from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
import json
from pathlib import Path
import pytest
from test_pass_c_continuation import module
from test_pass_c_single_validation import aggregate_fixture


def stage(monkeypatch):
    old,c,ch,b,_,_=aggregate_fixture()
    c['expires_at']='2026-10-17T12:00:00Z'
    record=deepcopy(module.completion_record())
    record.update(root_run_id=old['root_run_id'],approval_sha256=module.digest(c),
                  scope_sha256=old['scope_sha256'],previous_policy_sha256=module.digest(old))
    baseline=deepcopy(ch[0]);baseline['run'].update(id=38181755889,head_sha=record['processing_commit'])
    baseline.update(parent='',recovery_id='')
    baseline['report']['campaign_sha256']=record['baseline_campaign_sha256']
    record['baseline_report_sha256']=module.digest(baseline['report'])
    p={**old,'enabled':True,'head_sha':'f'*40,'max_runs':53,'max_actions_minutes':1152,
       'approval_sha256':record['approval_sha256']}
    p['commit_transition']=dict(version=7,record_sha256=module.digest(record),previous_policy=old,
        new_head_sha=p['head_sha'],authorized_at='2026-10-12T00:00:00Z',authorization='Explicit test approval')
    monkeypatch.setattr(module,'completion_record',lambda:record)
    b['created_at']='2026-10-12T00:00:00Z'
    return p,c,[baseline],b,datetime(2026,10,12,1,tzinfo=timezone.utc),record


def child(p,chain,identity=38190000000,minutes=17,completed=4):
    row=deepcopy(chain[0]);row['run'].update(id=identity,head_sha=p['head_sha'])
    row['parent']=str(chain[0]['run']['id']);row['report']['campaign_sha256']=p['approval_sha256']
    row['report']['performance']['jobs_completed']=completed
    row['jobs']=[dict(status='completed',conclusion='success',started_at='2026-10-12T00:00:00Z',
                     completed_at=f'2026-10-12T00:{minutes:02d}:00Z')]
    chain.insert(0,row)
    return row


def test_targeted_baseline_is_not_relabelled_and_all_prior_cost_is_retained(monkeypatch):
    p,c,ch,b,n,r=stage(monkeypatch);before=deepcopy(ch)
    assert module.decide(p,c,ch,b,n)=='continue'
    assert ch==before
    report=module.campaign_report(p,ch,'continue',{})
    assert report['maintenance_attempts']==23
    assert report['total_actions_minutes_upper_bound']==457 # 452 plus this stage's initial controller
    assert report['result_states_before']=={} # No false whole-scope baseline from two cases.
    assert not report['completed_audited_unique_jobs']
    assert report['baseline_is_targeted_not_historical_checkpoint']
    child(p,ch)
    assert module.decide(p,c,ch,b,n)=='continue'
    report=module.campaign_report(p,ch,'continue',{})
    assert report['maintenance_attempts']==24 and report['total_actions_minutes_upper_bound']==479
    assert report['runs']==24 and len(report['run_ids'])==24
    assert '38083593505' in report['run_ids'] # Failed history is counted, never a successful checkpoint.


@pytest.mark.parametrize('fault',['pin','old_approval','history','budget','attempts','audit','restore','replay','parent','scope','baseline_hash','marker'])
def test_stage_fail_closed(monkeypatch,fault):
    p,c,ch,b,n,r=stage(monkeypatch)
    if fault=='pin':p['head_sha']='a'*40
    if fault=='old_approval':p['commit_transition']['previous_policy']['max_runs']=18
    if fault=='history':ch=[]
    if fault=='budget':p['max_actions_minutes']=1153
    if fault=='attempts':p['max_runs']=54
    if fault=='audit':ch[0]['report']['windows'][0]['integrity']['no_deletion']=False
    if fault=='restore':ch[0]['restore_passed']=False
    if fault=='replay':ch[0]['run']['run_attempt']=2
    if fault=='parent':ch[0]['parent']='old-root'
    if fault=='scope':p['scope_sha256']='wrong'
    if fault=='baseline_hash':ch[0]['report']['performance']['jobs_completed']=99
    if fault=='marker':child(p,ch)['recovery_id']='consumed-validation'
    with pytest.raises(ValueError):module.decide(p,c,ch,b,n)


def test_budget_reserves_whole_next_run_and_stops_without_reset(monkeypatch):
    p,c,ch,b,n,r=stage(monkeypatch)
    for i in range(29):child(p,ch,38190000000+i,minutes=17)
    assert module.decide(p,c,ch,b,n)=='continue'
    child(p,ch,38190000030)
    assert module.decide(p,c,ch,b,n)=='run_budget'
    p,c,ch,b,n,r=stage(monkeypatch)
    for i in range(17):child(p,ch,38190000000+i,minutes=35)
    assert module.decide(p,c,ch,b,n)=='actions_budget'


def test_two_unproductive_runs_expiry_backup_and_completion(monkeypatch):
    p,c,ch,b,n,r=stage(monkeypatch)
    child(p,ch,completed=0);child(p,ch,38190000001,completed=0)
    assert module.decide(p,c,ch,b,n)=='two_unproductive_runs'
    ch[0]['report']['result_completion']['complete']=True
    assert module.decide(p,c,ch,b,n)=='complete'
    b['created_at']='2026-10-10T00:00:00Z'
    assert module.decide(p,c,ch,b,n)=='backup_expiry_or_failure'
    assert module.decide(p,c,ch,b,datetime(2026,10,17,12,tzinfo=timezone.utc))=='campaign_expiry'


def test_exact_production_ledger_includes_failed_and_targeted_attempts():
    r=json.loads(Path('config/pass-c-completion-stage.json').read_text())
    assert len(r['history'])==r['prior_attempts']==23
    assert len({x['run_id'] for x in r['history']})==23
    assert sum(x['minutes'] for x in r['history'])+r['prior_controller_minutes']==452
    assert sum(x['kind']=='targeted' for x in r['history'])==6
    assert {x['run_id'] for x in r['history'] if x['conclusion']=='failure'}=={'38049495957','38083593505','38158018915'}
    assert r['additional_runs']==30 and r['additional_minutes']==700


def test_dispatch_boundary_receipts_and_duplicate_prevention(monkeypatch):
    p,c,ch,b,n,r=stage(monkeypatch);baseline=ch[0];runs=[];calls=[]
    monkeypatch.setattr(module,'completion_proof',lambda *args:{'verified':True})
    monkeypatch.setattr(module,'wait_completed',lambda *args:None)
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return n
    monkeypatch.setattr(module,'datetime',Clock)
    controller=dict(id=50,display_title=module.continuation_title(r['baseline_run_id']))
    def pages(path,key):return [controller] if '/workflows/pass-c-continuation' in path else runs
    gh=SimpleNamespace(entry=lambda i:baseline,get=lambda path:{'sha':p['head_sha']} if path=='/commits/main' else b,
                       pages=pages,dispatch=lambda v:calls.append(v))
    monkeypatch.setattr(module,'GitHub',lambda:gh)
    for key,val in dict(GITHUB_RUN_ATTEMPT='1',GITHUB_SHA=p['head_sha'],GITHUB_RUN_ID='50').items():monkeypatch.setenv(key,val)
    args=SimpleNamespace(mode='follow',parent=r['baseline_run_id'])
    assert module.execute(args,p,c,[],{})=='continue'
    assert len(calls)==1 and calls[0]['receipt_run']==''
    assert calls[0]['continuation_parent']==r['baseline_run_id']
    runs.append(dict(id=38190000000,display_title=controller['display_title']))
    assert module.execute(args,p,c,[],{})=='successor_already_exists' and len(calls)==1
    runs.append(dict(id=38190000001,display_title=controller['display_title']))
    with pytest.raises(ValueError,match='Duplicate'):module.execute(args,p,c,[],{})


def test_archive_proof_retains_failures_and_rejects_processing_changes(monkeypatch):
    p,c,ch,b,n,r=stage(monkeypatch)
    rows={x['run_id']:x for x in r['history']+r['controller_history']}
    bad={};files=[dict(filename='scripts/pass-c-continuation.py',status='modified')]
    def pages(path,key):
        if key=='workflow_runs':
            controller='pass-c-continuation.yml' in path
            return [dict(id=x['run_id'],head_sha=x['head_sha'],conclusion=bad.get(x['run_id'],x['conclusion']),
                status='completed',head_branch='main',run_attempt=1,
                path='.github/workflows/'+('pass-c-continuation.yml' if controller else module.WORKFLOW),
                repository={'full_name':'example-org/open-chamber'}) for x in r['controller_history' if controller else 'history']]
        row=rows[path.split('/')[3]]
        return [dict(status='completed',conclusion='success',started_at='2026-10-12T00:00:00Z',
                     completed_at=f'2026-10-12T00:{row.get("minutes",1):02d}:00Z')]
    gh=SimpleNamespace(repo='example-org/open-chamber',pages=pages,get=lambda _:dict(status='ahead',
        merge_base_commit={'sha':r['processing_commit']},files=files))
    assert module.completion_proof(gh,p)['prior_attempts']==23
    files.extend(dict(filename=name,status='modified') for name in
        ('scripts/stream-backup.mjs','scripts/bounded-restore.mjs','scripts/verify-daily-backup.mjs',
         'scripts/package-backup.py','package.json','package-lock.json','tests/backup.test.cjs','tests/backup-stream-capacity.mjs'))
    assert module.completion_proof(gh,p)['prior_minutes']==452
    bad['38083593505']='success'
    with pytest.raises(ValueError):module.completion_proof(gh,p)
    bad.clear();files.append(dict(filename='scraper/result_completion.py',status='modified'))
    with pytest.raises(ValueError):module.completion_proof(gh,p)


def test_stage_notifier_and_next_child_use_standard_handoff(monkeypatch):
    p,c,ch,b,n,r=stage(monkeypatch);row=child(p,ch)
    row['jobs'][0].update(name='maintenance')
    calls=[]
    gh=SimpleNamespace(entry=lambda i:row,get=lambda path:{'sha':p['head_sha']},pages=lambda *args:[],
                       wake_controller=lambda parent:calls.append(parent))
    for key,value in dict(GITHUB_RUN_ID=str(row['run']['id']),GITHUB_SHA=p['head_sha'],PASS_PHASE='C',
                          PASS_APPROVAL=p['approval_sha256']).items():monkeypatch.setenv(key,value)
    assert module.notify(SimpleNamespace(parent=str(row['run']['id'])),p,c,gh,{})=='controller_notified'
    assert calls==[str(row['run']['id'])]
    row['report']['windows'][0]['integrity']['result_source_provenance']=False
    with pytest.raises(ValueError):module.notify(SimpleNamespace(parent=str(row['run']['id'])),p,c,gh,{})


def test_product_report_uses_full_scope_stage_counts_not_targeted_counts(monkeypatch):
    p,c,ch,b,n,r=stage(monkeypatch);row=child(p,ch)
    row['report']['windows'][0].update(number=1,
        result_before=dict(phases=934,stored_states={'committee':{'VERIFIED RESULT':39,'PENDING PROCESSING':248}}),
        result_after=dict(phases=934,stored_states={'committee':{'VERIFIED RESULT':161,'PENDING PROCESSING':126}}))
    row['report']['jobs']=[dict(id='dependency',job_type='reconcile_result_case',window=1,telemetry={'jobs_completed':1})]
    report=module.campaign_report(p,ch,'actions_budget',{})
    assert report['result_state_net_changes']['VERIFIED RESULT']==122
    assert report['phase_checks_after']==934
    assert report['completed_dependencies_by_type']=={'reconcile_result_case':1}
    assert report['status']=='PASS C NOT COMPLETE' and report['gross_completed_result_checks'] is None
