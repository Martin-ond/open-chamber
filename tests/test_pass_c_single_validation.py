from copy import deepcopy
from types import SimpleNamespace
import hashlib
import io
import json
import zipfile
import pytest
from test_pass_c_recovery import recovery_inputs
from test_pass_c_continuation import module


def fixture():
    p,c,ch,b,n=recovery_inputs()
    previous=deepcopy(p['commit_transition'])
    ordered=list(reversed(ch))
    for identity in range(4,15):
        row=deepcopy(ordered[-1]);row['run'].update(id=identity,head_sha=p['head_sha'])
        row['parent']=str(ordered[-1]['run']['id'])
        row['recovery_id']=previous['recovery']['id'] if identity==4 else ''
        ordered.append(row)
    for i,row in enumerate(ordered):
        row['jobs'][0].update(started_at='2026-10-10T00:00:00Z',completed_at=f'2026-10-10T00:{23 if i==12 else 18}:00Z')
    for row in ordered[-2:]:row['report']['performance']['jobs_completed']=0
    p.update(enabled=False,head_sha='e'*40,max_runs=15,max_actions_minutes=358)
    history=[dict(run_id=str(e['run']['id']),head_sha=e['run']['head_sha'],parent=e['parent']) for e in ordered]
    report=dict(decision='two_unproductive_runs',root_run_id=p['root_run_id'],approval_sha256=p['approval_sha256'],
        scope_sha256=p['scope_sha256'],maintenance_attempts=14,total_actions_minutes_upper_bound=316,
        run_ids=[r['run_id'] for r in history])
    raw=json.dumps(report).encode()
    v=dict(id='heavy-validation-once',parent='14',stop_run_id='100',stop_report_sha256=hashlib.sha256(raw).hexdigest(),
           processing_commit='f'*40,prior_attempts=14,prior_minutes=316)
    p['commit_transition']={**previous,'version':4,'previous_transition':previous,'new_head_sha':p['head_sha'],
        'historical_runs':history,'resume_parent_id':'14','authorized_at':'2026-10-10T00:50:00Z','single_validation':v}
    return p,c,list(reversed(ordered)),b,n,raw


def test_exact_stop_exception_and_accounting_preserved():
    p,c,ch,b,n,_=fixture()
    before=deepcopy(ch)
    assert module.decide(p,c,ch,b,n)=='continue'
    assert ch==before and not p['enabled']
    assert module.campaign_report(p,ch,'continue',{})['total_actions_minutes_upper_bound']==316


@pytest.mark.parametrize('fault',['budget','attempts','enabled','history','cost','semantic_pin','scope','stop_parent','not_stopped','audit'])
def test_exception_fail_closed(fault):
    p,c,ch,b,n,_=fixture()
    if fault=='budget':p['max_actions_minutes']=359
    if fault=='attempts':p['max_runs']=16
    if fault=='enabled':p['enabled']=True
    if fault=='history':ch.pop()
    if fault=='cost':ch[0]['jobs'][0]['completed_at']='2026-10-10T00:24:00Z'
    if fault=='semantic_pin':ch[0]['run']['head_sha']='a'*40
    if fault=='scope':p['scope_sha256']='bad'
    if fault=='stop_parent':p['commit_transition']['single_validation']['parent']='13'
    if fault=='not_stopped':ch[0]['report']['performance']['jobs_completed']=1
    if fault=='audit':ch[0]['report']['windows'][0]['integrity']['no_deletion']=False
    with pytest.raises(ValueError):module.decide(p,c,ch,b,n)


def test_expired_backup_and_campaign_still_stop():
    p,c,ch,b,n,_=fixture();b['created_at']='2026-10-08T00:00:00Z'
    assert module.decide(p,c,ch,b,n)=='backup_expiry_or_failure'


def test_stop_artifact_and_processing_code_verified():
    p,c,ch,b,n,raw=fixture();buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:z.writestr('pass-c-campaign-report.json',raw)
    run=dict(status='completed',conclusion='success',head_branch='main',head_sha='d'*40,
        path='.github/workflows/pass-c-continuation.yml',event='workflow_dispatch',run_attempt=1,
        repository={'full_name':'example-org/open-chamber'},display_title=module.continuation_title('14'))
    comparison=dict(status='ahead',merge_base_commit={'sha':'f'*40},files=[dict(filename='scripts/pass-c-continuation.py',status='modified')])
    gh=SimpleNamespace(repo='example-org/open-chamber',get=lambda path:comparison if '/compare/' in path else run,
        pages=lambda *args:[dict(name='pass-c-campaign-14',expired=False,archive_download_url='exact')],
        session=SimpleNamespace(get=lambda *args,**kw:SimpleNamespace(content=buf.getvalue(),raise_for_status=lambda:None)))
    assert module.validation_proof(gh,p)['verified'] is True
    comparison['files'].append(dict(filename='scraper/result_work.py',status='modified'))
    with pytest.raises(ValueError):module.validation_proof(gh,p)
    comparison['files'].pop();p['commit_transition']['single_validation']['stop_report_sha256']='0'*64
    with pytest.raises(ValueError):module.validation_proof(gh,p)


def test_one_dispatch_replay_and_no_automatic_successor(monkeypatch):
    p,c,ch,b,n,_=fixture();sent=[];children=[]
    entries={str(e['run']['id']):e for e in ch}
    marker=p['commit_transition']['single_validation']['id']
    controllers=[dict(id=101,display_title=module.continuation_title('14',marker))]
    old=dict(id=30,display_title=module.continuation_title('2'))
    replacement=dict(id=4,display_title=module.continuation_title('2',p['commit_transition']['recovery']['id']))
    class GH:
        def get(self,path):
            if path=='/commits/main':return {'sha':p['head_sha']}
            return b if path.endswith('/9') else entries[path.rsplit('/',1)[-1]]['run']
        def entry(self,i):return entries[i]
        def pages(self,path,key):return controllers if 'pass-c-continuation.yml' in path else [old,replacement,*children]
        def dispatch(self,inputs):
            sent.append(inputs);children.append(dict(id=102,display_title=module.continuation_title('14',marker)))
    class Clock(module.datetime):
        @staticmethod
        def now(tz):return n
    monkeypatch.setattr(module,'GitHub',GH);monkeypatch.setattr(module,'datetime',Clock)
    monkeypatch.setattr(module,'validation_proof',lambda *args:{'verified':True})
    monkeypatch.setattr(module,'recovery_proof',lambda *args:{'verified':True})
    for k,v in dict(GITHUB_RUN_ATTEMPT='1',GITHUB_SHA=p['head_sha'],GITHUB_RUN_ID='101',RECOVERY_ID=marker,
                    PASS_PHASE='C',PASS_APPROVAL=p['approval_sha256'],PASS_BACKUP='9',PASS_RECEIPT='14').items():monkeypatch.setenv(k,v)
    call=lambda mode='follow',parent='14':module.execute(SimpleNamespace(mode=mode,parent=parent),p,c,[],{})
    assert call()=='continue' and len(sent)==1
    assert call()=='successor_already_exists' and len(sent)==1
    monkeypatch.setenv('GITHUB_RUN_ID','102')
    assert call('validate-child')=='continue'
    assert call('notify','102')=='single_validation_no_continuation'
    with pytest.raises(ValueError):call('follow','102')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT','2')
    with pytest.raises(ValueError):call('validate-child')
    assert len(sent)==1


def read_validation_fixture():
    p,c,ch,b,n,raw=fixture();previous=deepcopy(p['commit_transition'])
    consumed=deepcopy(ch[0]);consumed['run'].update(id=15,head_sha=p['head_sha'])
    consumed.update(parent='14',recovery_id=previous['single_validation']['id'])
    consumed['jobs'][0].update(started_at='2026-10-10T00:00:00Z',completed_at='2026-10-10T00:06:00Z')
    consumed['report'].update(status='passed_with_exceptions',stop_reason='admission_reserve_no_job_fits',jobs=[])
    ch.insert(0,consumed)
    p.update(head_sha='9'*40,max_runs=16,max_actions_minutes=369)
    v={**previous['single_validation'],'id':'read-validation-once','parent':'15','stop_run_id':'15',
       'stop_report_sha256':module.digest(consumed['report']),
       'processing_commit':'0b50b999cecb0ee4c52f9f56d52b50b368ba69d9','prior_attempts':15,'prior_minutes':327}
    p['commit_transition']={**previous,'version':5,'new_head_sha':p['head_sha'],'previous_transition':previous,
       'historical_runs':[dict(run_id=str(e['run']['id']),head_sha=e['run']['head_sha'],parent=e['parent']) for e in reversed(ch)],
       'resume_parent_id':'15','single_validation':v}
    return p,c,ch,b,n,raw


def test_read_validation_preserves_prior_attempt_and_budget():
    p,c,ch,b,n,_=read_validation_fixture();before=deepcopy(ch)
    assert module.decide(p,c,ch,b,n)=='continue'
    assert ch==before
    r=module.campaign_report(p,ch,'continue',{})
    assert r['maintenance_attempts']==15 and r['total_actions_minutes_upper_bound']==327
    assert module.expected_commit(p,'15')=='e'*40
    assert module.expected_commit(p,'16')=='9'*40


def aggregate_fixture():
    p,c,ch,b,n,raw=read_validation_fixture()
    c['expires_at']='2026-10-17T12:00:00Z';p['approval_sha256']=module.digest(c)
    cursor=p['commit_transition']
    while cursor:
        cursor['approval_sha256']=p['approval_sha256'];cursor=cursor.get('previous_transition')
    for entry in ch:entry['report']['campaign_sha256']=p['approval_sha256']
    previous=deepcopy(p['commit_transition'])
    consumed=deepcopy(ch[0]);consumed['run'].update(id=16,head_sha=p['head_sha'])
    consumed.update(parent='15',recovery_id=previous['single_validation']['id'])
    consumed['jobs'][0].update(started_at='2026-10-10T00:00:00Z',completed_at='2026-10-10T00:12:00Z')
    consumed['report']['performance']['jobs_completed']=2
    ch.insert(0,consumed)
    p.update(head_sha='8'*40,max_runs=17,max_actions_minutes=386)
    v={**previous['single_validation'],'id':'aggregate-validation-once','parent':'16','stop_run_id':'16',
       'stop_report_sha256':module.digest(consumed['report']),
       'processing_commit':'c5bdf9446b2dea0328d45dcf20471a29bc02303a','prior_attempts':16,'prior_minutes':344,
       'not_before':'2026-10-10T20:15:00Z'}
    p['commit_transition']={**previous,'version':6,'new_head_sha':p['head_sha'],'previous_transition':previous,
       'historical_runs':[dict(run_id=str(e['run']['id']),head_sha=e['run']['head_sha'],parent=e['parent']) for e in reversed(ch)],
       'resume_parent_id':'16','single_validation':v}
    b['created_at']='2026-10-10T20:00:00Z'
    return p,c,ch,b,module.instant('2026-10-10T20:15:00Z'),raw


def test_aggregate_validation_exact_history_timing_and_budget():
    p,c,ch,b,n,_=aggregate_fixture();before=deepcopy(ch)
    assert module.decide(p,c,ch,b,n)=='continue'
    assert ch==before
    r=module.campaign_report(p,ch,'continue',{})
    assert r['maintenance_attempts']==16 and r['total_actions_minutes_upper_bound']==344
    assert module.expected_commit(p,'15')=='e'*40 and module.expected_commit(p,'16')=='9'*40
    assert module.decide(p,c,ch,b,n-module.timedelta(seconds=1))=='validation_not_before'
    assert module.execute(SimpleNamespace(mode='notify',parent='17'),p,c,[],{})=='single_validation_no_continuation'


@pytest.mark.parametrize('fault',['minutes','attempts','not_before','old_id','old_id2','pin','enabled','history','cost','marker','replay','audit'])
def test_aggregate_validation_rejects_reuse_and_scope_changes(fault):
    p,c,ch,b,n,_=aggregate_fixture();v=p['commit_transition']['single_validation']
    if fault=='minutes':p['max_actions_minutes']=387
    if fault=='attempts':p['max_runs']=18
    if fault=='not_before':v['not_before']='2026-10-10T11:30:45Z'
    if fault=='old_id':v['id']='read-validation-once'
    if fault=='old_id2':v['id']='heavy-validation-once'
    if fault=='pin':v['processing_commit']='a'*40
    if fault=='enabled':p['enabled']=True
    if fault=='history':p['commit_transition']['historical_runs'].pop(0)
    if fault=='cost':ch[0]['jobs'][0]['completed_at']='2026-10-10T00:13:00Z'
    if fault=='marker':ch[1]['recovery_id']=''
    if fault=='replay':ch.insert(0,{**deepcopy(ch[0]),'parent':'16','run':{**ch[0]['run'],'id':17,'head_sha':p['head_sha']}})
    if fault=='audit':ch[0]['report']['windows'][0]['integrity']['no_deletion']=False
    with pytest.raises(ValueError):module.decide(p,c,ch,b,n)


def test_aggregate_exact_parent_artifact_and_processing_pin(monkeypatch):
    p,c,ch,b,n,_=aggregate_fixture();prior_calls=[]
    original=module.validation_proof
    def prior(gh,policy):
        assert policy['commit_transition']['version']==5
        prior_calls.append(policy['head_sha']);return {'verified':True}
    monkeypatch.setattr(module,'validation_proof',prior)
    ch[0]['run'].update(repository={'full_name':'example-org/open-chamber'},event='workflow_dispatch',
        display_title=module.continuation_title('15','read-validation-once'))
    files=[{'filename':'scripts/pass-c-continuation.py','status':'modified'}]
    gh=SimpleNamespace(repo='example-org/open-chamber',entry=lambda _:ch[0],
        get=lambda _:dict(status='ahead',merge_base_commit={'sha':p['commit_transition']['single_validation']['processing_commit']},files=files))
    assert original(gh,p)['verified'] and prior_calls==['9'*40]
    ch[0]['report']['performance']['jobs_completed']=0
    with pytest.raises(ValueError):original(gh,p)
    ch[0]['report']['performance']['jobs_completed']=2
    files.append({'filename':'scraper/foundation_worker.py','status':'modified'})
    with pytest.raises(ValueError):original(gh,p)


@pytest.mark.parametrize('fault',['budget','attempts','enabled','history','cost','old_marker','old_code','new_processing',
                                 'scope','parent','audit','consumed','repeat_id'])
def test_read_validation_rejects_resets_and_replay(fault):
    p,c,ch,b,n,_=read_validation_fixture();t=p['commit_transition'];v=t['single_validation']
    if fault=='budget':p['max_actions_minutes']=370
    if fault=='attempts':p['max_runs']=17
    if fault=='enabled':p['enabled']=True
    if fault=='history':t['historical_runs'].pop(0)
    if fault=='cost':ch[0]['jobs'][0]['completed_at']='2026-10-10T00:07:00Z'
    if fault=='old_marker':ch[0]['recovery_id']=''
    if fault=='old_code':ch[0]['run']['head_sha']=p['head_sha']
    if fault=='new_processing':v['processing_commit']='8'*40
    if fault=='scope':p['scope_sha256']='bad'
    if fault=='parent':v['parent']='14'
    if fault=='audit':ch[0]['report']['windows'][0]['integrity']['no_deletion']=False
    if fault=='consumed':ch.insert(0,{**deepcopy(ch[0]),'parent':'15','run':{**ch[0]['run'],'id':16,'head_sha':p['head_sha']}})
    if fault=='repeat_id':v['id']=t['previous_transition']['single_validation']['id']
    with pytest.raises(ValueError):module.decide(p,c,ch,b,n)


def test_read_validation_exact_stop_and_authorization_only_code():
    p,c,ch,b,n,raw=read_validation_fixture();buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:z.writestr('pass-c-campaign-report.json',raw)
    old_run=dict(status='completed',conclusion='success',head_branch='main',head_sha='d'*40,
        path='.github/workflows/pass-c-continuation.yml',event='workflow_dispatch',run_attempt=1,
        repository={'full_name':'example-org/open-chamber'},display_title=module.continuation_title('14'))
    ch[0]['run'].update(repository={'full_name':'example-org/open-chamber'},event='workflow_dispatch',
        display_title=module.continuation_title('14','heavy-validation-once'))
    files=[dict(filename='scripts/pass-c-continuation.py',status='modified')]
    gh=SimpleNamespace(repo='example-org/open-chamber',
        get=lambda path:dict(status='ahead',merge_base_commit={'sha':path.split('/')[2].split('...')[0]},files=files) if '/compare/' in path else old_run,
        entry=lambda identity:ch[0],
        pages=lambda *args:[dict(name='pass-c-campaign-14',expired=False,archive_download_url='exact')],
        session=SimpleNamespace(get=lambda *args,**kw:SimpleNamespace(content=buf.getvalue(),raise_for_status=lambda:None)))
    assert module.validation_proof(gh,p)['verified'] is True
    for mutate in [lambda:ch[0]['report'].update(stop_reason='other'),
                   lambda:ch[0].update(restore_passed=False),
                   lambda:ch[0]['run'].update(head_sha='a'*40),
                   lambda:files.append(dict(filename='scraper/result_work.py',status='modified'))]:
        saved=deepcopy(ch[0]);mutate()
        with pytest.raises(ValueError):module.validation_proof(gh,p)
        ch[0]=saved


def test_read_validation_no_successor(monkeypatch):
    p,c,ch,b,n,_=read_validation_fixture()
    assert module.execute(SimpleNamespace(mode='notify',parent='16'),p,c,[],{})=='single_validation_no_continuation'
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT','1');monkeypatch.setenv('RECOVERY_ID',p['commit_transition']['single_validation']['id'])
    with pytest.raises(ValueError):module.execute(SimpleNamespace(mode='follow',parent='16'),p,c,[],{})


def test_read_validation_single_dispatch_and_child_preflight(monkeypatch):
    p,c,ch,b,n,_=read_validation_fixture();sent=[];children=[]
    entries={str(e['run']['id']):e for e in ch};marker=p['commit_transition']['single_validation']['id']
    controllers=[dict(id=101,display_title=module.continuation_title('15',marker))]
    siblings=[dict(id=30,display_title=module.continuation_title('2')),
              dict(id=4,display_title=module.continuation_title('2',p['commit_transition']['recovery']['id']))]
    class GH:
        def get(self,path):
            if path=='/commits/main':return {'sha':p['head_sha']}
            return b if path.endswith('/9') else entries[path.rsplit('/',1)[-1]]['run']
        def entry(self,i):return entries[i]
        def pages(self,path,key):return controllers if 'pass-c-continuation.yml' in path else [*siblings,*children]
        def dispatch(self,inputs):
            sent.append(inputs);children.append(dict(id=102,display_title=module.continuation_title('15',marker)))
    class Clock(module.datetime):
        @staticmethod
        def now(tz):return n
    monkeypatch.setattr(module,'GitHub',GH);monkeypatch.setattr(module,'datetime',Clock)
    monkeypatch.setattr(module,'validation_proof',lambda *args:{'verified':True})
    monkeypatch.setattr(module,'recovery_proof',lambda *args:{'verified':True})
    for k,v in dict(GITHUB_RUN_ATTEMPT='1',GITHUB_SHA=p['head_sha'],GITHUB_RUN_ID='101',RECOVERY_ID=marker,
                   PASS_PHASE='C',PASS_APPROVAL=p['approval_sha256'],PASS_BACKUP='9',PASS_RECEIPT='15').items():monkeypatch.setenv(k,v)
    call=lambda mode:module.execute(SimpleNamespace(mode=mode,parent='15'),p,c,[],{})
    assert call('follow')=='continue' and len(sent)==1
    assert sent[0]['receipt_run']=='15'
    assert call('follow')=='successor_already_exists' and len(sent)==1
    monkeypatch.setenv('GITHUB_RUN_ID','102')
    assert call('validate-child')=='continue'
    children.append(dict(id=103,display_title=module.continuation_title('15',marker)))
    with pytest.raises(ValueError):call('validate-child')
    assert len(sent)==1
