from copy import deepcopy
from types import SimpleNamespace
import pytest
from test_pass_c_continuation import module, handoff_inputs


def recovery_inputs():
    p,c,ch,b,n=handoff_inputs();previous=deepcopy(p['commit_transition'])
    p['head_sha']='d'*40
    p['commit_transition']={**previous,'version':3,'new_head_sha':p['head_sha'],
        'previous_transition':previous,'authorized_at':'2026-10-10T00:40:00Z',
        'recovery':dict(id='receipt-recovery-once',parent='2',failed_run_id='30',failed_sha='c'*40,
                       controller_run_id='90',maintenance_minutes=2,controller_minutes=5)}
    return p,c,ch,b,n


def fake(monkeypatch):
    p,c,ch,b,n=recovery_inputs();r=p['commit_transition']['recovery'];sent=[];woken=[]
    old=dict(id=30,head_sha='c'*40,path='.github/workflows/historical-content.yml',head_branch='main',
             event='workflow_dispatch',run_attempt=1,status='completed',conclusion='failure',
             display_title='PASS C continuation after 2',repository={'full_name':'example-org/open-chamber'})
    ctrl={**old,'id':90,'path':'.github/workflows/pass-c-continuation.yml','conclusion':'success'}
    fj=[dict(name='maintenance',status='completed',conclusion='failure',started_at='2026-10-10T00:20:00Z',completed_at='2026-10-10T00:21:10Z',
         steps=[dict(name='Explicit bounded pass',conclusion='skipped'),dict(name='Verify prior confirmed retry receipts',conclusion='failure')])]
    cj=[dict(status='completed',started_at='2026-10-10T00:19:00Z',completed_at='2026-10-10T00:19:20Z')]
    children=[old];controllers=[dict(id=91,display_title=module.continuation_title('2',r['id']))]
    entries={str(e['run']['id']):e for e in ch}
    class GH:
        repo='example-org/open-chamber'
        def get(self,path):
            if path=='/commits/main':return {'sha':p['head_sha']}
            i=path.rsplit('/',1)[-1]
            return {'30':old,'90':ctrl,'9':b}.get(i) or entries[i]['run']
        def pages(self,path,key):
            if '/runs/30/jobs' in path:return fj
            if '/runs/90/jobs' in path:return cj
            return controllers if 'pass-c-continuation.yml' in path else children
        def entry(self,i):return entries[i]
        def dispatch(self,inputs):
            sent.append(inputs);children.append(dict(id=4,display_title=module.continuation_title(inputs['continuation_parent'],inputs.get('recovery_id',''))))
        def wake_controller(self,parent):woken.append(parent)
    class Clock(module.datetime):
        @staticmethod
        def now(tz):return n
    monkeypatch.setattr(module,'GitHub',GH);monkeypatch.setattr(module,'datetime',Clock)
    for k,v in dict(GITHUB_RUN_ATTEMPT='1',GITHUB_SHA=p['head_sha'],GITHUB_RUN_ID='91',RECOVERY_ID=r['id'],CONTROLLER_MANUAL_RESUME='false',
                    PASS_PHASE='C',PASS_APPROVAL=p['approval_sha256'],PASS_BACKUP='9',PASS_RECEIPT='2').items():monkeypatch.setenv(k,v)
    def call(mode='follow',parent='2'):return module.execute(SimpleNamespace(mode=mode,parent=parent),p,c,[],{})
    return SimpleNamespace(**locals())


def test_recovery_one_dispatch_child_admission_then_standard_handoff(monkeypatch):
    f=fake(monkeypatch)
    assert f.call()=='continue' and len(f.sent)==1
    assert f.sent[0]['receipt_run']=='2' and f.sent[0]['recovery_id']==f.r['id']
    assert f.call()=='successor_already_exists' and len(f.sent)==1
    monkeypatch.setenv('GITHUB_RUN_ID','4')
    assert f.call('validate-child')=='continue'
    new=deepcopy(f.ch[0]);new['run'].update(id=4,head_sha=f.p['head_sha']);new['parent']='2';new['recovery_id']=f.r['id']
    new['jobs'][0].update(name='maintenance',conclusion='success');f.entries['4']=new
    monkeypatch.setenv('RECOVERY_ID','')
    assert f.call('notify','4')=='controller_notified' and f.woken==['4']
    f.controllers.append(dict(id=92,display_title=module.continuation_title('4')));monkeypatch.setenv('GITHUB_RUN_ID','92')
    assert f.call('follow','4')=='continue' and len(f.sent)==2
    assert f.sent[-1]['continuation_parent']=='4' and 'recovery_id' not in f.sent[-1]


@pytest.mark.parametrize('fault',['success','active','processing_ran','missing_step','wrong_sha','wrong_parent','wrong_repo','replay',
    'understated_cost','controller_active','competitor','duplicate_recovery','duplicate_controller','wrong_marker','late_old_notification'])
def test_recovery_denied(monkeypatch,fault):
    f=fake(monkeypatch)
    if fault=='success':f.old['conclusion']='success'
    if fault=='active':f.old['status']='in_progress'
    if fault=='processing_ran':f.fj[0]['steps'][0]['conclusion']='success'
    if fault=='missing_step':f.fj[0]['steps']=[]
    if fault=='wrong_sha':f.old['head_sha']='f'*40
    if fault=='wrong_parent':f.old['display_title']='PASS C continuation after 1'
    if fault=='wrong_repo':f.old['repository']['full_name']='wrong/repo'
    if fault=='replay':monkeypatch.setenv('GITHUB_RUN_ATTEMPT','2')
    if fault=='understated_cost':f.fj[0]['completed_at']='2026-10-10T00:23:00Z'
    if fault=='controller_active':f.ctrl['status']='in_progress'
    if fault=='competitor':f.children.append({**f.old,'id':31,'conclusion':'success'})
    if fault=='duplicate_recovery':f.children.extend(dict(id=i,display_title=module.continuation_title('2',f.r['id'])) for i in (4,5))
    if fault=='duplicate_controller':f.controllers.append({**f.controllers[0],'id':92})
    if fault=='wrong_marker':monkeypatch.setenv('RECOVERY_ID','other')
    if fault=='late_old_notification':monkeypatch.setenv('RECOVERY_ID','')
    with pytest.raises(ValueError):f.call()
    assert not f.sent


def test_failed_attempt_budget_and_history_not_processing_progress():
    p,c,ch,b,n=recovery_inputs()
    report=module.campaign_report(p,ch,'continue',{})
    assert report['runs']==2 and report['maintenance_attempts']==3
    assert report['failed_attempt_minutes_upper_bound']==7
    assert report['total_actions_minutes_upper_bound']==62 # fixture uses 20m per success, production 19m
    assert module.expected_commit(p,'1')=='a'*40 and module.expected_commit(p,'2')=='b'*40
    assert module.expected_commit(p,'4')=='d'*40
    p['max_runs']=3;assert module.decide(p,c,ch,b,n)=='run_budget'
    p['max_runs']=20;p['max_actions_minutes']=103
    assert module.decide(p,c,ch,b,n)=='actions_budget' # 62 consumed + 42 reservation


@pytest.mark.parametrize('change',['history','failed_sha','cost','marker','parent'])
def test_recovery_authorization_fail_closed(change):
    p,c,ch,b,n=recovery_inputs();t=p['commit_transition'];r=t['recovery']
    if change=='history':t['historical_runs']=t['historical_runs'][:1]
    if change=='failed_sha':r['failed_sha']='f'*40
    if change=='cost':r['maintenance_minutes']=0
    if change=='marker':r['id']=''
    if change=='parent':r['parent']='1'
    with pytest.raises(ValueError):module.decide(p,c,ch,b,n)
