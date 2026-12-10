from copy import deepcopy
from datetime import datetime,timezone
import importlib.util
from pathlib import Path
import pytest
import json
spec=importlib.util.spec_from_file_location('continuation',Path('scripts/pass-c-continuation.py'))
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def inputs():
    c={'expires_at':'2026-10-10T12:00:00Z','documents':[]}
    p=dict(enabled=True,root_run_id='1',head_sha='approved',approval_sha256=module.digest(c),
           backup_run_id='9',max_runs=10,max_actions_minutes=100,
           campaign_id='bootstrap-approved-20260928',
           scope_sha256=module.digest({k:c.get(k) for k in ('documents','excluded_blockers')}))
    report=dict(phase='C',campaign_sha256=p['approval_sha256'],status='passed',
        windows=[dict(audit_completed=True,lease_released=True,safety_reserve_seconds=91,
                      integrity={**dict.fromkeys(module.INTEGRITY_CHECKS,True),'fingerprint_contract':1},eligible_work_remaining=True)],
        result_completion={'complete':False,'runnable':10},performance={'jobs_completed':3})
    chain=[dict(run=dict(id=1,status='completed',conclusion='success',head_branch='main',
                        head_sha='approved',run_attempt=1,path='.github/workflows/historical-content.yml'),
                report=report,parent='',restore_passed=True,jobs=[dict(status='completed',
                started_at='2026-10-10T00:00:00Z',completed_at='2026-10-10T00:20:00Z')])]
    backup=dict(conclusion='success',head_branch='main',name='Application backup',created_at='2026-10-09T23:00:00Z')
    return p,c,chain,backup,datetime(2026,10,10,1,tzinfo=timezone.utc)


def test_finite_continuation_and_conservative_actions_budget():
    p,c,chain,b,n=inputs()
    assert module.decide(p,c,chain,b,n)=='continue'
    p['max_actions_minutes']=64
    assert module.decide(p,c,chain,b,n)=='actions_budget' # 20 + controller 5 + next maximum 40.
    p['enabled']=False
    assert module.decide(p,c,chain,b,n)=='disabled'


@pytest.mark.parametrize('mutate',[
    lambda e:e['run'].update(run_attempt=2),
    lambda e:e['run'].update(head_sha='other'),
    lambda e:e['report'].update(campaign_sha256='other'),
    lambda e:e['report'].update(status='failed'),
    lambda e:e['report']['windows'][0].update(lease_released=False),
    lambda e:e['report']['windows'][0].update(integrity={}),
    lambda e:e.update(restore_passed=False),
])
def test_fail_closed(mutate):
    p,c,chain,b,n=inputs();mutate(chain[0])
    with pytest.raises(ValueError):module.decide(p,c,chain,b,n)


def test_no_empty_loop_complete_and_expiration():
    p,c,chain,b,n=inputs();child=deepcopy(chain[0]);child['run']['id']=2;child['parent']='1'
    chain.insert(0,child)
    for e in chain:e['report']['performance']['jobs_completed']=0
    assert module.decide(p,c,chain,b,n)=='two_unproductive_runs'
    child['report']['result_completion']['complete']=True
    assert module.decide(p,c,chain,b,n)=='complete'
    c['expires_at']='2026-10-10T01:20:00Z';p['approval_sha256']=module.digest(c)
    assert module.decide(p,c,chain,b,n)=='campaign_expiry'


def test_dispatch_permission_only_explicit_controller_job_and_policy_required():
    workflow=Path('.github/workflows/pass-c-continuation.yml').read_text()
    assert "vars.PSP_PASS_C_CONTINUATION_POLICY != ''" in workflow
    assert '  actions: read' in workflow and '\n  actions: write' not in workflow
    assert '\n      actions: write' in workflow
    maintenance=Path('.github/workflows/historical-content.yml').read_text()
    processing,notification=maintenance.split('  notify-continuation:')
    assert 'actions: write' not in processing
    assert notification.count('actions: write')==1 and 'notify --parent' in notification
    assert 'timeout-minutes: 5' in workflow
    assert "timeout-minutes: ${{ inputs.targeted_manifest == 'config/pn-result-producer-execution-resealed-20261103.json' && 60 || 35 }}" in maintenance
    assert not __import__('json').loads(Path('config/pass-c-continuation.json').read_text())['enabled']


def production_windows():
    return json.loads(Path('tests/fixtures/pass_c_integrity_38034337838.json').read_text())['windows']


def test_real_production_report_four_windows_accepted():
    windows=production_windows()
    assert len(windows)==4
    module.validate_integrity_windows(windows)
    p,c,chain,b,n=inputs()
    for window in windows:window['eligible_work_remaining']=True
    chain[0]['report']['windows']=windows
    assert module.decide(p,c,chain,b,n)=='continue'


@pytest.mark.parametrize('key',sorted(module.INTEGRITY_CHECKS))
@pytest.mark.parametrize('value',[False,1,'true',None,[],{}])
def test_every_check_requires_exact_boolean_true(key,value):
    windows=production_windows();windows[-1]['integrity'][key]=value
    with pytest.raises(ValueError):module.validate_integrity_windows(windows)


@pytest.mark.parametrize('key',sorted(module.INTEGRITY_CHECKS|{'fingerprint_contract'}))
def test_every_contract_field_required(key):
    windows=production_windows();del windows[0]['integrity'][key]
    with pytest.raises(ValueError):module.validate_integrity_windows(windows)


@pytest.mark.parametrize('version',[True,False,1.0,'1',None,0,2])
def test_version_is_explicit_supported_integer(version):
    windows=production_windows();windows[0]['integrity']['fingerprint_contract']=version
    with pytest.raises(ValueError):module.validate_integrity_windows(windows)


def test_unknown_integrity_field_rejected_even_if_true():
    windows=production_windows();windows[0]['integrity']['new_required_check']=True
    with pytest.raises(ValueError):module.validate_integrity_windows(windows)


@pytest.mark.parametrize('field',['audit_completed','lease_released','integrity','safety_reserve_seconds'])
def test_missing_audit_fields_rejected(field):
    windows=production_windows();del windows[0][field]
    with pytest.raises(ValueError):module.validate_integrity_windows(windows)


@pytest.mark.parametrize('field,value',[
    ('audit_completed',1),('audit_completed','true'),('audit_completed',False),
    ('lease_released',1),('lease_released',False),('integrity',[]),('integrity',None),
    ('safety_reserve_seconds',True),('safety_reserve_seconds','100'),
    ('safety_reserve_seconds',89.9),('safety_reserve_seconds',float('nan')),
    ('safety_reserve_seconds',float('inf')),
])
def test_invalid_audit_rejected(field,value):
    windows=production_windows();windows[0][field]=value
    with pytest.raises(ValueError):module.validate_integrity_windows(windows)


@pytest.mark.parametrize('windows',[None,[],{},'true',[None]])
def test_missing_or_invalid_windows_rejected(windows):
    p,c,chain,b,n=inputs();chain[0]['report']['windows']=windows
    with pytest.raises(ValueError):module.decide(p,c,chain,b,n)


def test_window_telemetry_is_not_an_integrity_assertion():
    windows=production_windows();windows[0]['duration_seconds']=123.4
    module.validate_integrity_windows(windows)


@pytest.mark.parametrize('change',[{'campaign_id':'other'},{'scope_sha256':'other'},
    {'max_runs':21},{'max_actions_minutes':351}])
def test_authorized_identity_scope_and_absolute_limits(change):
    p,c,chain,b,n=inputs();p.update(change)
    with pytest.raises(ValueError):module.decide(p,c,chain,b,n)


def test_expiry_extension_preserves_exact_campaign_and_history():
    c=json.loads(Path('config/bootstrap-approved-20260928.json').read_text())
    prior=deepcopy(c);proof=prior['approval_history'].pop()
    assert proof['kind']=='explicit_campaign_expiry_extension'
    prior['expires_at']=proof['previous_expires_at']
    assert module.digest(prior)==proof['previous_campaign_sha256']
    assert c['expires_at']==proof['new_expires_at']=='2026-10-17T12:00:00Z'
    assert proof['scope_sha256']==module.digest({k:c[k] for k in ('documents','excluded_blockers')})
    assert len(c['documents'])==675 and len({d['case_id'] for d in c['documents']})==200


def test_cumulative_report_counts_confirmed_work_not_deferrals_or_jobs_as_results():
    p,c,chain,b,n=inputs();e=chain[0];w=e['report']['windows'][0];w['number']=1
    w['result_before']={'stored_states':{'committee':{'PENDING PROCESSING':2,'VERIFIED RESULT':1}},'runnable':10}
    w['result_after']={'stored_states':{'committee':{'PENDING PROCESSING':2,'VERIFIED RESULT':1}},'runnable':8}
    w['telemetry']={'jobs_created_by_fixpoint':1}
    w['preflight_reads']=[{'table':'psp_amendments','bytes':100,'calls':1}]
    w['audit_reads']=[{'table':'psp_amendments','bytes':200,'calls':1}]
    e['report']['jobs']=[{'id':'done','window':1,'telemetry':{'jobs_completed':1}},
        {'id':'retry','window':1,'telemetry':{'jobs_completed':0}},
        {'id':'unaudited','window':2,'telemetry':{'jobs_completed':1}}]
    e['report']['psp_requests']=3
    r=module.campaign_report(p,chain,'run_budget',{'backup':b})
    assert r['completed_audited_unique_jobs']==1
    assert r['net_terminal_result_checks']==0 and r['gross_completed_result_checks'] is None
    assert r['remaining_runnable']==8 and r['fixpoint_created_jobs']==1
    assert r['measured_snapshot_response_bytes']==300 and r['supabase_billed_egress'] is None
    assert r['maintenance_billed_minutes']==20 and r['total_actions_minutes_upper_bound']==25
    assert r['psp_requests']==3 and r['status']=='PASS C NOT COMPLETE'
    assert r['stop_reason']=='run_budget'


def test_hard_stop_report_never_claims_integrity_or_completion():
    p,c,chain,b,n=inputs()
    r=module.campaign_report(p,chain,'hard_stop',{'error':'scope mismatch'})
    assert r['status']=='PASS C NOT COMPLETE'
    assert r['integrity_provenance']=='NOT CONFIRMED / STOP'
    assert r['detail']=='scope mismatch'


@pytest.mark.parametrize('children,expected',[(0,'continue'),(1,'successor_already_exists')])
def test_controller_dispatches_at_most_one_successor(monkeypatch,children,expected):
    from types import SimpleNamespace
    p,c,chain,b,n=inputs();p['max_actions_minutes']=350
    # Use a fixed authorized clock; no live dispatch or external services.
    class Clock(datetime):
        @staticmethod
        def now(tz):return n
    sent=[]
    class FakeGitHub:
        def entry(self,identity):assert identity=='1';return chain[0]
        def get(self,path):return {'sha':'approved'} if path=='/commits/main' else b
        def pages(self,path,key):return [{'display_title':'PASS C continuation after 1'}]*children
        def dispatch(self,inputs):sent.append(inputs)
    monkeypatch.setattr(module,'GitHub',FakeGitHub);monkeypatch.setattr(module,'datetime',Clock)
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT','1')
    assert module.execute(SimpleNamespace(parent='1',mode='follow'),p,c,[],{})==expected
    assert len(sent)==(1 if children==0 else 0)
    if sent:assert sent[0]['phase']=='C' and sent[0]['receipt_run']=='1'


def test_uncertain_dispatch_has_no_retry(monkeypatch):
    import requests
    gh=object.__new__(module.GitHub);gh.base='https://example.invalid'
    calls=[]
    class Session:
        def post(self,*args,**kwargs):calls.append(args);raise requests.Timeout('uncertain dispatch')
    gh.session=Session()
    with pytest.raises(requests.Timeout):gh.dispatch({'phase':'C'})
    assert len(calls)==1


def test_campaign_digest_identical_without_processing_imports():
    from bootstrap_execution import digest as production_digest
    campaign=json.loads(Path('config/bootstrap-approved-20260928.json').read_text())
    for value in (campaign,{'text':'Žluťoučký kůň','null':None,'nested':[1,True,{'b':2,'a':1}]},{}):
        assert module.digest(value)==production_digest(value)


def test_controller_starts_without_bs4_or_processing_stack():
    # Reproduces run 38038907126's environment even in the full pytest env.
    import subprocess,sys
    code='''
import sys,importlib.abc,runpy
class NoProcessing(importlib.abc.MetaPathFinder):
    def find_spec(self,fullname,path=None,target=None):
        if fullname.split('.')[0] in ('bs4','bootstrap_execution','foundation_worker'):
            raise ModuleNotFoundError("No module named '"+fullname+"'")
sys.meta_path.insert(0,NoProcessing())
sys.argv=['scripts/pass-c-continuation.py','--help']
runpy.run_path(sys.argv[0],run_name='__main__')
'''
    result=subprocess.run([sys.executable,'-c',code],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert 'validate-child' in result.stdout


def migrated_inputs():
    p,c,chain,b,n=inputs();p['head_sha']='b'*40;chain[0]['run']['head_sha']='a'*40
    p['commit_transition']=dict(version=1,root_run_id='1',historical_root_sha='a'*40,
        new_head_sha='b'*40,approval_sha256=p['approval_sha256'],scope_sha256=p['scope_sha256'],
        authorized_at='2026-10-10T00:00:00Z',authorization='Explicit authorization; same campaign/root/budget',
        prior_controller_run_id='99',prior_controller_minutes_upper_bound=5)
    return p,c,chain,b,n


def test_mixed_commit_lineage_keeps_root_and_consumption():
    p,c,chain,b,n=migrated_inputs()
    assert module.decide(p,c,chain,b,n)=='continue'
    p['max_actions_minutes']=69
    assert module.decide(p,c,chain,b,n)=='actions_budget' # 20 + 5 + prior 5 + next 40.
    p['max_actions_minutes']=350
    child=deepcopy(chain[0]);child['run'].update(id=2,head_sha=p['head_sha']);child['parent']='1'
    chain.insert(0,child)
    assert module.decide(p,c,chain,b,n)=='continue'
    report=module.campaign_report(p,chain,'continue',{})
    assert report['runs']==2 and report['total_actions_minutes_upper_bound']==55


@pytest.mark.parametrize('mutation',[
    lambda p,c: c[-1]['run'].update(head_sha='b'*40),
    lambda p,c: c[0]['run'].update(head_sha='a'*40),
    lambda p,c: c[0]['run'].update(head_sha='c'*40),
    lambda p,c: c[0]['run'].update(run_attempt=2),
    lambda p,c: c[0].update(parent='wrong'),
    lambda p,c: c[-1].update(parent='2'),
    lambda p,c: p['commit_transition'].update(root_run_id='other'),
    lambda p,c: p['commit_transition'].update(approval_sha256='other'),
    lambda p,c: p['commit_transition'].update(scope_sha256='other'),
    lambda p,c: p['commit_transition'].update(new_head_sha='c'*40),
    lambda p,c: p['commit_transition'].update(prior_controller_minutes_upper_bound=0),
    lambda p,c: p['commit_transition'].update(authorization=''),
])
def test_migration_rejects_rewritten_history_wrong_sha_replay_and_lineage(mutation):
    p,c,chain,b,n=migrated_inputs();child=deepcopy(chain[0]);child['run'].update(id=2,head_sha=p['head_sha']);child['parent']='1';chain.insert(0,child)
    mutation(p,chain)
    with pytest.raises(ValueError):module.decide(p,c,chain,b,n)


@pytest.mark.parametrize('children,recoveries,attempt,expected',[
    (0,1,'1','continue'),(1,1,'1','successor_already_exists'),(2,1,'1','STOP'),
    (0,2,'1','STOP'),(0,1,'2','STOP'),
])
def test_one_time_recovery_is_not_rerun_or_duplicate_dispatch(monkeypatch,children,recoveries,attempt,expected):
    from types import SimpleNamespace
    p,c,chain,b,n=migrated_inputs();sent=[]
    class Clock(datetime):
        @staticmethod
        def now(tz):return n
    class FakeGitHub:
        def entry(self,identity):assert identity=='1';return chain[0]
        def get(self,path):return {'sha':p['head_sha']} if path=='/commits/main' else b
        def pages(self,path,key):
            if 'pass-c-continuation.yml' in path:return [{'id':7,'display_title':'PASS C recovery after 1'}]*recoveries
            return [{'display_title':'PASS C continuation after 1'}]*children
        def dispatch(self,inputs):sent.append(inputs)
    monkeypatch.setattr(module,'GitHub',FakeGitHub);monkeypatch.setattr(module,'datetime',Clock)
    for k,v in {'GITHUB_RUN_ATTEMPT':attempt,'GITHUB_SHA':p['head_sha'],'GITHUB_RUN_ID':'7','CONTROLLER_MANUAL_RESUME':'true'}.items():monkeypatch.setenv(k,v)
    call=lambda:module.execute(SimpleNamespace(parent='1',mode='follow'),p,c,[],{})
    if expected=='STOP':
        with pytest.raises(ValueError):call()
    else:assert call()==expected
    assert len(sent)==(1 if expected=='continue' else 0)


def handoff_inputs():
    p,c,chain,b,n=migrated_inputs();p['max_actions_minutes']=350
    second=deepcopy(chain[0]);second['run'].update(id=2,head_sha='b'*40);second['parent']='1';chain.insert(0,second)
    previous=deepcopy(p['commit_transition']);p['head_sha']='c'*40
    p['commit_transition']={**previous,'version':2,'new_head_sha':p['head_sha'],
        'authorized_at':'2026-10-10T00:30:00Z','previous_transition':previous,
        'historical_runs':[{'run_id':str(e['run']['id']),'head_sha':e['run']['head_sha'],'parent':e['parent']} for e in reversed(chain)],
        'resume_parent_id':'2','notification_minutes':2}
    return p,c,chain,b,n


def test_handoff_keeps_both_historical_commits_and_notification_budget():
    p,c,chain,b,n=handoff_inputs()
    assert module.decide(p,c,chain,b,n)=='continue'
    assert module.expected_commit(p,'1')=='a'*40
    assert module.expected_commit(p,'2')=='b'*40
    assert module.expected_commit(p,'3')=='c'*40
    assert module.campaign_report(p,chain,'continue',{})['total_actions_minutes_upper_bound']==55
    p['max_actions_minutes']=96 # 55 consumed conservative + 35 maintenance + 2 notification + 5 controller
    assert module.decide(p,c,chain,b,n)=='actions_budget'


def test_actual_failed_third_attempt_cannot_be_promoted_to_successful_lineage():
    origins=json.loads(Path('tests/fixtures/pass-c-run-origins.json').read_text())
    p,c,chain,b,n=handoff_inputs()
    # Preserve the exact production workflow identity/failure while testing the
    # existing closed lineage guard. A failed attempt needs separate accounting,
    # never a fabricated successful report or a replay of its predecessor.
    failed=deepcopy(chain[0]);failed['run']=origins['38049495957']
    failed['parent']='2';p['head_sha']=failed['run']['head_sha']
    p['commit_transition']['new_head_sha']=p['head_sha']
    with pytest.raises(ValueError,match='Unapproved or repeated writer run'):
        module.decide(p,c,[failed,*chain],b,n)


@pytest.mark.parametrize('mutate',[
    lambda p,ch:p['commit_transition']['historical_runs'][1].update(head_sha='c'*40),
    lambda p,ch:p['commit_transition']['historical_runs'][1].update(parent='other'),
    lambda p,ch:p['commit_transition'].update(resume_parent_id='1'),
    lambda p,ch:p['commit_transition'].update(notification_minutes=0),
    lambda p,ch:p['commit_transition']['previous_transition'].update(authorization=''),
    lambda p,ch:ch.pop(0),
    lambda p,ch:ch[0]['run'].update(head_sha='c'*40),
])
def test_handoff_rejects_rewritten_history_or_lost_consumption(mutate):
    p,c,chain,b,n=handoff_inputs();mutate(p,chain)
    with pytest.raises(ValueError):module.decide(p,c,chain,b,n)


def test_explicit_handoff_is_single_dispatcher_without_workflow_run():
    controller=Path('.github/workflows/pass-c-continuation.yml').read_text()
    maintenance=Path('.github/workflows/historical-content.yml').read_text()
    assert 'workflow_run:' not in controller and 'workflow_dispatch:' in controller
    assert 'group: pass-c-continuation\n' in controller
    assert 'needs: maintenance' in maintenance and "needs.maintenance.result == 'success'" in maintenance
    notification=maintenance.split('  notify-continuation:')[1]
    assert 'notify --parent' in notification and 'follow --parent' not in notification
    assert 'timeout-minutes: 2' in notification and 'secrets.' not in notification
    assert "timeout-minutes: ${{ inputs.targeted_manifest == 'config/pn-result-producer-execution-resealed-20261103.json' && 60 || 35 }}" in maintenance


def handoff_fake(monkeypatch):
    from types import SimpleNamespace
    p,c,chain,b,n=handoff_inputs();sent=[];woken=[]
    new=deepcopy(chain[0]);new['run'].update(id=3,head_sha=p['head_sha']);new['parent']='2'
    new['jobs'][0].update(name='maintenance',conclusion='success')
    entries={str(e['run']['id']):e for e in [new,*chain]}
    controllers=[{'id':91,'display_title':'PASS C continuation after 3'}]
    children=[{'id':3,'display_title':'PASS C continuation after 2'}]
    class Clock(datetime):
        @staticmethod
        def now(tz):return n
    class FakeGitHub:
        def entry(self,identity):return entries[identity]
        def get(self,path):
            if path=='/commits/main':return {'sha':p['head_sha']}
            identity=path.rsplit('/',1)[-1]
            return b if identity=='9' else entries[identity]['run']
        def pages(self,path,key):return controllers if 'pass-c-continuation.yml' in path else children
        def dispatch(self,inputs):
            sent.append(inputs);children.append({'id':4,'display_title':'PASS C continuation after '+inputs['continuation_parent']})
        def wake_controller(self,parent):
            woken.append(parent);controllers.append({'id':91,'display_title':'PASS C continuation after '+parent})
    monkeypatch.setattr(module,'GitHub',FakeGitHub);monkeypatch.setattr(module,'datetime',Clock)
    for k,v in {'GITHUB_RUN_ATTEMPT':'1','GITHUB_SHA':p['head_sha'],'GITHUB_RUN_ID':'91',
                'PASS_PHASE':'C','PASS_APPROVAL':p['approval_sha256'],'CONTROLLER_MANUAL_RESUME':'false'}.items():monkeypatch.setenv(k,v)
    def call(mode='follow'):
        return module.execute(SimpleNamespace(mode=mode,parent='3'),p,c,[],{})
    return SimpleNamespace(p=p,c=c,entries=entries,controllers=controllers,children=children,sent=sent,woken=woken,call=call)


def test_bot_maintenance_continues_without_any_workflow_run_event(monkeypatch):
    # Reproduce absent workflow_run delivery: only explicit dispatches are delivered.
    f=handoff_fake(monkeypatch);f.controllers.clear();monkeypatch.setenv('GITHUB_RUN_ID','3')
    f.entries['3']['run']['status']='in_progress'
    assert f.call('notify')=='controller_notified'
    assert f.woken==['3'] and not f.sent # notifier cannot dispatch processing
    assert f.call('notify')=='controller_already_notified' # duplicate notification no POST
    f.entries['3']['run']['status']='completed';monkeypatch.setenv('GITHUB_RUN_ID','91')
    assert f.call()=='continue' and len(f.sent)==1
    assert f.sent[0]['continuation_parent']=='3' and f.sent[0]['receipt_run']=='3'
    assert f.call()=='successor_already_exists' and len(f.sent)==1 # late reevaluation no duplicate writer


@pytest.mark.parametrize('fault',['failed_parent','failed_report','missing_restore','integrity','duplicate_controller','duplicate_child','replay','wrong_sha'])
def test_explicit_handoff_stop_scenarios(monkeypatch,fault):
    f=handoff_fake(monkeypatch)
    if fault=='failed_parent':f.entries['3']['run']['conclusion']='failure'
    if fault=='failed_report':f.entries['3']['report']['status']='failed'
    if fault=='missing_restore':f.entries['3']['restore_passed']=False
    if fault=='integrity':f.entries['3']['report']['windows'][0]['integrity']['no_deletion']=False
    if fault=='duplicate_controller':f.controllers.append({'id':92,'display_title':'PASS C continuation after 3'})
    if fault=='duplicate_child':f.children.extend([{'id':4,'display_title':'PASS C continuation after 3'},{'id':5,'display_title':'PASS C continuation after 3'}])
    if fault=='replay':monkeypatch.setenv('GITHUB_RUN_ATTEMPT','2')
    if fault=='wrong_sha':f.entries['3']['run']['head_sha']='d'*40
    with pytest.raises(ValueError):f.call()
    assert not f.sent


@pytest.mark.parametrize('fault',['failed_job','running_job','wrong_report','empty_audit','wrong_scope','wrong_self','replay','unapproved_v1'])
def test_notifier_fail_closed(monkeypatch,fault):
    f=handoff_fake(monkeypatch);f.controllers.clear();monkeypatch.setenv('GITHUB_RUN_ID','3')
    if fault=='failed_job':f.entries['3']['jobs'][0]['conclusion']='failure'
    if fault=='running_job':f.entries['3']['jobs'][0]['status']='in_progress'
    if fault=='wrong_report':f.entries['3']['report']['campaign_sha256']='other'
    if fault=='empty_audit':f.entries['3']['report']['windows']=[]
    if fault=='wrong_scope':monkeypatch.setenv('PASS_APPROVAL','other')
    if fault=='wrong_self':monkeypatch.setenv('GITHUB_RUN_ID','4')
    if fault=='replay':monkeypatch.setenv('GITHUB_RUN_ATTEMPT','2')
    if fault=='unapproved_v1':
        f.p['commit_transition']=f.p['commit_transition']['previous_transition'];f.p['head_sha']='b'*40
    with pytest.raises(ValueError):f.call('notify')
    assert not f.woken and not f.sent


@pytest.mark.parametrize('complete',[True,False])
def test_bounded_wait_for_whole_workflow_including_notification(monkeypatch,complete):
    p,c,ch,b,n=handoff_inputs();ticks=[0];calls=[]
    monkeypatch.setattr(module.time,'monotonic',lambda:ticks[0])
    monkeypatch.setattr(module.time,'sleep',lambda seconds:ticks.__setitem__(0,ticks[0]+seconds))
    class GitHub:
        def get(self,path):
            calls.append(path)
            return {**ch[0]['run'],'status':'completed' if complete and ticks[0]>=15 else 'in_progress'}
    if complete:module.wait_completed(GitHub(),'2',p)
    else:
        with pytest.raises(ValueError,match='bounded handoff'):module.wait_completed(GitHub(),'2',p)
    assert ticks[0]==(15 if complete else 120)


def test_uncertain_notification_dispatch_never_retries():
    import requests
    gh=object.__new__(module.GitHub);gh.base='https://example.invalid';calls=[]
    class Session:
        def post(self,*args,**kwargs):calls.append((args,kwargs));raise requests.Timeout('uncertain')
    gh.session=Session()
    with pytest.raises(requests.Timeout):gh.wake_controller('3')
    assert len(calls)==1 and '/pass-c-continuation.yml/dispatches' in calls[0][0][0]


def test_notification_job_minutes_are_counted_not_hidden(monkeypatch):
    f=handoff_fake(monkeypatch)
    f.entries['3']['jobs'].append(dict(name='notify-continuation',status='completed',
        started_at='2026-10-10T00:20:00Z',completed_at='2026-10-10T00:21:01Z'))
    chain=[f.entries[k] for k in ('3','2','1')]
    report=module.campaign_report(f.p,chain,'continue',{})
    assert report['maintenance_billed_minutes']==62
    assert report['total_actions_minutes_upper_bound']==82
