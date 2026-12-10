"""Explicit local controller for the approved finite campaign; not a scheduler.

Dispatches existing bounded workflow sequentially. Durable local journal is
written before dispatch; an uncertain dispatch/result always stops, never retries.
No Supabase credentials, worker or alternate processing path is used here.
"""
import argparse,json,math,subprocess,time,uuid
from datetime import datetime,timezone
from pathlib import Path

REPO='example-org/open-chamber'

def gh(*args):
    return subprocess.check_output(['gh',*args,*([] if args[0]=='api' else ['--repo',REPO])],text=True,encoding='utf8')

def persist(path,data):
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(data,indent=2),encoding='utf8');temp.replace(path)

def verdict(result,stalls):
    if result.get('status')=='failed' or result.get('cleanup_errors') or result.get('error_type'):return 'technical_or_integrity_failure',stalls
    if not result.get('integrity'):return 'missing_integrity_audit',stalls
    if result.get('stop_reason') in ('systematic_retry','no_progress'):return result['stop_reason'],stalls
    before=result.get('campaign_before',{});after=result.get('campaign_after',before)
    if not before or not after:return 'missing_campaign_audit',stalls
    if after['interpreted']+after['blocked']==after['total']:return 'required_content_complete_except_explicit_blockers',stalls
    if result.get('stop_reason')=='no_runnable_campaign_work':return 'no_runnable_work_requires_dependency_audit',stalls
    progress=after['extracted']>before['extracted'] or after['interpreted']>before['interpreted']
    if result.get('before',{}).get('outcomes')!=result.get('after',{}).get('outcomes'):progress=True
    stalls=0 if progress else stalls+1
    if stalls>=2:return 'two_runs_without_completion_progress',stalls
    old=result.get('global_before',{}).get('retry_reasons',{});new=result.get('global_after',{}).get('retry_reasons',{})
    for reason,count in new.items():
        if reason not in ('processing_budget_exhausted','source_budget_exhausted','ocr_budget_deferred') and count-old.get(reason,0)>=3:
            return 'systematic_retry_group:'+str(reason),stalls
    return None,stalls

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--sha',required=True);p.add_argument('--approval',required=True);p.add_argument('--backup-run',required=True)
    p.add_argument('--journal',type=Path,required=True);p.add_argument('--initial-minutes',type=int,default=0)
    a=p.parse_args()
    if a.journal.exists():raise ValueError('Refusing automatic resume or duplicate dispatch; inspect existing journal')
    a.journal.parent.mkdir(parents=True,exist_ok=True)
    state=dict(started_at=datetime.now(timezone.utc).isoformat(),sha=a.sha,minutes=a.initial_minutes,runs=[],stop=None)
    persist(a.journal,state);stalls=0
    while not state['stop']:
        if state['minutes']+12>350:state['stop']='350_minute_ceiling_with_next_run_reserve';break
        if json.loads(gh('api','repos/'+REPO+'/commits/main'))['sha']!=a.sha:
            state['stop']='main_changed';break
        # Do not dispatch behind another foundation/sync writer. Cloud concurrency
        # and the shared DB lease remain authoritative protections against races.
        recent=json.loads(gh('run','list','--limit','40','--json','databaseId,workflowName,status'))
        if any(r['status']!='completed' and r['workflowName'] in ('PSP foundation','PSP sync','Application backup') for r in recent):
            print('Waiting for existing operational workflow',flush=True);time.sleep(30);continue
        slot='approved-bootstrap-'+uuid.uuid4().hex
        record=dict(slot=slot,dispatch='requested',run_id=None);state['runs'].append(record);persist(a.journal,state)
        gh('workflow','run','foundation.yml','--ref','main','-f','scheduler_slot='+slot,
           '-f','bootstrap_manifest_sha256='+a.approval,'-f','bootstrap_backup_run='+a.backup_run)
        record['dispatch']='acknowledged';persist(a.journal,state)
        for _ in range(20):
            runs=json.loads(gh('run','list','--workflow','foundation.yml','--limit','30','--json','databaseId,displayTitle,headSha'))
            matches=[r for r in runs if slot in r['displayTitle']]
            if len(matches)>1:raise ValueError('Duplicate dispatch')
            if matches:break
            time.sleep(10)
        else:raise ValueError('Dispatch uncertain; no automatic retry')
        record['run_id']=matches[0]['databaseId'];persist(a.journal,state)
        if matches[0]['headSha']!=a.sha:raise ValueError('Unexpected execution SHA')
        print('Started run '+str(record['run_id']),flush=True)
        while True:
            run=json.loads(gh('run','view',str(record['run_id']),'--json','status,conclusion,jobs'))
            if run['status']=='completed':break
            time.sleep(30)
        minutes=sum(math.ceil((datetime.fromisoformat(j['completedAt'].replace('Z','+00:00'))-datetime.fromisoformat(j['startedAt'].replace('Z','+00:00'))).total_seconds()/60)
            for j in run['jobs'] if j['conclusion']!='skipped')
        record.update(conclusion=run['conclusion'],minutes=minutes);state['minutes']+=minutes;persist(a.journal,state)
        dest=a.journal.parent/str(record['run_id'])
        gh('run','download',str(record['run_id']),'--name','bootstrap-pilot-'+str(record['run_id']),'--dir',str(dest))
        reports=list(dest.rglob('bootstrap-result.json'))
        if len(reports)!=1:raise ValueError('Missing or ambiguous run audit')
        result=json.loads(reports[0].read_text(encoding='utf8'))
        state['stop'],stalls=verdict(result,stalls)
        record.update(report=str(reports[0]),before=result.get('campaign_before'),after=result.get('campaign_after'),
                      requests=result.get('psp_metrics'),runtime=result.get('runtime_seconds'))
        if run['conclusion']!='success':state['stop']=state['stop'] or 'workflow_failed'
        # Review a material, unexplained throughput drop before more dispatches.
        delta=(result.get('campaign_after',{}).get('interpreted',0)-result.get('campaign_before',{}).get('interpreted',0))
        runtime=result.get('runtime_seconds',0)
        if runtime>240 and delta*60/runtime<2 and not state['stop']:state['stop']='throughput_drop_requires_diagnosis'
        persist(a.journal,state)
        print(json.dumps({'run':record['run_id'],'minutes_total':state['minutes'],'scope':record['after'],'stop':state['stop']}),flush=True)
    persist(a.journal,state);print('STOP: '+str(state['stop']),flush=True)

if __name__=='__main__':main()
