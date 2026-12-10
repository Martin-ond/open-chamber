"""One bounded pipeline. Without --apply this only prints the execution plan."""
from __future__ import annotations
import argparse
import importlib
import json
import re
import traceback
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests
import runtime
from daily_budget import DEFAULT_SYNC_SECONDS, SYNC_CLEANUP_SECONDS, DailyBudgetStop
from rpc_response import rpc_result,cleanup

MONITORING = ['legislative_enrich', 'sync_changes', 'sync_calendar', 'sync_plenary', 'sync_senate',
              'sync_committee_originals', 'sync_committee_watch']
NORMAL = [*MONITORING, 'pn_documents', 'sync_thematic_relevance', 'legislative_evidence']
COLLECTION = [MONITORING[0], 'legislative_evidence', *MONITORING[1:], 'pn_admission', 'sync_thematic_relevance']
REGULAR_COLLECTION_MODES = ('normal', 'collect')
LEASED_MODES = ('collect', 'collect-lite', 'pn-content')
SHORT_COLLECT_SECONDS = 150


def attest_preprocessing_skip(reason):
    # Called only at the two proven pre-processing exits, never from a summary.
    # A conditional Actions step persists this evidence independently of artifacts.
    if reason not in ('lease_busy','pilot_window_closed'):
        raise ValueError('Invalid pre-processing exit')
    output=os.getenv('GITHUB_OUTPUT')
    if output:
        with open(output,'a',encoding='utf8')as stream:
            stream.write('preprocessing_skip='+reason+'\n')


def pilot_window_open(now=None):
    """Optional expiry for existing automatic slots; manual approvals stay explicit."""
    raw=os.getenv('PSP_SYNC_UNTIL','')
    if not raw:return True
    inputs=json.loads(os.getenv('PN_RECOVERY_INPUTS','{}'))
    automatic=os.getenv('GITHUB_EVENT_NAME')=='schedule' or bool(inputs.get('scheduler_slot'))
    if not raw or not automatic:return True
    now=now or datetime.now(timezone.utc)
    until=datetime.fromisoformat(raw.replace('Z','+00:00'))
    if until.tzinfo is None or (until-now).total_seconds()>7*86400:
        raise ValueError('Invalid seven-day pilot expiry')
    return now<until
MAINTENANCE = {'documents':'hydrate_amendments','evidence':'legislative_evidence','invitations':'public_agenda','agendas':'sync_committee_originals'}


def safe_exception(exc):
    """No raw exception args, locals, source lines, URLs or request payloads."""
    # Only this interpreter-generated grammar contains proven-safe type names.
    # Arbitrary custom messages may contain whole documents or credentials.
    message='[redacted untrusted exception message]'
    if type(exc) is TypeError:
        raw=str(exc)
        names='str|float|int|bool|NoneType|dict|list|tuple|set|bytes'
        grammar=r"'[<>!=+*/%-]{1,2}' not supported between instances of '(?:"+names+r")' and '(?:"+names+r")'"
        if re.fullmatch(grammar,raw):message=raw
    frames=[]
    for frame,lineno in traceback.walk_tb(exc.__traceback__):
        frames.append({'file':Path(frame.f_code.co_filename).name,
                       'function':frame.f_code.co_name,'line':lineno})
    return {'error_type':type(exc).__name__,'error_message':message,'traceback':frames[-24:]}


def fair_stage_order(stages, previous):
    """Resume skipped stages, without suppressing any stage or freshness gate."""
    owed={s['stage'] for s in (previous[0].get('stages') or [])
          if (s.get('status')=='skipped' and s.get('reason') in ('time_reserve','upstream_failure','response_budget'))
          or (s.get('status')=='partial' and s.get('reason') in ('stage_reserve','stage_response_reserve'))} if previous else set()
    dependencies={'sync_thematic_relevance':['legislative_enrich','sync_calendar','sync_plenary','sync_senate','sync_committee_originals','sync_committee_watch','pn_admission','pn_documents'],
                  'legislative_evidence':['legislative_enrich','sync_thematic_relevance'],
                  'sync_changes':['legislative_enrich']}
    if 'pn_admission' in stages:
        dependencies['legislative_evidence']=['legislative_enrich']
        dependencies['sync_changes'].append('legislative_evidence')
    result=[]
    def add(stage):
        if stage not in stages or stage in result:return
        for parent in dependencies.get(stage,[]):add(parent)
        result.append(stage)
    # Current registry discovery always receives the first bounded slice.
    # Owed collectors rotate first; document/derived work cannot jump collection.
    if 'legislative_enrich' in stages:add('legislative_enrich')
    if 'sync_changes' in stages:add('sync_changes')
    for stage in stages:
        if stage in owed and stage in MONITORING:add(stage)
    for stage in stages:
        if stage in MONITORING:add(stage)
    for stage in stages:
        if stage in owed:add(stage)
    for stage in stages:add(stage)
    return result


def verified_inputs(results):
    merged={}
    for row in results:
        for kind,ids in row.get('relevance_verified',{}).items():
            merged.setdefault(kind,set()).update(ids)
    return {kind:sorted(ids)for kind,ids in merged.items()}


def dispatch_recovery_limit(raw, event, attempt):
    """Only an explicit typed, first manual normal invocation enables recovery.

    Six bounds initial transport attempts, not successful same-plan catch-up."""
    try:
        value=json.loads(raw)
    except (TypeError, ValueError):
        value=None
    valid=isinstance(value,dict)
    value=value if valid else {}
    slot=value.get('scheduler_slot','') # GitHub omits an optional empty/default input.
    predicates={'inputs_object':valid,'manual':event=='workflow_dispatch',
                'normal':type(value.get('mode'))is str and value['mode']=='normal',
                'empty_slot':type(slot)is str and slot=='',
                'explicit_boolean_true':value.get('pn_recovery')is True,
                'first_attempt':attempt=='1'}
    diagnostic={**predicates,'recovery_type':type(value.get('pn_recovery')).__name__,
                'slot_type':type(slot).__name__}
    return (6 if all(predicates.values())else 0),diagnostic


def dispatch_pn_content(raw,event):
    if event!='workflow_dispatch':return False
    try:
        value=json.loads(raw)
    except (ValueError,TypeError):
        return False
    return isinstance(value,dict) and value.get('mode')=='collect' and value.get('with_pn_content') is True


def progress_fields(progress):
    return {k:progress[k]for k in ('pn_register_plan','pn_register_coverage','pn_register_failures','pn_inventory','calendar_coverage','cooldown_recovery','pn_recovery','pn_register_pending',
        'relevance_verified','resume_pending','registry_process','history_ids','history_attempted','hydration_done','confirmed_registers',
        'coverage','operational_status','foundation','pn_foundation_pending','feed','calendar_relevance')if k in progress}


def time_floor(stage):
    # Useful protected opportunities, not claims that a whole phase will finish.
    return {'sync_thematic_relevance':45,'sync_changes':20,'sync_committee_watch':50,
            'sync_committee_originals':30,'sync_calendar':20}.get(stage,30)


def previous_stage_reports(api,key):
    # Explicit top3, not get_all's full-inventory pagination. No documents/text.
    response=requests.get(api+'/rest/v1/sync_runs',headers=runtime.headers(key),
        params={'select':'started_at,message,stages:stats->stages','message':'in.(normal,collect)','order':'id.desc','limit':3},timeout=15)
    response.raise_for_status();rows=response.json()
    if not isinstance(rows,list) or len(rows)>3:raise ValueError('Invalid bounded sync stage history')
    return rows


def prior_register_pending(previous):
    for report in previous: # Already loaded newest-first, bounded top3.
        for stage in report.get('stages')or[]:
            if stage.get('stage')!='legislative_enrich':continue
            pending=stage.get('pn_register_pending')
            failures=stage.get('pn_register_failures')or[]
            if isinstance(pending,dict)or failures:
                restored=dict(pending)if isinstance(pending,dict)else{}
                if failures:
                    at=datetime.fromisoformat(report['started_at']).timestamp()
                    for r in failures:
                        restored.setdefault(str(r['print_no']),{'reason':r.get('deferral','source_error'),
                            'first_deferred_at':at,'last_deferred_at':at})
                # Older reports can contain pending entries restored after their
                # HTML checks succeeded. Retain the newest confirmed prefix.
                confirmed=set(stage.get('confirmed_registers')or[])
                confirmed.update(((stage.get('pn_inventory')or{}).get('supplementary_sd')or{}).get('html_comparisons',{}))
                restored={n:v for n,v in restored.items()if n not in confirmed}
                if report.get('message')=='collect':
                    admission=next((s for s in report['stages'] if s.get('stage')=='pn_admission'),{})
                    # Source confirmation and canonical admission have separate
                    # deadlines. A successful HTML read cannot clear owed admission.
                    if admission.get('status') in (None,'failed','skipped') or admission.get('error_type'):
                        owed=confirmed
                    else:
                        owed={i.split(':')[-1] for i in admission.get('foundation',{}).get('source_pending',[])
                              if re.fullmatch(r'psp:10:print:[1-9][0-9]*',i)}
                    if owed:
                        at=datetime.fromisoformat(report['started_at']).timestamp()
                        for no in owed:
                            restored.setdefault(no,{'reason':'foundation_admission_pending',
                                'first_deferred_at':at,'last_deferred_at':at})
                return restored # Respect a genuinely cleared latest checkpoint.
    return {}


def rpc(api,key,name,payload):
    response=requests.post(api+'/rest/v1/rpc/'+name,headers=runtime.headers(key),json=payload,timeout=30)
    return rpc_result(response)


def sync_run_payload(record):
    """Keep local diagnostics intact; persist only existing sync_runs columns."""
    columns={'started_at','finished_at','status','message','stats'}
    payload={k:v for k,v in record.items()if k in columns}
    payload['stats']=dict(record.get('stats') or {})
    extra={k:v for k,v in record.items()if k not in columns}
    if os.getenv('GITHUB_RUN_ID','').isdigit():extra['github_run_id']=os.environ['GITHUB_RUN_ID']
    if extra:
        payload['stats']['diagnostics']={**payload['stats'].get('diagnostics',{}),**extra}
    return payload


def with_plenary_checkpoint(checkpoint):
    previous=runtime.STATS.get('full_plenary',{}).get('checkpoint',{})
    if previous.get('plenary_checked_at'):
        checkpoint.update(plenary=previous['plenary'],plenary_checked_at=previous['plenary_checked_at'])
    return checkpoint


def collection_checkpoint(results,finished_at):
    """Only acknowledged coverage markers, with no row bodies or source text."""
    calendar=next((row['calendar_coverage'] for row in results if row.get('calendar_coverage')),{})
    registers=next((row for row in results if row['stage']=='legislative_enrich'),{})
    comparisons=((registers.get('pn_inventory') or {}).get('supplementary_sd') or {}).get('html_comparisons',{})
    mismatches={no for no,row in comparisons.items() if row.get('zip_only') or row.get('identity_conflicts')}
    pending={no:row for no,row in registers.get('pn_register_pending',{}).items()
             if row.get('reason')!='foundation_admission_pending'}
    pending.update({no:{'reason':'export_registry_mismatch'} for no in mismatches})
    return {'finished_at':finished_at,
            'registers':sorted(set(registers.get('confirmed_registers',[]))-mismatches),
            'register_pending':pending,
            'calendar':calendar.get('days_verified',[]),
            'calendar_pending':calendar.get('days_unverified',[])}


def save_summary(record):
    from content_completeness import report
    record.setdefault('stats',{})['content_completeness']=report()
    record['stats']['source_http']=runtime.source_diagnostics()
    path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'));path.mkdir(parents=True,exist_ok=True)
    temporary=path/'last-run.json.tmp'
    temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
    temporary.replace(path/'last-run.json')


def recover_collect_sources(candidates,results):
    """Use one reserved half-open request per host at the admission boundary."""
    from daily_budget import DailyStageDeferred
    recovered={}
    for source,(identity,url) in candidates.items():
        progress=runtime._stage_results[source]
        target=({'print_no':identity} if source=='legislative_enrich' else {'date':identity.isoformat()})
        outcome={'status':'not_ready','requests':0}
        try:
            if runtime.source_ready(url):
                if source=='legislative_enrich':
                    from legislative_enrich import recover_registers
                    recover_registers(progress,1,cooperative=True,only=identity)
                    recovery=progress.get('pn_recovery',{})
                    outcome={'status':'verified' if identity in progress.get('confirmed_registers',[]) else 'unverified',
                             'requests':recovery.get('attempts',0)}
                else:
                    from sync_calendar import recover_day
                    outcome=recover_day(progress,identity)
        except (runtime.SourceStageDeferred,DailyStageDeferred):
            outcome['status']='stage_reserve'
        finally:
            runtime.release_source_probe(url)
        recovered[source]={**target,**outcome}
        for result in results:
            if result['stage']==source:result.update(progress_fields(progress))
    return recovered


def process_daily_documents(recovery_limit=0, *, admission_only=False, queued_only=False):
    """Run PN admission, the durable content queue, or the legacy combined turn."""
    if not runtime._regular_active:return {}
    runtime.regular_check()
    document_progress=runtime.stage_progress()
    progress={} if queued_only else runtime._stage_results.get('legislative_enrich',{})
    if not queued_only and not progress.get('native_pn_handoff'):return {}
    try:
        if recovery_limit and progress.get('pn_register_plan'):
            import legislative_enrich
            try:legislative_enrich.recover_registers(progress,recovery_limit)
            except runtime.SourceStageDeferred:pass
        import sync_foundation
        api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
        deadline=runtime._stage_deadline
        ready=[]
        published=progress.setdefault('_foundation_published',set())

        def flush_ready():
            if not ready:return
            import sync_thematic_relevance
            publication=sync_thematic_relevance.publish_ready_content(
                api,os.environ['SUPABASE_SERVICE_ROLE_KEY'],ready)
            published.update(ready)
            ready.clear()
            verified=progress.setdefault('relevance_verified',{}).setdefault('amendment',[])
            verified.extend(i for _,i in publication.pop('ready_entities',[])if i not in verified)
            totals=progress['foundation'].setdefault('thematic',{})
            for k,v in publication.items():
                if type(v)is int:totals[k]=totals.get(k,0)+v

        def publish(document_id):
            if document_id in published or document_id in ready:return
            ready.append(document_id)
            # Bound a transaction below the assessment selector's existing
            # limit (12). Analyses are already durable if publication yields.
            if len(ready)>=4:flush_ready()

        if admission_only:
            native=sync_foundation.continue_pn(api,os.environ['SUPABASE_SERVICE_ROLE_KEY'],progress,deadline,admission_only=True)
            return {'foundation':native,'resume_pending':['pn_admission'] if native['source_pending'] else []}
        native=sync_foundation.continue_pn(api,os.environ['SUPABASE_SERVICE_ROLE_KEY'],progress,deadline,on_ready=publish)
        if ready and time.monotonic()<deadline:flush_ready()
        pending=bool(ready or native.get('pending_documents')or native.get('source_pending')or native.get('blocked')
                     or native.get('thematic',{}).get('entities_deferred_unverified'))
        return {'foundation':native,'relevance_verified':progress.get('relevance_verified',{}),
                'resume_pending':['pn_documents']if pending else []}
    finally:
        # Preserve the acknowledged prefix even if a later document write stops.
        document_progress.update(progress_fields(progress))
        if document_progress.get('resume_pending'):
            document_progress['resume_pending']=['pn_admission' if admission_only else 'pn_documents']



def public_summary(record):
    status=record.get('operational_status')
    if status not in ('COMPLETE','PARTIAL','BLOCKED','FAILED','SUCCESS','UNVERIFIED'):
        status='UNVERIFIED'
    stats=record.get('stats') or {}
    lines=[f'## PSP sync: {status}']
    for key,label in (('requests','Logical source requests'),('request_errors','Source request errors')):
        value=stats.get(key)
        if type(value) is int and value>=0:
            lines.append(f'- {label}: {value}')
    for stage in stats.get('stages',[]):
        if stage.get('stage')=='sync_changes':
            feed=(stage.get('feed') or {}).get('status')
            if feed in ('COMPLETE','PARTIAL','NOT_REQUESTED','FAILED'):
                lines.append(f'- Change feed: {feed}')
            break
    return '\n'.join(lines)+'\n'


def _main(argv=None):
    import content_completeness
    content_completeness.reset()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode',choices=['normal','collect','collect-lite','pn-content','watchdog','foundation',*MAINTENANCE],default='normal')
    parser.add_argument('--apply',action='store_true',help='Fetch official sources and write to the configured database')
    parser.add_argument('--with-pn-content',action='store_true',help='Run queued PN content after collect under the same lease')
    parser.add_argument('--summary',action='store_true',help='Offline diagnostic summary, including interrupted runs')
    parser.add_argument('--public-summary',action='store_true',help='Offline allowlisted status for public Actions')
    args=parser.parse_args(argv)
    if args.with_pn_content and args.mode!='collect':
        parser.error('--with-pn-content requires collect')
    if args.mode=='collect' and dispatch_pn_content(os.getenv('PN_RECOVERY_INPUTS'),os.getenv('GITHUB_EVENT_NAME')):
        args.with_pn_content=True
    if args.summary or args.public_summary:
        path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'last-run.json'
        record=json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
        if args.public_summary:
            text=public_summary(record)
            if target:=os.getenv('GITHUB_STEP_SUMMARY'):
                with open(target,'a',encoding='utf8') as stream:stream.write(text)
            else:print(text,end='')
            return 0
        if not record or record.get('status')=='running':
            record.update(status='failed',operational_status='FAILED',reason='pipeline_not_started_or_interrupted')
            save_summary(record)
        text='## PSP sync: '+record.get('operational_status',record.get('status','FAILED'))+'\n\n```json\n'+json.dumps(record,ensure_ascii=False,indent=2)+'\n```\n'
        target=os.getenv('GITHUB_STEP_SUMMARY')
        if target:
            with open(target,'a',encoding='utf8') as stream:stream.write(text)
        else:print(text)
        if record.get('status')!='success':print('::warning title=PSP sync incomplete::See saved run summary; data freshness is not confirmed.')
        return 0
    if os.getenv('PSP_PERIOD','10')!='10':
        raise ValueError('This rollout preserves period-10 legacy identities. Review identity migration before switching periods.')
    # Additional source traffic requires a separate activation, not just publication.
    recovery_limit=int(os.getenv('PN_REGISTER_RECOVERY_ATTEMPTS','0'))if args.mode=='normal'else 0
    if not 0<=recovery_limit<=6:raise ValueError('PN recovery attempt cap must be in [0,6]')
    stages=NORMAL if args.mode=='normal' else [MAINTENANCE[args.mode],'sync_thematic_relevance','sync_changes'] if args.mode in MAINTENANCE else ['calendar_coverage']
    if args.mode=='collect':stages=[*COLLECTION,'pn_documents'] if args.with_pn_content else COLLECTION
    if args.mode=='collect-lite':stages=['short_collect']
    if args.mode=='pn-content':stages=['pn_documents']
    if args.mode=='evidence':stages=['sync_thematic_relevance','legislative_evidence','sync_changes']
    foundation_enabled=os.getenv('PSP_FOUNDATION_ENABLED')=='true'
    if args.mode=='foundation':stages=['sync_foundation']
    elif args.mode=='normal' and foundation_enabled:stages=[*stages,'sync_foundation']
    os.environ.setdefault('LOOKBACK_DAYS','7' if args.mode=='watchdog' else '3')
    os.environ.setdefault('LOOKAHEAD_DAYS','30' if args.mode=='watchdog' else '21')
    os.environ.setdefault('MAX_SOURCE_REQUESTS','180' if args.mode=='normal' else '50')
    os.environ.setdefault('MAX_SYNC_SECONDS',str(DEFAULT_SYNC_SECONDS))
    if not args.apply:
        print(json.dumps({'mode':args.mode,'stages':stages,'writes':False,'overlap':os.environ['LOOKBACK_DAYS'],'horizon':os.environ['LOOKAHEAD_DAYS']}))
        return 0
    if args.mode in LEASED_MODES and not runtime._regular_active:
        raise ValueError('Split synchronization requires bounded regular I/O')
    if args.mode in LEASED_MODES and os.getenv('GITHUB_ACTIONS')=='true' and not os.getenv('PSP_SYNC_RESUME_AFTER'):
        raise ValueError('Split synchronization requires an approved STOP review boundary')
    if args.mode=='foundation' and not foundation_enabled:raise RuntimeError('Foundation is disabled')
    started=datetime.now(timezone.utc).isoformat()
    save_summary({'started_at':started,'status':'running','message':args.mode})
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    from sync_stop_gate import check
    check(api,key) # Read-only, before even schema RPC or lease acquisition.
    if rpc(api,key,'monitor_schema_version',{})!=1:raise RuntimeError('Apply reviewed schema migration before running sync')
    owner=str(uuid.uuid4())
    acquired=rpc(api,key,'acquire_sync_lease',{'p_owner':owner})
    if acquired is False:
        save_summary({'started_at':started,'finished_at':datetime.now(timezone.utc).isoformat(),
                      'status':'skipped','message':args.mode,'reason':'lease_busy'})
        attest_preprocessing_skip('lease_busy')
        print('Another sync is active; no work started')
        return 0
    if acquired is not True:raise RuntimeError('Unconfirmed sync lease result')
    started=datetime.now(timezone.utc).isoformat();results=[];failed=False;cleanup_errors=[];active_stage='setup'
    collect_candidates={}
    try:
        previous=[]
        if args.mode in REGULAR_COLLECTION_MODES and runtime._regular_active and set(MONITORING).issubset(stages):
            previous=previous_stage_reports(api,key)
            stages=(fair_stage_order(COLLECTION,previous)+['pn_documents'] if args.with_pn_content
                    else fair_stage_order(stages,previous))
        for index,stage in enumerate(stages):
            active_stage=stage
            if runtime._regular_active and time.monotonic()-runtime._started>=int(os.getenv('MAX_SYNC_SECONDS',str(DEFAULT_SYNC_SECONDS)))-SYNC_CLEANUP_SECONDS:
                failed=True
                for remaining in stages[index:]:
                    prior=next((r for r in results if r['stage']==remaining),None)
                    if prior is not None:prior.update(status='partial',reason='time_reserve')
                    else:results.append({'stage':remaining,'status':'skipped','reason':'time_reserve','seconds':0})
                break
            if runtime._daily_budget is not None:
                runtime._daily_budget.begin_stage(stage,stages[index:],protect_pn_content=args.with_pn_content)
            if runtime._regular_active:
                save_summary({'started_at':started,'status':'running','message':args.mode,'active_stage':stage,
                              'stats':{**runtime.STATS,'stages':results}})
            # Source outages do not invalidate existing source-backed rows.
            # Evidence has its own bounded fetches; changes use stored evidence.
            # Keep the overall run PARTIAL, without suppressing independent work.
            tick=time.monotonic()
            db_before=dict(runtime.DB_STATS)
            deferrals_before=runtime._stage_deferrals
            old_deadline=runtime._stage_deadline
            if runtime._regular_active:
                end=runtime._started+int(os.getenv('MAX_SYNC_SECONDS',str(DEFAULT_SYNC_SECONDS)))-SYNC_CLEANUP_SECONDS
                # Protect a share for every later stage; use the same total
                # processing budget, never an increased timeout or extra run.
                # Reserve one full PSP connect+read envelope per later stage.
                future=min(sum(90 if args.with_pn_content and s=='pn_documents' else time_floor(s)
                               for s in stages[index+1:]),max(0,end-tick-time_floor(stage)))
                runtime._stage_deadline=end-future
            runtime._active_stage=stage
            progress=runtime.stage_progress()
            if stage=='sync_changes':progress['feed']={'status':'PENDING','changed_alerts':None}
            if stage=='legislative_enrich'and previous:
                progress['pn_previous_pending']=prior_register_pending(previous)
            if stage=='legislative_enrich' and args.with_pn_content:
                from short_collect import previous_checkpoint
                for no,reason in previous_checkpoint(api,key).get('register_pending',{}).items():
                    progress.setdefault('pn_previous_pending',{}).setdefault(no,reason)
            if args.mode in REGULAR_COLLECTION_MODES and stage=='legislative_enrich':
                progress['monitoring_only']=True;progress['_native_pn_requested']=True
            errors_before=runtime.STATS['failed']
            reports_before=runtime._failure_reports
            try:
                if runtime._regular_active:runtime.regular_check()
                module=None if stage in ('pn_documents','pn_admission')else importlib.import_module(stage);stage_result=None
                with runtime.item_handoffs(None):
                    if stage=='sync_thematic_relevance':
                        verified=verified_inputs(results)
                        bounded=args.mode in REGULAR_COLLECTION_MODES
                        prior_calendar=next((s['calendar_relevance'] for r in previous for s in (r.get('stages') or [])
                            if s.get('stage')=='sync_thematic_relevance' and isinstance(s.get('calendar_relevance'),dict)),{})
                        stage_result=module.main(stage_status={r['stage']:r['status'] for r in results} if bounded else None,
                            verified_entities=verified,
                            **({'calendar_checkpoint':prior_calendar,
                                'only_entities':{(kind,identity)for kind,ids in verified.items()for identity in ids
                                                  if kind not in ('event','agenda_item')
                                                  and (args.mode!='collect' or kind!='amendment')}}if bounded else{}))
                    elif stage=='pn_admission':
                        if collect_candidates:
                            progress['cooldown_recovery']=recover_collect_sources(collect_candidates,results)
                            collect_candidates.clear()
                        stage_result=process_daily_documents(admission_only=True)
                    elif stage=='pn_documents':
                        stage_result=(process_daily_documents(queued_only=True)
                                      if args.mode=='pn-content' or args.with_pn_content
                                      else process_daily_documents(recovery_limit))
                    elif stage=='sync_foundation':module.run_shared()
                    elif stage=='sync_changes' and args.mode=='collect' and 'legislative_evidence' in stages:
                        from psp_registry import PRAGUE
                        from short_collect import collect_plenary, previous_checkpoint
                        report={'checkpoint':{},'unverified':{}}
                        if runtime._stage_deadline is None or runtime._stage_deadline-time.monotonic()>45:
                            prior=previous_checkpoint(api,key)
                            report['checkpoint']={k:prior[k] for k in ('plenary','plenary_checked_at') if k in prior}
                            runtime.STATS['full_plenary']=report
                            collect_plenary(api,key,datetime.now(timezone.utc).astimezone(PRAGUE),report,feed_reserve=20)
                            # The plenary probe shares the feed's budget, but a
                            # safe deferral is not a failure of the feed itself.
                            plenary_errors=max(0,runtime.STATS['failed']-errors_before,runtime._failure_reports-reports_before)
                            plenary_deferred=max(runtime._stage_deferrals-deferrals_before,
                                len(report['unverified'])+report.get('plenary',{}).get('unfinished',0))
                            feed_started=time.monotonic()
                            results.append({'stage':'plenary_live','status':'partial' if plenary_errors or plenary_deferred else 'success',
                                'failures':plenary_errors,'entities_deferred_unverified':plenary_deferred,
                                'seconds':round(feed_started-tick,2),
                                'database':{k:runtime.DB_STATS[k]-db_before[k] for k in ('requests','response_bytes','seconds')}})
                            tick,db_before=feed_started,dict(runtime.DB_STATS)
                            errors_before,reports_before=runtime.STATS['failed'],runtime._failure_reports
                            deferrals_before=runtime._stage_deferrals
                        stage_result=module.main()
                    else:stage_result=module.main()
                if runtime._regular_active:runtime.regular_check()
                if isinstance(stage_result,dict):progress.update(progress_fields(stage_result))
                errors=max(0,runtime.STATS['failed']-errors_before,runtime._failure_reports-reports_before)
                deferred=max((stage_result or {}).get('entities_deferred_unverified',0),runtime._stage_deferrals-deferrals_before,int(bool((stage_result or {}).get('resume_pending'))))
                if progress.get('calendar_relevance',{}).get('state')=='DEFERRED':
                    deferred=max(1,deferred)
                coverage=(stage_result or {}).get('pn_register_coverage',{})
                if runtime._regular_active and coverage.get('plan_complete',coverage.get('complete')) is False:
                    deferred=max(1,deferred)
                failed=failed or bool(deferred)
                results.append({'stage':stage,'status':'partial' if errors or deferred else 'success','failures':errors,'seconds':round(time.monotonic()-tick,2),**({'entities_deferred_unverified':deferred} if deferred else {}),
                    **({'reason':'stage_reserve'} if runtime._stage_deferrals>deferrals_before else {}),
                    **({'pn_register_coverage':stage_result['pn_register_coverage']} if isinstance(stage_result,dict) and 'pn_register_coverage' in stage_result else {}),
                    **({'pn_register_failures':stage_result['pn_register_failures']} if isinstance(stage_result,dict) and 'pn_register_failures' in stage_result else {}),
                    **({'pn_inventory':stage_result['pn_inventory']} if isinstance(stage_result,dict) and 'pn_inventory' in stage_result else {}),
                    **progress_fields(progress)})
                if args.mode=='collect' and runtime._regular_active:
                    if stage=='sync_changes' and results[-1]['status']=='success' and progress.get('feed',{}).get('status')=='COMPLETE':
                        from legislative_enrich import priority_deferred_register
                        candidate=priority_deferred_register(runtime._stage_results.get('legislative_enrich',{}))
                        if candidate:collect_candidates['legislative_enrich']=candidate
                    elif stage=='sync_calendar' and any(r['stage']=='sync_changes' and r.get('status')=='success'
                              and r.get('feed',{}).get('status')=='COMPLETE' for r in results):
                        from sync_calendar import priority_deferred_day
                        candidate=priority_deferred_day(progress)
                        if candidate:collect_candidates['sync_calendar']=candidate
            except Exception as exc:
                from daily_budget import DailyStageDeferred
                if isinstance(exc,DailyStageDeferred):
                    if stage=='sync_changes':progress['feed']['status']='PARTIAL'
                    failed=True
                    results.append({'stage':stage,'status':'partial','reason':'stage_response_reserve',
                                    'error_type':type(exc).__name__,'seconds':round(time.monotonic()-tick,2),**progress_fields(progress)})
                    continue
                if isinstance(exc,runtime.DatabaseUnavailable):
                    results.append({'stage':stage,'status':'failed',**safe_exception(exc),
                                    'seconds':round(time.monotonic()-tick,2),**progress_fields(progress)})
                    save_summary({'started_at':started,'status':'running','message':args.mode,'active_stage':stage,
                                  'stats':{**runtime.STATS,'stages':results}})
                    raise # Preserve acknowledged progress; never retry an uncertain write.
                if runtime._regular_active:runtime.regular_check()
                if runtime._regular_active and not isinstance(exc,(runtime.SourceUnavailable,runtime.SourceRejected)) and 'budget exhausted' not in str(exc):
                    results.append({'stage':stage,'status':'failed',**safe_exception(exc),
                                    'seconds':round(time.monotonic()-tick,2),**progress_fields(progress)})
                    raise
                failed=True
                results.append({'stage':stage,'status':'failed','error_type':type(exc).__name__,'cause_type':type(exc.__cause__).__name__ if exc.__cause__ else None,'seconds':round(time.monotonic()-tick,2),**progress_fields(progress)})
                if isinstance(exc,runtime.SourceStageDeferred):
                    results[-1].update(status='partial',reason='stage_reserve',**progress_fields(progress))
                    continue # No uncertain DB write; other stages have their own share.
                # A known public-source failure does not invalidate independent
                # ingestion (e.g. Senate after PSP). Do not relax DB/parser errors,
                # the shared host circuit, budgets, or derived-stage protection.
                independent_source_stage=(stage in MONITORING and stage!='sync_changes' or
                    args.with_pn_content and stage in ('pn_admission','legislative_evidence'))
                if independent_source_stage and isinstance(exc,(runtime.SourceUnavailable,runtime.SourceRejected)):
                    continue
                # Derived stages must never publish a misleading complete result after partial ingestion.
                if stage!='sync_foundation':
                    results.extend({'stage':remaining,'status':'skipped','reason':'upstream_failure','seconds':0} for remaining in stages[index+1:])
                    break
            finally:
                if runtime._daily_budget is not None:runtime._daily_budget.end_stage()
                runtime._stage_deadline=old_deadline
                if results and results[-1].get('stage')==stage:
                    results[-1]['database']={k:runtime.DB_STATS[k]-db_before[k] for k in ('requests','response_bytes','seconds')}
        for stage in results:
            foundation=stage.get('foundation',{})
            if stage['stage']=='pn_documents' and (foundation.get('pending_documents') or foundation.get('source_pending')) and stage['status']=='success':
                stage.update(status='partial',reason='foundation_pending')
        content=content_completeness.report()
        failed=any(r['status']!='success'for r in results) or runtime.STATS['failed']>0 or content['status']=='PARTIAL'
        record={'started_at':started,'finished_at':datetime.now(timezone.utc).isoformat(),'status':'partial' if failed else 'success',
                'message':args.mode,'stats':{**runtime.STATS,'stages':results,'content_completeness':content,
                    'database':dict(runtime.DB_STATS),'database_operations':dict(runtime.DB_OPERATIONS),'stage_schedule':{'order':stages,
                        'recent_skip_counts':{s:sum(any(x.get('stage')==s and x.get('status')=='skipped' for x in r.get('stages') or [])for r in previous)for s in stages}}}}
        if args.mode=='collect':
            record['stats']['coverage_checkpoint']=with_plenary_checkpoint(collection_checkpoint(results,record['finished_at']))
        if args.mode=='collect-lite':
            record['operational_status']='PARTIAL' if failed else 'SCOPED'
        save_summary(record)
        r=requests.post(api+'/rest/v1/sync_runs',headers=runtime.headers(key),json=sync_run_payload(record),timeout=30);r.raise_for_status()
        print(json.dumps(record,ensure_ascii=False))
        return 1 if failed else 0
    finally:
        import sys
        primary=sys.exc_info()[0];primary_error=sys.exc_info()[1]
        if runtime._daily_budget is not None:
            runtime._daily_budget.phase='reconcile'
            # Persist a bounded continuation report after a prewrite/read budget
            # stop. Never send another reporting mutation after an uncertain one.
            if (primary is not None and not getattr(primary_error,'uncertain_write',False)
                    and not isinstance(primary_error,runtime.DatabaseUnavailable)
                    and (runtime._regular_error is None or
                         (runtime._regular_error is primary_error and isinstance(primary_error,DailyBudgetStop)
                          and not getattr(primary_error,'uncertain_write',False)))):
                done={r['stage'] for r in results}
                reason='response_budget' if runtime._daily_budget.stopped else 'upstream_failure'
                results.extend({'stage':s,'status':'skipped','reason':reason,'seconds':0,
                                **progress_fields(runtime._stage_results.get(s,{}))}
                               for s in stages if s not in done)
                interrupted={'started_at':started,'finished_at':datetime.now(timezone.utc).isoformat(),
                    'status':'partial','message':args.mode,'active_stage':active_stage,'operational_status':'PARTIAL' if isinstance(primary_error,DailyBudgetStop) else 'FAILED',
                    **safe_exception(primary_error),
                    'stats':{**runtime.STATS,'stages':results,'budget':runtime._daily_budget.receipt()}}
                if args.mode=='collect' and isinstance(primary_error,DailyBudgetStop):
                    interrupted['stats']['coverage_checkpoint']=with_plenary_checkpoint(collection_checkpoint(results,interrupted['finished_at']))
                save_summary(interrupted)
                def checkpoint_report():
                    response=requests.post(api+'/rest/v1/sync_runs',headers=runtime.headers(key),json=sync_run_payload(interrupted),timeout=15)
                    response.raise_for_status()
                cleanup('save_budget_continuation' if runtime._daily_budget.stopped else 'save_failure_continuation',checkpoint_report,errors=cleanup_errors)
        cleanup('prune_cache',runtime.prune_cache,errors=cleanup_errors)
        cleanup('release_sync_lease',lambda:rpc(api,key,'release_sync_lease',{'p_owner':owner}),errors=cleanup_errors)
        if runtime._daily_budget is not None and not cleanup_errors:
            def verify_release():
                if rpc(api,key,'sync_lease_owned',{'p_owner':owner}) is not False:
                    raise RuntimeError('Daily lease release unconfirmed')
            cleanup('verify_sync_lease_release',verify_release,errors=cleanup_errors)
        if runtime._regular_active and cleanup_errors:
            path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'last-run.json'
            saved=json.loads(path.read_text(encoding='utf8'))
            saved['cleanup_errors']=cleanup_errors;save_summary(saved)
            if primary is None:raise RuntimeError('Regular cleanup failed; inspect saved diagnostic result')


def main(argv=None):
    import sys
    arguments=list(sys.argv[1:] if argv is None else argv)
    if '--safety-verdict'in arguments:
        from sync_stop_gate import local_verdict
        try:return local_verdict(json.loads((Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'last-run.json').read_text(encoding='utf8')))
        except Exception:return 1 # Missing/invalid verdict is not evidence of safety.
    if '--apply'in arguments:
        try:pilot_open=pilot_window_open()
        except (ValueError,TypeError,AttributeError):
            save_summary({'status':'blocked','operational_status':'BLOCKED','reason':'invalid_pilot_expiry'})
            return 1
        if not pilot_open:
            save_summary({'status':'skipped','operational_status':'BLOCKED','reason':'pilot_window_closed'})
            attest_preprocessing_skip('pilot_window_closed')
            return 0 # No schema query, lease acquisition, source request or write.
    if 'PN_RECOVERY_INPUTS' in os.environ:
        limit,diagnostic=dispatch_recovery_limit(os.environ['PN_RECOVERY_INPUTS'],
                                              os.getenv('GITHUB_EVENT_NAME',''),os.getenv('GITHUB_RUN_ATTEMPT',''))
        os.environ['PN_REGISTER_RECOVERY_ATTEMPTS']=str(limit)
        print(json.dumps({'pn_recovery_gate':diagnostic,'transport_limit':limit}))
    if os.getenv('PSP_REGULAR_RESILIENCE')=='true' and '--apply' in arguments and not os.getenv('HISTORY_OPERATION'):
        from daily_budget import DailyBudget
        # One clock for orchestration, transport and cleanup; setup precedes the lease.
        total_seconds=int(os.getenv('MAX_SYNC_SECONDS',str(DEFAULT_SYNC_SECONDS)))
        short=('--mode=collect-lite' in arguments or
               any(a=='--mode' and b=='collect-lite' for a,b in zip(arguments,arguments[1:])))
        if short:total_seconds=min(total_seconds,SHORT_COLLECT_SECONDS)
        budget=DailyBudget(clock=time.monotonic,requests_limit=8 if short else 160,
                           http_limit=2_000_000 if short else 64_000_000,
                           active_limit=4_000_000 if short else 32_000_000,
                           reconcile_limit=4_000_000,seconds=total_seconds,active_seconds=total_seconds-SYNC_CLEANUP_SECONDS,
                           reconcile_reports=True,active_write_timeout=(10,30) if short else None)
        old_transport=os.environ.get('SOURCE_TRANSPORT');runtime._daily_budget=budget
        old_seconds=os.environ.get('MAX_SYNC_SECONDS')
        if short:os.environ['MAX_SYNC_SECONDS']=str(total_seconds)
        os.environ['SOURCE_TRANSPORT']='requests'
        try:
            with budget.transport(os.environ['SUPABASE_URL']),runtime.regular_io():
                budget.started=runtime._started
                return regular_main(arguments)
        finally:
            runtime._daily_budget=None
            if short:
                if old_seconds is None:os.environ.pop('MAX_SYNC_SECONDS',None)
                else:os.environ['MAX_SYNC_SECONDS']=old_seconds
            if old_transport is None:os.environ.pop('SOURCE_TRANSPORT',None)
            else:os.environ['SOURCE_TRANSPORT']=old_transport
    try:
        return _main(arguments)
    except Exception as exc:
        # Never print request exceptions: URLs/headers can contain credentials.
        record={'finished_at':datetime.now(timezone.utc).isoformat(),'status':'failed',
                **safe_exception(exc)}
        if '--apply' in arguments:save_summary(record)
        print(json.dumps(record))
        return 1


def regular_main(arguments):
    """Local diagnostics survive early DB failure and SIGTERM; no DB reporting retry."""
    import signal
    previous=signal.getsignal(signal.SIGTERM)
    def interrupted(*_):raise InterruptedError('Workflow interrupted')
    signal.signal(signal.SIGTERM,interrupted)
    path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'last-run.json'
    try:
        code=_main(arguments)
        record=json.loads(path.read_text(encoding='utf8'))
        success='SCOPED' if record.get('message')=='collect-lite' else 'COMPLETE'
        record['operational_status']={'success':success,'skipped':'BLOCKED','partial':'PARTIAL'}.get(record.get('status'),'FAILED')
        save_summary(record)
        if code:print('::warning title=PSP sync incomplete::See last-run.json; stored data is retained.')
        return code or (0 if record['operational_status'] in ('COMPLETE','SCOPED') else 1)
    except (Exception,KeyboardInterrupt) as exc:
        record=json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
        status=getattr(getattr(exc,'response',None),'status_code',None)
        record.setdefault('active_stage','setup')
        safe_stop=isinstance(exc,DailyBudgetStop) and not getattr(exc,'uncertain_write',False)
        record.update(finished_at=datetime.now(timezone.utc).isoformat(),status='partial' if safe_stop else 'blocked' if isinstance(exc,runtime.DatabaseUnavailable) else 'failed',
                      operational_status='PARTIAL' if safe_stop else 'BLOCKED' if isinstance(exc,runtime.DatabaseUnavailable) else 'FAILED',**safe_exception(exc),http_status=status,
                      uncertain_write=getattr(exc,'uncertain_write',False))
        if hasattr(exc,'gate_reason'):record['reason']=exc.gate_reason
        save_summary(record);print('::error title=PSP sync blocked or failed::See local diagnostic summary; no automatic API retry.')
        return 1
    finally:
        if runtime._daily_budget is not None and path.exists():
            record=json.loads(path.read_text(encoding='utf8'));record.setdefault('stats',{})['budget']=runtime._daily_budget.receipt()
            record['stats']['database']=dict(runtime.DB_STATS)
            record['stats']['database_operations']=dict(runtime.DB_OPERATIONS)
            if 'unconfirmed_alert_update' in runtime.STATS:
                record['stats']['unconfirmed_alert_update']=dict(runtime.STATS['unconfirmed_alert_update'])
            save_summary(record)
        signal.signal(signal.SIGTERM,previous)


if __name__=='__main__':raise SystemExit(main())
