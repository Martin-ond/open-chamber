"""Explicit maintenance only: four bounded lease windows, existing Worker/RPCs."""
import argparse
import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from bootstrap_io import CachedStore, MeasuredAPI
from bootstrap_execution import digest
from bulk_passes import candidates, worker_for, exception_inventory, verify_pass_b
from bootstrap_campaign import inventory
from run_bootstrap import snapshot, verify_integrity, save
from processing_telemetry import Telemetry, performance

# Only narrow, non-text tables use larger pages. Steady-state defaults stay 500.
SNAPSHOT_PAGE_SIZES = {t:1000 for t in (
    'client_relevance','psp_source_links','psp_event_cases','psp_event_documents',
    'psp_source_references','psp_coverage_scopes')}
# The complete PN audit metadata is large (~62 MB in the current snapshot).
# Bound serialization per request; retain every row and exact-count pagination.
SNAPSHOT_PAGE_SIZES['psp_amendments'] = 50
PREFLIGHT_SECONDS = 120
ADMISSION_SECONDS = 360
JOB_SECONDS = 150
AUDIT_SECONDS = 120
AUDIT_CPU_RESERVE = 30
LEASE_SECONDS = 720
RELEASE_RESERVE = 60
# Measured heavy-case audit: keep >=90s to the 660s release deadline.
PASS_C_SAFETY_SECONDS = 90
PASS_C_SHUTDOWN_SECONDS = LEASE_SECONDS-RELEASE_RESERVE
PASS_C_FINAL_SECONDS = PASS_C_SHUTDOWN_SECONDS-PASS_C_SAFETY_SECONDS
# The final deadline includes lease release, not only the before-release audit.
PASS_C_RELEASE_SECONDS = 30
PASS_C_AUDITED_SECONDS = PASS_C_FINAL_SECONDS-PASS_C_RELEASE_SECONDS
assert ADMISSION_SECONDS+JOB_SECONDS+AUDIT_SECONDS+AUDIT_CPU_RESERVE <= LEASE_SECONDS-RELEASE_RESERVE

TARGETED_MANIFEST = 'config/result-targeted-st83-st67-20261011.json'
TARGETED_CASES = {'psp:10:print:67','psp:10:print:83'}
PRODUCER_EXECUTION='config/pn-result-producer-execution-resealed-20261103.json'
PRODUCER_EXECUTION_SHA='fa5afb14c0d825f71510327e5a293124c7be0bc1d8c642c0f02ed0e33b61d692'


def load_approval(path, approval, phase, *, targeted=False):
    campaign=json.loads(path.read_text(encoding='utf8'))
    if digest(campaign)!=approval:raise ValueError('Scope approval mismatch')
    if datetime.now(timezone.utc)>=datetime.fromisoformat(campaign['expires_at']):raise ValueError('Approved scope expired')
    if campaign.get('mode')=='bounded_result_producers':
        from result_completion import producer_stage,PRODUCER_SHA,PRODUCER_STAGE,phase_review_stage,ready_producers
        if (not targeted or phase!='C' or path.resolve()!=Path(PRODUCER_EXECUTION).resolve()
            or approval!=PRODUCER_EXECUTION_SHA or campaign['producer_sha256']!=PRODUCER_SHA
            or campaign['producer_manifest']!=PRODUCER_STAGE):
            raise ValueError('Invalid bounded producer authorization')
        stage=producer_stage();base=phase_review_stage()
        original=json.loads(Path(base['original_campaign_path']).read_text(encoding='utf8'))
        cases={p['case_id'] for p in ready_producers(stage)}
        return {**original,**campaign,'execution_approval_sha256':approval,
                'case_ids':sorted(cases),'documents':[d for d in original['documents'] if d['case_id'] in cases]}
    if targeted:
        from amendment_interpretation import VERSION
        if (path.resolve()!=Path(TARGETED_MANIFEST).resolve() or phase!='C'
                or campaign.get('mode')!='targeted_result_validation'
                or campaign.get('case_ids')!=sorted(TARGETED_CASES)
                or campaign.get('continuation_allowed') is not False
                or campaign.get('interpreter_version')!=VERSION):
            raise ValueError('Invalid targeted result authorization')
        docs=campaign['documents'];ids={d['id'] for d in docs}
        if len(ids)!=len(docs) or {d['case_id'] for d in docs}!=TARGETED_CASES:
            raise ValueError('Targeted document scope differs')
        owners={d['id']:d['case_id'] for d in docs}
        for key in ('amendments','versions'):
            rows=campaign[key]
            if not rows or len({r['id'] for r in rows})!=len(rows):raise ValueError('Invalid targeted identities')
            if any(r['document_id'] not in ids for r in rows):raise ValueError('Out-of-scope evidence')
        if any(a['case_id']!=owners[a['document_id']] for a in campaign['amendments']):
            raise ValueError('Targeted PN case mismatch')
    elif campaign.get('mode')=='targeted_result_validation':
        raise ValueError('Targeted manifest requires explicit targeted execution')
    return campaign


def verify_targeted_baseline(snapshot, campaign):
    """Exact approved current inputs; existing per-write/audit guards remain in force."""
    from registry_reapproval import assert_fresh
    assert_fresh(campaign,snapshot['psp_documents'])
    docs={d['id'] for d in snapshot['psp_documents'] if d['case_id'] in TARGETED_CASES}
    if docs!={d['id'] for d in campaign['documents']}:raise ValueError('Targeted document inventory changed')
    for key,table,fields in (
        ('amendments','psp_amendments',('id','case_id','document_id','sd_no')),
        ('versions','psp_document_versions',('id','document_id','content_sha256','extraction_state'))):
        current={r['id']:tuple(r.get(k) for k in fields) for r in snapshot[table] if r.get('document_id') in docs}
        expected={r['id']:tuple(r.get(k) for k in fields) for r in campaign[key]}
        if current!=expected:raise ValueError('Targeted '+key+' baseline changed')
    urls={v['id']:v.get('metadata',{}).get('source_url') for v in snapshot['psp_document_versions'] if v['document_id'] in docs}
    if urls!={v['id']:v['source_url'] for v in campaign['versions']}:
        raise ValueError('Targeted source identity changed')


def result_complexity(job, view):
    """Use already loaded scope, never extra reads or case-number exceptions."""
    from result_local_work import metadata_only_document
    if metadata_only_document(job,view):return 'document_metadata'
    required=('psp_documents','psp_amendments','psp_event_cases')
    if not view or any(k not in view for k in required):return 'unknown'
    case=job.get('case_id') or next((d['case_id'] for d in view['psp_documents'] if d['id']==job.get('document_id')),None)
    if not case:return 'unknown'
    counts=tuple(sum(r.get('case_id')==case for r in view[t]) for t in required)
    amendments=[r for r in view['psp_amendments'] if r.get('case_id')==case]
    if any('source_metadata' not in r for r in amendments):return 'unknown'
    from transcript_read_context import AuditHistory
    # A refreshed PN can retain receipt-backed lazy history. Its size is not
    # known locally; use the existing conservative envelope, never load or
    # omit historical evidence merely to classify admission cost.
    if any(isinstance(r['source_metadata'].get('result_check_audit'),AuditHistory) for r in amendments):
        return 'unknown'
    metadata_bytes=sum(len(json.dumps(r['source_metadata'],ensure_ascii=False).encode('utf-8')) for r in amendments)
    if metadata_bytes<=2_000_000 and all(n<=limit for n,limit in zip(counts,(30,20,100))):return 'light'
    if metadata_bytes<=8_000_000 and all(n<=limit for n,limit in zip(counts,(60,60,200))):return 'normal'
    return 'heavy'


def result_admission_cost(report, job_type=None, complexity='unknown'):
    """Conservative envelopes; telemetry may increase, never weaken safety floors.

    Unknown work: Worker 150s plus one transport/failure-report allowance; refresh 60s;
    full after-snapshot/targeted audit 180s (> measured heavy 136.86s).
    Successful production samples: case reconciliation 2.07--13.17s, stored
    result documents 0.51--2.76s (runs 37146578498/37148607205). Only these local
    handlers receive bounded light/normal envelopes (90/120s including 30s
    transport reserve). Failed source deferrals are NOT cheap-work samples.
    The matching Worker budget is capped to the admitted envelope minus 30s.
    Full audit/release floors remain unchanged. Unknown/network/heavy work
    retains the original envelope; measured overruns can only raise it.
    """
    def estimate(floor, samples):
        import math
        valid=[x for x in samples if isinstance(x,(int,float)) and math.isfinite(x) and x>=0]
        return max(floor, max(valid,default=0)*1.25)
    jobs=report.get('jobs',[])
    windows=report.get('windows',[])
    floor=JOB_SECONDS+30
    if job_type in ('reconcile_result_case','reconstruct_result_document'):
        floor={'document_metadata':90,'light':90,'normal':120}.get(complexity,floor)
    return dict(job=estimate(floor,[j.get('telemetry',{}).get('elapsed_seconds')
                    for j in jobs if (job_type is None or j.get('job_type')==job_type)
                    and (complexity=='unknown' or j.get('complexity','unknown') in (complexity,'unknown'))]),
        refresh=estimate(60,[j.get('refresh_seconds') for j in jobs]),
        audit=estimate(180,[w.get('after_audit_seconds') for w in windows if w.get('audit_completed')]),
        release=PASS_C_RELEASE_SECONDS)


def result_admission(elapsed, report, job_type=None, complexity='unknown'):
    costs=result_admission_cost(report,job_type,complexity)
    return dict(allowed=elapsed+sum(costs.values())<=PASS_C_FINAL_SECONDS,
                elapsed=elapsed,costs=costs,release_deadline=PASS_C_FINAL_SECONDS,
                minimum_safety_reserve=90)


def result_deadlines(acquired, report):
    """One lease anchor; preparation borrows only time not reserved for closure.

    The transport guard still reserves a full request timeout inside each
    derived deadline. Slow preparation reduces admission time, never the audit
    or the 90-second reserve before absolute shutdown.
    """
    costs=result_admission_cost(report)
    release=acquired+PASS_C_FINAL_SECONDS
    audited=release-costs['release']
    return dict(release=release,audited=audited,
                preparation=audited-costs['audit'],
                audit_reads=audited-AUDIT_CPU_RESERVE)


def result_candidate(jobs, view, report, elapsed):
    """Try all ordered case heads first; bypass only proven local markers.

    Reconsider heads on every selection/window, including their original queue
    age. A cheap marker never erases, defers or completes the heavier job.
    """
    seen=set();decisions=[]
    docs={d['id']:d['case_id'] for d in view['psp_documents']}
    # Rotate case heads using the existing run report, retaining each case's
    # dependency order. Attempts count too, so a slow retry cannot monopolize
    # every window. The manifest still contains every transcript/dependency.
    attempts={};types={}
    for done in report.get('jobs',[]):
        case=done.get('case_id') or docs.get(done.get('document_id'))
        attempts[case]=attempts.get(case,0)+1
        kind=done.get('job_type');types[kind]=types.get(kind,0)+1
    heads=[]
    for job in jobs:
        case=job.get('case_id') or docs.get(job.get('document_id'))
        if not case:raise RuntimeError('Result job without case scope')
        if case in seen:continue
        seen.add(case)
        heads.append(job)
    heads.sort(key=lambda j:(attempts.get(j.get('case_id') or docs.get(j.get('document_id')),0),
                             types.get(j.get('job_type'),0)))
    for job in heads:
        complexity=result_complexity(job,view)
        decision=result_admission(elapsed,report,job.get('job_type'),complexity)
        decisions.append(dict(job_id=job['id'],complexity=complexity,
            enqueued_at=job.get('enqueued_at'),selection='ordered_case_head',**decision))
        if decision['allowed']:return job,complexity,decisions
    from result_local_work import independent_document
    prefixes={}
    for job in jobs:
        case=job.get('case_id') or docs.get(job.get('document_id'))
        earlier=prefixes.setdefault(case,[])
        proof=independent_document(job,view,earlier) if earlier else None
        earlier.append(job)
        if proof is None:continue
        decision=result_admission(elapsed,report,job.get('job_type'),'document_metadata')
        decisions.append(dict(job_id=job['id'],complexity='document_metadata',
            selection='proven_independent_document',independence=proof,**decision))
        if decision['allowed']:return job,'document_metadata',decisions
    return None,None,decisions


def result_window_jobs(jobs, documents, case_id):
    doc_cases={d['id']:d['case_id'] for d in documents}
    def case(j):return j.get('case_id') or doc_cases.get(j.get('document_id'))
    return [j for j in jobs if case_id is None or case(j)==case_id]


def measured_snapshot(api, metrics, clock=time.monotonic):
    class Reads:
        def read(self, query):
            started=clock()
            baseline={k:getattr(api,k,0) for k in ('calls','seconds','bytes')}
            rows=api.read(query)
            elapsed=clock()-started
            metrics.append(dict(table=query.partition('?')[0],rows=len(rows),seconds=elapsed,
                calls=getattr(api,'calls',0)-baseline['calls'],
                bytes=getattr(api,'bytes',0)-baseline['bytes'],
                http_seconds=getattr(api,'seconds',0)-baseline['seconds']))
            return rows
    return snapshot(Reads())


def verify_backup(path):
    checked = json.loads((path/'verification.json').read_text())
    if checked['restore'] != 'passed' or len(checked['restored_rows']) != 27:
        raise ValueError('Backup restore prerequisite failed')
    age = (datetime.now(timezone.utc)-datetime.fromisoformat(checked['verified_at'].replace('Z','+00:00'))).total_seconds()
    if not 0 <= age < 3600: raise ValueError('Restore expired')
    for name, sha in checked['sha256'].items():
        if hashlib.sha256((path/name).read_bytes()).hexdigest() != sha:
            raise ValueError('Backup checksum mismatch')


def run(api, campaign, phase, fetch, page_ocr, report_path, clock=time.monotonic, *, light_snapshots=True, telemetry=None, retry_evidence=None):
    import runtime
    report = dict(phase=phase, status='running', windows=[], jobs=[], exceptions=[])
    retry_evidence=retry_evidence or {}
    report['campaign_sha256']=digest(campaign)
    report['retry_receipts']=retry_evidence.get('receipts',{})
    report['retry_origin']=retry_evidence.get('origin')
    targeted=campaign.get('mode')=='targeted_result_validation'
    bounded=campaign.get('mode')=='bounded_result_producers'
    if bounded:
        if phase!='C' or retry_evidence:raise ValueError('Producer batch cannot import historical continuation')
        report.update(execution_scope='bounded_result_producers',historical_pass_c_complete=False,
                      execution_approval_sha256=campaign['execution_approval_sha256'])
    if targeted:
        if phase!='C' or retry_evidence:raise ValueError('Targeted run cannot import historical campaign receipts')
        report.update(execution_scope='targeted_result_validation',case_ids=sorted(TARGETED_CASES),
                      historical_pass_c_complete=False)
    attempted=set(); documents=set(); started=clock()
    telemetry=telemetry or Telemetry(clock)
    api.telemetry=telemetry
    run_mark=telemetry.mark()
    def checkpoint(value):
        report['checkpoint']=value
        save(report_path, report)  # failure is fatal, never silently ignored
    try:
        for number in range(4):
            if clock()-started >= 1800 or len(documents)>=100 or runtime.STATS['requests']>=400: break
            owner=str(uuid.uuid4())
            acquired=clock()  # Includes acquire RPC round-trip in the lease budget.
            window_mark=telemetry.mark()
            if not api.rpc('acquire_sync_lease', {'p_owner': owner}):
                raise RuntimeError('Operational lease busy; no automatic spin')
            primary=None
            try:
                window=dict(number=number+1,jobs=0,preflight_reads=[],audit_reads=[])
                report['windows'].append(window)
                use_light=phase=='C' and light_snapshots
                deadlines=result_deadlines(acquired,report) if phase=='C' else None
                admission=deadlines['preparation']-acquired if deadlines else ADMISSION_SECONDS
                if deadlines:
                    window['deadlines_seconds']={k:v-acquired for k,v in deadlines.items()}
                    api.read_deadline=deadlines['preparation']
                window_case=None
                if use_light:
                    from light_snapshot import capture,processing_view,verify as verify_light
                    before=telemetry.call('before_snapshot',capture,api,clock=clock)
                    window['preflight_reads']=before.metrics
                else:before=telemetry.call('before_snapshot',measured_snapshot,api,window['preflight_reads'],clock)
                telemetry.known_jobs.update(j['id'] for j in before['psp_processing_jobs'])
                if targeted and number==0:verify_targeted_baseline(before,campaign)
                window['preflight_seconds']=clock()-acquired
                if any(j['state']=='running' for j in before['psp_processing_jobs']):
                    raise RuntimeError('Unfinished job lease requires review')
                if phase!='C' and clock()-acquired>PREFLIGHT_SECONDS: raise RuntimeError('Insufficient lease reserve after snapshot')
                store=CachedStore(api); store.checkpoint=checkpoint
                if phase=='C':
                    # Snapshot projections are NOT complete cache entries.
                    # Worker mutations hydrate full PN rows through existing targeted reads.
                    store.heavy_reuse=True
                    store.result_refresh_enabled=True
                    if not use_light:
                        from heavy_reads import seed
                        seed(store,before)
                    from processing_evidence_audit import EvidenceAudit
                    evidence_audit=EvidenceAudit(before,campaign)
                    from retry_receipts import collect
                    evidence_audit.retry_receipts=collect(report)
                    report['retry_receipts']=evidence_audit.retry_receipts
                    evidence_audit.legacy_retry_code_verified=retry_evidence.get('legacy_code_verified',False)
                    store.evidence_audit=evidence_audit
                    window['event_write_receipts']=evidence_audit.receipts
                    window['reused_event_receipts']=evidence_audit.reused_receipts
                manifest={'documents':campaign['documents']}
                def content_counts(data):
                    if targeted or bounded:
                        from foundation_content import content_complete
                        rows=[d for d in data['psp_documents'] if d['case_id'] in (set(campaign['case_ids']) if bounded else TARGETED_CASES)]
                        versions=data['psp_document_versions']
                        read={d['id'] for d in rows if content_complete(d,[v for v in versions if v['document_id']==d['id']])}
                        return dict(total=len(rows),acquired=len(read),interpreted='NOT_EVALUATED_RESULT_ONLY',
                                    awaiting_acquisition=[d['id'] for d in rows if d['id'] not in read],blocked=[])
                    rows=inventory(data,campaign)
                    return dict(total=len(rows),acquired=sum(d['extracted'] for d in rows),
                                interpreted=sum(d['interpreted'] for d in rows),
                                awaiting_acquisition=[d['id'] for d in rows if not d['extracted']],
                                blocked=[d['id'] for d in rows if d['blocked'] and not d['extracted']])
                window['before']=content_counts(before)
                view=telemetry.call('job_selection_orchestration',processing_view,before,api) if use_light else before
                if phase=='C' and clock()-acquired>=admission:
                    window['admission_stop']='preparation_consumed_processing_budget'
                while clock()-acquired<admission and clock()-started<1620 and len(documents)<100 and runtime.STATS['requests']<400:
                    if phase=='C':
                        # Do not spend the reserved after-audit time preparing
                        # another candidate. Selection itself can issue writes.
                        costs=result_admission_cost(report)
                        if clock()-acquired+60+costs['audit']+costs['release']>PASS_C_FINAL_SECONDS:
                            window['admission_stop']='selection_would_consume_audit_reserve'
                            break
                        from result_maintenance import prepare,summary
                        def can_persist(plan):
                            # Queue insertion is a durable preparation checkpoint,
                            # not a processing claim. Reserve insertion + closure;
                            # admit processing separately using its actual elapsed time.
                            costs=result_admission_cost(report)
                            allowed=clock()-acquired+60+costs['audit']+costs['release']<=PASS_C_FINAL_SECONDS
                            window['queue_preparation']=dict(planned_jobs=len(plan['new_jobs']),allowed=allowed)
                            return allowed
                        if bounded:
                            from result_completion import producer_plan,producer_summary
                            if datetime.now(timezone.utc)>=datetime.fromisoformat(campaign['expires_at']):
                                raise ValueError('Approved scope expired')
                            plan=producer_plan(view,datetime.now(timezone.utc).isoformat(),attempted)
                        else:
                            view,plan=telemetry.call('job_selection_orchestration',prepare,store,view,campaign,datetime.now(timezone.utc).isoformat(),can_persist=can_persist)
                        if plan.get('admission_deferred'):
                            window['admission_stop']='next_job_would_consume_audit_reserve'
                            break
                        window.setdefault('result_before',producer_summary(plan) if bounded else summary(plan))
                        jobs=[j for j in plan['runnable'] if j['id'] not in attempted]
                        doc_cases={d['id']:d['case_id'] for d in view['psp_documents']}
                        def job_case(j):return j.get('case_id') or doc_cases.get(j.get('document_id'))
                        jobs=jobs if bounded else result_window_jobs(jobs,view['psp_documents'],window_case)
                    else:
                        jobs=telemetry.call('job_selection_orchestration',candidates,view,campaign,phase,attempted,datetime.now(timezone.utc))
                    if not jobs: break
                    j=jobs[0];complexity='unknown'
                    if phase=='C':
                        j,complexity,decisions=result_candidate(jobs,view,report,clock()-acquired)
                        window.setdefault('admission_decisions',[]).extend(decisions)
                        if j is None:
                            window['admission_stop']='next_job_would_consume_audit_reserve'
                            break
                        window_case=job_case(j)
                        if not window_case:raise RuntimeError('Result job without case scope')
                        window['case_id']=window_case
                    # Candidate selection/checkpoint also consume lease time.
                    if clock()-acquired>=admission: break
                    if phase=='C':
                        decision=result_admission(clock()-acquired,report,j.get('job_type'),complexity)
                        window.setdefault('admission_decisions',[]).append(dict(job_id=j['id'],**decision))
                        if not decision['allowed']:
                            window['admission_stop']='next_job_would_consume_audit_reserve'
                            break
                    checkpoint(dict(job_id=j['id'], state='before_claim'))
                    if clock()-acquired>=admission:break
                    if phase=='C' and not result_admission(clock()-acquired,report,j.get('job_type'),complexity)['allowed']:
                        window['admission_stop']='checkpoint_consumed_admission_reserve'
                        break
                    if phase=='C':evidence_audit.admit(j,view,store)
                    if phase=='C' and not result_admission(clock()-acquired,report,j.get('job_type'),complexity)['allowed']:
                        window['admission_stop']='provenance_preflight_consumed_admission_reserve'
                        break
                    attempted.add(j['id'])
                    if j.get('document_id'): documents.add(j['document_id'])
                    def source(url):
                        if phase=='B': raise RuntimeError('Pass B cannot fetch source content')
                        response=telemetry.call('psp_network',fetch,url)
                        if phase=='C':evidence_audit.fetched_source(url,response)
                        return response
                    worker_seconds=min(JOB_SECONDS,result_admission_cost(report,j.get('job_type'),complexity)['job']-30) if phase=='C' else JOB_SECONDS
                    def stored_only(url):raise RuntimeError('Bounded producers cannot fetch source content')
                    worker=worker_for(phase,store,stored_only if bounded else source,page_ocr=None if bounded else page_ocr,seconds=worker_seconds)
                    if bounded:
                        worker.max_jobs=1
                        worker.result_handlers={'reconstruct_result_document':worker.reconstruct_bounded_producer}
                    writes_before=len(getattr(store,'write_metrics',[]))
                    job_mark=telemetry.mark()
                    category='result_reconstruction' if j.get('job_type') in ('discover_debate','reconstruct_result_document','reconcile_result_case') else 'extraction_parsing'
                    result=telemetry.call(category,worker.run,job_ids=[j['id']], stop_on_technical=True)
                    report['jobs'].append(dict(id=j['id'],document_id=j.get('document_id'),job_type=j.get('job_type'),
                        window=number+1,case_id=window_case,complexity=complexity,worker_seconds=worker_seconds,telemetry=telemetry.since(job_mark),
                        writes=getattr(store,'write_metrics',[])[writes_before:],**result))
                    window['jobs']+=1
                    if result['technical_errors']: raise RuntimeError('DB/parser/integrity failure; stop')
                    if clock()-acquired>(admission if phase=='C' else 600): raise RuntimeError('Lease reserve exhausted')
                    # Refresh only mutable selector inputs, not 27 tables per document.
                    if phase=='C':
                        from result_maintenance import refresh
                        refresh_started=clock()
                        refresh_io=(getattr(api,'calls',0),getattr(api,'bytes',0))
                        view=telemetry.call('job_selection_orchestration',refresh,store,view,j)
                        report['jobs'][-1]['refresh_seconds']=clock()-refresh_started
                        report['jobs'][-1]['refresh_io']=dict(calls=getattr(api,'calls',0)-refresh_io[0],
                            response_bytes=getattr(api,'bytes',0)-refresh_io[1],
                            mode=getattr(store,'last_result_refresh','full_case_graph'))
                    else:
                        for table,fields in (('psp_processing_jobs','*'),('psp_document_versions','id,document_id,extraction_state,metadata')):
                            view={**view,table:store.read(table+'?select='+fields)}
                    checkpoint(dict(job_id=j['id'],state='attempt_finished'))
                after_started=clock()
                if phase=='C':api.read_deadline=deadlines['audit_reads']
                if use_light:
                    after=telemetry.call('after_snapshot_integrity_audit',capture,api,previous=before,clock=clock)
                    window['audit_reads']=after.metrics
                else:after=telemetry.call('after_snapshot_integrity_audit',measured_snapshot,api,window['audit_reads'],clock)
                audit_started=clock()
                window['integrity']=telemetry.call('after_snapshot_integrity_audit',verify_light,before,after,campaign,event_receipts=evidence_audit.receipts) if use_light else (telemetry.call('after_snapshot_integrity_audit',verify_integrity,before,after,manifest,allow_new_case_documents=True,event_receipts=evidence_audit.receipts) if phase=='C' else telemetry.call('after_snapshot_integrity_audit',verify_integrity,before,after,manifest))
                if phase=='C':
                    from result_maintenance import verify_pass_c,summary
                    from result_work import manifest as result_manifest
                    if not use_light:window['integrity'].update(verify_pass_c(before,after,campaign))
                    after_view=telemetry.call('after_snapshot_integrity_audit',processing_view,after,api) if use_light else after
                    if bounded:
                        from result_completion import producer_plan,producer_summary,verify_producer_jobs
                        window['integrity'].update(verify_producer_jobs(before,after))
                        if runtime.STATS['requests']!=0:raise RuntimeError('Bounded producers made source requests')
                        final_plan=producer_plan(after_view,datetime.now(timezone.utc).isoformat(),attempted)
                    else:
                        final_plan=telemetry.call('after_snapshot_integrity_audit',result_manifest,after_view,campaign,datetime.now(timezone.utc).isoformat())
                    window['result_after']=producer_summary(final_plan) if bounded else summary(final_plan)
                    report['result_completion']=window['result_after']
                if phase=='B':
                    window['integrity'].update(verify_pass_b(before,after))
                    if runtime.STATS['requests']!=0:
                        raise RuntimeError('PASS B made external source requests')
                window['integrity_seconds']=clock()-audit_started
                window['after']=content_counts(after)
                report['exceptions']=exception_inventory(after,campaign)
                if phase=='C':
                    report['exceptions']=([dict(id=i,state='deferred') for i in final_plan['deferred']] if bounded else final_plan['exceptions']+report['result_completion']['phase_exceptions'])
                # The post-work snapshot is already fresh, complete and audited
                # under this lease. Reuse the SAME pass selector before deciding
                # to acquire another lease/read another full snapshot.
                window['eligible_work_remaining']=bool(final_plan['runnable']) if bounded else bool(candidates(
                    after_view if use_light else after,campaign,phase,attempted,datetime.now(timezone.utc)))
                window['seconds']=clock()-acquired
                window['after_audit_seconds']=clock()-after_started
                if window['seconds']>(PASS_C_AUDITED_SECONDS if phase=='C' else 660): raise RuntimeError('Insufficient lease reserve after audit')
                checkpoint(dict(window=number+1,state='audited'))
                window['audit_completed']=True
                if bounded and not window['eligible_work_remaining']:
                    report['stop_reason']='bounded_producers_finished' if final_plan['producer_batch_complete'] else 'bounded_producers_deferred_no_repeat'
                    break
                if not window['eligible_work_remaining']:
                    report['stop_reason']=('result_scope_complete' if report['result_completion']['complete'] else 'result_scope_incomplete_or_backoff') if phase=='C' else 'no_eligible_runnable_work'
                    if phase=='C' and not final_plan['runnable'] and not final_plan['complete']:
                        raise RuntimeError('Result scope is not terminal and has no runnable producer')
                    break
                if not window['jobs']:
                    if window.get('admission_stop'):report['stop_reason']='admission_reserve_no_job_fits'
                    break
            except BaseException as exc:
                primary=exc
                raise
            finally:
                try:
                    api.rpc('release_sync_lease', {'p_owner':owner})
                    window['lease_released']=True
                    if phase=='C' and clock()-acquired>PASS_C_FINAL_SECONDS:
                        raise RuntimeError('Insufficient safety reserve after lease release')
                except Exception as exc:
                    report['cleanup_error']=type(exc).__name__
                    if primary is None: raise
                finally:api.read_deadline=None
                window['telemetry']=telemetry.since(window_mark)
                window['safety_reserve_seconds']=PASS_C_SHUTDOWN_SECONDS-(clock()-acquired)
                try:
                    checkpoint(dict(window=number+1,state='lease_released' if 'cleanup_error' not in report else 'cleanup_failed'))
                except Exception:
                    if primary is None: raise
        report['status']='passed_with_exceptions' if (report['exceptions'] or
            (phase=='C' and not report.get('result_completion',{}).get('complete'))) else 'passed'
        return report
    except BaseException as exc:
        report.update(status='failed',error=type(exc).__name__,reason=str(exc)[:200])
        raise
    finally:
        report.update(runtime_seconds=clock()-started,psp_requests=runtime.STATS['requests'])
        report['telemetry']=telemetry.since(run_mark)
        report['performance']=performance([report])
        save(report_path,report)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--phase',choices=['A','B','C','D'],required=True)
    p.add_argument('--campaign',type=Path,required=True)
    p.add_argument('--approval-sha256',required=True)
    p.add_argument('--backup',type=Path,required=True)
    p.add_argument('--targeted',action='store_true')
    p.add_argument('--validate-only',action='store_true',help='Validate committed approval before backup/production I/O')
    a=p.parse_args()
    campaign=load_approval(a.campaign,a.approval_sha256,a.phase,targeted=a.targeted)
    if a.validate_only:
        print(json.dumps(dict(approval_sha256=a.approval_sha256,targeted=a.targeted)))
        return
    if any(os.getenv(k)!='true' for k in ('PSP_FOUNDATION_ENABLED','PSP_PROCESSING_ENABLED')): raise ValueError('Writer gates off')
    telemetry=Telemetry()
    startup=telemetry.mark()
    telemetry.call('preflight_backup_verification',verify_backup,a.backup)
    import runtime
    from foundation_extract import page_ocr,ocr_available
    pages=dict(SNAPSHOT_PAGE_SIZES)
    if a.phase=='C':
        from heavy_reads import PASS_C_PAGE_SIZES
        pages.update(PASS_C_PAGE_SIZES)
    api=MeasuredAPI(os.environ['SUPABASE_URL'].rstrip('/').removesuffix('/rest/v1'),os.environ['SUPABASE_SERVICE_ROLE_KEY'],page_sizes=pages)
    api.telemetry=telemetry
    if a.phase=='C' and campaign.get('mode')!='bounded_result_producers':
        from registry_reapproval import assert_fresh
        # Lightweight pre-admission check. The existing in-lease inventory guard
        # remains authoritative against changes racing this read.
        telemetry.call('preflight_backup_verification',lambda:assert_fresh(campaign,api.read('psp_documents?select=id,case_id,document_kind,metadata_hash&order=id')))
    bounded=campaign.get('mode')=='bounded_result_producers'
    os.environ.update(MAX_SOURCE_REQUESTS='0' if bounded else '400',MAX_SYNC_SECONDS='1800',MAX_OCR_PAGES='0' if bounded else '6',SOURCE_REQUEST_INTERVAL='1')
    runtime._started=time.monotonic()
    startup_metrics=telemetry.since(startup)
    path=Path('.sync-state/bulk-report.json')
    retry_path=Path('.sync-state/retry-evidence.json')
    retry_evidence=json.loads(retry_path.read_text()) if retry_path.exists() else None
    if retry_evidence and (a.phase!='C' or retry_evidence['campaign_sha256']!=digest(campaign)):
        raise ValueError('Retry artifact campaign/scope mismatch')
    try:
        run(api,campaign,a.phase,runtime.source_get,None if bounded else page_ocr if ocr_available() else None,path,telemetry=telemetry,retry_evidence=retry_evidence)
    finally:
        if path.exists():
            report=json.loads(path.read_text())
            report['startup_telemetry']=startup_metrics
            timing=Path('.sync-state/bulk-preflight-timing.json')
            if timing.exists():report['backup_restore_telemetry']=json.loads(timing.read_text())
            report['performance']=performance([report])
            save(path,report)


if __name__=='__main__': main()
