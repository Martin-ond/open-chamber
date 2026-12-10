"""Optional bootstrap I/O; steady-state entry points are unchanged.

Exact-count pagination never infers EOF from a short page. Cached values are
deep copies, scoped to the exclusive processing lease and invalidated after
every successful mutation of their table (or completely on uncertainty).
"""
from copy import deepcopy
from contextlib import nullcontext,contextmanager
import re
import time
from urllib.parse import parse_qsl

import requests
from foundation_worker import Store
from rpc_response import rpc_result
from runtime import headers


class MeasuredAPI:
    def __init__(self, api, key, session=None, page_sizes=None):
        self.api,self.key=api.rstrip('/'),key
        self.session=session or requests.Session()
        self.calls=0;self.seconds=0.;self.bytes=0
        self.wire_bytes=0;self.wire_measured_calls=0
        self.page_sizes=page_sizes or {}

    def request(self, method, path, **kwargs):
        # A REST call can occupy its entire 30-second transport timeout. Do not
        # start it unless that timeout still fits the caller's lease/read budget.
        deadline=getattr(self,'read_deadline',None)
        if deadline is not None and path!='rpc/release_sync_lease' and time.monotonic()+30>deadline:
            raise RuntimeError('Insufficient lease reserve for database request')
        started=time.monotonic()
        self.calls+=1
        telemetry=getattr(self,'telemetry',None)
        params=dict(kwargs.get('params',[]))
        targeted=(path=='rpc/psp_snapshot_fingerprints' and kwargs.get('json',{}).get('p_full') is True) or (
            path in ('psp_amendments','psp_document_versions') and params.get('select')=='*' and 'id' in params)
        category=('targeted_heavy_reads' if targeted else 'db_reads' if method=='GET' or
                  path=='rpc/psp_snapshot_fingerprints' else 'db_writes')
        if telemetry and targeted:telemetry.heavy_calls+=1
        try:
            with telemetry.span(category) if telemetry else nullcontext():
                response=self.session.request(method,self.api+'/rest/v1/'+path,timeout=30,**kwargs)
            self.bytes+=len(response.content)
            raw=getattr(response,'raw',None)
            if raw is not None and callable(getattr(raw,'tell',None)):
                observed=raw.tell()
                # Some transports expose a reset/empty raw stream after decoding.
                # Zero for a nonempty body is unknown, never zero billed egress.
                if observed>0 or not response.content:
                    self.wire_bytes+=observed;self.wire_measured_calls+=1
            response.raise_for_status()
            return response
        finally:self.seconds+=time.monotonic()-started

    def read(self, path):
        table,_,query=path.partition('?')
        params=[(k,v) for k,v in parse_qsl(query) if k not in ('offset','limit')]
        if not any(k=='order' for k,v in params):
            order={'psp_event_documents':'event_id,document_id,relationship',
                   'psp_event_cases':'event_id,case_id',
                   'category_rules':'name',
                   'event_watch_state':'event_id'}.get(table,'id')
            params.append(('order',order))
        rows=[];total=None
        # Identity-only membership is tiny even for rows with megabytes of audit.
        # Heavy full-row limits must not turn this into one page per two IDs.
        page_size=500 if dict(params).get('select')=='id' else self.page_sizes.get(table,500)
        while True:
            response=self.request('GET',table,headers=headers(self.key,'count=exact'),
                                  params=params+[('offset',len(rows)),('limit',page_size)])
            page=response.json()
            if not isinstance(page,list):raise ValueError('Invalid database page')
            match=re.fullmatch(r'(?:\d+-\d+|\*)/(\d+)',response.headers.get('Content-Range',''))
            if match:
                observed=int(match[1])
                position=response.headers['Content-Range'].partition('/')[0]
                if page and position!=f'{len(rows)}-{len(rows)+len(page)-1}':raise ValueError('Unexpected database page range')
                if total is not None and observed!=total:raise ValueError('Database inventory changed during pagination')
                total=observed
            rows.extend(page)
            if total is not None:
                if len(rows)>total or (not page and len(rows)<total):raise ValueError('Incomplete database page')
                if len(rows)==total:return rows
            elif not page:return rows

    def rpc(self,name,args):
        response=self.request('POST','rpc/'+name,headers=headers(self.key),json=args)
        return rpc_result(response)


class CachedStore(Store):
    def __init__(self, api):
        self.api=api;self.cache={};self.entities={};self.logical_reads=0;self.hits=0
        self.rpc_calls=0;self.last_failure=None
        self.result_refresh_writes={}
        self.result_refresh_enabled=False
        self._regular_selection={}
        self._coverage_versions={}
        self.checkpoint=lambda value:None
        super().__init__(self.call,self.cached_read,processing_rpc='psp_apply_processing_v2')

    def cached_read(self,query):
        if getattr(self,'heavy_reuse',False):
            from heavy_reads import projected_read
            rows=projected_read(self,query)
            if rows is not None:return rows
        if query in self.cache:
            self.hits+=1;return deepcopy(self.cache[query])
        self.logical_reads+=1
        rows=self.api.read(query)
        self.cache[query]=deepcopy(rows)
        if 'select=*' in query:
            table=query.partition('?')[0]
            for row in rows:
                if 'id' in row:self.entities[(table,row['id'])]=deepcopy(row)
        return deepcopy(rows)

    def content_versions(self, document_ids):
        if not getattr(self,'daily_version_reads',False):
            return super().content_versions(document_ids)
        identities = sorted(set(document_ids))
        cache = self._coverage_versions
        missing = [identity for identity in identities if identity not in cache]
        cache.update(super().content_versions(missing, compact=True))
        # The worker may overlay a staged version before submitting the RPC.
        return {identity:deepcopy(cache[identity]) for identity in identities}

    def one(self,table,identity):
        if (table,identity) in self.entities:
            self.hits+=1
            return deepcopy(self.entities[(table,identity)])
        return super().one(table,identity)

    def prepare_transcript(self,case_id,*,include_versions=True):
        if getattr(self,'heavy_reuse',False):
            from transcript_read_context import preload
            preload(self,None,case_id,include_versions=include_versions)

    def invalidate(self,tables=None):
        if tables is None or 'psp_document_versions' in tables:self._coverage_versions={}
        self._regular_selection={k:v for k,v in self._regular_selection.items() if tables is not None and k[0] not in tables}
        if tables is None or 'psp_processing_jobs' in tables:self._regular_jobs=None
        if tables is None:self.cache.clear();self.entities.clear();return
        self.cache={q:r for q,r in self.cache.items() if q.partition('?')[0] not in tables}
        self.entities={k:r for k,r in self.entities.items() if k[0] not in tables}

    def eligible(self,types,now):
        if getattr(self,'regular_queue_cache',False):
            from datetime import datetime,timezone
            rows=self.regular_queue_rows()
            instant=datetime.fromisoformat(now.replace('Z','+00:00'))
            def read(query):
                if query.startswith('psp_processing_jobs?') and '&or=' in query:
                    def due(j):
                        value=j.get('lease_until') if j['state']=='running' else j.get('available_at')
                        return value and datetime.fromisoformat(value.replace('Z','+00:00'))<=instant
                    return [deepcopy(j) for j in rows if j['state'] in ('pending','retry','running') and due(j)]
                projected=self.regular_selection_read(query)
                return self.cached_read(query) if projected is None else projected
            # Keep the existing revision, current-input, fairness and HOLD
            # filters. Only the repeated transport of the queue is replaced.
            view=Store(self.rpc,read,self.processing_rpc)
            for name in ('regular_input_priority','priority_discovery_cases','current_priority_turn'):
                if hasattr(self,name):setattr(view,name,getattr(self,name))
            result=view.eligible(types,now)
            self.regular_selection_evidence=getattr(view,'regular_selection_evidence',{})
            return result
        if not hasattr(self,'eligible_rows'):return super().eligible(types,now)
        from datetime import datetime
        instant=datetime.fromisoformat(now.replace('Z','+00:00'))
        return [j['id'] for j in self.eligible_rows() if j['job_type'] in types
                and j['state'] in ('pending','retry')
                and datetime.fromisoformat(j['available_at'].replace('Z','+00:00'))<=instant]

    QUEUE_FIELDS='id,scope_id,case_id,document_id,job_type,input_version,state,available_at,enqueued_at,lease_owner,lease_until,completed_at,last_error_code,payload'

    def regular_selection_read(self,query):
        """Light eligibility fields only, never full entity/CAS/text evidence."""
        from urllib.parse import parse_qs,quote
        import json
        table,_,raw=query.partition('?');p=parse_qs(raw)
        allowed={'psp_cases':'id,metadata_hash','psp_documents':'id,metadata_hash',
                 'psp_document_versions':'id,extraction_state,interpreter_version:metadata->>interpreter_version'}
        if (table not in allowed or set(p)!={'select','id'} or p['select']!=[allowed[table]]
            or len(p['id'])!=1 or not p['id'][0].startswith('in.(')):
            return None
        ids=json.loads('['+p['id'][0][4:-1]+']');projection=allowed[table]
        missing=[i for i in ids if (table,projection,i) not in self._regular_selection]
        if missing:
            values=quote('('+','.join(json.dumps(i) for i in missing)+')',safe='')
            rows=self.api.read(table+'?select='+projection+'&id=in.'+values)
            if len({r['id'] for r in rows})!=len(rows) or any(r['id'] not in missing for r in rows):
                raise ValueError('Regular projection membership mismatch')
            lookup={r['id']:r for r in rows}
            for identity in missing:self._regular_selection[table,projection,identity]=deepcopy(lookup.get(identity))
        return [deepcopy(self._regular_selection[table,projection,i]) for i in ids
                if self._regular_selection[table,projection,i] is not None]

    def regular_queue_rows(self):
        if not getattr(self,'regular_queue_cache',False):raise ValueError('Regular queue cache is not enabled')
        if getattr(self,'_regular_jobs',None) is None:
            rows=self.api.read('psp_processing_jobs?select='+self.QUEUE_FIELDS+'&state=in.(pending,retry,running)')
            if len({j['id'] for j in rows})!=len(rows):raise ValueError('Duplicate regular queue identity')
            self._regular_jobs={j['id']:deepcopy(j) for j in rows}
        return list(self._regular_jobs.values())

    def call(self,name,args):
        queue=getattr(self,'_regular_jobs',None) if getattr(self,'regular_queue_cache',False) else None
        selection=dict(self._regular_selection) if getattr(self,'regular_queue_cache',False) else None
        audit=getattr(self,'evidence_audit',None)
        if audit and name in ('psp_apply_processing_v2','psp_apply_processing_delta'):
            from retry_receipts import omit_confirmed
            args=omit_confirmed(audit,args)
        self.rpc_calls+=1
        retained={}
        if getattr(self,'heavy_reuse',False):
            from heavy_reads import retained_rows
            retained=retained_rows(self,name,args)
        proofs=audit.prepare(args) if audit and name in ('psp_apply_processing_v2','psp_apply_processing_delta') else []
        from result_local_work import version_write_candidate
        witness=version_write_candidate(self,args) if self.result_refresh_enabled and name=='psp_apply_processing_v2' else None
        try:result=self.api.rpc(name,args)
        except Exception:
            self.invalidate();raise
        if name in ('psp_apply_processing_v2','psp_apply_processing_delta'):
            if result is not True:
                self.invalidate();raise RuntimeError('Processing transaction was not confirmed')
            if self.result_refresh_enabled and args.get('p_job'):
                self.result_refresh_writes.setdefault(args['p_job'],[]).append(witness)
            telemetry=getattr(self.api,'telemetry',None)
            if telemetry and args.get('p_finish',True):telemetry.completed.add(args['p_job'])
            coverage = self._coverage_versions
            written = args['p_payload'].get('psp_document_versions', []) if coverage else []
            touched_documents = {row.get('document_id') for row in written}
            written_versions = {row.get('id') for row in written}
            if None in touched_documents or None in written_versions:
                coverage = {}  # Unknown write scope cannot preserve cached membership.
            self.invalidate(set(args['p_payload'])|{'psp_processing_jobs','psp_amendments'})
            confirmed_events={}
            # The transaction returned True. Use the existing reserved work
            # window for mandatory read-after-write proof, not the admission
            # deadline which stops NEW work90seconds earlier. Never extend the
            #200second work end or admit another claim using this reservation.
            with self.confirmed_history_verification():
                for event in args['p_payload'].get('psp_parliamentary_events',[]):
                    current=self.one('psp_parliamentary_events',event['id'])
                    if current.get('metadata',{}).get('date_conflict'):
                        raise ValueError('Canonical date conflict; bootstrap stopped')
                    confirmed_events[event['id']]=current
                if audit:audit.confirmed(proofs,confirmed_events)
            # Keep only unaffected coverage reads under the existing writer
            # lease. A touched document is reread from storage; never promote
            # the submitted payload into an authoritative stored version.
            self._coverage_versions = {doc:rows for doc,rows in coverage.items()
                                       if doc not in touched_documents
                                       and not any(row['id'] in written_versions for row in rows)}
            self.entities.update(retained)
        elif name=='psp_claim_scoped_job':self.invalidate({'psp_processing_jobs'})
        elif name=='psp_fail_processing':
            if result is not True:raise RuntimeError('Processing failure was not persisted')
            self.last_failure=(args['p_id'],args['p_state'],args['p_error_code'])
            self.invalidate({'psp_processing_jobs'})
        else:
            self.invalidate()
            if name=='psp_apply_discovery' and type(result) is int and result==len(args.get('p_payload',{}).get('psp_processing_jobs',[])):
                self.entities.update(retained)
        if name in ('psp_apply_processing_v2','psp_apply_processing_delta','psp_fail_processing'):
            self.checkpoint(dict(job_id=args.get('p_job') or args.get('p_id'),rpc=name,confirmed=True))
        if queue is not None and name in ('psp_apply_processing_v2','psp_apply_processing_delta','psp_fail_processing','psp_claim_scoped_job'):
            # Never infer ON CONFLICT child state or server retry deadlines.
            # Refetch exact affected rows after a confirmed RPC; all other rows
            # remain immutable under the existing exclusive parliament lease.
            touched={i for i in (args.get('p_job'),args.get('p_id')) if i}
            touched.update(args.get('p_ids') or [])
            touched.update(j['id'] for j in args.get('p_payload',{}).get('psp_processing_jobs',[]))
            updated=dict(queue)
            try:
                if name=='psp_claim_scoped_job':
                    # The claim already returns authoritative full rows. Do not
                    # GET those same rows a second time; only an unclaimed/raced
                    # identity needs a separate state read.
                    if not isinstance(result,list) or len({r['id'] for r in result})!=len(result):
                        raise ValueError('Invalid regular claim response')
                    for row in result:
                        if row['id'] not in touched or row.get('state')!='running' or row.get('lease_owner')!=args['p_owner']:
                            raise ValueError('Regular claim ownership mismatch')
                        updated[row['id']]=deepcopy(row);touched.remove(row['id'])
                for start in range(0,len(touched),100):
                    ids=sorted(touched)[start:start+100]
                    from urllib.parse import quote
                    values=quote('('+','.join('"'+i+'"' for i in ids)+')',safe='')
                    rows=self.api.read('psp_processing_jobs?select='+self.QUEUE_FIELDS+'&id=in.'+values)
                    if {j['id'] for j in rows}!=set(ids):raise ValueError('Regular queue confirmation membership mismatch')
                    for row in rows:
                        updated.pop(row['id'],None)
                        if row['state'] in ('pending','retry','running'):updated[row['id']]=deepcopy(row)
            except Exception:
                self.invalidate();raise
            self._regular_jobs=updated
        if selection is not None and name in ('psp_apply_processing_v2','psp_apply_processing_delta','psp_fail_processing','psp_claim_scoped_job'):
            changed={(table,row['id']) for table in ('psp_cases','psp_documents','psp_document_versions')
                     for row in args.get('p_payload',{}).get(table,[])}
            self._regular_selection={key:value for key,value in selection.items() if (key[0],key[2]) not in changed}
        telemetry=getattr(self.api,'telemetry',None)
        if telemetry and name in ('psp_apply_processing_v2','psp_apply_processing_delta','psp_apply_discovery'):
            confirmed=result is True or (name=='psp_apply_discovery' and type(result) is int and result==len(args.get('p_payload',{}).get('psp_processing_jobs',[])))
            if confirmed:
                ids={j['id'] for j in args.get('p_payload',{}).get('psp_processing_jobs',[])}
                telemetry.created.update(ids-telemetry.known_jobs)
                telemetry.known_jobs.update(ids)
        return result

    @contextmanager
    def confirmed_history_verification(self):
        deadline=getattr(self,'history_work_deadline',None)
        if deadline is None:
            yield;return
        missing=object()
        previous={key:getattr(self,key,missing) for key in ('selection_deadline','history_read_deadline')}
        self.selection_deadline=None;self.history_read_deadline=deadline
        try:yield
        finally:
            for key,value in previous.items():
                if value is missing:delattr(self,key)
                else:setattr(self,key,value)
