"""Bounded foundation worker, dependency-injected and offline unless explicitly hosted.

No legacy writer or production entry point. Durable commits use psp_apply_processing.
"""
from datetime import datetime, timezone
from io import BytesIO
import time
import uuid
import hashlib
import requests
from urllib.parse import quote,urlsplit
import re

from foundation_content import discover_amendments, formats, version, relevance, event, PARSER,content_complete
from foundation_store import source_row, scope_row
from foundation_identity import stable_key, canonical_source_url
from processing_queue import make_job, ProcessingQueue
from coverage import compare_coverage
from runtime import SelectionReadBudgetExhausted
from phase_certification_guard import UnsupportedCertifiedFormat, CertificationStop
from foundation_events import history_events,committee_recommendations,transcript_votes
from amendment_interpretation import procedure_map,merge_procedures,vote_result,amendment_summary,amendment_content_analysis,CONTENT_VERSION,amendment_legal_interpretation,LEGAL_VERSION,explicit_nonvote,dependency_outcomes,VERSION as INTERPRETER


class Blocked(Exception):pass


class DailySourceConflict(ValueError):
    foundation_prewrite_stop=True
    foundation_write_not_started=True


# Discovery is one indivisible transaction. Match the existing result batch
# byte ceiling, but include the complete serialized RPC envelope here.
MAX_DISCOVERY_RPC_BYTES = 750_000
STOPPED_DISCOVERY_CASES = frozenset({'psp:10:print:189', 'psp:10:print:222'})
# Unresolved legacy observations are not admission candidates for daily work.
BLOCKED_DAILY_PN = frozenset('psp:10:sd:'+n for n in ('1776','2003','2099','2109'))
# Retained HOLDs bind immutable versions, never job revisions or entire prints.
HELD_INTERPRETATION_VERSIONS = frozenset({
    'psp:document-version:2af2a00e51861408dd406423a918d0ba614c67ddb6ba95581d69aa03d579d89f',  # ST 62/0
    'psp:document-version:2d951a49373acc76f6cb1eca92ae162db6da08205118427fc5050daf24c9b9e7',  # ST 223/0
    'psp:document-version:1e35546cca412ead9b30427cc81729036400eecb4286ad1d4cebb1640751df17',  # ST 253/0
    'psp:document-version:176aa93d3d5815a69ff3a99672389822af6248cc1353a91292f5bf22992121a4',  # ST 270/0
    'psp:document-version:078f0aafb2e29c80e2fad23ec5379573cbbcad917225b7df38c3bdcceeec1e87',  # SD 1134
    'psp:document-version:044985a1f5f012cd8a32704b93f1c75463f76263e62bc3b291c0f10d3623c3a1',  # SD 1249
    'psp:document-version:081bb116a2580eeca9876427badaaa15641ae3e94b6249f000dbab72e914b598',  # SD 1300
    'psp:document-version:06036c50dbd2e556cbc519b57737e0f45f695440bcadf28541ba5e3362122a39',  # SD 1306
})


class ProcessingUnconfirmed(RuntimeError):pass


class DebateTranscriptUnavailable(ValueError):
    """An official day index has no complete per-debate transcript attachment.

    Keep the job retryable; never parse the entire day or just its first speech
    as complete evidence for one print.
    """
    foundation_source_failure=True


def utc():return datetime.now(timezone.utc).isoformat()


def case_input_matches(current,case,completed):
    """Same revision contract for preselection and the authoritative handler."""
    watchdog=(current.get('payload') or {}).get('reason')=='bounded_active_case_watchdog'
    daily=(current.get('payload') or {}).get('pn_handoff') is True
    expected=(current.get('payload') or {}).get('case_metadata_hash') if watchdog or daily else current.get('input_version')
    if not expected and watchdog and case.get('metadata_hash'):
        dates=[datetime.fromisoformat(j['completed_at'].replace('Z','+00:00'))
               for j in completed if j.get('completed_at')]
        token=stable_key('watchdog',case['metadata_hash'],max(dates).isoformat() if dates else 'initial')
        if token==current.get('input_version'):expected=case['metadata_hash']
    return not (current.get('input_version') and case.get('metadata_hash') and expected!=case['metadata_hash'])


def link(ref, kind, identity):
    return {'id':stable_key('psp:source-link',ref['id'],kind,identity),'source_id':ref['id'],
        kind+'_id':identity,'relationship':'lists','evidence':{}}


def job(scope, kind, identity, task, input_version, now, payload=None):
    result=make_job(scope,kind,identity,task,input_version,now,payload)
    result.update(attempts=0,lease_owner=None,lease_until=None,completed_at=None,last_error_code=None)
    return result


class Store:
    def __init__(self,rpc,read,processing_rpc='psp_apply_processing'):
        self.rpc,self.read,self.processing_rpc=rpc,read,processing_rpc
        self.write_metrics=[]
    def rows(self,table,field,value):
        # Injected read must paginate and fail closed on incomplete HTTP results.
        return self.read(table+'?select=*&'+field+'=eq.'+quote(value,safe=''))
    def content_versions(self,document_ids,*,compact=False):
        """Batched, paginated coverage metadata; never transfer extracted texts."""
        identities=sorted(set(document_ids));result={identity:[] for identity in identities}
        columns = 'id,document_id,extraction_state,metadata'
        if compact:
            columns = ('id,document_id,extraction_state,source_url:metadata->source_url,'
                       'source_urls:metadata->source_urls')
        for offset in range(0,len(identities),50):
            group=identities[offset:offset+50]
            values=','.join('"'+identity+'"' for identity in group)
            rows=self.read('psp_document_versions?select='+columns
                           +'&document_id=in.'+quote('('+values+')',safe=''))
            for row in rows:
                if row['document_id'] not in group:raise ValueError('Unexpected coverage document identity')
                if compact:
                    # An array (including an empty array) takes precedence over
                    # the legacy single URL. Invalid values cannot prove coverage.
                    urls = row.pop('source_urls')
                    url = row.pop('source_url')
                    if urls is None:
                        urls = [url] if isinstance(url,str) else []
                    if not isinstance(urls,list) or any(not isinstance(u,str) for u in urls):
                        raise ValueError('Invalid version coverage URLs')
                    row['metadata'] = {'source_urls':urls}
                result[row['document_id']].append(row)
        return result
    def one(self,table,identity):
        rows=self.rows(table,'id',identity)
        if len(rows)!=1:raise ValueError('Missing or ambiguous processing entity')
        return rows[0]
    def by_ids(self,table,identities,field='id'):
        values=sorted(set(identities));rows=[]
        for offset in range(0,len(values),50):
            selected=','.join('"'+identity+'"' for identity in values[offset:offset+50])
            rows.extend(self.read(table+'?select=*&'+field+'=in.'+quote('('+selected+')',safe='')))
        return rows
    def job_states(self,identities):
        values=sorted(set(identities));rows=[]
        for offset in range(0,len(values),100):
            selected=','.join('"'+identity+'"' for identity in values[offset:offset+100])
            rows.extend(self.read('psp_processing_jobs?select=id,state&id=in.'+quote('('+selected+')',safe='')))
        if len(rows)!=len({r['id'] for r in rows}):raise ValueError('Duplicate historical state proof')
        return rows
    def revised_votes(self, events):
        identities=sorted({e['id'] for e in events if e['change_type']=='vote'})
        revised=set()
        for start in range(0,len(identities),50):
            selected=quote('('+','.join(identities[start:start+50])+')',safe='')
            revised.update(row['id'] for row in self.read('psp_parliamentary_events?select=id&id=in.'+selected+
                                                            '&metadata->live_vote_revision=not.is.null'))
        return revised

    def commit(self,current,payload,finish=True):
        from phase_certification_guard import validate_payload
        if current.get('job_type')=='discover_case':
            protected=self.revised_votes(payload.get('psp_parliamentary_events',[]))
            if protected:
                payload={**payload,'psp_parliamentary_events':[e for e in payload['psp_parliamentary_events'] if e['id'] not in protected]}
                for table in ('psp_event_cases','psp_source_links'):
                    if table in payload:payload[table]=[item for item in payload[table] if item.get('event_id') not in protected]
        if (current.get('payload') or {}).get('pn_handoff'):
            for task in payload.get('psp_processing_jobs',[]):
                task['payload']={**task.get('payload',{}),'pn_handoff':True}
        scope=getattr(self,'daily_content_scope',None)
        if scope is not None:
            if current.get('document_id') not in scope.pins:
                raise Blocked('daily_document_scope')
            allowed={'psp_documents','psp_document_versions','psp_source_references','psp_source_links',
                     'psp_processing_jobs','psp_coverage_scopes','psp_coverage_checks',
                     'psp_parliamentary_events','psp_event_cases','psp_event_documents'}
            if set(payload)-allowed:raise Blocked('daily_content_write_scope')
            for table in ('psp_documents','psp_document_versions','psp_processing_jobs'):
                for row in payload.get(table,[]):
                    if (row['id'] if table=='psp_documents' else row.get('document_id')) not in scope.pins:
                        raise Blocked('daily_payload_document_scope')
            for v in payload.get('psp_document_versions',[]):
                old=scope.existing_analysis.get(v['id'])
                if old is not None and v.get('metadata',{}).get('content_analysis')!=old:
                    raise Blocked('daily_existing_analysis_preserved')
            if any(e.get('change_type')!='document_publication' for e in payload.get('psp_parliamentary_events',[])):
                raise Blocked('daily_event_scope')
            for task in payload.get('psp_processing_jobs',[]):
                if task['job_type'] not in ('discover_document','extract_document') and not (
                    task['job_type']=='interpret_document' and task.get('payload',{}).get('reason')=='content_analysis_refresh'):
                    raise Blocked('daily_child_scope')
        validate_payload(self, payload)
        if getattr(self,'regular_input_priority',False) and (
                (current.get('payload') or {}).get('origin')=='regular_sync' or
                current['id'] in getattr(self,'history_urgent_ids',set())):
            for task in payload.get('psp_processing_jobs',[]):
                task['payload']={**task.get('payload',{}),'origin':'regular_sync'}
        deadline=getattr(self,'history_work_deadline',None)
        if deadline is not None and time.monotonic()+90>deadline:
            # No processing RPC or uncertain metric yet. Native retry records
            # this controlled deferral; genuine transport/DB errors still STOP.
            raise TimeoutError('Processing budget exhausted')
        rpc='psp_apply_processing_delta' if 'psp_amendment_metadata_deltas' in payload else self.processing_rpc
        args={'p_job':current['id'],'p_owner':current['lease_owner'],'p_payload':payload,'p_finish':finish}
        import json
        metric=dict(job_id=current['id'],rpc=rpc,payload_bytes=len(json.dumps(args,allow_nan=False).encode()),
            amendment_deltas=len(payload.get('psp_amendment_metadata_deltas',[])),finish=finish,confirmed=False)
        if current.get('job_type') in {'discover_case','discover_document'} and metric['payload_bytes']>MAX_DISCOVERY_RPC_BYTES:
            # No RPC/prefix has been sent. The worker retains this job as
            # blocked, without changing canonical data or retrying it.
            raise Blocked('discovery_rpc_size_limit_exceeded')
        started=time.monotonic()
        attempted=True
        try:
            result=self.rpc(rpc,args)
            if result is not True:raise ProcessingUnconfirmed('Processing transaction was not confirmed')
            metric['confirmed']=True
            if getattr(self,'regular_input_priority',False):
                published=getattr(self,'published_content_documents',set())
                published.update(v['document_id'] for v in payload.get('psp_document_versions',[])
                                 if v.get('metadata',{}).get('content_analysis'))
                self.published_content_documents=published
            if scope is not None:
                from copy import deepcopy
                scope.expected_analysis.update({v['id']:deepcopy(v.get('metadata',{}).get('content_analysis'))
                    for v in payload.get('psp_document_versions',[])})
            return result
        except Exception as exc:
            # Transport errors/invalid JSON can also leave a write unconfirmed.
            # Preserve the original error (including CAS/provenance details),
            # but never claim another job in the same normal or scoped run.
            attempted=not getattr(exc,'foundation_write_not_started',False)
            if attempted:exc.foundation_rpc_unconfirmed=True
            raise
        finally:
            metric['seconds']=time.monotonic()-started
            if attempted:self.write_metrics.append(metric)
    def commit_review_chunks(self,current,payload,before_write=lambda:None):
        """Resumable PASS B reviews, then atomic document completion.

        Each PN's CAS + audit append remains atomic. A failed chunk leaves the
        document unmarked and the job unfinished, so a fresh retry reconciles
        again and compact_amendments omits previously committed, unchanged PN.
        No outcome or cross-PN decision is written by this path.
        """
        from metadata_delta import review_chunks
        if current['job_type']!='interpret_document' or self.processing_rpc!='psp_apply_processing_v2':
            raise ValueError('Split reviews require v2 interpretation job')
        chunks=review_chunks(payload)  # validate the ENTIRE plan before writing
        if len(chunks)<=1:
            before_write()
            return self.commit(current,payload)
        final={k:v for k,v in payload.items() if k!='psp_amendment_metadata_deltas'}
        # v2 verifies the existing version identity/hash and retains its text.
        # Interpretation only changes metadata; do not resend megabytes of text.
        final['psp_document_versions']=[{k:v[k] for k in ('id','document_id','content_sha256','media_type','metadata')}
                                        for v in payload.get('psp_document_versions',[])]
        for chunk in chunks:
            before_write()
            self.commit(current,{'psp_amendment_metadata_deltas':chunk},finish=False)
        before_write()
        return self.commit(current,final,finish=True)

    def commit_discovery_chunks(self,current,payload,before_write=lambda:None):
        """Validate the whole bounded plan first; completion/coverage is last.

        Existing p_finish=False RPCs check the live lease on every transaction.
        Confirmed prefixes are idempotent; an uncertain write stops the worker.
        No job is marked completed and no COMPLETE check is published early.
        """
        import json
        order=('psp_source_references','psp_coverage_scopes','psp_documents',
               'psp_document_versions','psp_amendments','psp_parliamentary_events',
               'psp_event_cases','psp_event_documents','psp_source_links',
               'psp_amendment_metadata_deltas','psp_processing_jobs','psp_coverage_checks')
        def size(part,finish=False):
            return len(json.dumps(dict(p_job=current['id'],p_owner=current['lease_owner'],
                p_payload=part,p_finish=finish),allow_nan=False).encode())
        if size(payload,True)<=MAX_DISCOVERY_RPC_BYTES and all(len(v)<=1000 for v in payload.values()):
            before_write();return self.commit(current,payload)
        if (current['job_type'] not in {'discover_case','discover_document'}
                or self.processing_rpc!='psp_apply_processing_v2' or set(payload)-set(order)):
            raise Blocked('unsupported_discovery_chunk_contract')
        plan=[]
        for table in order:
            rows=payload.get(table,[])
            if not isinstance(rows,list):raise Blocked('invalid_discovery_chunk_contract')
            group=[]
            for row in rows:
                if not isinstance(row,dict) or size({table:[row]})>MAX_DISCOVERY_RPC_BYTES:
                    raise Blocked('discovery_rpc_size_limit_exceeded')
                if group and (len(group)>=1000 or size({table:group+[row]})>MAX_DISCOVERY_RPC_BYTES):
                    plan.append({table:group});group=[]
                group.append(row)
            if group:plan.append({table:group})
        # Coverage writes and finish share one final transaction. Reject a final
        # coverage batch too large to be atomic before sending any prefix.
        checks=[p for p in plan if 'psp_coverage_checks' in p]
        if len(checks)>1:raise Blocked('discovery_coverage_size_limit_exceeded')
        final=checks[0] if checks else {}
        if size(final,True)>MAX_DISCOVERY_RPC_BYTES:raise Blocked('discovery_rpc_size_limit_exceeded')
        for part in plan:
            if 'psp_coverage_checks' in part:continue
            before_write();self.commit(current,part,finish=False)
        before_write();return self.commit(current,final,finish=True)
    def fail(self,current,state,reason):
        import runtime
        budget=runtime._daily_budget
        cleanup=bool((current.get('payload')or{}).get('pn_handoff') and runtime._regular_active and budget
                     and (budget.stopped or reason=='daily_budget_stop')
                     and not getattr(runtime._regular_error,'uncertain_write',False)
                     and not getattr(runtime._regular_error,'foundation_rpc_unconfirmed',False))
        phase=budget.phase if budget else None
        try:
            # A safe prewrite/read stop may release only this owned native claim
            # using the existing cleanup ledger. An uncertain write never enters.
            if cleanup:budget.phase='reconcile'
            return self.rpc('psp_fail_processing',{'p_id':current['id'],'p_owner':current['lease_owner'],
                'p_state':state,'p_error_code':reason[:100]})
        finally:
            if cleanup:budget.phase=phase

    def commit_result_chunks(self,current,payload,before_write=lambda:None):
        from metadata_delta import result_write_plan
        if self.processing_rpc!='psp_apply_processing_v2':raise ValueError('Result writes require v2')
        prefix,chunks,final=result_write_plan(payload)
        if prefix:
            before_write();self.commit(current,prefix,finish=False)
        for chunk in chunks:
            before_write();self.commit(current,{'psp_amendment_metadata_deltas':chunk},finish=False)
        before_write()
        return self.commit(current,final,finish=True)
    def eligible(self,types,now):
        instant=quote(now,safe='')
        rows=self.read('psp_processing_jobs?select=id,case_id,document_id,job_type,state,attempts,input_version,available_at,enqueued_at,lease_until,payload'
            +'&or=(and(state.in.(pending,retry),available_at.lte.'+instant+'),and(state.eq.running,lease_until.lte.'+instant+'))'
            +'&order=available_at.asc,enqueued_at.asc,id.asc')
        # Waiting retries rotate to their availability time. Sorting solely by
        # original enqueue time lets permanently failing old jobs starve new work.
        ordered=sorted((r for r in rows if r['job_type'] in types
            and not (r['job_type']=='discover_case' and r.get('case_id') in STOPPED_DISCOVERY_CASES)
            and not (r['job_type']=='interpret_document'
                and (r.get('payload') or {}).get('version_id') in HELD_INTERPRETATION_VERSIONS)),
            key=lambda r:(r.get('lease_until') if r['state']=='running' else r['available_at'],r['enqueued_at'],r['id']))
        # Read only light revision evidence. No claim/state/retry mutation for
        # superseded jobs; the handler repeats this check after the claim.
        case_ids=sorted({r['case_id'] for r in ordered if r['job_type']=='discover_case' and r.get('input_version')})
        cases={};completed={}
        for offset in range(0,len(case_ids),50):
            values=quote('('+','.join('"'+v+'"' for v in case_ids[offset:offset+50])+')',safe='')
            cases.update({c['id']:c for c in self.read('psp_cases?select=id,metadata_hash&id=in.'+values)})
        legacy={r['case_id'] for r in ordered if r['job_type']=='discover_case'
                and (r.get('payload') or {}).get('reason')=='bounded_active_case_watchdog'
                and not (r.get('payload') or {}).get('case_metadata_hash')}
        if getattr(self,'regular_input_priority',False):
            # Same revision proof, bounded batches rather than one REST call per case.
            identities=sorted(legacy);completed={identity:[] for identity in identities}
            for offset in range(0,len(identities),50):
                values=quote('('+','.join('"'+v+'"' for v in identities[offset:offset+50])+')',safe='')
                for done in self.read('psp_processing_jobs?select=case_id,completed_at&job_type=eq.discover_case&state=eq.completed&case_id=in.'+values):
                    if done['case_id'] not in completed:raise ValueError('Unexpected completed discovery case')
                    completed[done['case_id']].append(done)
        else:
            for identity in sorted(legacy):
                completed[identity]=self.read('psp_processing_jobs?select=completed_at&job_type=eq.discover_case&state=eq.completed&case_id=eq.'+quote(identity,safe=''))
        ordered=[r for r in ordered if r['job_type']!='discover_case' or r.get('case_id') not in cases
                 or case_input_matches(r,cases[r['case_id']],completed.get(r['case_id'],[]))]
        if getattr(self,'regular_input_priority',False):
            deferrals={r['id']:'obsolete_case_revision' for r in rows if r['job_type']=='discover_case'
                       and r.get('case_id') in cases and not case_input_matches(r,cases[r['case_id']],completed.get(r['case_id'],[]))}
            document_ids=sorted({r['document_id'] for r in ordered if r.get('document_id')})
            documents={}
            for offset in range(0,len(document_ids),100):
                values=quote('('+','.join('"'+v+'"' for v in document_ids[offset:offset+100])+')',safe='')
                documents.update({d['id']:d for d in self.read('psp_documents?select=id,metadata_hash&id=in.'+values)})
            for row in ordered:
                expected=(row.get('payload') or {}).get('document_metadata_hash')
                actual=documents.get(row.get('document_id'),{}).get('metadata_hash')
                if expected and actual and expected!=actual:deferrals[row['id']]='obsolete_document_revision'
            version_ids=sorted({r.get('payload',{}).get('version_id') for r in ordered
                                if r['job_type']=='interpret_document' and r.get('payload',{}).get('version_id')})
            versions={}
            for offset in range(0,len(version_ids),100):
                values=quote('('+','.join('"'+v+'"' for v in version_ids[offset:offset+100])+')',safe='')
                versions.update({v['id']:v for v in self.read('psp_document_versions?select=id,extraction_state,interpreter_version:metadata->>interpreter_version&id=in.'+values)})
            for row in ordered:
                if row['job_type']!='interpret_document':continue
                meta=row.get('payload') or {};v=versions.get(meta.get('version_id'))
                if not v or v.get('extraction_state')!='read':deferrals[row['id']]='waiting_readable_version'
                elif meta.get('reason')=='interpreter_upgrade' and meta.get('interpreter_version')==v.get('interpreter_version'):
                    deferrals[row['id']]='interpreter_already_current'
            ordered=[r for r in ordered if r['id'] not in deferrals]
            from collections import Counter
            self.regular_selection_evidence={'scope':'due_selection_snapshot_not_global_coverage',
                'due':len(rows),'ready_candidates':len(ordered),'deferred':dict(Counter(deferrals.values()))}
        priority=getattr(self,'priority_discovery_cases',set())
        # Stable promotion within the case-discovery lane only. Keep all other
        # lanes, claims, dependencies and unavailable retries unchanged.
        ordered.sort(key=lambda r:not (r['job_type']=='discover_case' and r.get('case_id') in priority))
        # One lane per type: ready interpretation gets the first turn, but cannot
        # consume the entire queue before discovery/extraction get a turn.
        lanes={kind:[] for kind in ('interpret_document','discover_debate','discover_case',
                                   'discover_document','extract_document','revalidate_document') if kind in types}
        for row in ordered:lanes.setdefault(row['job_type'],[]).append(row['id'])
        result=[]
        while any(lanes.values()):
            for kind,lane in lanes.items():
                for _ in range(4 if kind=='interpret_document' else 1):
                    if lane:result.append(lane.pop(0))
        if getattr(self,'current_work_priority',False):
            from foundation_watchdog import prioritize_current
            result=prioritize_current(self,rows,result,now,priority)
        return result

    def eligible_for_ids(self,types,now,identities):
        """Native eligibility on an explicit bounded window; claims still arbitrate."""
        identities=list(dict.fromkeys(identities))
        if len(identities)>32:raise ValueError('Historical selection window exceeds32')
        if not identities:return []
        values=quote('('+','.join('"'+i+'"' for i in identities)+')',safe='')
        def read(query):
            if query.startswith('psp_processing_jobs?') and '&or=' in query:
                query+='&id=in.'+values
            return self.read(query)
        return Store(self.rpc,read,self.processing_rpc).eligible(types,now)



class Worker:
    def __init__(self,store,fetch,*,ocr=None,page_ocr=None,seconds=120,max_jobs=10,clock=time.monotonic,now=utc,follow_events=False,result_reconstruction=True):
        self.store,self.fetch,self.ocr=store,fetch,ocr
        self.seconds,self.max_jobs,self.clock,self.now=seconds,max_jobs,clock,now
        self.started=None
        self.requests=0
        self.failed_sources=[]
        self.technical_errors=[]
        self.deferred_unsupported_formats=[]
        self.last_source=None
        self.follow_events=follow_events
        self.result_reconstruction=result_reconstruction
        self.page_ocr=page_ocr
        self._pn_global_inventory=None
    def get(self,url):
        if not self.result_reconstruction and getattr(self.store,'daily_content_scope',None) is None:
            raise RuntimeError('Content-only interpretation cannot fetch source content')
        canonical_source_url(url)
        if self.started is not None and self.clock()-self.started>=self.seconds:raise TimeoutError('Processing budget exhausted')
        self.requests+=1
        self.last_source=url
        try:
            response=self.fetch(url)
            if hasattr(response,'raise_for_status'):response.raise_for_status()
        except Exception as exc:
            from runtime import SourceRejected,SourceUnavailable
            if type(exc) is ValueError and str(exc)=='Source exceeds 20 MB budget':
                raise Blocked('document_size_limit') from None
            if isinstance(exc,(requests.RequestException,SourceRejected,SourceUnavailable)):
                exc.foundation_source_failure=True
            raise
        if len(response.content)>20_000_000:raise Blocked('document_size_limit')
        return response
    def discover_case(self,current):
        case=self.store.one('psp_cases',current['case_id']);now=self.now()
        daily=(current.get('payload') or {}).get('pn_handoff') is True
        if daily and (case['id'] in STOPPED_DISCOVERY_CASES or case.get('processing_scope')!='active'):
            raise Blocked('daily_discovery_scope')
        url=case.get('source_metadata',{}).get('history_url')
        if not url:
            # Publication-list stubs can precede their bounded registry batch.
            # They are not a parsed PN inventory and must not fail other work
            # with KeyError. Registry enrichment enqueues its own new revision.
            raise Blocked('registry_metadata_not_ready')
        legacy_watchdog=(current.get('payload') or {}).get('reason')=='bounded_active_case_watchdog' and not (current.get('payload') or {}).get('case_metadata_hash')
        completed=([j for j in self.store.rows('psp_processing_jobs','case_id',case['id'])
                    if j.get('job_type')=='discover_case' and j.get('state')=='completed'] if legacy_watchdog else [])
        if not case_input_matches(current,case,completed):
            raise Blocked('stale_case_input')
        if daily:url=f"https://www.psp.cz/sqw/ppn.sqw?o={case['period']}&ct={case['print_no']}"
        try:
            response=self.get(url)
        except Exception as exc:
            if isinstance(exc,requests.RequestException) or getattr(exc,'foundation_source_failure',False):
                scope=case['id']+':amendments'
                actual=self.store.rows('psp_amendments','case_id',case['id'])
                check=compare_coverage(None,[a['id'] for a in actual],source_complete=False,failed=True)
                check['details'].update(classification='FETCH_FAILED',reason=type(exc).__name__,
                    source_url=url,checked_at=now)
                # Preserve all old observations and source rows. This is a new
                # failed inspection, not a successful zero-item snapshot.
                scopes=[] if self.store.rows('psp_coverage_scopes','id',scope) else [scope_row(scope,'amendments',{},now,case['id'])]
                self.store.commit(current,{'psp_coverage_scopes':scopes,
                    'psp_coverage_checks':[dict(id=stable_key('psp:coverage-fetch-failure',scope,current['id'],now),
                        scope_id=scope,checked_at=now,parser_version=PARSER,**check)]},finish=False)
            raise
        found=discover_amendments(response.text,case,now)
        if daily:
            if hashlib.sha256(response.content).hexdigest()!=current['payload']['registry_sha256']:
                raise Blocked('daily_registry_source_changed')
            if not found['complete']:raise ValueError('missing_or_ambiguous_pn_table')
            wanted=set(current['payload']['amendment_ids'])
            from interpretation_refresh import CONTENT_HOLD_PN,DailyContentScope
            if wanted & (CONTENT_HOLD_PN|BLOCKED_DAILY_PN):raise Blocked('daily_PN_HOLD')
            if not wanted<=set(found['expected_ids']):raise Blocked('daily_registry_identity_changed')
            source_pn={a['id']:a for a in found['amendments']}
            source_docs={d['id']:d for d in found['documents']}
            pn_writes=set();doc_writes=set()
            pinned_pn={a['id']:a for a in self.store.by_ids('psp_amendments',wanted)}
            pinned_docs={d['id']:d for d in self.store.by_ids('psp_documents',[i+':document'for i in wanted])}
            for identity in wanted:
                prior=[pinned_pn[identity]]if identity in pinned_pn else []
                actual=DailyContentScope.row_hash(prior[0]) if len(prior)==1 else None
                desired=source_pn[identity]
                def same_value(key,left,right):
                    if key=='submitted_at' and left and right:
                        return datetime.fromisoformat(left.replace('Z','+00:00'))==datetime.fromisoformat(right.replace('Z','+00:00'))
                    return left==right
                # A previously acknowledged discovery chunk can already contain
                # this row. Skip identical owned fields; never replay old defaults
                # over newer results or require rewriting a completed prefix.
                same=bool(len(prior)==1 and all(same_value(k,prior[0].get(k),v) for k,v in desired.items()
                    if k!='source_metadata' and v is not None) and all(prior[0].get('source_metadata',{}).get(k)==v
                    for k,v in desired['source_metadata'].items()if k in ('source_url','description')))
                if len(prior)>1 or (not same and actual!=current['payload']['pn_preimages'][identity]):
                    raise DailySourceConflict('daily_PN_CAS')
                if not same:pn_writes.add(identity)
                docs=[pinned_docs[identity+':document']]if identity+':document'in pinned_docs else []
                actual=docs[0]['metadata_hash'] if len(docs)==1 else None
                if actual==source_docs[identity+':document']['metadata_hash']:
                    if docs[0]['case_id']!=case['id']:raise DailySourceConflict('daily_document_identity')
                elif len(docs)>1 or actual!=current['payload']['document_preimages'][identity]:
                    raise DailySourceConflict('daily_document_CAS')
                else:doc_writes.add(identity+':document')
            daily_documents=[d for d in found['documents']if d['id'].removesuffix(':document')in wanted]
            daily_amendments=[a for a in found['amendments']if a['id']in wanted]
            found={**found,'amendments':[a for a in found['amendments']if a['id']in pn_writes],
                   'documents':[d for d in found['documents']if d['id']in doc_writes]}
        from pn_coverage import disposition, search_url, search_inventory, NOT_APPLICABLE
        independent=None; search_failure=None
        if not found['complete'] and case.get('psp_type') not in NOT_APPLICABLE:
            lookup=search_url(case)
            try:
                check=self.get(lookup)
                independent=search_inventory(check.text,case,getattr(check,'url',None) or lookup)
                independent.update(source_url=lookup,source_sha256=hashlib.sha256(check.content).hexdigest(),checked_at=now)
            except requests.RequestException as exc:
                search_failure=type(exc).__name__
        global_inventory=None
        if not found['complete'] and case.get('psp_type') not in NOT_APPLICABLE:
            from pn_coverage import fetch_global_inventory
            if self._pn_global_inventory is None:
                try:
                    self._pn_global_inventory=fetch_global_inventory(self.get,period=case['period'])
                except Exception as exc:
                    if not (isinstance(exc,requests.RequestException) or getattr(exc,'foundation_source_failure',False)):raise
                    self._pn_global_inventory=dict(complete=False,reason='global_search_fetch_failed',error=type(exc).__name__)
            global_inventory=self._pn_global_inventory
            if global_inventory.get('complete') and case['id'] not in global_inventory['identities'].values():
                found={**found,'complete':True,'expected_ids':[]}
        diagnosis=disposition(found,case,now,url,response.content,search=independent,search_error=search_failure)
        if global_inventory:
            diagnosis['global_inventory']={k:v for k,v in global_inventory.items() if k!='identities'}
            if found['complete'] and not found['expected_ids'] and global_inventory.get('complete'):
                diagnosis['reason']='zero_from_complete_official_term_written_PN_register'
                diagnosis['observation']='PN_TABLE_ABSENT'
        if diagnosis['classification']=='DENOMINATOR_UNKNOWN':found['complete']=False
        scope=case['id']+':amendments'
        ref=source_row(url,'print_history',PARSER,now)
        ref['source_metadata']['content_sha256']=hashlib.sha256(response.content).hexdigest()
        jobs=[]
        for d in (daily_documents if daily else found['documents']):
            parts=d['source_metadata'].get('required_parts',[])
            if parts:
                jobs += [job(scope,'document',d['id'],'extract_document',stable_key('part-input',d['metadata_hash'],p['url']),now,{'url':p['url']}) for p in parts]
            else:jobs.append(job(scope,'document',d['id'],'extract_document',d['metadata_hash'],now))
        existing=self.store.rows('psp_amendments','case_id',case['id'])
        for amendment in found['amendments']:
            prior=next((a for a in existing if a['id']==amendment['id']),None)
            if prior:
                if daily and amendment.get('official_sd_id') is None:
                    amendment['official_sd_id']=prior.get('official_sd_id')
                amendment['source_metadata']={**prior['source_metadata'],**amendment['source_metadata'],
                    **{k:v for k,v in prior['source_metadata'].items() if k in ('outcomes','outcome_state','relevance','interpretation_state')}}
        for document in found['documents']:
            prior=self.store.rows('psp_documents','id',document['id'])
            if prior:
                if daily:document['first_detected_at']=prior[0]['first_detected_at']
                if daily and 'required_parts'not in document['source_metadata']:
                    prior[0]['source_metadata'].pop('required_parts',None)
                document['source_metadata']={**prior[0]['source_metadata'],**document['source_metadata'],
                    **{k:v for k,v in prior[0]['source_metadata'].items() if k in ('relevance','interpretation_state')}}
        observed_writes=[a['id']for a in found['amendments']]if daily else (found['expected_ids']or[])
        coverage=compare_coverage(found['expected_ids'],[a['id'] for a in existing]+observed_writes,source_complete=found['complete'])
        coverage['details'].update(diagnosis)
        if not found['complete']:
            coverage['details'].update(reason=diagnosis['reason'],source_url=url,
                source_sha256=ref['source_metadata']['content_sha256'])
        payload={'psp_documents':found['documents'],'psp_amendments':found['amendments'],
            'psp_source_references':[ref], 'psp_source_links':[link(ref,'amendment',a['id']) for a in (daily_amendments if daily else found['amendments'])]+[link(ref,'document',d['id']) for d in (daily_documents if daily else found['documents'])],
            'psp_coverage_scopes':[scope_row(scope,'amendments',{'expected_ids':found['expected_ids'],'pn_discovery':diagnosis},now,case['id'])],
            'psp_coverage_checks':[{'id':stable_key('psp:coverage',scope,'evidence',found['expected_ids'] or []),
                'scope_id':scope,'checked_at':now,'parser_version':PARSER,**coverage}],
            'psp_processing_jobs':jobs}
        if daily:
            # Same processing RPC and native child jobs, no case/result rewrite.
            # Preserve the source observation time when resuming cached evidence.
            observed=current['payload']['registry_checked_at']
            ref['last_verified_at']=observed
            for row in payload['psp_documents']:row['last_verified_at']=observed
            from metadata_delta import compact_amendments
            payload=compact_amendments(payload,{a['id']:a for a in existing})
            self.store.commit_discovery_chunks(current,payload)
            return
        events,outputs=history_events(response.text,case,now)
        if self.follow_events:
            from foundation_lifecycle import registry_events
            from psp_registry import REGISTRY_URL
            registry_rows=registry_events(case,now)
            registry_ref=source_row(REGISTRY_URL,'registry',PARSER,now)
            payload['psp_source_references'].append(registry_ref)
            payload['psp_source_links'] += [{**link(registry_ref,'event',e['id']),'evidence':e['metadata']['evidence']} for e in registry_rows]
            # Prefer the richer history wording; retain official transition data.
            merged={e['id']:e for e in registry_rows}
            for e in events:
                if e['id'] in merged:
                    e['metadata']={**merged[e['id']]['metadata'],**e['metadata']}
                merged[e['id']]=e
            events=list(merged.values())
            for item in events:
                debate=item['metadata']['evidence'].get('debate_url')
                if debate:
                    jobs.append(job(scope,'case',case['id'],'discover_debate',
                        stable_key('debate-input-v2',case['id'],debate,item.get('occurred_on') or 'date-unknown',INTERPRETER),now,
                        {'url':debate,'occurred_on':item['occurred_on']}))
        for document in found['documents']:
            publication=event(case['period'],document['id'],'document_publication',now,
                evidence={'source_url':url,'document_url':document['source_metadata']['source_url'],'reference':document['full_reference']})
            publication['metadata'].update(summary='Zveřejněn '+document['full_reference'],
                published_on=document['published_on'],published_at=document['published_at'])
            events.append(publication)
            outputs.append({'event_id':publication['id'],'document_id':document['id'],'relationship':'publication'})
        known_docs={d['id'] for d in self.store.rows('psp_documents','case_id',case['id'])}
        known_docs.update(d['id'] for d in found['documents'])
        payload['psp_parliamentary_events']=events
        payload['psp_event_cases']=[{'event_id':e['id'],'case_id':case['id']} for e in events]
        payload['psp_event_documents']=[r for r in outputs if r['document_id'] in known_docs]
        payload['psp_source_links'] += [{**link(ref,'event',e['id']),'evidence':e['metadata']['evidence']} for e in events
                                       if e['metadata']['evidence'].get('source_url')==url]
        prior_checks=self.store.rows('psp_coverage_checks','scope_id',scope)
        for dimension in ('content','interpretation'):
            if dimension=='interpretation' and any(c['dimension']==dimension for c in prior_checks):continue
            read=[]
            if dimension=='content':
                documents={d['id']:d for d in self.store.rows('psp_documents','case_id',case['id']) if d['document_kind']=='written_amendment'}
                documents.update((d['id'],d) for d in found['documents'])
                versions=self.store.content_versions(documents)
                read=[identity for identity,d in documents.items() if content_complete(d,versions[identity])]
            check=compare_coverage([d['id'] for d in found['documents']] if dimension=='content' and found['complete'] else None,read,
                source_complete=dimension=='content' and found['complete'],dimension=dimension)
            payload['psp_coverage_checks'].append({'id':stable_key('psp:coverage',scope,dimension),
                'scope_id':scope,'checked_at':now,'parser_version':PARSER,**check})
        # This discovery inspection is finished, not necessarily its coverage.
        # Unknown inventory remains explicit and the bounded watchdog checks it
        # later. Only a failed request/parser operation is a technical retry.
        self.commit(current,payload,finish=True)

    def discover_debate(self,current):
        from legislative_evidence import resolve_transcript_link
        case=self.store.one('psp_cases',current['case_id']);now=self.now()
        url=current['payload']['url'];response=self.get(url)
        if '/stenprot/' not in url:raise ValueError('Expected official debate source')
        # History frequently links a day index with an anchor, not the transcript.
        aggregate_response=None
        try:
            target,resolution=resolve_transcript_link(response.text,url,case,current['payload'].get('occurred_on'))
        except ValueError:
            if re.search(r'/\d+-\d+\.html$',urlsplit(url).path):
                from legislative_evidence import linked_transcript_aggregate
                try:
                    target,resolution,aggregate_response=linked_transcript_aggregate(
                        response.text,url,case,current['payload'].get('occurred_on'),self.get)
                except ValueError:
                    raise DebateTranscriptUnavailable('Official debate transcript attachment unavailable') from None
            else:target=url;resolution=None
        if resolution:
            resolution.update(index_content_sha256=hashlib.sha256(response.content).hexdigest(),
                              job_id=current['id'],input_version=current.get('input_version'),parser_version=PARSER)
        if target!=url:url=target;response=aggregate_response if aggregate_response is not None else self.get(url)
        if hasattr(self.store,'prepare_transcript'):
            self.store.prepare_transcript(case['id'])
        amendments=self.store.rows('psp_amendments','case_id',case['id'])
        maps=[];procedure_versions=[]
        for document in self.store.rows('psp_documents','case_id',case['id']):
            if document.get('category') not in {'positions','proposals'}:continue
            for version in self.store.rows('psp_document_versions','document_id',document['id']):
                if version['extraction_state']!='read':continue
                from source_html import content_root
                from procedural_mapping import transcript_definition_map
                mapping=transcript_definition_map(document,version,amendments,
                    content_root(response.text).get_text(' ',strip=True),case['id'],current['payload'].get('occurred_on'))
                if mapping:maps.append(mapping);procedure_versions.append(version)
        events=transcript_votes(response.text,case,url,now,current['payload'].get('occurred_on'),
                                known_sd={a['sd_no'] for a in amendments},procedures=merge_procedures(maps))
        ref=source_row(url,'plenary_transcript',PARSER,now)
        ref['source_metadata']['content_sha256']=hashlib.sha256(response.content).hexdigest()
        if resolution:ref['source_metadata']['transcript_resolution']=resolution
        refs=[ref];source_links=[];vote_proofs={}
        if resolution and resolution['contract']=='transcript-linked-aggregate-1':
            # Include every fetched link in processing-input receipts, not only
            # the final aggregate. Source changes must invalidate receipt reuse.
            for address,hash_key in ((resolution['original_url'],'index_content_sha256'),
                                     (resolution['speech_url'],'speech_content_sha256')):
                intermediate=source_row(address,'plenary_transcript',PARSER,now)
                intermediate['source_metadata'].update(content_sha256=resolution[hash_key],
                    transcript_resolution=resolution,role='aggregate_resolution_evidence')
                refs.append(intermediate)
        from conditional_reconstruction import candidate_rules
        conditional_labels={s for v in procedure_versions for s,t,q in candidate_rules(v['extracted_text'],merge_procedures(maps))}
        for item in events:
            meta=item['metadata'];links=meta.get('amendment_links',[])
            conditional_candidate=bool(meta.get('case_link',{}).get('state')=='verified' and any(
                re.search(r'pozměňovací návrh\s+(?:pod písmenem\s+)?'+re.escape(label)+r'(?![A-Z0-9])',meta['evidence']['quote'],re.I)
                for label in conditional_labels))
            if not links and not (maps and meta.get('procedure_approval')) and not conditional_candidate:continue
            proof_response=self.get(meta['vote_url']);proof=vote_result(proof_response.text)
            from voting_scope import verify_vote_proof
            verify_vote_proof(meta,proof,getattr(proof_response,'url',None) or meta['vote_url'])
            vote_proofs[meta['official_id'].split(':')[-1]]={'result':proof,'source_url':meta['vote_url']}
            meta.update(amendment_link_state='verified' if links else 'unverified',vote_result=proof,interpreter_version=INTERPRETER)
            from voting_scope import suitability
            meta['voting_suitability']={'state':suitability(item),'version':'pn-vote-scope-1'}
            proof_ref=source_row(meta['vote_url'],'plenary_vote',PARSER,now)
            proof_ref['source_metadata']['content_sha256']=hashlib.sha256(proof_response.content).hexdigest()
            refs.append(proof_ref);source_links.append({**link(proof_ref,'event',item['id']),'evidence':proof})
            for identity in links:
                procedure_ref=source_row(identity['source_url'],'document_content',PARSER,now)
                refs.append(procedure_ref);source_links.append({**link(procedure_ref,'event',item['id']),'evidence':identity})
        from source_html import content_root
        from foundation_content import clean
        paragraphs=[]
        for paragraph in content_root(response.text).find_all('p'):
            text=clean(paragraph.get_text(' ',strip=True));paragraphs.append(text)
            if re.search(r'končím projednávání (?:tohoto )?bodu|končím tento bod',text,re.I):break
        transcript=' '.join(paragraphs);mapping=merge_procedures(maps)
        nonvotes=explicit_nonvote(transcript,mapping,url)
        approved=any(e['metadata'].get('procedure_approval') and e['metadata'].get('vote_result',{}).get('outcome')=='adopted' for e in events)
        for version in procedure_versions:
            for outcome in dependency_outcomes(version['extracted_text'],mapping,events,procedure_approved=approved):
                # The precise condition must also be stated in the voted plenary procedure.
                if outcome['position_quote'] in transcript:nonvotes.append(outcome)
        for outcome in nonvotes:
            if any(outcome['label']==x['label'] for e in events for x in e['metadata'].get('amendment_links',[])):continue
            item=event(case['period'],stable_key('procedure-result',case['id'],outcome.get('version_id'),outcome['label'],url),
                'plenary_proceeding',now,body_id='PSP',body_name='Plénum PSP',on=current['payload'].get('occurred_on'),
                evidence={'source_url':url,'procedure':outcome,'quote':outcome['position_quote']})
            item['metadata'].update(summary=outcome['position_quote'],outcome=outcome['state'],
                amendment_link_state='verified',amendment_links=[{**outcome,'procedure_step':outcome['label'],'group_vote':False}],
                dependency_label=outcome.get('dependency_label'))
            events.append(item)
            if outcome.get('source_url') and outcome['source_url'] != url:
                procedure_ref=source_row(outcome['source_url'],'document_content',PARSER,now)
                refs.append(procedure_ref)
                source_links.append({**link(procedure_ref,'event',item['id']),'evidence':outcome})
        from conditional_reconstruction import reconstruct_available
        conditional,conditional_gaps=reconstruct_available(case,amendments,procedure_versions,response.content,
            vote_proofs,events,url,current['payload'].get('occurred_on'),now)
        by_identity={e['id']:e for e in events}
        for result in conditional:
            item=result['event'];by_identity[item['id']]=item
            for evidence in result['rule']['provenance']:
                procedure_ref=source_row(evidence['source_url'],'document_content',PARSER,now)
                refs.append(procedure_ref)
                source_links.append({**link(procedure_ref,'event',item['id']),'evidence':evidence})
        events=list(by_identity.values())
        if hasattr(self.store,'revised_votes'):
            revised=self.store.revised_votes(events)
            events=[e for e in events if e['id'] not in revised]
        updates=[]
        for amendment in amendments:
            outcomes={stable_key('plenary-outcome',o.get('vote_id','unknown'),o.get('label','unknown')):o
                      for o in amendment['source_metadata'].get('outcomes',[]) if o.get('venue')=='plenary'}
            for item in events:
                meta=item['metadata']
                if meta.get('amendment_link_state')!='verified':continue
                for identity in meta.get('amendment_links',[]):
                    if identity['sd_no']!=amendment['sd_no']:continue
                    outcome={'venue':'plenary','body_id':'PSP','body_name':'Poslanecká sněmovna','phase':'plenary_vote',
                             'state':meta['outcome'],'vote_id':item['id'],'canonical_event_id':item['id'],
                             'label':identity['label'],'procedure_step':identity['procedure_step'],'group_vote':identity['group_vote'],
                             'occurred_on':item.get('occurred_on'),'vote_no':meta.get('vote_no'),'link_state':'verified',
                             'dependency_label':meta.get('dependency_label'),
                             'evidence':{**meta['evidence'],'procedure':identity,'vote_result':meta.get('vote_result')},
                             'identity_quote':identity['identity_quote']}
                    outcomes[stable_key('plenary-outcome',item['id'],outcome['label'])]=outcome
            if outcomes:
                old=[o for o in amendment['source_metadata'].get('outcomes',[]) if o.get('venue')!='plenary']
                amendment['source_metadata']={**amendment['source_metadata'],'outcomes':old+list(outcomes.values()),
                                             'outcome_state':'verified_individual_votes_only'}
                updates.append(amendment)
        updates=self.phase_checks(case['id'],updates,'plenary',{
            'key':current['payload']['url'],'source_url':url,'state':'checked',
            'sha256':ref['source_metadata']['content_sha256'],'checked_at':now,
            'procedure_versions':[v['id'] for v in procedure_versions],
            'conditional_review_gaps':conditional_gaps,
            'occurred_on':current['payload'].get('occurred_on'),'phase':'plenary_vote',
            'covered_sd':sorted({i['sd_no'] for e in events for i in e.get('metadata',{}).get('amendment_links',[])}),
            'scope_evidence':[e['metadata'].get('evidence') for e in events if e.get('metadata',{}).get('amendment_links')],
            'reason':'Inspected transcript and available procedure evidence; no inferred vote links'},current['id'])
        payload={'psp_parliamentary_events':events,'psp_event_cases':[{'event_id':e['id'],'case_id':case['id']} for e in events
                 if e['change_type']!='vote' or e['metadata'].get('case_link',{}).get('state')=='verified'],
                 'psp_amendments':updates,'psp_source_references':list({r['id']:r for r in refs}.values()),
                 'psp_source_links':list({r['id']:r for r in source_links+[{**link(ref,'event',e['id']),'evidence':e['metadata']['evidence']} for e in events]}.values())}
        payload.update(self.interpretation_coverage(case['id'],updates,now))
        self.commit(current,payload)
    def discover_document(self,current):
        doc=self.store.one('psp_documents',current['document_id']);now=self.now()
        expected=current.get('payload',{}).get('document_metadata_hash')
        if expected and expected!=doc['metadata_hash']:raise Blocked('stale_document_revision')
        url=doc['source_metadata'].get('document_url') or doc['source_metadata']['source_url']
        # Publication evidence must describe the exact response used by this job,
        # including direct-source documents with no separate index page.
        response=self.get(url)
        if '/tiskt.sqw' in url:
            representations=formats(response.text,url)
        else:representations=[{'url':url,'format':'unknown','label':doc['title']}]
        # All representations persist. Written interpellations also publish the
        # question and answer as separate PDFs, not alternative cover formats.
        case=self.store.one('psp_cases',doc['case_id'])
        updated={**doc,'source_metadata':{**doc['source_metadata'],'formats':representations}}
        groups={}
        for p in representations:
            stem=re.sub(r'\.(?:docx|doc|pdf)$','',p['label'].strip().casefold())
            groups.setdefault(stem,[]).append(p)
        # Retain the existing format preference within each explicitly named
        # group. A different stem is not silently covered by the first file.
        parts=[g[0] for g in groups.values()]
        if case.get('psp_type')=='Písemná interpelace' and len(parts)>1 and all(p['format']=='pdf' for p in representations):
            updated['source_metadata']['required_parts']=[{'url':p['url'],'label':p['label']} for p in parts]
        known=doc['source_metadata'].get('formats',[])
        old_urls={p['url'] for p in known};old_stems={re.sub(r'\.(?:docx|doc|pdf)$','',p['label'].strip().casefold()) for p in known}
        pending=self.store.rows('psp_processing_jobs','document_id',doc['id'])
        tasks=[]
        for p in parts:
            if any(j.get('state')!='completed' and j.get('job_type') in {'extract_document','revalidate_document'}
                   and (j.get('payload',{}).get('url') or (known[0]['url'] if known else None))==p['url'] for j in pending):continue
            refresh=current.get('payload',{}).get('reason')=='bounded_content_hash_watchdog' and p['url'] in old_urls
            revision=stable_key('document-content-watchdog',current['input_version'],p['url']) if refresh else stable_key('part-input',doc.get('metadata_hash') or current['input_version'],p['url']) if len(parts)>1 else doc.get('metadata_hash') or current['input_version']
            tasks.append(job(current['scope_id'],'document',doc['id'],'revalidate_document' if refresh else 'extract_document',revision,now,{'url':p['url'],**({'document_metadata_hash':doc['metadata_hash']} if doc.get('metadata_hash') else {})}))
        publication=event(case['period'],doc['id'],'document_publication',now,
            evidence={'source_url':url,'reference':doc['full_reference']})
        publication['metadata'].update(summary='Zveřejněn '+doc['full_reference'],
            published_on=doc.get('published_on'),published_at=doc.get('published_at'))
        ref=source_row(url,'document_index',PARSER,now)
        ref['source_metadata']['content_sha256']=hashlib.sha256(response.content).hexdigest()
        publications=[publication]
        if known:
            for stem,group in groups.items():
                new=[p for p in group if p['url'] not in old_urls]
                if not new:continue
                item=event(case['period'],stable_key('document-files',doc['id'],sorted(p['url'] for p in new)),'document_publication',now,
                    evidence={'source_url':url,'reference':doc['full_reference'],'files':new})
                item['metadata'].update(summary=('Nový formát ' if stem in old_stems else 'Nová obsahová skupina; obsah dosud neověřen: ')+doc['full_reference'],published_on=None,published_at=None)
                publications.append(item)
        self.commit(current,{'psp_documents':[updated],'psp_processing_jobs':tasks,
            'psp_parliamentary_events':publications,
            'psp_event_cases':[{'event_id':p['id'],'case_id':doc['case_id']} for p in publications],
            'psp_event_documents':[{'event_id':p['id'],'document_id':doc['id'],'relationship':'publication'} for p in publications],
            'psp_source_references':[ref],
            'psp_source_links':[link(ref,'document',doc['id']),
                *[{**link(ref,'event',p['id']),'evidence':p['metadata']['evidence']} for p in publications]]})
    def extract_document(self,current):
        doc=self.store.one('psp_documents',current['document_id']);now=self.now()
        expected=current.get('payload',{}).get('document_metadata_hash')
        if expected and expected!=doc.get('metadata_hash'):raise Blocked('stale_document_input')
        versions=self.store.rows('psp_document_versions','document_id',doc['id'])
        known=next((v for v in versions if current['input_version'] in [v['metadata'].get('input_version'),*v['metadata'].get('input_versions',[])] and v['extraction_state']=='read'),None)
        if known:
            self.commit(current,{})
            return
        url=(current.get('payload') or {}).get('url') or doc['source_metadata'].get('document_url') or doc['source_metadata']['source_url']
        if '/tiskt.sqw' in url:url=formats(self.get(url).text,url)[0]['url']
        response=self.get(url);data=response.content
        media='application/pdf' if data.startswith(b'%PDF') else 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' if data.startswith(b'PK') else 'application/msword' if data.startswith(bytes.fromhex('d0cf11e0')) else None
        if not media:raise Blocked('unsupported_format')
        if getattr(self.store,'daily_content_scope',None) is not None and media=='application/msword':
            import shutil
            if not shutil.which('antiword'):raise Blocked('required_converter_unavailable:antiword')
        fresh=version(doc['id'],data,media,now)
        prior=next((v for v in versions if v['id']==fresh['id']),None)
        if prior and prior['extraction_state']=='read':
            # Identical bytes in a second required attachment share the immutable
            # version, but both source URLs and processing inputs retain evidence.
            metadata=prior['metadata']
            # Older procedural extractions have a proven byte hash and source
            # URL but no queue input_version. Never invent that missing revision;
            # add only the current, byte-confirmed binding. dict.get defaults are
            # evaluated eagerly, even when the plural field already exists.
            source_urls=set(metadata.get('source_urls',[]))
            if metadata.get('source_url'):source_urls.add(metadata['source_url'])
            inputs=set(metadata.get('input_versions',[]))
            if metadata.get('input_version'):inputs.add(metadata['input_version'])
            prior['metadata']={**metadata,
                'source_urls':sorted(source_urls|{url}),
                'input_versions':sorted(inputs|{current['input_version']}|({expected} if expected else set()))}
            ref=source_row(url,'document_content',PARSER,now)
            ref['source_metadata']['content_sha256']=prior['content_sha256']
            self.commit(current,{'psp_document_versions':[prior],'psp_source_references':[ref],
                'psp_source_links':[link(ref,'version',prior['id']),link(ref,'document',doc['id'])],
                **self.content_coverage(doc,prior,now)})
            return
        canonical_input=expected or current['input_version']
        fresh['metadata']={'source_url':url,'input_version':canonical_input,'input_versions':sorted({canonical_input,current['input_version']}),'interpretation_state':'pending'}
        if prior:fresh['metadata']={**prior['metadata'],**fresh['metadata']}
        # Publish a proven byte revision before OCR can block. The immutable
        # version and its exact source hash commit atomically with the event.
        if not prior and any(v['extraction_state']=='read' and url in v.get('metadata',{}).get('source_urls',[v.get('metadata',{}).get('source_url')]) for v in versions):
            case=self.store.one('psp_cases',doc['case_id'])
            changed=event(case['period'],fresh['id'],'document_publication',now,evidence={'source_url':url,'reference':doc.get('full_reference'),'content_sha256':fresh['content_sha256']})
            changed['metadata'].update(summary='Změněný obsah dokumentu '+str(doc.get('full_reference') or doc['id']),published_on=None,published_at=None)
            revision_ref=source_row(url,'document_content',PARSER,now)
            revision_ref['source_metadata']['content_sha256']=fresh['content_sha256']
            self.commit(current,{'psp_document_versions':[fresh],'psp_source_references':[revision_ref],
                'psp_source_links':[link(revision_ref,'version',fresh['id']),{**link(revision_ref,'event',changed['id']),'evidence':changed['metadata']['evidence']}],
                'psp_parliamentary_events':[changed],'psp_event_cases':[{'event_id':changed['id'],'case_id':doc['case_id']}],
                'psp_event_documents':[{'event_id':changed['id'],'document_id':doc['id'],'relationship':'publication'}]},finish=False)
        if media.endswith('document'):
            from docx import Document
            from docx_text import lines as word_lines

            text='\n'.join(word_lines(Document(BytesIO(data))))
        elif media=='application/msword':
            from foundation_extract import legacy_word
            text=legacy_word(data)
        else:
            from pypdf import PdfReader

            pages=[p.extract_text() or '' for p in PdfReader(BytesIO(data)).pages]
            if any(len(p.strip())<40 for p in pages) and getattr(self,'ocr_forbidden',False):
                raise Blocked('historical_ocr_forbidden')
            if any(len(p.strip())<40 for p in pages) and self.page_ocr:
                # Resume page-by-page without repeating OCR after a successful
                # result. A reserved page without a result requires review after
                # a crash; retries cannot secretly repeat that OCR operation.
                states=fresh['metadata'].setdefault('ocr_pages',{})
                for number,value in enumerate(pages,1):
                    if len(value.strip())>=40:continue
                    state=states.get(str(number),{})
                    if state.get('state')=='read':pages[number-1]=state['text'];continue
                    if state.get('state')=='reserved':raise Blocked('ocr_page_reserved_review_required')
                    if self.started is not None and self.clock()-self.started>self.seconds-45:
                        raise TimeoutError('OCR page deferred by runtime budget')
                    if hasattr(self.page_ocr,'check_budget'):self.page_ocr.check_budget()
                    states[str(number)]={'state':'reserved','reserved_at':now}
                    self.commit(current,{'psp_document_versions':[fresh]},finish=False)
                    text=self.page_ocr(data,number)
                    if len(text.strip())<40:raise Blocked('ocr_page_insufficient_text')
                    states[str(number)]={'state':'read','text':text}
                    self.commit(current,{'psp_document_versions':[fresh]},finish=False)
                    pages[number-1]=text
                text='\n'.join(pages)
                # Page text is now stored once in extracted_text, not twice.
                fresh['metadata']['ocr_pages']={k:{'state':'read'} for k in states}
            elif any(len(p.strip())<40 for p in pages):
                if prior and prior['metadata'].get('ocr_attempted'):raise Blocked('ocr_already_attempted_review_required')
                if not self.ocr:raise Blocked('ocr_not_available')
                # Persist reservation before invoking OCR. Crash never permits automatic second OCR.
                fresh['metadata']['ocr_attempted']=True
                self.commit(current,{'psp_document_versions':[fresh]},finish=False)
                text=self.ocr(data)
            else:text='\n'.join(pages)
        if len(text.strip())<40:raise Blocked('insufficient_extracted_text')
        fresh.update(extracted_text=text,extraction_state='read')
        ref=source_row(url,'document_content',PARSER,now)
        ref['source_metadata']['content_sha256']=fresh['content_sha256']
        task=job(current['scope_id'],'document',doc['id'],'interpret_document',fresh['id'],now,{'version_id':fresh['id'],**({'reason':'bounded_content_hash_watchdog'} if current.get('job_type')=='revalidate_document' else {})})
        children=[] if getattr(self.store,'daily_content_scope',None) is not None else [task]
        if getattr(self.store,'regular_input_priority',False) and doc.get('document_kind')=='written_amendment':
            from interpretation_refresh import content_plan,CONTENT_HOLD_PN
            children+=content_plan([doc],[fresh],[],now=now,
                excluded_documents={a+':document'for a in CONTENT_HOLD_PN})
        payload={'psp_document_versions':[fresh],'psp_source_references':[ref],
            'psp_source_links':[link(ref,'version',fresh['id']),link(ref,'document',doc['id'])],
            'psp_processing_jobs':children,**self.content_coverage(doc,fresh,now)}
        if getattr(self.store,'regular_input_priority',False) and doc.get('document_kind')=='written_amendment':
            # Persist content + children atomically without running case-wide
            # outcome/certification reconciliation. That belongs to the separate
            # result interpretation job, with all existing receipt/CAS guards.
            self.store.commit(current,payload)
        else:self.commit(current,payload)
    def revalidate_document(self,current):
        # The shared source reader uses ETag/Last-Modified and its hash cache.
        # Equal byte hashes return before extraction/OCR; changed bytes create a
        # new immutable version. This bounded watchdog catches in-place edits.
        self.extract_document(current)
    def content_coverage(self,doc,fresh,now):
        suffix='amendments' if doc['document_kind']=='written_amendment' else 'documents'
        scope=doc['case_id']+':'+suffix
        scope_rows=self.store.rows('psp_coverage_scopes','id',scope)
        if not scope_rows: return {}  # Unknown denominator must not become a fabricated complete scope.
        docs=[d for d in self.store.rows('psp_documents','case_id',doc['case_id']) if (d['document_kind']=='written_amendment')==(suffix=='amendments')]
        checks=self.store.rows('psp_coverage_checks','scope_id',scope)
        evidence=sorted((c for c in checks if c['dimension']=='evidence'),key=lambda c:c.get('checked_at',''),reverse=True)
        confirmed=bool(evidence and evidence[0]['status']=='verified')
        read=[]
        grouped=self.store.content_versions(d['id'] for d in docs)
        for d in docs:
            versions=grouped[d['id']]
            if d['id']==doc['id']:versions.append(fresh)
            if content_complete(d,versions):read.append(d['id'])
        result=compare_coverage([d['id'] for d in docs] if confirmed else None,read,source_complete=confirmed,dimension='content')
        return {'psp_coverage_checks':[{'id':stable_key('psp:coverage',scope,'content'), 'scope_id':scope,
            'checked_at':now,'parser_version':PARSER,**result}]}
    def interpret_document(self,current):
        v=self.store.one('psp_document_versions',current['payload']['version_id'])
        if v['extraction_state']!='read':raise Blocked('content_not_read')
        from thematic_relevance import PROTECTED_VERSIONS
        if v['id'] in PROTECTED_VERSIONS:raise Blocked('held_interpretation_version')
        legal_only=current.get('payload',{}).get('legal_interpretation_version')
        if legal_only:
            if (legal_only!=LEGAL_VERSION or not getattr(self,'history_content_only',False)
                or self.result_reconstruction or self.store.processing_rpc!='psp_apply_processing_v2'):
                raise Blocked('legal_interpretation_scope_conflict')
            if v['id'] in HELD_INTERPRETATION_VERSIONS:raise Blocked('held_interpretation_version')
            from interpretation_refresh import content_identity
            doc=self.store.one('psp_documents',v['document_id'])
            amendments=self.store.rows('psp_amendments','document_id',doc['id'])
            links=self.store.rows('psp_source_links','version_id',v['id'])+self.store.rows('psp_source_links','document_id',doc['id'])
            common=({x['source_id']for x in links if x.get('version_id')==v['id']}
                    &{x['source_id']for x in links if x.get('document_id')==doc['id']})
            content_identity(doc,v,amendments,source_links=links,source_references=self.store.by_ids('psp_source_references',common),historical_reading=True)
            analysis=amendment_legal_interpretation(v['extracted_text'],v['metadata']['source_url'],v['id'],v['content_sha256'],
                outcomes=amendments[0]['source_metadata'].get('outcomes',[]),source_extract=v['metadata'].get('content_analysis'))
            prior=v['metadata'].get('legal_interpretation')
            if prior:
                if prior!=analysis:raise Blocked('legal_interpretation_revision_conflict')
                self.store.commit(current,{})
                return
            v['metadata']={**v['metadata'],'legal_interpretation':analysis}
            self.commit(current,{'psp_document_versions':[v]})
            return
        content_only=current.get('payload',{}).get('content_analysis_version')
        if content_only:
            historical=getattr(self,'history_content_only',False)
            daily=(current.get('payload',{}).get('reason')=='content_analysis_refresh')
            if content_only!=CONTENT_VERSION or not (historical or daily) or (historical and self.result_reconstruction):
                raise Blocked('content_analysis_scope_conflict')
            if v['id'] in HELD_INTERPRETATION_VERSIONS:raise Blocked('held_interpretation_version')
            doc=self.store.one('psp_documents',v['document_id'])
            if doc.get('document_kind')!='written_amendment':raise Blocked('content_analysis_document_kind')
            if daily and not historical:
                from interpretation_refresh import content_identity
                proof={}
                inputs=[v['metadata'].get('input_version'),*v['metadata'].get('input_versions',[])]
                if doc.get('metadata_hash') not in inputs:
                    links=self.store.rows('psp_source_links','version_id',v['id'])+self.store.rows('psp_source_links','document_id',doc['id'])
                    common=({x['source_id']for x in links if x.get('version_id')==v['id']}
                            &{x['source_id']for x in links if x.get('document_id')==doc['id']})
                    proof={'source_links':links,'source_references':self.store.by_ids('psp_source_references',common)}
                try:content_identity(doc,v,self.store.rows('psp_amendments','document_id',doc['id']),**proof)
                except ValueError as exc:raise Blocked(str(exc))from None
            if v['metadata'].get('content_analysis'):
                # Do not downgrade/replace an imported analysis, even if its
                # interpreter version differs. New source bytes have a new ID.
                self.store.commit(current,{})
                return
            # Content-only refresh must not reset outcome/process/relevance state.
            v['metadata']={**v['metadata'],'content_analysis':amendment_content_analysis(
                v['extracted_text'],v['metadata']['source_url'],v['id'],v['content_sha256'],complete_quotes=daily)}
            if daily and not historical:
                from interpretation_refresh import validate_content_analysis
                checked=validate_content_analysis(v['metadata']['content_analysis'],v['extracted_text'],v['id'],v['content_sha256'],v['metadata']['source_url'])
                if checked['review_reasons']:raise Blocked('content_analysis_requires_review')
                # No result reconstruction or phase-review side effects. The
                # existing transaction RPC still enforces claim/immutable version.
                self.store.commit(current,{'psp_document_versions':[v]})
            else:self.commit(current,{'psp_document_versions':[v]})
            return
        # Relevance is evaluated independently. A legislative result is NOT inferred from this.
        v['metadata']={**v['metadata'],'relevance':relevance(v['extracted_text'],True,proofs=[{'id':v['id'],'sha256':v.get('content_sha256',''),'url':v['metadata']['source_url']}]),
            'interpreter_version':INTERPRETER,
            'interpretation_state':'pending','interpretation_reason':'Outcome/lifecycle interpretation requires explicit official evidence'}
        payload={'psp_document_versions':[v]}
        doc=self.store.one('psp_documents',v['document_id'])
        if doc.get('document_kind')=='written_amendment':
            if v['id'] in HELD_INTERPRETATION_VERSIONS:raise Blocked('held_interpretation_version')
            # New immutable inputs use the existing literal legal reader. Existing
            # source extracts and readings are preserved, never upgraded to COMPLETE.
            if not v['metadata'].get('content_analysis'):
                v['metadata']['content_analysis']=amendment_content_analysis(v['extracted_text'],v['metadata']['source_url'],v['id'],v.get('content_sha256',''),complete_quotes=True)
            if not v['metadata'].get('legal_interpretation') and v.get('content_sha256'):
                v['metadata']['legal_interpretation']=amendment_legal_interpretation(v['extracted_text'],v['metadata']['source_url'],v['id'],v['content_sha256'],source_extract=v['metadata']['content_analysis'])
            summary=amendment_summary(v['extracted_text'],v['metadata']['source_url'],v['id'])
            if summary['state']=='verified_extract' or not v['metadata'].get('summary'):
                v['metadata']['summary']=summary
            amendments=self.store.rows('psp_amendments','document_id',doc['id'])
            for amendment in amendments:
                meta=amendment['source_metadata']
                meta['result_checks']={'committee':{},'plenary':{},**meta.get('result_checks',{})}
            if amendments:payload['psp_amendments']=amendments
        if not self.result_reconstruction and doc.get('category') in {'positions','proposals'}:
            v['metadata']['result_reconstruction_deferred']=True
        if self.result_reconstruction:
            payload=self.result_document_payload(current,doc,v,payload)
        self.commit(current,payload)

    def result_document_payload(self,current,doc,v,payload=None):
        """Shared result parsers only; no summary/relevance/content interpretation."""
        payload=payload if payload is not None else {'psp_document_versions':[v]}
        if self.result_reconstruction and doc.get('category')=='positions':
            events=[self.store.one('psp_parliamentary_events',r['event_id']) for r in self.store.rows('psp_event_documents','document_id',doc['id']) if r['relationship']=='output']
            bodies={e['body_id'] for e in events if e.get('body_id') and e['body_id']!='PSP'}
            if len(bodies)==1:
                from committee_document_evidence import parse as committee_evidence
                from procedural_mapping import VERSION as MAPPING_VERSION
                amendments,scope_map,outcomes=committee_evidence(self.store,doc,v,events)
                v['metadata']['procedure_mapping_version']=MAPPING_VERSION
                v['metadata']['committee_recommendations']=outcomes
                updated=[]
                for amendment in amendments:
                    matches=[r for r in outcomes if r['sd_no']==amendment['sd_no']]
                    if not matches:continue
                    known={stable_key('outcome',r.get('version_id',v['id']),r['label'],r['state']):r for r in amendment['source_metadata'].get('outcomes',[])}
                    for result in matches:
                        source_event=next(e for e in events if e.get('body_id')==result['body_id'])
                        result={**result,'version_id':v['id'],'canonical_event_id':source_event['id'],
                            'body_name':source_event.get('body_name'),'phase':'committee_recommendation',
                            'occurred_on':result.get('occurred_on') or source_event.get('occurred_on'),'document_id':doc['id']}
                        known[stable_key('outcome',v['id'],result['label'],result['state'])]=result
                    amendment['source_metadata']={**amendment['source_metadata'],'outcomes':list(known.values()),'outcome_state':'committee_recommendation_only'}
                    updated.append(amendment)
                updated=self.phase_checks(doc['case_id'],updated,'committee',{
                    'key':doc['id'],'source_url':v['metadata']['source_url'],'state':'checked',
                    'sha256':v.get('content_sha256') or hashlib.sha256(v['extracted_text'].encode()).hexdigest(),
                    'version_id':v['id'],'body_id':next(iter(bodies)), 'checked_at':self.now(),
                    'occurred_on':__import__('phase_review').resolution_date(v['extracted_text']),
                    'phase':'committee_recommendation',
                    'covered_sd':sorted({o['sd_no'] for o in scope_map.values()}),
                    'scope_evidence':list(scope_map.values()),
                    'reason':'Inspected committee document; only explicit label/SD links become results'},current['id'])
                payload['psp_amendments']=updated
                for source_event in events:
                    known=source_event.get('metadata',{}).get('amendment_results',[])
                    from metadata_delta import contains_evidence
                    combined=known+[o for o in outcomes if not any(contains_evidence(o,k) for k in known)]
                    source_event['metadata']={**source_event['metadata'],'amendment_results':combined,'interpreter_version':INTERPRETER}
                payload['psp_parliamentary_events']=events
                definitions={}
                for identity in scope_map.values():
                    if identity.get('definition_document_id'):definitions.setdefault(identity['source_url'],[]).append(identity)
                if definitions:
                    refs=[source_row(url,'document_content',PARSER,self.now()) for url in definitions]
                    payload['psp_source_references']=refs
                    payload['psp_source_links']=[{**link(ref,'event',e['id']),'evidence':{'procedures':definitions[ref['original_url']]}}
                        for ref in refs for e in events]
                payload.update(self.interpretation_coverage(doc['case_id'],updated,self.now()))
        if self.result_reconstruction and doc.get('category') in {'positions','proposals'} and procedure_map(v['extracted_text'],
                {a['sd_no'] for a in self.store.rows('psp_amendments','case_id',doc['case_id'])},v['metadata']['source_url'],v['id']):
            # Revisit already-known debate sources after procedure evidence becomes readable.
            # Revision IDs are deterministic; old jobs and enqueue timestamps remain intact.
            debates=self.store.rows('psp_processing_jobs','case_id',doc['case_id'])
            urls={j['payload']['url']:j for j in debates if j['job_type']=='discover_debate' and j.get('payload',{}).get('url')}
            payload['psp_processing_jobs']=[job(current['scope_id'],'case',doc['case_id'],'discover_debate',
                stable_key(INTERPRETER,v['id'],url),self.now(),{'url':url,'occurred_on':j['payload'].get('occurred_on'),
                'reason':'procedure_evidence_available','procedure_version':v['id']}) for url,j in sorted(urls.items())]
        return payload

    def phase_checks(self,case_id,updated,venue,inspection,current_id):
        # Record inspection only. PN-specific validity is evaluated against the
        # complete transaction overlay in commit(), never case-wide here.
        amendments={a['id']:a for a in self.store.rows('psp_amendments','case_id',case_id)}
        amendments.update((a['id'],a) for a in updated)
        for amendment in amendments.values():
            meta=amendment['source_metadata'];prior=meta.get('result_checks',{})
            checks={**prior.get(venue,{})}
            record={**inspection}
            if amendment['sd_no'] in record.get('covered_sd',[]):
                record['no_result_reason']='Explicit PN scope inspected; no unambiguous additional part-level decision reconstructed'
            old=checks.get('inspections',{}).get(inspection['key'],{})
            if {k:v for k,v in old.items() if k!='checked_at'}=={k:v for k,v in record.items() if k!='checked_at'} and old.get('checked_at'):
                record['checked_at']=old['checked_at']
            checks['inspections']={**checks.get('inspections',{}),inspection['key']:record}
            meta['result_checks']={**prior,venue:checks}
        return list(amendments.values())

    def commit(self,current,payload,finish=True):
        # Reconcile in the same transaction as dependency completion. No refresh
        # jobs, no recursive commit, and no timestamp-driven re-evaluation loop.
        if getattr(self.store,'daily_content_scope',None) is not None:
            return self.store.commit(current,payload,finish)
        originals={}
        if getattr(self,'history_content_only',False):
            # The manifest guard admits only content dependencies. Reuse the
            # existing lossless compactor, without reconciling any PN results.
            if 'psp_processing_jobs' in payload:
                allowed={'extract_document','interpret_document'}|({'revalidate_document'} if getattr(self,'history_revalidation_allowed',False) else set())
                payload={**payload,'psp_processing_jobs':[j for j in payload['psp_processing_jobs'] if j['job_type'] in allowed]}
            if payload.get('psp_amendments'):
                case_id=payload['psp_amendments'][0]['case_id']
                originals={a['id']:a for a in self.store.rows('psp_amendments','case_id',case_id)}
        if finish and self.follow_events and not getattr(self,'history_content_only',False):
            from phase_review import reconcile
            from phase_certification_guard import ReceiptGuard
            certification_guard=ReceiptGuard(self.store,payload)
            case_id=current.get('case_id')
            document_id=current.get('document_id')
            if not document_id and current.get('payload',{}).get('version_id'):
                document_id=self.store.one('psp_document_versions',current['payload']['version_id'])['document_id']
            if not case_id and document_id:
                case_id=self.store.one('psp_documents',document_id)['case_id']
            if not case_id and payload.get('psp_amendments'):
                case_id=payload['psp_amendments'][0]['case_id']
            if case_id:
                amendments={a['id']:a for a in self.store.rows('psp_amendments','case_id',case_id)}
                from copy import deepcopy
                originals=deepcopy(amendments)
                amendments.update((a['id'],a) for a in payload.get('psp_amendments',[]))
                if any(a.get('source_metadata',{}).get('result_checks') for a in amendments.values()):
                    def overlay(table,field='case_id',value=case_id):
                        rows={r['id']:r for r in self.store.rows(table,field,value)}
                        rows.update((r['id'],r) for r in payload.get(table,[]))
                        return rows
                    documents=overlay('psp_documents')
                    jobs=overlay('psp_processing_jobs')
                    jobs.update((j['id'],j) for j in self.store.by_ids('psp_processing_jobs',documents,field='document_id'))
                    from processing_queue import effective_jobs
                    jobs=effective_jobs(jobs,payload.get('psp_processing_jobs',[]))
                    if current['id'] in jobs:jobs[current['id']]={**jobs[current['id']],'state':'completed'}
                    event_ids=[r['event_id'] for r in self.store.rows('psp_event_cases','case_id',case_id)]
                    events={e['id']:e for e in self.store.by_ids('psp_parliamentary_events',event_ids)}
                    events.update((e['id'],e) for e in payload.get('psp_parliamentary_events',[]))
                    relations=self.store.by_ids('psp_event_documents',documents,field='document_id')+payload.get('psp_event_documents',[])
                    coverage=list(overlay('psp_coverage_checks','scope_id',case_id+':amendments').values())
                    case_rows=self.store.rows('psp_cases','id',case_id)
                    review_context=(getattr(self,'_phase_review_context',None)
                        if getattr(self,'result_completion',False) and current['job_type']=='reconcile_result_case' else None)
                    changes=reconcile(list(amendments.values()),documents,{},events,relations,list(jobs.values()),coverage,self.now(),case_event_ids=events,
                        case=case_rows[0] if len(case_rows)==1 else None,review_context=review_context,
                        certification_guard=certification_guard)
                    if getattr(self,'result_completion',False):
                        from result_completion import finalize_checks
                        effective={**amendments,**{a['id']:a for a in changes}}
                        changes=finalize_checks(list(effective.values()),documents,events,list(jobs.values()),self.now(),review_context=review_context,
                                                certification_guard=certification_guard)
                    if any(check.get('verified_conflicts') for a in changes for check in a['source_metadata']['result_checks'].values()):
                        raise ValueError('Verified amendment outcome temporal conflict')
                    if changes:
                        from phase_review import apply_review
                        audited=[]
                        for row in changes:
                            results=row['source_metadata']['result_checks']
                            old=originals.get(row['id'],{}).get('source_metadata',{})
                            row['source_metadata']['result_checks']=deepcopy(old.get('result_checks',{}))
                            row['source_metadata']['result_check_audit']=deepcopy(old.get('result_check_audit',{}))
                            for venue,result in results.items():
                                row=apply_review(row,venue,result,self.now(),certification_guard=certification_guard)
                            audited.append(row)
                        # Include existing payload rows unchanged alongside reconciled rows.
                        rows={a['id']:a for a in payload.get('psp_amendments',[])}
                        rows.update((a['id'],a) for a in audited)
                        payload['psp_amendments']=list(rows.values())
        if originals and getattr(self.store,'processing_rpc',None)=='psp_apply_processing_v2':
            from metadata_delta import compact_amendments
            payload=compact_amendments(payload,originals)
        if finish and getattr(self,'result_completion',False) and payload.get('psp_amendment_metadata_deltas'):
            def reserve_result():
                if self.started is not None and self.clock()-self.started>=self.seconds-30:
                    raise RuntimeError('Processing budget exhausted')
            return self.store.commit_result_chunks(current,payload,before_write=reserve_result)
        # Regular interpretation can produce case-wide check refreshes too.
        # Reuse the existing independent-review batches; coupled source/outcome
        # writes retain their original atomic path. Completion stays last.
        independent_reviews=(current.get('job_type')=='interpret_document'
            and not payload.get('psp_amendments')
            and not set(payload)-{'psp_amendments','psp_document_versions','psp_amendment_metadata_deltas'}
            and all(not set(d['changes'])-{'result_checks'}
                    for d in payload.get('psp_amendment_metadata_deltas',[])))
        if finish and (not self.result_reconstruction or independent_reviews) and payload.get('psp_amendment_metadata_deltas'):
            def reserve():
                if self.started is not None and self.clock()-self.started>=self.seconds-30:
                    raise RuntimeError('Processing budget exhausted')
            return self.store.commit_review_chunks(current,payload,before_write=reserve)
        if finish and current.get('job_type') in {'discover_case','discover_document'} and not getattr(self,'history_content_only',False):
            def reserve_discovery():
                if self.started is not None and self.clock()-self.started>=self.seconds-30:
                    raise RuntimeError('Processing budget exhausted')
            return self.store.commit_discovery_chunks(current,payload,before_write=reserve_discovery)
        return self.store.commit(current,payload,finish=finish)

    def interpretation_coverage(self,case_id,updated,now):
        scope=case_id+':amendments'
        if not self.store.rows('psp_coverage_scopes','id',scope):return {}
        amendments={a['id']:a for a in self.store.rows('psp_amendments','case_id',case_id)}
        amendments.update({a['id']:a for a in updated})
        evidenced=[a['id'] for a in amendments.values() if any(o.get('link_state')=='verified' and o.get('evidence')
                    for o in a['source_metadata'].get('outcomes',[]))]
        result=compare_coverage(None,evidenced,source_complete=False,dimension='interpretation')
        result['details'].update(measurement='amendments_with_any_evidenced_outcome',
            reason='Individual outcomes do not prove complete interpretation of all PN parts')
        return {'psp_coverage_checks':[{'id':stable_key('psp:coverage',scope,'interpretation'),
            'scope_id':scope,'checked_at':now,'parser_version':PARSER,**result}]}
    def run(self,job_ids=None,case_id=None,selector=None,stop_on_technical=False):
        if case_id and (job_ids is not None or self.store.one('psp_cases',case_id).get('processing_scope')!='active'):
            raise ValueError('Completion requires one active case and the standard eligible queue')
        self.started=self.clock();queue=ProcessingQueue(self.store.rpc)
        handlers={name:getattr(self,name) for name in ('discover_case','discover_document','extract_document','interpret_document')}
        if self.follow_events:
            handlers['discover_debate']=self.discover_debate
            handlers['revalidate_document']=self.revalidate_document
        handlers.update(getattr(self,'result_handlers',{}))
        processed=0;candidates=[];attempted=set();selection_budget_exhausted=False
        cycle_budget_exhausted=bool(getattr(self.store,'history_admission_reserve',0)
                                   and self.seconds<=self.store.history_admission_reserve)
        while processed<self.max_jobs and self.clock()-self.started<self.seconds:
            reserve=getattr(self.store,'history_admission_reserve',0)
            if reserve and self.clock()-self.started>=self.seconds-reserve:
                cycle_budget_exhausted=True;break
            if job_ids is not None and not job_ids:break
            if self.follow_events and job_ids is None:
                if not candidates:
                    if selector is not None and hasattr(selector,'scope_ids'):
                        self.store.selection_deadline=min(time.monotonic()+15,getattr(self.store,'history_read_deadline',float('inf')))
                        try:
                            eligible=self.store.eligible_for_ids(handlers,self.now(),selector.scope_ids())
                            eligible=selector(eligible)
                        except SelectionReadBudgetExhausted:
                            selection_budget_exhausted=True
                            break # No claim; next cycle rechecks unconfirmed candidates.
                        finally:self.store.selection_deadline=None
                    else:
                        eligible=self.store.eligible(handlers,self.now())
                    if selector is not None and not hasattr(selector,'scope_ids'):
                        allowed=selector()
                        eligible=[identity for identity in allowed if identity in set(eligible)]
                    if case_id:
                        documents=[d['id'] for d in self.store.rows('psp_documents','case_id',case_id)]
                        scoped=self.store.rows('psp_processing_jobs','case_id',case_id)+self.store.by_ids('psp_processing_jobs',documents,field='document_id')
                        allowed={j['id'] for j in scoped}
                        eligible=[identity for identity in eligible if identity in allowed]
                    candidates=[identity for identity in eligible if identity not in attempted]
                if not candidates:break
                # Selection/metadata reads may consume the remaining budget.
                # Do not claim a new document just to fail before its first GET.
                reserve=max(reserve,30 if getattr(self.store,'current_work_priority',False) else 0)
                if self.clock()-self.started>=self.seconds-reserve:
                    cycle_budget_exhausted=bool(getattr(self.store,'history_admission_reserve',0));break
                identity=candidates.pop(0);attempted.add(identity)
                claimed=self.store.rpc('psp_claim_scoped_job',{'p_owner':str(uuid.uuid4()),'p_ids':[identity],'p_types':list(handlers)})
                if not claimed:continue  # Concurrent/expired candidate is not evidence of an empty queue.
            else:
                claimed=(self.store.rpc('psp_claim_scoped_job',{'p_owner':str(uuid.uuid4()),'p_ids':list(job_ids),'p_types':list(handlers)})
                    if job_ids is not None else queue.claim(1,handlers))
            if not claimed:break
            current=claimed[0]
            self.last_source=None
            metrics=getattr(self.store,'write_metrics',None)
            writes_before=len(metrics) if isinstance(metrics,list) else None
            try:handlers[current['job_type']](current)
            except Blocked as exc:self.store.fail(current,'blocked',str(exc))
            except UnsupportedCertifiedFormat as exc:
                if getattr(exc,'foundation_rpc_unconfirmed',False):raise
                if writes_before is None or not isinstance(getattr(self.store,'write_metrics',None),list) or len(self.store.write_metrics)<writes_before:
                    raise CertificationStop('CERTIFIED_PHASE_STOP: DEFERRAL_WRITE_BOUNDARY_UNVERIFIED') from exc
                # Deferral is only safe before this attempt's first processing
                # RPC. A confirmed prefix still requires ordinary reconciliation;
                # an uncertain prefix must retain ambiguous-write STOP.
                writes=self.store.write_metrics[writes_before:]
                if writes:
                    stop=CertificationStop('CERTIFIED_PHASE_STOP: UNSUPPORTED_FORMAT_AFTER_PROCESSING_RPC')
                    stop.foundation_write_not_started=False
                    stop.foundation_rpc_unconfirmed=any(not m.get('confirmed') for m in writes)
                    raise stop from exc
                cases={current['case_id']} if current.get('case_id') else set()
                document_id=current.get('document_id')
                version_id=(current.get('payload') or {}).get('version_id')
                if version_id:
                    version_doc=self.store.one('psp_document_versions',version_id)['document_id']
                    if document_id and document_id!=version_doc:
                        raise CertificationStop('CERTIFIED_PHASE_STOP: DEFERRAL_JOB_DOCUMENT_CONFLICT') from exc
                    document_id=version_doc
                if document_id:cases.add(self.store.one('psp_documents',document_id)['case_id'])
                if cases!={exc.case_id}:
                    raise CertificationStop('CERTIFIED_PHASE_STOP: DEFERRAL_JOB_CASE_CONFLICT') from exc
                if self.store.fail(current,'retry',exc.state) is not True:
                    raise CertificationStop('CERTIFIED_PHASE_STOP: DEFERRAL_LEASE_NOT_CONFIRMED') from exc
                self.deferred_unsupported_formats.append(dict(job_id=current['id'],
                    amendment_id=exc.amendment_id,venue=exc.venue,state=exc.state))
                self.failed_sources.append(dict(job_id=current['id'],source_url=self.last_source,reason=exc.state))
                # No COMPLETE or success marker; existing retry/backoff owns
                # this job. Other eligible jobs retain their normal selection.
            except SelectionReadBudgetExhausted as exc:
                if getattr(exc,'foundation_rpc_unconfirmed',False):raise
                # Read-only local deadline, no processing RPC started. Keep the
                # claimed candidate retryable and audit the capacity deferral.
                self.store.fail(current,'retry','processing_budget_exhausted')
                selection_budget_exhausted=True;break
            except Exception as exc:
                uncertain=bool(getattr(exc,'foundation_rpc_unconfirmed',False))
                from daily_budget import DailyBudgetStop
                from runtime import SourceStageDeferred
                if isinstance(exc,DailyBudgetStop) and ((current.get('payload')or{}).get('pn_handoff') or getattr(self.store,'daily_content_scope',None)):
                    if not uncertain:self.store.fail(current,'retry','daily_budget_stop')
                    raise
                # An uncertain RPC is a global STOP, not a retry transition.
                # Keep the claimed row untouched for read-only reconciliation,
                # but return diagnostics so the entry point can save its receipt.
                response=getattr(exc,'response',None)
                status=getattr(response,'status_code',None)
                budget_reason={
                    'Processing budget exhausted':'processing_budget_exhausted',
                    'OCR page deferred by runtime budget':'ocr_budget_deferred',
                    'Source request/time budget exhausted; resume next run':'source_budget_exhausted',
                    'Source time budget exhausted; resume next run':'source_budget_exhausted',
                }.get(str(exc)) if type(exc) in (RuntimeError,TimeoutError) else None
                reason=(str(exc) if getattr(exc,'foundation_prewrite_stop',False) else
                        budget_reason or ('HTTP_'+str(status) if isinstance(status,int) else type(exc).__name__))
                if not uncertain:
                    self.store.fail(current,'retry',reason)
                    self.failed_sources.append({'job_id':current['id'],'source_url':self.last_source,'reason':reason})
                # Reporting only: preserve the existing retry/claim/commit behavior.
                expected=isinstance(exc,SourceStageDeferred) or getattr(exc,'foundation_source_failure',False) or (
                    type(exc) is ValueError and str(exc)=='missing_or_ambiguous_pn_table') or (
                    type(exc) in (RuntimeError,TimeoutError) and str(exc) in {
                        'Processing budget exhausted','OCR page deferred by runtime budget',
                        'OCR page budget exhausted before reservation','OCR time budget exhausted before reservation',
                        'Source request/time budget exhausted; resume next run',
                        'Source time budget exhausted; resume next run'})
                if uncertain or not expected:
                    # No exception message/response/payload: these may contain
                    # credentials or source text. Preserve only bounded codes.
                    code=getattr(exc,'sqlstate',None) or getattr(exc,'pgcode',None) or getattr(exc,'code',None)
                    diagnostic={'job_id':current['id'],'error_type':type(exc).__name__,
                                'operation':current['job_type'],**({'uncertain_write':True}if uncertain else {})}
                    if isinstance(code,str) and re.fullmatch('[0-9A-Z]{5}',code):diagnostic['sqlstate']=code
                    if isinstance(status,int) and 100<=status<=599:diagnostic['http_status']=status
                    self.technical_errors.append(diagnostic)
                    if case_id or stop_on_technical or getattr(exc,'foundation_rpc_unconfirmed',False) or getattr(exc,'foundation_prewrite_stop',False):break
            processed+=1
            if getattr(self.store,'current_work_priority',False):
                self.store.current_priority_turn=getattr(self.store,'current_priority_turn',0)+1
            if self.follow_events or case_id or selector is not None:
                candidates=[]  # Admit newly-ready children through the same guarded selector.
        return {'processed':processed,'source_requests':self.requests,'runtime_seconds':self.clock()-self.started,
            **({'deferred_unsupported_formats':list(self.deferred_unsupported_formats)} if self.deferred_unsupported_formats else {}),
            **({'input_deferrals':list(getattr(self.store,'regular_input_deferrals',{}).values())} if getattr(self.store,'regular_input_priority',False) else {}),
            'selection_budget_exhausted':selection_budget_exhausted,
            'cycle_budget_exhausted':cycle_budget_exhausted,
            'failed_sources':self.failed_sources,
            'technical_errors':self.technical_errors,
            **({'uncertain_write':True}if any(e.get('uncertain_write')for e in self.technical_errors)else {}),
            'health':'unverified','note':'Processing success is not interpretation completeness'}
