"""Explicitly authorized finite Actions continuation; policy defaults disabled.

No Supabase access, no processing implementation. Revalidates the completed
main-run artifact lineage and reserves the NEXT workflow's maximum cost. One
dispatch only, never retries an uncertain dispatch response. The maintenance
workflow still repeats every mandatory campaign/backup/lease/scope preflight.
"""
import argparse
from datetime import datetime,timezone,timedelta
import hashlib,io,json,math,os,re,time,zipfile
from pathlib import Path
import requests

def digest(value):
    # Exact campaign hashing contract, without importing the processing stack.
    # Equality with bootstrap_execution.digest is regression-tested.
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()

MAINTENANCE_MINUTES=35
CONTROLLER_MINUTES=5
NOTIFICATION_MINUTES=2
PARENT_COMPLETION_WAIT_SECONDS=120
WORKFLOW='historical-content.yml'
# Closed integrity schema: new checks/versions require an explicit update.
INTEGRITY_CHECKS=frozenset({
    'legacy_unchanged','no_deletion','stable_timestamps',
    'unrelated_foundation_unchanged','version_provenance','pass_b_not_repeated',
    'result_audit_preserved','prior_outcomes_preserved',
    'result_source_provenance','heavy_history_checked',
})

def validate_integrity_windows(windows):
    if type(windows) is not list or not windows:
        raise ValueError('Missing confirmed integrity audit windows')
    for window in windows:
        if type(window) is not dict:
            raise ValueError('Invalid integrity audit window')
        # Other window fields are producer telemetry, not integrity assertions.
        if window.get('audit_completed') is not True or window.get('lease_released') is not True:
            raise ValueError('Missing confirmed integrity audit/release')
        reserve=window.get('safety_reserve_seconds')
        if type(reserve) not in (int,float) or not math.isfinite(reserve) or reserve<90:
            raise ValueError('Invalid integrity audit safety reserve')
        integrity=window.get('integrity')
        if type(integrity) is not dict or set(integrity)!=INTEGRITY_CHECKS|{'fingerprint_contract'}:
            raise ValueError('Missing or unknown integrity contract fields')
        version=integrity['fingerprint_contract']
        if type(version) is not int or version!=1:
            raise ValueError('Unsupported fingerprint contract version')
        if any(integrity[key] is not True for key in INTEGRITY_CHECKS):
            raise ValueError('Integrity checks must be exactly boolean true')

def instant(x):return datetime.fromisoformat(x.replace('Z','+00:00'))


def completion_record():
    # Closed, reviewed ledger for this one stage; not a new root or reusable recovery.
    return json.loads(Path('config/pass-c-completion-stage.json').read_text())


def completion_proof(gh,policy):
    record=completion_record();validate_transition(policy)
    comparison=gh.get('/compare/'+record['processing_commit']+'...'+policy['head_sha'])
    allowed={'scripts/pass-c-continuation.py','config/pass-c-completion-stage.json',
             'tests/test_pass_c_completion_stage.py',
             # Explicit 2026-10-12 restore repair authorization. The exact new
             # SHA still requires the pinned policy; processing remains excluded.
             'scripts/verify-daily-backup.mjs','scripts/bounded-restore.mjs',
             'scripts/stream-backup.mjs','scripts/package-backup.py',
             'package.json','package-lock.json','tests/backup.test.cjs',
             'tests/backup-stream-capacity.mjs'}
    if (comparison.get('status')!='ahead'
        or comparison.get('merge_base_commit',{}).get('sha')!=record['processing_commit']
        or not comparison.get('files')
        or any(f.get('filename') not in allowed or f.get('status') not in ('modified','added') for f in comparison['files'])):
        raise ValueError('Completion authorization changes processing or unapproved files')
    for key,workflow in [('history',WORKFLOW),('controller_history','pass-c-continuation.yml')]:
        runs={str(r['id']):r for r in gh.pages('/actions/workflows/'+workflow+'/runs','workflow_runs')}
        total=0
        for row in record[key]:
            r=runs.get(row['run_id'],{})
            if (r.get('status')!='completed' or r.get('conclusion')!=row['conclusion']
                or r.get('head_sha')!=row['head_sha'] or r.get('head_branch')!='main'
                or r.get('run_attempt')!=1 or r.get('path')!='.github/workflows/'+workflow
                or r.get('repository',{}).get('full_name')!=gh.repo):
                raise ValueError('Archived execution identity/replay mismatch')
            jobs=gh.pages('/actions/runs/'+row['run_id']+'/jobs','jobs')
            if not jobs or any(j.get('status')!='completed' for j in jobs):raise ValueError('Incomplete archived cost')
            minutes=sum(math.ceil((instant(j['completed_at'])-instant(j['started_at'])).total_seconds()/60)
                        for j in jobs if j.get('conclusion')!='skipped')
            if key=='history' and minutes!=row['minutes']:raise ValueError('Historical consumption changed')
            total+=minutes
        if total>(sum(r['minutes'] for r in record['history']) if key=='history' else record['prior_controller_minutes']):
            raise ValueError('Archived cost exceeds preserved allowance')
    return dict(verified=True,prior_attempts=record['prior_attempts'],prior_minutes=record['prior_minutes'],
                execution_history=record['history'],previous_policy_sha256=record['previous_policy_sha256'])


def previous_policy(policy, transition):
    previous=transition['previous_transition']
    p={**policy,'head_sha':previous['new_head_sha'],'commit_transition':previous}
    if previous['version']==4:
        p.update(enabled=False,max_runs=15,max_actions_minutes=358)
    if previous['version']==5:
        p.update(enabled=False,max_runs=16,max_actions_minutes=369)
    return p


def validate_transition(policy):
    transition=policy.get('commit_transition')
    if transition is None:return None
    if transition.get('version')==7:
        record=completion_record()
        if (set(transition)!={'version','record_sha256','previous_policy','new_head_sha','authorized_at','authorization'}
            or transition['record_sha256']!=digest(record)
            or digest(transition['previous_policy'])!=record['previous_policy_sha256']
            or transition['new_head_sha']!=policy.get('head_sha')
            or not re.fullmatch('[0-9a-f]{40}',str(policy.get('head_sha','')))
            or policy.get('head_sha')==record['processing_commit']
            or type(policy.get('enabled')) is not bool
            or any(policy.get(k)!=record[k] for k in ('root_run_id','campaign_id','approval_sha256','scope_sha256'))
            or policy.get('max_runs')!=record['prior_attempts']+record['additional_runs']
            or policy.get('max_actions_minutes')!=record['prior_minutes']+record['additional_minutes']
            or type(transition['authorization']) is not str or not transition['authorization'].strip()
            or instant(transition['authorized_at']).tzinfo is None):
            raise ValueError('Invalid finite completion-stage authorization')
        validate_transition(transition['previous_policy'])
        return transition
    required={'version','root_run_id','historical_root_sha','new_head_sha',
              'approval_sha256','scope_sha256','authorized_at','authorization',
              'prior_controller_run_id','prior_controller_minutes_upper_bound'}
    version=transition.get('version') if type(transition) is dict else None
    if version in (2,3,4,5,6):required|={'historical_runs','previous_transition','resume_parent_id','notification_minutes'}
    if version in (3,4,5,6):required.add('recovery')
    if version in (4,5,6):required.add('single_validation')
    if type(transition) is not dict or set(transition)!=required:
        raise ValueError('Invalid explicit commit transition record')
    if (type(transition['version']) is not int or transition['version'] not in (1,2,3,4,5,6)
        or transition['root_run_id']!=policy['root_run_id']
        or transition['new_head_sha']!=policy['head_sha']
        or transition['approval_sha256']!=policy['approval_sha256']
        or transition['scope_sha256']!=policy['scope_sha256']
        or any(type(transition[k]) is not str or not re.fullmatch('[0-9a-f]{40}',transition[k])
               for k in ('historical_root_sha','new_head_sha'))
        or transition['historical_root_sha']==transition['new_head_sha']
        or not isinstance(transition['authorization'],str) or not transition['authorization'].strip()
        or not isinstance(transition['prior_controller_run_id'],str) or not transition['prior_controller_run_id'].isdigit()
        or type(transition['prior_controller_minutes_upper_bound']) is not int
        or transition['prior_controller_minutes_upper_bound']!=CONTROLLER_MINUTES):
        raise ValueError('Unapproved commit transition or lost prior consumption')
    if instant(transition['authorized_at']).tzinfo is None:
        raise ValueError('Commit transition requires UTC authorization timestamp')
    if version in (2,3,4,5,6):
        previous=transition['previous_transition']
        if type(previous) is not dict or previous.get('version')!=version-1:
            raise ValueError('Missing original commit approval history')
        prior=previous_policy(policy,transition)
        validate_transition(prior)
        if any(previous[k]!=transition[k] for k in ('root_run_id','historical_root_sha','approval_sha256','scope_sha256',
                                                   'prior_controller_run_id','prior_controller_minutes_upper_bound')):
            raise ValueError('Rewritten prior authorization')
        history=transition['historical_runs']
        if type(history) is not list or not 1<=len(history)<=20:
            raise ValueError('Missing exact historical run prefix')
        seen=set();parent=''
        for index,row in enumerate(history):
            if (type(row) is not dict or set(row)!={'run_id','head_sha','parent'}
                or type(row['run_id']) is not str or not row['run_id'].isdigit() or row['run_id'] in seen
                or row['parent']!=parent
                or row['head_sha']!=expected_commit(prior,row['run_id'])):
                raise ValueError('Invalid historical commit/lineage prefix')
            seen.add(row['run_id']);parent=row['run_id']
        if (history[0]['run_id']!=policy['root_run_id'] or parent!=transition['resume_parent_id']
            or type(transition['notification_minutes']) is not int or transition['notification_minutes']!=NOTIFICATION_MINUTES
            or instant(transition['authorized_at'])<instant(previous['authorized_at'])):
            raise ValueError('Invalid recovery boundary or notification budget')
        if version in (4,5,6):
            v=transition['single_validation']
            keys={'id','parent','stop_run_id','stop_report_sha256','processing_commit','prior_attempts','prior_minutes'}
            if version==6:keys.add('not_before')
            if (type(v) is not dict or set(v)!=keys or transition['recovery']!=previous['recovery']
                or type(v['id']) is not str or not re.fullmatch('[a-z0-9-]{8,80}',v['id'])
                or v['parent']!=parent or type(v['stop_run_id']) is not str or not v['stop_run_id'].isdigit()
                or type(v['stop_report_sha256']) is not str or not re.fullmatch('[a-f0-9]{64}',v['stop_report_sha256'])
                or type(v['processing_commit']) is not str or not re.fullmatch('[a-f0-9]{40}',v['processing_commit'])
                or type(v['prior_attempts']) is not int or v['prior_attempts']!=({4:14,5:15,6:16}[version])
                or type(v['prior_minutes']) is not int or v['prior_minutes']!=({4:316,5:327,6:344}[version])
                or len(history)+1!=v['prior_attempts']
                or policy.get('enabled') is not False or policy.get('max_runs')!=({4:15,5:16,6:17}[version])
                or policy.get('max_actions_minutes')!=({4:358,5:369,6:386}[version])):
                raise ValueError('Invalid single validation authorization')
            if version==5 and (history[:-1]!=previous['historical_runs']
                or history[-1]['parent']!=previous['single_validation']['parent']
                or v['stop_run_id']!=parent or v['id']==previous['single_validation']['id']
                or v['processing_commit']!='0b50b999cecb0ee4c52f9f56d52b50b368ba69d9'):
                raise ValueError('Read validation must preserve the consumed prior exception')
            if version==6 and (history[:-1]!=previous['historical_runs']
                or history[-1]['parent']!=previous['single_validation']['parent']
                or v['stop_run_id']!=parent or v['id'] in {previous['single_validation']['id'],previous['previous_transition']['single_validation']['id']}
                or v['processing_commit']!='c5bdf9446b2dea0328d45dcf20471a29bc02303a'
                or v['not_before']!='2026-10-10T20:15:00Z'):
                raise ValueError('Aggregate validation must preserve consumed history and timing')
        if version==3:
            r=transition['recovery']
            keys={'id','parent','failed_run_id','failed_sha','controller_run_id','maintenance_minutes','controller_minutes'}
            if (type(r) is not dict or set(r)!=keys or history!=previous['historical_runs']
                or type(r['id']) is not str or not re.fullmatch('[a-z0-9-]{8,80}',r['id'])
                or r['parent']!=parent or r['failed_sha']!=previous['new_head_sha']
                or any(type(r[k]) is not str or not r[k].isdigit() for k in ('failed_run_id','controller_run_id'))
                or r['failed_run_id'] in seen or r['controller_run_id']==r['failed_run_id']
                or type(r['maintenance_minutes']) is not int or not 1<=r['maintenance_minutes']<=MAINTENANCE_MINUTES
                or type(r['controller_minutes']) is not int or r['controller_minutes']!=CONTROLLER_MINUTES):
                raise ValueError('Invalid one-time failed-attempt recovery authorization')
    return transition


def expected_commit(policy,identity):
    t=validate_transition(policy)
    if t and t['version']==7:
        return next((r['head_sha'] for r in completion_record()['history'] if r['run_id']==str(identity)),policy['head_sha'])
    if t and t['version'] in (2,3,4,5,6):
        return next((r['head_sha'] for r in t['historical_runs'] if r['run_id']==str(identity)),policy['head_sha'])
    return t['historical_root_sha'] if t and str(identity)==str(policy['root_run_id']) else policy['head_sha']


def decide(policy,campaign,chain,backup,now):
    """chain newest first, fetched from GitHub, never trusted dispatch inputs."""
    transition=validate_transition(policy)
    validation=(transition or {}).get('single_validation')
    stage=completion_record() if transition and transition['version']==7 else None
    if not policy.get('enabled') and not validation:return 'disabled'
    if (not policy.get('root_run_id') or not policy.get('head_sha') or not policy.get('backup_run_id')
            or type(policy.get('max_runs')) is not int or not 1<=policy['max_runs']<=(53 if stage else 20)
            or type(policy.get('max_actions_minutes')) is not int or not 0<policy['max_actions_minutes']<=(1152 if stage else 386 if transition and transition['version']==6 else 369 if transition and transition['version']==5 else 358 if validation else 350)):
        raise ValueError('Continuation requires explicit finite authorization')
    if digest(campaign)!=policy['approval_sha256']:raise ValueError('Campaign approval changed')
    if policy.get('campaign_id')!='bootstrap-approved-20260928':raise ValueError('Wrong campaign identity')
    if policy.get('scope_sha256')!=digest({k:campaign.get(k) for k in ('documents','excluded_blockers')}):
        raise ValueError('Campaign scope changed')
    transition=validate_transition(policy)
    recovery=(transition or {}).get('recovery')
    notification=NOTIFICATION_MINUTES if transition and transition['version'] in (2,3,4,5,6,7) else 0
    next_minutes=MAINTENANCE_MINUTES+notification
    if now+timedelta(minutes=next_minutes+CONTROLLER_MINUTES)>=instant(campaign['expires_at']):return 'campaign_expiry'
    if (backup['conclusion']!='success' or backup['head_branch']!='main' or backup['name']!='Application backup'
            or not 0<=(now-instant(backup['created_at'])).total_seconds()<=86400-60*next_minutes):return 'backup_expiry_or_failure'
    boundary=stage['baseline_run_id'] if stage else str(policy['root_run_id'])
    if not chain or str(chain[-1]['run']['id'])!=boundary:raise ValueError('Wrong campaign root/baseline')
    if transition and instant(transition['authorized_at'])>now:raise ValueError('Future transition approval')
    seen=set();cost=stage['prior_minutes']+CONTROLLER_MINUTES if stage else transition['prior_controller_minutes_upper_bound'] if transition else 0
    if recovery:cost+=recovery['maintenance_minutes']+recovery['controller_minutes']
    for index,entry in enumerate(chain):
        run,report=entry['run'],entry['report']
        identity=str(run['id'])
        if identity in seen:raise ValueError('Run lineage cycle')
        seen.add(identity)
        baseline=bool(stage and identity==boundary)
        expected_sha=(next(r['head_sha'] for r in stage['history'] if r['run_id']==identity)
                      if baseline else policy['head_sha']) if stage else expected_commit(policy,identity)
        if (run['status']!='completed' or run['conclusion']!='success' or run['head_branch']!='main'
                or run['head_sha']!=expected_sha or run.get('run_attempt')!=1
                or run['path']!='.github/workflows/'+WORKFLOW):raise ValueError('Unapproved or repeated writer run')
        if identity==str(policy['root_run_id']) and entry['parent']!='':raise ValueError('Root has unexpected parent')
        if index+1<len(chain) and str(entry['parent'])!=str(chain[index+1]['run']['id']):raise ValueError('Broken run lineage')
        if recovery:
            if identity==recovery['failed_run_id']:raise ValueError('Failed attempt cannot become processing checkpoint')
            recovery_transition=transition
            while recovery_transition['version']>3:
                recovery_transition=recovery_transition['previous_transition']
            recovery_history=recovery_transition['historical_runs']
            is_replacement=entry['parent']==recovery['parent'] and identity not in {r['run_id'] for r in recovery_history}
            expected_marker=recovery['id'] if is_replacement else ''
            cursor=transition
            while cursor['version']>=5:
                if identity==cursor['single_validation']['parent']:
                    expected_marker=cursor['previous_transition']['single_validation']['id']
                cursor=cursor['previous_transition']
            if entry.get('recovery_id','')!=expected_marker:
                raise ValueError('Missing or misplaced one-time recovery marker')
        expected_approval=stage['baseline_campaign_sha256'] if baseline else policy['approval_sha256']
        if report.get('phase')!='C' or report.get('campaign_sha256')!=expected_approval:raise ValueError('Scope/phase mismatch')
        if baseline and (entry['parent'] or digest(report)!=stage['baseline_report_sha256']):
            raise ValueError('Targeted baseline changed; never a historical receipt checkpoint')
        if stage and not baseline and entry.get('recovery_id',''):
            raise ValueError('Consumed recovery cannot be replayed')
        if report.get('status') not in ('passed','passed_with_exceptions') or report.get('cleanup_error'):raise ValueError('Hard stop')
        validate_integrity_windows(report.get('windows'))
        if not entry.get('restore_passed'):raise ValueError('Missing artifact restore proof')
        if not entry.get('jobs') or any(j['status']!='completed' for j in entry['jobs']):raise ValueError('Incomplete Actions consumption')
        if not baseline:
            cost+=sum(math.ceil((instant(j['completed_at'])-instant(j['started_at'])).total_seconds()/60) for j in entry['jobs'])
            cost+=CONTROLLER_MINUTES  # Conservative upper bound, including this controller.
    if transition and transition['version'] in (2,3,4,5,6):
        actual=[{'run_id':str(e['run']['id']),'head_sha':e['run']['head_sha'],'parent':e['parent']} for e in reversed(chain)]
        history=transition['historical_runs']
        if actual[:len(history)]!=history:raise ValueError('Confirmed historical prefix missing or rewritten')
    latest=chain[0]['report'];completion=latest.get('result_completion',{})
    first_stage=bool(stage and len(chain)==1)
    if not first_stage and completion.get('complete') is True:return 'complete'
    if not isinstance(completion.get('runnable'),int):raise ValueError('Missing live fixpoint count')
    if not first_stage and (not completion['runnable'] or not latest['windows'][-1].get('eligible_work_remaining')):return 'no_runnable_work'
    recent=chain[:-1] if stage else chain
    unproductive=len(recent)>=2 and all(e['report'].get('performance',{}).get('jobs_completed',0)==0 for e in recent[:2])
    if validation:
        if (str(chain[0]['run']['id'])!=validation['parent'] or len(chain)+bool(recovery)!=validation['prior_attempts']
                or cost!=validation['prior_minutes'] or (transition['version']!=6 and not unproductive)):
            raise ValueError('Single validation stop/history/accounting changed')
        if transition['version']==6 and now<instant(validation['not_before']):return 'validation_not_before'
    elif unproductive:return 'two_unproductive_runs'
    attempts=stage['prior_attempts']+len(chain)-1 if stage else len(chain)+bool(recovery)
    if attempts>=policy['max_runs']:return 'run_budget'
    if cost+next_minutes+CONTROLLER_MINUTES>policy['max_actions_minutes']:return 'actions_budget'
    return 'continue'


class GitHub:
    def __init__(self):
        self.repo=os.environ['GITHUB_REPOSITORY'];self.base='https://api.github.com/repos/'+self.repo
        self.session=requests.Session();self.session.headers.update(Authorization='Bearer '+os.environ['GH_TOKEN'],Accept='application/vnd.github+json')
    def get(self,path):
        r=self.session.get(self.base+path,timeout=30);r.raise_for_status();return r.json()
    def pages(self,path,key):
        result=[]
        for page in range(1,1001):
            rows=self.get(path+('&' if '?' in path else '?')+f'per_page=100&page={page}')[key]
            result.extend(rows)
            if len(rows)<100:return result
        raise ValueError('GitHub pagination bound exceeded')
    def entry(self,identity):
        run=self.get('/actions/runs/'+identity)
        artifacts=self.pages('/actions/runs/'+identity+'/artifacts','artifacts')
        matches=[a for a in artifacts if a['name']=='bulk-pass-'+identity and not a['expired']]
        if len(matches)!=1:raise ValueError('Missing/ambiguous cloud report')
        r=self.session.get(matches[0]['archive_download_url'],timeout=30);r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            def read(name):
                paths=[p for p in z.namelist() if Path(p).name==name]
                if len(paths)!=1:raise ValueError('Missing/ambiguous artifact member: '+name)
                return json.loads(z.read(paths[0]))
            report=read('bulk-report.json');inputs=read('continuation-input.json');restore=read('bulk-preflight-timing.json')
        return dict(run=run,report=report,parent=inputs['parent'],recovery_id=inputs.get('recovery_id',''),restore_passed=restore.get('passed') is True,
                    jobs=self.pages('/actions/runs/'+identity+'/jobs','jobs'))
    def dispatch(self,inputs):
        # Never retry a POST: an ambiguous network response requires operator review.
        r=self.session.post(self.base+'/actions/workflows/'+WORKFLOW+'/dispatches',json={'ref':'main','inputs':inputs},timeout=30)
        r.raise_for_status()

    def wake_controller(self,parent):
        # Notification only. This method cannot dispatch a maintenance workflow.
        r=self.session.post(self.base+'/actions/workflows/pass-c-continuation.yml/dispatches',
                            json={'ref':'main','inputs':{'parent':parent}},timeout=30)
        r.raise_for_status() # Ambiguous POST is never retried.


def wait_completed(gh,identity,policy):
    deadline=time.monotonic()+PARENT_COMPLETION_WAIT_SECONDS
    while True:
        r=gh.get('/actions/runs/'+identity)
        if (r.get('head_sha')!=expected_commit(policy,identity) or r.get('head_branch')!='main'
            or r.get('path')!='.github/workflows/'+WORKFLOW or r.get('run_attempt')!=1):
            raise ValueError('Wrong pending parent identity/code/replay')
        if r['status']=='completed':return # Full success, artifacts and audits validated by decide.
        if r['status'] not in ('queued','in_progress','waiting','pending') or time.monotonic()>=deadline:
            raise ValueError('Parent completion not confirmed within bounded handoff wait')
        time.sleep(min(5,max(0,deadline-time.monotonic())))


def recovery_proof(gh,policy):
    """One explicitly identified failed attempt, never a successful checkpoint."""
    r=(policy.get('commit_transition') or {}).get('recovery')
    if not r:return None
    run=gh.get('/actions/runs/'+r['failed_run_id'])
    if (str(run.get('id'))!=r['failed_run_id'] or run.get('head_sha')!=r['failed_sha']
        or run.get('path')!='.github/workflows/'+WORKFLOW or run.get('head_branch')!='main'
        or run.get('event')!='workflow_dispatch' or run.get('run_attempt')!=1
        or run.get('status')!='completed' or run.get('conclusion')!='failure'
        or run.get('display_title')!='PASS C continuation after '+r['parent']
        or run.get('repository',{}).get('full_name')!=gh.repo):
        raise ValueError('Failed attempt identity or terminal failure not proven')
    jobs=gh.pages('/actions/runs/'+r['failed_run_id']+'/jobs','jobs')
    maintenance=[j for j in jobs if j.get('name')=='maintenance']
    if len(maintenance)!=1:raise ValueError('Ambiguous failed maintenance job')
    steps=maintenance[0].get('steps',[])
    for name,conclusion in [('Explicit bounded pass','skipped'),('Verify prior confirmed retry receipts','failure')]:
        matches=[s for s in steps if s.get('name')==name]
        if len(matches)!=1 or matches[0].get('conclusion')!=conclusion:
            raise ValueError('Failure before processing not proven')
    if any(j.get('status')!='completed' for j in jobs):raise ValueError('Failed attempt still active')
    minutes=sum(math.ceil((instant(j['completed_at'])-instant(j['started_at'])).total_seconds()/60) for j in jobs)
    controller=gh.get('/actions/runs/'+r['controller_run_id'])
    if (controller.get('status')!='completed' or controller.get('conclusion')!='success'
        or controller.get('head_sha')!=r['failed_sha'] or controller.get('run_attempt')!=1
        or controller.get('head_branch')!='main' or controller.get('event')!='workflow_dispatch'
        or controller.get('path')!='.github/workflows/pass-c-continuation.yml'
        or controller.get('display_title')!='PASS C continuation after '+r['parent']):
        raise ValueError('Failed-attempt controller history not proven')
    cj=gh.pages('/actions/runs/'+r['controller_run_id']+'/jobs','jobs')
    if not cj or any(j.get('status')!='completed' for j in cj):raise ValueError('Incomplete controller accounting')
    cm=sum(math.ceil((instant(j['completed_at'])-instant(j['started_at'])).total_seconds()/60) for j in cj)
    if minutes>r['maintenance_minutes'] or cm>r['controller_minutes']:raise ValueError('Failed-attempt budget understated')
    return {**r,'verified':True,'actual_rounded_maintenance_minutes':minutes,'actual_rounded_controller_minutes':cm}


def continuation_title(parent,recovery_id=''):
    return ('PASS C recovery '+recovery_id+' after ' if recovery_id else 'PASS C continuation after ')+parent


def validation_proof(gh,policy):
    """Exact prior STOP artifact and authorization-only code change, not a reset."""
    t=validate_transition(policy);v=t['single_validation']
    if t['version'] in (5,6):
        prior=previous_policy(policy,t)
        validation_proof(gh,prior)  # Preserve the original STOP/authorization proof.
        entry=gh.entry(v['stop_run_id']);run=entry['run']
        old=t['previous_transition']['single_validation']
        if (str(run.get('id'))!=v['parent'] or run.get('status')!='completed' or run.get('conclusion')!='success'
            or run.get('head_branch')!='main' or run.get('head_sha')!=prior['head_sha']
            or run.get('path')!='.github/workflows/'+WORKFLOW or run.get('event')!='workflow_dispatch'
            or run.get('run_attempt')!=1 or run.get('repository',{}).get('full_name')!=gh.repo
            or run.get('display_title')!=continuation_title(old['parent'],old['id'])
            or entry['parent']!=old['parent'] or entry.get('recovery_id')!=old['id']
            or entry.get('restore_passed') is not True):
            raise ValueError('Prior consumed validation origin mismatch')
        report=entry['report'];validate_integrity_windows(report.get('windows'))
        # Canonical JSON digest binds the actual downloaded report, not a reconstructed receipt.
        if (digest(report)!=v['stop_report_sha256'] or report.get('phase')!='C'
            or report.get('campaign_sha256')!=policy['approval_sha256']
            or report.get('status')!='passed_with_exceptions' or report.get('cleanup_error')
            or (t['version']==5 and (report.get('stop_reason')!='admission_reserve_no_job_fits'
                or report.get('performance',{}).get('jobs_completed')!=0 or report.get('jobs')!=[]))
            or (t['version']==6 and report.get('performance',{}).get('jobs_completed')!=2)):
            raise ValueError('Prior admission STOP receipt mismatch')
        verify_validation_code(gh,policy,v)
        return {'stop_run_id':v['stop_run_id'],'stop_report_sha256':v['stop_report_sha256'],'verified':True}
    run=gh.get('/actions/runs/'+v['stop_run_id'])
    if (run.get('status')!='completed' or run.get('conclusion')!='success'
        or run.get('head_branch')!='main' or run.get('head_sha')!=t['previous_transition']['new_head_sha']
        or run.get('path')!='.github/workflows/pass-c-continuation.yml'
        or run.get('event')!='workflow_dispatch' or run.get('run_attempt')!=1
        or run.get('repository',{}).get('full_name')!=gh.repo
        or run.get('display_title')!=continuation_title(v['parent'])):
        raise ValueError('Single validation STOP origin mismatch')
    artifacts=gh.pages('/actions/runs/'+v['stop_run_id']+'/artifacts','artifacts')
    matches=[a for a in artifacts if a['name']=='pass-c-campaign-'+v['parent'] and not a['expired']]
    if len(matches)!=1:raise ValueError('Missing exact STOP artifact')
    response=gh.session.get(matches[0]['archive_download_url'],timeout=30);response.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        paths=[p for p in z.namelist() if Path(p).name=='pass-c-campaign-report.json']
        if len(paths)!=1:raise ValueError('Ambiguous STOP report')
        raw=z.read(paths[0])
    if hashlib.sha256(raw).hexdigest()!=v['stop_report_sha256']:raise ValueError('STOP receipt changed')
    report=json.loads(raw)
    if (report.get('decision')!='two_unproductive_runs' or report.get('root_run_id')!=policy['root_run_id']
        or report.get('approval_sha256')!=policy['approval_sha256'] or report.get('scope_sha256')!=policy['scope_sha256']
        or report.get('maintenance_attempts')!=14 or report.get('total_actions_minutes_upper_bound')!=316
        or [str(i) for i in report.get('run_ids',[])]!=[r['run_id'] for r in t['historical_runs']]):
        raise ValueError('STOP history or budget mismatch')
    verify_validation_code(gh,policy,v)
    return {'stop_run_id':v['stop_run_id'],'stop_report_sha256':v['stop_report_sha256'],'verified':True}


def verify_validation_code(gh,policy,v):
    comparison=gh.get('/compare/'+v['processing_commit']+'...'+policy['head_sha'])
    allowed={'scripts/pass-c-continuation.py','tests/test_pass_c_single_validation.py'}
    files=comparison.get('files',[])
    if (comparison.get('status')!='ahead' or comparison.get('merge_base_commit',{}).get('sha')!=v['processing_commit']
        or not files or any(f.get('filename') not in allowed or f.get('status')!='modified' and f.get('status')!='added' for f in files)):
        raise ValueError('Validation commit changes processing or unapproved files')


def notify(a,policy,campaign,gh,context):
    t=validate_transition(policy)
    if not t or t['version'] not in (2,3,7):raise ValueError('Explicit handoff authorization required')
    if (a.parent!=os.environ.get('GITHUB_RUN_ID') or os.environ.get('GITHUB_SHA')!=policy['head_sha']
        or os.environ.get('PASS_PHASE')!='C' or os.environ.get('PASS_APPROVAL')!=policy['approval_sha256']
        or digest(campaign)!=policy['approval_sha256']):raise ValueError('Wrong notifier run/scope/code')
    entry=gh.entry(a.parent);run=entry['run'];report=entry['report']
    if (run['head_sha']!=policy['head_sha'] or run['head_branch']!='main' or run['run_attempt']!=1
        or run['path']!='.github/workflows/'+WORKFLOW or not entry['parent']
        or report.get('phase')!='C' or report.get('campaign_sha256')!=policy['approval_sha256']
        or report.get('status') not in ('passed','passed_with_exceptions') or report.get('cleanup_error')
        or entry.get('restore_passed') is not True):raise ValueError('Unconfirmed maintenance notification')
    validate_integrity_windows(report.get('windows'))
    jobs=[j for j in entry['jobs'] if j.get('name')=='maintenance']
    if len(jobs)!=1 or jobs[0].get('status')!='completed' or jobs[0].get('conclusion')!='success':
        raise ValueError('Maintenance job has not succeeded')
    if gh.get('/commits/main')['sha']!=policy['head_sha']:raise ValueError('Main code changed after authorization')
    matches=[r for r in gh.pages('/actions/workflows/pass-c-continuation.yml/runs?event=workflow_dispatch','workflow_runs')
             if r['display_title']=='PASS C continuation after '+a.parent]
    if len(matches)>1:raise ValueError('Duplicate controller notifications')
    if matches:return 'controller_already_notified'
    gh.wake_controller(a.parent)
    context['notification_parent']=a.parent
    return 'controller_notified'


def execute(a,policy,campaign,chain,context):
    transition=validate_transition(policy)
    stage=completion_record() if transition and transition['version']==7 else None
    validation=(transition or {}).get('single_validation')
    if validation and a.mode=='notify':return 'single_validation_no_continuation'
    if not policy['enabled'] and not validation:
        if a.mode=='validate-child':raise ValueError('Continuation not activated')
        return 'disabled'
    if os.environ.get('GITHUB_RUN_ATTEMPT')!='1':raise ValueError('Continuation reruns require explicit review')
    transition=validate_transition(policy)
    explicit=transition and transition['version'] in (2,3,4,5,6,7)
    recovery=(transition or {}).get('recovery')
    marker=os.environ.get('RECOVERY_ID','')
    if validation and (a.parent!=validation['parent'] or marker!=validation['id']):
        raise ValueError('Single validation parent/marker mismatch; no successor authorized')
    if marker and not validation and (not recovery or marker!=recovery['id'] or a.parent!=recovery['parent'] or a.mode=='notify'):
        raise ValueError('Unapproved recovery invocation')
    if recovery and a.parent==recovery['parent'] and a.mode!='notify' and marker!=recovery['id']:
        raise ValueError('Explicit one-time recovery marker required')
    manual=os.environ.get('CONTROLLER_MANUAL_RESUME')=='true'
    if manual and (a.mode!='follow' or not transition or a.parent!=policy['root_run_id']
                   or os.environ.get('GITHUB_SHA')!=policy['head_sha']):
        raise ValueError('Unapproved manual recovery parent/code')
    gh=GitHub();identity=a.parent
    if validation:context['single_validation']=validation_proof(gh,policy)
    if a.mode=='notify':return notify(a,policy,campaign,gh,context)
    if stage:context['completion_stage']=completion_proof(gh,policy)
    if recovery:context['failed_attempt']=recovery_proof(gh,policy)
    if explicit and a.mode=='follow':
        if os.environ.get('GITHUB_SHA')!=policy['head_sha']:raise ValueError('Wrong controller commit')
        matches=[r for r in gh.pages('/actions/workflows/pass-c-continuation.yml/runs?event=workflow_dispatch','workflow_runs')
                 if r['display_title']==continuation_title(a.parent,marker)]
        if len(matches)!=1 or str(matches[0]['id'])!=os.environ.get('GITHUB_RUN_ID'):
            raise ValueError('Duplicate/ambiguous controller invocation')
        wait_completed(gh,a.parent,policy)
    for _ in range(policy['max_runs']+1):
        if not identity.isdigit() or identity in {str(e['run']['id']) for e in chain}:raise ValueError('Invalid lineage')
        entry=gh.entry(identity);chain.append(entry)
        if identity==(stage['baseline_run_id'] if stage else str(policy['root_run_id'])):break
        identity=str(entry['parent'])
    else:raise ValueError('Lineage exceeds authorized bound')
    backup=gh.get('/actions/runs/'+str(policy['backup_run_id']))
    context['backup']={k:backup.get(k) for k in ('id','created_at','conclusion')}
    decision=decide(policy,campaign,chain,backup,datetime.now(timezone.utc))
    if gh.get('/commits/main')['sha']!=policy['head_sha']:raise ValueError('Main code changed after authorization')
    if manual:
        recoveries=gh.pages('/actions/workflows/pass-c-continuation.yml/runs?event=workflow_dispatch','workflow_runs')
        same=[r for r in recoveries if r['display_title']=='PASS C recovery after '+a.parent]
        if len(same)!=1 or str(same[0]['id'])!=os.environ.get('GITHUB_RUN_ID'):
            raise ValueError('Duplicate/ambiguous recovery invocation')
    title=continuation_title(a.parent,marker)
    runs=gh.pages('/actions/workflows/'+WORKFLOW+'/runs?event=workflow_dispatch','workflow_runs')
    children=[r for r in runs if r['display_title']==title]
    if stage:
        known={r['run_id'] for r in stage['history']}|{str(e['run']['id']) for e in chain}|{str(r['id']) for r in children}
        if any(str(r['id']) not in known and int(r['id'])>=int(stage['root_run_id']) for r in runs):
            raise ValueError('Unaccounted maintenance attempt or competing writer')
    if recovery:
        siblings=[r for r in runs if r['display_title'] in (continuation_title(recovery['parent']),continuation_title(recovery['parent'],recovery['id']))]
        old=[r for r in siblings if str(r['id'])==recovery['failed_run_id']]
        replacements=[r for r in siblings if str(r['id'])!=recovery['failed_run_id']]
        if len(old)!=1 or len(replacements)>1 or any(r['display_title']!=continuation_title(recovery['parent'],recovery['id']) for r in replacements):
            raise ValueError('Conflicting or duplicate recovery successor')
    if len(children)>1:raise ValueError('Duplicate maintenance successors')
    receipt='' if stage and a.parent==stage['baseline_run_id'] else a.parent
    if a.mode=='validate-child':
        if (os.environ.get('GITHUB_RUN_ATTEMPT')!='1' or os.environ.get('GITHUB_SHA')!=policy['head_sha']
                or os.environ.get('PASS_PHASE')!='C' or os.environ.get('PASS_APPROVAL')!=policy['approval_sha256']
                or os.environ.get('PASS_BACKUP')!=str(policy['backup_run_id']) or os.environ.get('PASS_RECEIPT')!=receipt):
            raise ValueError('Unapproved child inputs/replay/code')
        if decision!='continue' or len(children)!=1 or str(children[0]['id'])!=os.environ['GITHUB_RUN_ID']:
            raise ValueError('Child admission denied: '+decision)
    elif decision=='continue' and not children:
        dispatch=dict(phase='C',approval_sha256=policy['approval_sha256'],backup_run=str(policy['backup_run_id']),
                         receipt_run=receipt,continuation_parent=a.parent)
        if marker:dispatch['recovery_id']=marker
        gh.dispatch(dispatch)
    elif children:decision='successor_already_exists'
    return decision


def campaign_report(policy,chain,decision,context):
    """Report only confirmed audited progress; never infer VERIFIED from jobs."""
    stage=completion_record() if (policy.get('commit_transition') or {}).get('version')==7 else None
    ordered=list(reversed(chain[:-1] if stage else chain));valid=[]
    for entry in ordered:
        for window in entry['report'].get('windows',[]):
            try:validate_integrity_windows([window])
            except ValueError:continue
            valid.append(window)
    first=valid[0].get('result_before',{}) if valid else {}
    last=valid[-1].get('result_after',{}) if valid else {}
    before=first.get('stored_states',{});after=last.get('stored_states',{})
    # Aggregate states cannot prove gross per-PN transitions: report the exact
    # net change, not a fabricated count of newly completed result checks.
    terminal=lambda states:sum(n for phase in states.values() for state,n in phase.items()
                               if state!='PENDING PROCESSING')
    # Window jobs are identifiers in some producer versions; use run jobs with
    # audited window numbers in those versions.
    jobs=set()
    for entry in ordered:
        audited=set()
        for w in entry['report'].get('windows',[]):
            try:validate_integrity_windows([w]);audited.add(w.get('number'))
            except ValueError:pass
        jobs.update(j['id'] for j in entry['report'].get('jobs',[]) if j.get('window') in audited
                    and j.get('telemetry',{}).get('jobs_completed')==1)
    minutes=sum(math.ceil((instant(j['completed_at'])-instant(j['started_at'])).total_seconds()/60)
                for e in ordered for j in e.get('jobs',[]) if j.get('status')=='completed')
    io_bytes=sum(read.get('bytes',0) for w in valid for key in ('preflight_reads','audit_reads')
                 for read in w.get(key,[]))
    complete=decision=='complete'
    extra=(policy.get('commit_transition') or {}).get('prior_controller_minutes_upper_bound',0)
    recovery=(policy.get('commit_transition') or {}).get('recovery')
    failed_cost=(recovery['maintenance_minutes']+recovery['controller_minutes']) if recovery else 0
    result=dict(decision=decision,status='PASS C COMPLETE' if complete else 'PASS C NOT COMPLETE',
        stop_reason=None if decision=='continue' else decision,detail=context.get('error'),
        root_run_id=policy.get('root_run_id'),head_sha=policy.get('head_sha'),
        commit_transition=policy.get('commit_transition'),
        campaign_id=policy.get('campaign_id'),approval_sha256=policy.get('approval_sha256'),
        scope_sha256=policy.get('scope_sha256'),runs=len(chain),run_ids=[e['run']['id'] for e in ordered],
        completed_audited_unique_jobs=len(jobs),result_states_before=before,result_states_after=after,
        net_terminal_result_checks=(terminal(after)-terminal(before)) if before and after else None,
        gross_completed_result_checks=None,gross_check_count_note='Aggregate states do not prove individual transitions.',
        runnable_before=first.get('runnable'),remaining_runnable=last.get('runnable'),
        fixpoint_created_jobs=sum(w.get('telemetry',{}).get('jobs_created_by_fixpoint',0) for w in valid),
        maintenance_billed_minutes=minutes,controller_minutes_upper_bound=len(chain)*CONTROLLER_MINUTES,
        prior_failed_controller_minutes_upper_bound=extra,
        maintenance_attempts=len(chain)+bool(recovery),failed_attempt=context.get('failed_attempt'),
        failed_attempt_minutes_upper_bound=failed_cost,
        total_actions_minutes_upper_bound=minutes+len(chain)*CONTROLLER_MINUTES+extra+failed_cost,
        psp_requests=sum(e['report'].get('psp_requests',0) for e in ordered),
        measured_snapshot_response_bytes=io_bytes,supabase_billed_egress=None,
        egress_note='Measured unpacked snapshot/audit bytes only; not complete or billed Supabase egress.',
        backup=context.get('backup'),restore_verified=bool(chain) and all(e.get('restore_passed') is True for e in chain),
        integrity_provenance='PASS' if valid and decision in ('continue','complete','run_budget','actions_budget','two_unproductive_runs','no_runnable_work','successor_already_exists','campaign_expiry','backup_expiry_or_failure') else 'NOT CONFIRMED / STOP',
        phase_exceptions=last.get('phase_exceptions',[]),source_exceptions=last.get('exceptions',[]),
        document_reviews=last.get('document_reviews',[]),inventories=last.get('dispositions',{}),
        case_contracts=last.get('case_contracts',[]),updated_at=datetime.now(timezone.utc).isoformat())
    if stage:
        net={state:sum(p.get(state,0) for p in after.values())-sum(p.get(state,0) for p in before.values())
             for state in ('VERIFIED RESULT','REVIEW REQUIRED','BLOCKED','PENDING PROCESSING','NOT YET DECIDED','NO_CHECK')}
        from collections import Counter
        dependencies=Counter(j['job_type'] for e in ordered for j in e['report'].get('jobs',[])
            if j['id'] in jobs)
        result.update(archived_execution_history=stage['history'],prior_attempts=stage['prior_attempts'],
            prior_actions_minutes=stage['prior_minutes'],stage_runs=len(ordered),
            runs=stage['prior_attempts']+len(ordered),stage_run_ids=[e['run']['id'] for e in ordered],
            run_ids=[r['run_id'] for r in stage['history']]+[str(e['run']['id']) for e in ordered],
            completed_audited_unique_jobs_scope='completion_stage_only',
            maintenance_attempts=stage['prior_attempts']+len(ordered),
            total_actions_minutes_upper_bound=stage['prior_minutes']+minutes+(len(ordered)+1)*CONTROLLER_MINUTES,
            stage_actions_minutes_upper_bound=minutes+(len(ordered)+1)*CONTROLLER_MINUTES,
            baseline_run_id=stage['baseline_run_id'],baseline_is_targeted_not_historical_checkpoint=True,
            result_state_net_changes=net if before and after else None,
            completed_dependencies_by_type=dict(dependencies),
            phase_checks_before=first.get('phases'),phase_checks_after=last.get('phases'),
            outcome_note='Net result-state changes only; closed REVIEW/BLOCKED counts cannot be inferred from aggregate deltas. See phase exceptions and audited receipts. No automatic budget extension.')
    return result


def main():
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['follow','validate-child','notify'])
    p.add_argument('--parent',required=True);p.add_argument('--policy',type=Path,default=Path('config/pass-c-continuation.json'))
    a=p.parse_args();policy=json.loads(os.environ.get('PASS_C_CONTINUATION_POLICY') or a.policy.read_text())
    campaign=json.loads(Path('config/bootstrap-approved-20260928.json').read_text())
    chain=[];context={};decision='hard_stop'
    try:
        decision=execute(a,policy,campaign,chain,context)
        print(json.dumps(dict(parent=a.parent,decision=decision,runs=len(chain))))
    except Exception as exc:
        context['error']=type(exc).__name__+': '+str(exc)
        raise
    finally:
        if a.mode=='follow':
            report=campaign_report(policy,chain,decision,context)
            path=Path('.sync-state/pass-c-campaign-report.json');path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(report,indent=2),encoding='utf-8')
            if os.environ.get('GITHUB_STEP_SUMMARY'):
                with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f:
                    f.write('## PASS C campaign\n\n'+report['status']+'\n\n'+
                        '\n'.join(f'- {k}: {report[k]}' for k in ('decision','runs','completed_audited_unique_jobs','remaining_runnable','net_terminal_result_checks','total_actions_minutes_upper_bound','psp_requests'))+
                        '\n\nFull cumulative evidence and explicit exceptions: attached campaign report.\n')


if __name__=='__main__':main()
