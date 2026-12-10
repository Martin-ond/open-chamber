"""PSP-only RC pipeline. Default is an offline plan; activation requires two gates.

Uses the shared operational lease, writes only foundation tables, and never calls
Calendar, Senate, legacy changes or legacy relevance writers.
"""
import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import time
import uuid
import re

from foundation_store import FoundationStore
from foundation_worker import Store,Worker
from foundation_watchdog import schedule
from foundation_report import record
from sync_foundation import synchronize
from rpc_response import cleanup


def unchecked_pn_jobs(store):
    active={r['id'] for r in store.read('psp_cases?select=id&processing_scope=eq.active')}
    scopes={r['id']:r['case_id'] for r in store.read('psp_coverage_scopes?select=id,case_id&category=eq.amendments')}
    checked={scopes[r['scope_id']] for r in store.read('psp_coverage_checks?select=scope_id&dimension=eq.evidence') if r['scope_id'] in scopes}
    return [r['id'] for r in store.read('psp_processing_jobs?select=id,case_id&job_type=eq.discover_case&state=in.(pending,retry)&order=available_at.asc,enqueued_at.asc,id.asc') if r['case_id'] in active-checked]


def execute(store, processing_store, fetch, *, seconds=180, max_jobs=100, watchdog_limit=10,
            clock=time.monotonic, worker_factory=Worker,page_ocr=None,source_metrics=None,bootstrap_drain=False,bootstrap_pn=False,interpretation_case=None,completion_case=None,result_drain=False,
            content_job_ids=None,content_phase=None,history=None,history_blocked=False,daily_pn_ids=None):
    if daily_pn_ids is not None:
        if any((bootstrap_drain,bootstrap_pn,interpretation_case,completion_case,result_drain,content_job_ids,content_phase,history,history_blocked,os.getenv('HISTORY_OPERATION'))):
            raise ValueError('Daily PN scope cannot mix with historical/bootstrap modes')
        from interpretation_refresh import DailyContentScope
        daily_scope=DailyContentScope(processing_store,store,daily_pn_ids,lambda:datetime.now(timezone.utc).isoformat())
        processing_store.daily_content_scope=daily_scope
        processing_store.regular_input_priority=True
    phases={'discovery':{'discover_case'},'content':{'discover_document','extract_document'},'interpretation':{'interpret_document'}}
    if content_job_ids is not None or content_phase is not None:
        if (not bootstrap_drain or bootstrap_pn or interpretation_case or completion_case or result_drain
                or content_phase not in phases or not isinstance(content_job_ids,list)
                or not 1<=len(content_job_ids)<=100 or any(not isinstance(j,str) or not j for j in content_job_ids)
                or len(set(content_job_ids))!=len(content_job_ids)):
            raise ValueError('Invalid explicit content job selection')
        selected_cases=set()
        for identity in content_job_ids:
            row=processing_store.one('psp_processing_jobs',identity)
            if row['job_type'] not in phases[content_phase]:
                raise ValueError('Content selection cannot execute result or unrelated job types')
            if content_phase=='discovery':selected_cases.add(row['case_id'])
    if result_drain and (not bootstrap_drain or bootstrap_pn or interpretation_case or completion_case):
        raise ValueError('Result drain requires isolated temporary queue selection')
    if bootstrap_pn and not bootstrap_drain:
        raise ValueError('PN-only selection requires explicit temporary bootstrap drain')
    if interpretation_case and (not re.fullmatch(r'psp:10:print:\d+(?:-E)?',interpretation_case) or not bootstrap_drain or bootstrap_pn):
        raise ValueError('Invalid bounded interpretation scope')
    if completion_case and (not re.fullmatch(r'psp:10:print:\d+(?:-E)?',completion_case) or not bootstrap_drain or bootstrap_pn or interpretation_case):
        raise ValueError('Invalid bounded completion scope')
    scoped=(daily_pn_ids is not None or history is not None or bool(os.getenv('HISTORY_OPERATION')) or bootstrap_drain or bootstrap_pn
            or interpretation_case or completion_case or result_drain or content_job_ids is not None or content_phase is not None)
    if not 1<=seconds<=(240 if scoped else 300) or not 1<=max_jobs<=100:
        raise ValueError('Invalid RC processing budget')
    started=clock()
    queue_history=history is not None and history.manifest.get('selection_mode')=='bounded_snapshot_v2'
    cycle_deadline=getattr(history,'work_deadline',None) if queue_history else None
    if cycle_deadline is not None:
        from foundation_history import CYCLE_WRITE_RESERVE
        processing_store.history_work_deadline=cycle_deadline
        processing_store.history_read_deadline=cycle_deadline-CYCLE_WRITE_RESERVE
        processing_store.history_admission_reserve=CYCLE_WRITE_RESERVE
    seed_budget_exhausted=False
    if queue_history:
        processing_store.selection_deadline=min(time.monotonic()+15,getattr(processing_store,'history_read_deadline',float('inf')))
        try:seed_budget_exhausted=history.seed_missing(processing_store) is False
        finally:processing_store.selection_deadline=None
    discovery=({'publication_error':None,'skipped':'explicit_PN_document_discovery' if daily_pn_ids is not None else 'historical_queue_only' if queue_history else 'bootstrap_drain'} if daily_pn_ids is not None or bootstrap_drain or queue_history else synchronize(store,fetch,regular=not history and not os.getenv('HISTORY_OPERATION')))
    if content_phase=='discovery':
        discovery=synchronize(store,fetch,case_ids=selected_cases)
        if discovery.get('registry_error'):raise RuntimeError('Scoped registry freshness unavailable')
        # The existing preload must not retain pre-refresh case metadata.
        if hasattr(processing_store,'invalidate'):processing_store.invalidate()
        content_job_ids=[j['id'] for case_id in sorted(selected_cases)
            for j in processing_store.rows('psp_processing_jobs','case_id',case_id)
            if j['job_type']=='discover_case'
            and j['input_version']==processing_store.one('psp_cases',case_id)['metadata_hash']]
    watchdog_options={'limit':watchdog_limit}
    ignored=set()
    if history is not None or history_blocked:
        ignored.update(getattr(processing_store,'history_held_roots',set()))
        if history is not None:ignored.update(history.input_holds)
        ignored.update(getattr(processing_store,'history_input_holds',{}))
    if ignored:watchdog_options['ignored_pending_job_ids']=ignored
    watchdog=({'skipped':'explicit_PN_scope' if daily_pn_ids is not None else 'historical_queue_only' if queue_history else 'bootstrap_drain'} if daily_pn_ids is not None or bootstrap_drain or queue_history else schedule(store,**watchdog_options))
    if daily_pn_ids is None and not bootstrap_drain and not queue_history:
        # Only the regular runner promotes positive evidence of missing PN.
        # Historical maintenance selectors and retry eligibility are unchanged.
        processing_store.priority_discovery_cases=set(discovery.get('pn_discovery_cases',[]))
        processing_store.current_work_priority=True
        processing_store.regular_input_priority=history is None and not os.getenv('HISTORY_OPERATION')
        processing_store.regular_queue_cache=processing_store.regular_input_priority
    if interpretation_case:
        if not bootstrap_drain or bootstrap_pn:raise ValueError('Interpretation refresh requires isolated queue-only run')
        from interpretation_refresh import schedule as refresh_interpretation
        refresh_interpretation(store,interpretation_case,limit=30)
    remaining=max(0,seconds-(clock()-started))
    if cycle_deadline is not None:remaining=min(remaining,max(0,cycle_deadline-time.monotonic()))
    worker_options={'seconds':remaining,'max_jobs':max_jobs,'follow_events':content_phase!='content','page_ocr':page_ocr}
    if content_phase=='interpretation':worker_options['result_reconstruction']=False
    worker=worker_factory(processing_store,fetch,**worker_options)
    if daily_pn_ids is not None:
        worker.follow_events=True;worker.result_reconstruction=False
        worker.page_ocr=None;worker.ocr=None;worker.ocr_forbidden=True
    if history is not None:history.wrap(worker)
    if queue_history:
        processing_store.current_work_priority=True # preserve30s commit reserve
        worker.page_ocr=None;worker.ocr=None;worker.ocr_forbidden=True
        worker.history_revalidation_allowed=True
    if daily_pn_ids is not None:
        processing=worker.run(selector=daily_scope,stop_on_technical=True)
    elif content_job_ids is not None:
        # Existing scoped claim RPC retains retry deadlines and completion/CAS
        # guards. Newly enqueued children are observed, never auto-selected here.
        processing=worker.run(job_ids=content_job_ids,stop_on_technical=True)
    elif result_drain:
        from result_drain import selected_jobs
        processing=worker.run(selector=lambda:selected_jobs(store))
    elif completion_case:
        processing=worker.run(case_id=completion_case)
    elif interpretation_case:
        from interpretation_refresh import eligible_case_jobs
        processing=worker.run(job_ids=eligible_case_jobs(store,interpretation_case))
    elif history is not None:
        selector=(history.bounded_selector(processing_store,worker.now) if queue_history else
                  lambda:history.select(processing_store,{'discover_case','discover_document','extract_document','interpret_document','discover_debate','revalidate_document'},worker.now()))
        processing=worker.run(selector=selector,stop_on_technical=True)
    elif history_blocked:
        from foundation_history import current_ids
        def current_selection():
            rows=(processing_store.regular_queue_rows() if getattr(processing_store,'regular_queue_cache',False) else
                  processing_store.read('psp_processing_jobs?select=id,case_id,document_id,job_type,input_version,enqueued_at,payload'))
            ids=current_ids(processing_store,rows,worker.now())
            ids-=getattr(processing_store,'history_excluded',set())
            return [identity for identity in processing_store.eligible(
                {'discover_case','discover_document','extract_document','interpret_document','discover_debate','revalidate_document'},worker.now()) if identity in ids]
        processing=worker.run(selector=current_selection,stop_on_technical=True)
    else:processing=worker.run(job_ids=unchecked_pn_jobs(store)) if bootstrap_pn else worker.run()
    metrics={'discovery':discovery,'watchdog':watchdog,'processing':processing,
             'sources':source_metrics() if source_metrics else {},'runtime_seconds':clock()-started}
    if getattr(processing_store,'regular_input_priority',False):
        metrics['queue_readiness']=getattr(processing_store,'regular_selection_evidence',{})
    if queue_history:metrics['seed_read_budget_exhausted']=seed_budget_exhausted
    uncertain_write=isinstance(processing,dict) and processing.get('uncertain_write') is True
    published_documents=getattr(processing_store,'published_content_documents',set())
    if (daily_pn_ids is None and history is None and not os.getenv('HISTORY_OPERATION')
            and not any((bootstrap_drain,bootstrap_pn,interpretation_case,completion_case,result_drain))
            and not uncertain_write and not processing.get('technical_errors')
            and isinstance(published_documents,(set,frozenset)) and published_documents):
        from sync_thematic_relevance import publish_ready_content
        metrics['content_relevance']=publish_ready_content(os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1',''),
            os.environ['SUPABASE_SERVICE_ROLE_KEY'],published_documents)
    diagnostics=({'scope':'daily_content_only' if daily_pn_ids is not None else 'uncertain_write_stop' if uncertain_write else 'historical_manifest_only','failed_jobs':processing.get('failed_sources',[]),
                  'runtime':metrics,'whole_database_coverage':'NOT_EVALUATED'} if queue_history or daily_pn_ids is not None or uncertain_write else record(store,metrics=metrics))
    counts=diagnostics.get('backlog',{}).get('counts',{})
    partial=(seed_budget_exhausted or (queue_history and (processing.get('selection_budget_exhausted',False) is True or processing.get('cycle_budget_exhausted',False) is True)) or discovery.get('registry_error') or discovery['publication_error'] or diagnostics['failed_jobs'] or diagnostics.get('blocked_events')
             or any(counts.get(state,0) for state in ('pending','retry','blocked','running'))
             or any(diagnostics.get(dimension,{}).get('status') in ('unverified','partial','failed')
                    for dimension in ('evidence','content','interpretation')))
    technical=(processing.get('technical_errors',[]) if isinstance(processing,dict) else []) or discovery.get('publication_technical_error',False)
    return {'status':'failed' if technical else 'partial' if partial else 'completed',
            'diagnostics':diagnostics,'activation':'explicit_bounded_run',
            **({'uncertain_write':True}if uncertain_write else {})}


def exit_code(result):
    # SUCCESS means a safe bounded execution, never complete coverage or healthy backlog.
    return 0 if result.get('status') in ('completed','partial','skipped') and not result.get('cleanup_errors') else 1


def write_summary(result):
    diagnostics=result.get('diagnostics',{})
    if not diagnostics and os.getenv('PSP_REGULAR_RESILIENCE')=='true' and not os.getenv('HISTORY_OPERATION'):
        text='## Foundation: '+result.get('operational_status','FAILED')+'\n\nDiagnostics unavailable before completion; no coverage or queue-count claim.\n'
        text+='Reason: '+result.get('reason',result.get('error_type','early_failure'))+'; HTTP: '+str(result.get('http_status'))+'\n'
        target=os.getenv('GITHUB_STEP_SUMMARY')
        if target:
            with open(target,'a',encoding='utf8') as stream:stream.write(text)
        else:print(text)
        print('::error title=Foundation incomplete::See saved diagnostic record; no completeness claim.')
        return text
    if diagnostics.get('scope') in ('historical_manifest_only','daily_content_only'):
        lines=['## '+('Daily content' if diagnostics['scope']=='daily_content_only' else 'Historical Foundation')+': '+result.get('status','failed'),'',
               'Exact manifest scope only; global database coverage was not evaluated.',
               'Confirmed progress, exceptions, lease proof and budget are in foundation-history-receipt.','',
               'Processed attempts: '+str(diagnostics.get('runtime',{}).get('processing',{}).get('processed',0))]
        summary=os.getenv('GITHUB_STEP_SUMMARY')
        if summary:
            with open(summary,'a',encoding='utf8') as output:output.write('\n'.join(lines)+'\n')
        return
    counts=diagnostics.get('backlog',{}).get('counts',{})
    dimensions=('evidence','content','interpretation')
    unverified={d:sum(c.get('status')=='unverified' for c in diagnostics.get(d,{}).get('scopes',[])) for d in dimensions}
    status=result.get('status','failed')
    label=status if status in ('completed','partial','failed','skipped','blocked') else 'failed'
    lines=['## Foundation execution: '+result.get('operational_status',label),'',
           'Execution success does not mean complete coverage or a healthy backlog.','',
           '| Queue state | Count |','| --- | ---: |']
    lines += ['| '+state+' | '+str(counts.get(state,0))+' |' for state in ('completed','pending','retry','blocked','running')]
    lines += ['', '| Unverified coverage scopes | Count |','| --- | ---: |']
    lines += ['| '+d+' | '+str(unverified[d])+' |' for d in dimensions]
    metrics=diagnostics.get('runtime',{})
    failures=metrics.get('discovery',{}).get('source_failures',[])
    if failures:
        lines += ['', '| Failed PSP source | Reason | HTTP |','| --- | --- | --- |']
        lines += ['| '+f['source_url']+' | '+f['error_type']+' | '+str(f.get('http_status'))+' |' for f in failures]
    lines += ['', 'Oldest pending (seconds): '+str(diagnostics.get('backlog',{}).get('oldest_pending_age')),
              'Runtime (seconds): '+str(metrics.get('runtime_seconds')),
              'PSP requests: '+str(metrics.get('sources',{}).get('requests')),
              'Technical processing errors: '+str(len(metrics.get('processing',{}).get('technical_errors',[]))),
              'Cleanup errors: '+str(len(result.get('cleanup_errors',[]))),'']
    pn=diagnostics.get('pn_content',{})
    if pn:
        lines+=['| PN content metric | Count |','| --- | ---: |']
        lines+=['| '+name+' | '+str(pn.get(name))+' |'for name in (
            'new_pn','pn_with_extraction','pn_with_content_analysis','pn_waiting_without_attempt',
            'pn_without_text_waiting_without_attempt','oldest_unattempted_seconds',
            'content_admission_blocked_jobs','pn_on_installed_HOLD43','cas_conflict_jobs')]
        lines+=['','Validated but unimported drafts: see existing local review CSV; not inferred from COMPLETE.','']
    if status=='partial' and exit_code(result)==0:
        print('::warning title=Foundation partial::Bounded run completed with deferred or unverified work. See queue and coverage counts; this is not complete coverage.')
    elif exit_code(result):
        print('::error title=Foundation failure::Technical or cleanup failure. Existing execution failure is preserved.')
    writes=result.get('processing_writes',[])
    lines += ['Processing RPCs: '+str(len(writes)),
              'Unconfirmed processing RPCs: '+str(sum(not w['confirmed'] for w in writes)),
              'Largest processing RPC (bytes): '+str(max((w['payload_bytes'] for w in writes),default=0)),
              'Processing RPC seconds: '+str(sum(w['seconds'] for w in writes)), '']
    summary='\n'.join(lines)
    target=os.getenv('GITHUB_STEP_SUMMARY')
    if target:
        with open(target,'a',encoding='utf8') as stream:stream.write(summary)
    else:print(summary)
    return summary


def save(result):
    directory=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))
    directory.mkdir(parents=True,exist_ok=True)
    path=directory/'foundation-run.json'
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    temporary.replace(path)


def _run_main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--summary',action='store_true',help='Render the saved run result without network or database IO')
    parser.add_argument('--seconds',type=int,default=180)
    parser.add_argument('--max-jobs',type=int,default=100)
    parser.add_argument('--bootstrap-drain',action='store_true',help='One bounded pass of the existing queue; no registry scan/watchdog')
    parser.add_argument('--bootstrap-pn',action='store_true',help='Only existing case-discovery jobs for active cases without a PN check; preserves retry eligibility')
    parser.add_argument('--interpretation-case',help='Bounded re-interpretation of existing content for one active case ID; no extraction')
    parser.add_argument('--completion-case',help='One active case through the standard bounded queue; includes newly queued dependencies')
    parser.add_argument('--result-drain',action='store_true',help='Existing interpretation and recorded result dependencies only')
    parser.add_argument('--content-job-ids',type=json.loads,help='Explicit JSON job-ID list from the reviewed content manifest; requires bootstrap-drain')
    parser.add_argument('--content-phase',choices=['discovery','content','interpretation'],help='Existing content-only worker mode; no transcript/result jobs')
    parser.add_argument('--daily-pn-ids',type=json.loads,help='Explicit 1-4 PN identities; document discovery, extraction and content publication only')
    args=parser.parse_args(argv)
    if args.summary:
        path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-run.json'
        if os.getenv('PSP_REGULAR_RESILIENCE')=='true' and not os.getenv('HISTORY_OPERATION'):
            saved=json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
            if not saved or saved.get('status')=='running':
                saved.update(status='failed',operational_status='FAILED',reason='pipeline_not_started_or_interrupted')
                save(saved)
        write_summary(json.loads(path.read_text(encoding='utf8')))
        return 0
    if not args.apply:
        print(json.dumps({'network':False,'writes':False,'institution':'PSP',
                          'stages':(['processing','observability'] if args.bootstrap_drain else ['registry','publications','watchdog','processing','observability']),
                          'seconds':args.seconds,'max_jobs':args.max_jobs}))
        return 0
    if os.getenv('PSP_FOUNDATION_ENABLED')!='true' or os.getenv('PSP_PROCESSING_ENABLED')!='true':
        raise RuntimeError('Foundation and processing activation gates must both be enabled')
    if args.daily_pn_ids is not None and os.getenv('HISTORY_OPERATION'):
        raise ValueError('Daily PN scope cannot authorize historical operations')
    # Independent regular content admission never imports or renews historical
    # authorization. Normal/historical entry paths retain their existing guards.
    requested_history='' if args.daily_pn_ids is not None else os.getenv('PSP_HISTORICAL_COMPLETION_POLICY','')
    if requested_history:
        from foundation_history import regular_policy_inert
        if regular_policy_inert(json.loads(requested_history)):requested_history=''
    if requested_history and any((args.bootstrap_drain,args.bootstrap_pn,args.content_phase,args.content_job_ids,args.completion_case,args.interpretation_case,args.result_drain)):
        if json.loads(requested_history).get('enabled') is True:
            raise ValueError('Historical policy cannot be mixed with separate scoped/bootstrap processing')
    import runtime
    from foundation_extract import page_ocr,ocr_available
    from run_sync import rpc
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    call=lambda name,payload:rpc(api,key,name,payload)
    def read(query):
        deadlines=[d for d in (getattr(processing_store,'selection_deadline',None),getattr(processing_store,'history_read_deadline',None)) if d is not None]
        return runtime.get_all(api,key,query,deadline=min(deadlines) if deadlines else None)
    from types import SimpleNamespace
    from bootstrap_io import CachedStore
    processing_store=CachedStore(SimpleNamespace(read=read,rpc=call))
    processing_store.heavy_reuse=True
    processing_store.lazy_amendments=True
    history=None;history_blocked=False;history_error=None;history_terminal=None;history_regular=False
    history_policy=requested_history
    if history_policy and not any((args.bootstrap_drain,args.bootstrap_pn,args.content_phase,args.content_job_ids,args.completion_case,args.interpretation_case,args.result_drain)):
        try:
            policy=json.loads(history_policy)
            if policy.get('enabled') is True:
                processing_store.history_epoch=policy['not_before']
                from foundation_history import prepare,digest,load_manifest
                manifest=load_manifest(policy)
                if digest(manifest)!=policy['manifest_sha256']:raise ValueError('Historical manifest mismatch')
                processing_store.history_held_roots=set(manifest.get('held_root_job_ids',[]))
                processing_store.history_excluded={j['job_id'] for j in manifest['conditional_source_validation_jobs']}
                if policy.get('execution_addendum_sha256') and not os.getenv('HISTORY_OPERATION'):
                    history_regular=True;history_blocked=True
                else:
                    if policy.get('execution_addendum_sha256') and os.getenv('HISTORY_OPERATION')!=policy.get('operation_id'):raise ValueError('Historical operation identity mismatch')
                    history=prepare(history_policy)
        except Exception as exc:
            history_blocked=True;history_error=type(exc).__name__+': '+str(exc)
            history_terminal=getattr(exc,'terminal_state',None)
            processing_store.history_excluded=set(processing_store.__dict__.get('history_excluded',set()))|set(getattr(exc,'approved',{}))
            processing_store.history_input_holds=getattr(exc,'input_holds',{})
    if os.getenv('HISTORY_OPERATION') and (history is None or history_blocked):
        from foundation_history import save_receipt
        save_receipt({'state':'STOP','reason':history_error or 'Historical operation is not authorized'})
        save({'status':'failed','reason':'historical_preflight_failed'})
        return 1
    owner=str(uuid.uuid4())
    if not call('acquire_sync_lease',{'p_owner':owner}):
        save({'status':'skipped','reason':'lease_busy'})
        if history or history_blocked and not history_regular:
            from foundation_history import save_receipt
            save_receipt({'state':'STOP','reason':'lease_busy'})
        return 0
    result={'status':'failed','started_at':datetime.now(timezone.utc).isoformat()}
    errors=[]
    try:
        result.update(execute(FoundationStore(call,read),processing_store,runtime.source_get,
                              seconds=args.seconds,max_jobs=args.max_jobs,bootstrap_drain=args.bootstrap_drain,bootstrap_pn=args.bootstrap_pn,interpretation_case=args.interpretation_case,completion_case=args.completion_case,result_drain=args.result_drain,
                              content_job_ids=args.content_job_ids,content_phase=args.content_phase,page_ocr=page_ocr if ocr_available() else None,history=history,history_blocked=history_blocked,
                              daily_pn_ids=args.daily_pn_ids,
                              source_metrics=lambda:{k:runtime.STATS[k] for k in ('requests','cache_hits','request_errors')}))
    except Exception as exc:
        result['error_type']=type(exc).__name__
        raise
    finally:
        if runtime._daily_budget is not None:
            runtime._daily_budget.phase='reconcile'
        # Content admission is over. Cleanup/complete state proof has a separate
        # bounded reserve; it cannot borrow the continuation's final55seconds.
        processing_store.history_work_deadline=None
        processing_store.history_read_deadline=getattr(history,'receipt_deadline',None)
        result['processing_writes']=processing_store.write_metrics
        result['database_io']=dict(runtime.DB_STATS)
        result['database_operations']=dict(runtime.DB_OPERATIONS)
        # Preserve the primary result before attempting any cleanup.
        cleanup('save_primary_result',lambda:save(result),errors=errors)
        def release():
            if history or history_blocked or args.daily_pn_ids is not None:
                from foundation_history import release_lease_confirmed
                return release_lease_confirmed(call,owner)
            value=call('release_sync_lease',{'p_owner':owner})
            return value
        cleanup('release_sync_lease',release,errors=errors)
        if args.daily_pn_ids is not None:
            def reconcile_daily():
                # Bypass cache: exact selected-version readback after lease release;
                # no global full-table diagnostics and no additional mutations.
                from urllib.parse import quote
                result['daily_readback']={}
                for identity in args.daily_pn_ids:
                    result['daily_readback'][identity]=read('psp_document_versions?select=id,document_id,content_sha256,extraction_state,content_analysis:metadata->content_analysis&document_id=eq.'+quote(identity+':document',safe=''))
                scope=processing_store.daily_content_scope
                observed={v['id']:v.get('content_analysis') for rows in result['daily_readback'].values() for v in rows}
                expected={**{k:v for k,v in scope.existing_analysis.items() if v is not None},**scope.expected_analysis}
                if any(k not in observed or observed[k]!=v for k,v in expected.items()):
                    raise RuntimeError('DAILY_READBACK_STOP')
                result['daily_readback_verified']=True
                ready={i for i,rows in result['daily_readback'].items() if any(v.get('content_analysis') for v in rows)}
                missing_extractions=[i for i in args.daily_pn_ids
                    if not scope.initial_read_versions.get(i+':document')
                    and not any(v.get('extraction_state')=='read' for v in result['daily_readback'][i])]
                new_extractions=[i for i in args.daily_pn_ids if not scope.initial_read_versions.get(i+':document')
                    and any(v.get('extraction_state')=='read' for v in result['daily_readback'][i])]
                result['daily_new_extractions']=new_extractions
                result['daily_acceptance']='PASS' if (result.get('status') in ('completed','partial')
                    and len(ready)==len(args.daily_pn_ids) and not missing_extractions and new_extractions) else 'INCOMPLETE'
                result['daily_missing_content']=sorted(set(args.daily_pn_ids)-ready)
                result['daily_missing_extractions']=missing_extractions
                if result['daily_acceptance']!='PASS' and result.get('status')!='failed':result['status']='partial'
            cleanup('reconcile_daily',reconcile_daily,errors=errors)
            result['daily_budget']=runtime._daily_budget.receipt()
        cleanup('prune_cache',runtime.prune_cache,errors=errors)
        result['cleanup_errors']=errors
        cleanup('save_final_result',lambda:save(result),errors=errors)
        if history or history_blocked and not history_regular:
            from foundation_history import save_receipt
            def history_receipt():
                value=(history.receipt(result,not any(e.get('operation')=='release_sync_lease' for e in errors),processing_store)
                       if history else {'state':history_terminal or 'STOP','reason':history_error,
                                        'approved_jobs':{i:{} for i in getattr(processing_store,'history_excluded',set())},
                                        'input_holds':getattr(processing_store,'history_input_holds',{})})
                save_receipt(value)
            cleanup('save_history_receipt',history_receipt,errors=errors)
    print(json.dumps(result,ensure_ascii=False))
    return exit_code(result)


def _main(argv=None):
    import sys,runtime
    arguments=list(sys.argv[1:] if argv is None else argv)
    scoped=any(a=='--daily-pn-ids' or a.startswith('--daily-pn-ids=') for a in arguments)
    regular=(os.getenv('PSP_REGULAR_RESILIENCE')=='true' and not os.getenv('HISTORY_OPERATION')
             and not any(a.startswith(('--bootstrap','--completion','--interpretation','--result','--content')) for a in arguments))
    if '--apply' not in arguments or not (scoped or regular):return _run_main(arguments)
    from daily_budget import DailyBudget
    budget=(DailyBudget() if scoped else DailyBudget(requests_limit=80,http_limit=64_000_000,
        active_limit=32_000_000,reconcile_limit=4_000_000,seconds=360,active_seconds=300))
    runtime._daily_budget=budget
    previous={k:os.environ.get(k) for k in ('MAX_SOURCE_REQUESTS','SOURCE_TRANSPORT','MAX_OCR_PAGES')}
    os.environ.update(SOURCE_TRANSPORT='requests')
    if scoped:os.environ.update(MAX_SOURCE_REQUESTS='12',MAX_OCR_PAGES='0')
    try:
        with budget.transport(os.environ['SUPABASE_URL']):return _run_main(arguments)
    finally:
        path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-run.json'
        if path.exists():
            result=json.loads(path.read_text(encoding='utf8'))
            result['daily_budget']=budget.receipt()
            result['database_operations']=dict(runtime.DB_OPERATIONS)
            save(result)
        runtime._daily_budget=None
        for k,v in previous.items():
            if v is None:os.environ.pop(k,None)
            else:os.environ[k]=v


def main(argv=None):
    import sys,signal,runtime
    arguments=list(sys.argv[1:] if argv is None else argv)
    # Preserve the exact historical entry path, guards and receipt semantics.
    if os.getenv('PSP_REGULAR_RESILIENCE')!='true' or os.getenv('HISTORY_OPERATION') or '--apply' not in arguments:
        return _main(arguments)
    previous=signal.getsignal(signal.SIGTERM)
    def interrupted(*_):raise InterruptedError('Workflow interrupted')
    signal.signal(signal.SIGTERM,interrupted)
    save({'status':'running','started_at':datetime.now(timezone.utc).isoformat()})
    try:
        with runtime.regular_io():
            code=_main(arguments)
            runtime.regular_check()
        path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-run.json'
        result=json.loads(path.read_text(encoding='utf8'))
        result['operational_status']={'completed':'COMPLETE','partial':'PARTIAL','skipped':'BLOCKED'}.get(result.get('status'),'FAILED')
        if result.get('cleanup_errors'):result['operational_status']='FAILED'
        save(result)
        # A regular run with unverified/deferred coverage is never green success.
        return code or (0 if result['operational_status']=='COMPLETE' else 1)
    except (Exception,KeyboardInterrupt) as exc:
        path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-run.json'
        result=json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
        result.update(status='blocked' if isinstance(exc,runtime.DatabaseUnavailable) else 'failed',
                      operational_status='BLOCKED' if isinstance(exc,runtime.DatabaseUnavailable) else 'FAILED',
                      error_type=type(exc).__name__,http_status=getattr(getattr(exc,'response',None),'status_code',None),
                      uncertain_write=getattr(exc,'uncertain_write',False),finished_at=datetime.now(timezone.utc).isoformat())
        save(result);print('::error title=Foundation blocked or failed::See foundation-run.json; no automatic API retry.')
        return 1
    finally:signal.signal(signal.SIGTERM,previous)


if __name__=='__main__':
    raise SystemExit(main())
