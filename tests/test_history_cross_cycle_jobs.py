"""Only completed GitHub evidence may cross cycles; no production I/O."""
from copy import deepcopy
from datetime import timedelta
import json
from unittest.mock import Mock

import pytest
import foundation_history as h
from test_foundation_history import run_record,job_record,configuration,receipt


def evidence(count=58):
    runs=[dict(run_record(str(i+1)),updated_at='2026-10-22T06:26:00Z') for i in range(count)]
    jobs={str(r['id']):[job_record()] for r in runs}
    parent=dict(run_record(str(count+1)),updated_at='2026-10-22T06:27:00Z')
    policy=dict(operation_id='operation',manifest_sha256='manifest',execution_commit='commit')
    proof=dict(schema_version=1,run_id=str(parent['id']),run_attempt=1,head='commit',
        policy_sha256=h.digest(policy),verified_runs={str(r['id']):h.run_witness(r) for r in runs},jobs=jobs)
    record=dict(run_id=str(parent['id']),state='READY',rpc_confirmed=True,lease_released=True,operation_id='operation',
        manifest_sha256='manifest',continuation_preflight_proof=proof,continuation_preflight_sha256=h.digest(proof))
    return runs,parent,policy,record


def test_fifty_eight_completed_reads_are_reused_and_only_new_parent_is_fetched(monkeypatch):
    runs,parent,policy,record=evidence()
    cache=h.admission_job_witness(record,parent,policy,runs+[parent])
    reader=Mock(return_value=[job_record()]);monkeypatch.setattr(h,'pages',reader)
    token=h._admission_jobs.set(cache)
    try:
        jobs=h.completed_job_reads(runs+[parent])
        assert len(jobs)==59
        reader.assert_called_once_with('actions/runs/59/jobs?filter=all','jobs')
        # Cost is recomputed for all 59 rows, never read from a parent balance.
        assert sum(h.cost(r,jobs[str(r['id'])]) for r in runs+[parent])==59*6
    finally:h._admission_jobs.reset(token)


@pytest.mark.parametrize('fault',['attempt','sha','updated','removed','running','proof_hash','rpc','lease','policy','jobs_unbound'])
def test_changed_or_unconfirmed_evidence_cannot_be_reused(fault):
    runs,parent,policy,record=evidence(2)
    if fault=='attempt':runs[0]['run_attempt']=2
    elif fault=='sha':runs[0]['head_sha']='other'
    elif fault=='updated':runs[0]['updated_at']='2026-10-22T08:00:00Z'
    elif fault=='removed':runs.pop()
    elif fault=='running':runs[0]['status']='in_progress'
    elif fault=='proof_hash':record['continuation_preflight_sha256']='changed'
    elif fault=='rpc':record['rpc_confirmed']=False
    elif fault=='lease':record['lease_released']=False
    elif fault=='policy':policy['execution_commit']='new'
    elif fault=='jobs_unbound':
        record['continuation_preflight_proof']['jobs']['unbound']=[job_record()]
        record['continuation_preflight_sha256']=h.digest(record['continuation_preflight_proof'])
    with pytest.raises(ValueError):h.admission_job_witness(record,parent,policy,runs+[parent])


def test_slow_fresh_read_never_becomes_a_retry_or_partial_billing_set(monkeypatch):
    runs,parent,policy,record=evidence(2);cache=h.admission_job_witness(record,parent,policy,runs+[parent])
    network=Mock();monkeypatch.setattr(h,'_deadline',60);monkeypatch.setattr(h.time,'monotonic',lambda:40.01)
    monkeypatch.setattr(h.subprocess,'check_output',network)
    token=h._admission_jobs.set(cache)
    try:
        with pytest.raises(ValueError,match='Historical preflight time reserve'):h.completed_job_reads(runs+[parent])
        network.assert_not_called()
        assert str(parent['id']) not in cache['jobs']
    finally:h._admission_jobs.reset(token)


def test_slow_admission_keeps_twenty_second_reserve_without_repeating_fifty_eight_reads(monkeypatch):
    # Existing 60s admission budget refuses a new 20s request after second40.
    # With 2s responses, 58 uncached requests in four-reader waves cost30s;
    # preceding15s leaves no fresh guard reserve. Reuse removes those calls,
    # while the newly completed parent and subsequent fresh checks still run.
    runs,parent,policy,record=evidence()
    clock=[15.0];calls=[]
    monkeypatch.setattr(h,'_deadline',60);monkeypatch.setattr(h.time,'monotonic',lambda:clock[0])
    def response(command,**kwargs):
        calls.append(command[-1]);clock[0]+=2
        return json.dumps({'jobs':[job_record()]})
    monkeypatch.setattr(h.subprocess,'check_output',response)
    token=h._admission_jobs.set(h.admission_job_witness(record,parent,policy,runs+[parent]))
    try:
        h.completed_job_reads(runs+[parent])
        assert clock[0]==17 and len(calls)==1
        # Fresh checks remain real requests; their failure is never masked.
        h.gh('fresh-backup-check');h.gh('fresh-active-run-check')
        clock[0]=40.01
        with pytest.raises(ValueError,match='Historical preflight time reserve before fresh-lease-check'):
            h.gh('fresh-lease-check')
        assert len(calls)==3
    finally:h._admission_jobs.reset(token)


def test_cache_context_is_cleared_on_failed_admission(monkeypatch):
    original=h._admission_jobs.get();writer=Mock()
    def fail(_):
        h._admission_jobs.set({'jobs':{'secret_previous_cycle':[]},'verified_runs':{}})
        raise ValueError('Unconfirmed RPC')
    monkeypatch.setattr(h,'prepare_admission',fail);monkeypatch.setattr(h,'gh_post',writer)
    with pytest.raises(ValueError,match='Unconfirmed RPC'):h.prepare('{}')
    assert h._admission_jobs.get() is original;writer.assert_not_called()


def test_checkpoint_exception_cannot_accept_another_old_policy_or_receipt(monkeypatch):
    runs,parent,policy,record=evidence(2);policy['execution_commit']='new'
    monkeypatch.setattr(h,'CACHE_WITNESS',str(parent['id']));monkeypatch.setattr(h,'CACHE_HEAD','commit')
    monkeypatch.setattr(h,'CACHE_RECEIPT',h.digest(record));monkeypatch.setattr(h,'CACHE_PROOF',record['continuation_preflight_sha256'])
    monkeypatch.setattr(h,'CACHE_POLICY',record['continuation_preflight_proof']['policy_sha256'])
    assert h.admission_job_witness(record,parent,policy,runs+[parent])['jobs']
    changed=deepcopy(record);changed['extra']='not_approved'
    with pytest.raises(ValueError,match='policy drift'):h.admission_job_witness(changed,parent,policy,runs+[parent])


def test_exact_repair_contract_keeps_data_scope_and_all_existing_time_and_budget_limits():
    from pathlib import Path
    addon=json.loads(Path(h.CACHE_ADDENDUM).read_text(encoding='utf8'))
    assert addon==h.cache_addendum()
    assert addon['resume_from']['run_id']=='40422421168'
    assert addon['resume_from']['root_run_id']=='39982566454'
    assert len(addon['resume_from']['prior_history'])+addon['max_cycles']==120
    assert 671+28+35*8<=1000
    source=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    policy=dict(operation_id=source['operation_id'],manifest_path=h.RESUME_MANIFEST,manifest_sha256=h.digest(source),
        execution_addendum_path=h.CACHE_ADDENDUM,execution_addendum_sha256=h.digest(addon),resume_from=addon['resume_from'])
    out=h.execution_contract(source,policy)
    assert out['conditional_source_validation_jobs']==source['conditional_source_validation_jobs']
    assert out['budget']['ocr_pages']==0 and out['budget']['workflow_timeout_minutes']==6
    assert out['budget']['reservation_minutes_per_cycle']==8
    assert addon['cycle_time']['write_reserve_seconds']==90


def test_reuse_survives_two_admissions_without_repeating_valid_completed_reads(monkeypatch,tmp_path):
    runs,parent,policy,record=evidence(2)
    read=Mock(return_value=[job_record()]);monkeypatch.setattr(h,'pages',read)
    token=h._admission_jobs.set(h.admission_job_witness(record,parent,policy,runs+[parent]))
    current=dict(run_record('4'),updated_at='2026-10-22T06:28:00Z')
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path))
    try:
        jobs=h.completed_job_reads(runs+[parent])
        stamp=h.save_continuation_context(policy,{},current,runs+[parent],{},jobs)
        proof=json.loads((tmp_path/'foundation-history-preflight.json').read_text())
        next_record=dict(record,run_id=str(current['id']),continuation_preflight_proof=proof,continuation_preflight_sha256=stamp)
        h._admission_jobs.set(h.admission_job_witness(next_record,current,policy,runs+[parent,current]))
        h.completed_job_reads(runs+[parent,current])
        assert [c.args[0] for c in read.call_args_list]==['actions/runs/3/jobs?filter=all','actions/runs/4/jobs?filter=all']
    finally:h._admission_jobs.reset(token)


def test_fresh_checkpoint_budget_is_recomputed_but_never_below_preserved_reservation(monkeypatch):
    runs,parent,_,record=evidence(2)
    for r in runs+[parent]:r['display_title']='PSP foundation history [operation] after '+str(r['id']-1)
    stop_run=dict(run_record('4'),conclusion='failure',created_at='2026-10-22T06:29:00Z',display_title='PSP foundation history [operation] after 3')
    stop={'state':'STOP','reason':'ValueError: Historical preflight time reserve'}
    record.update(approved_jobs={},retained_valid=[],completed_this_cycle=[])
    monkeypatch.setattr(h,'CACHE_PARENT','4');monkeypatch.setattr(h,'CACHE_WITNESS','3')
    monkeypatch.setattr(h,'CACHE_HEAD','commit');monkeypatch.setattr(h,'CACHE_HISTORY',('1','2','3'))
    monkeypatch.setattr(h,'CACHE_STOP',h.digest(stop));monkeypatch.setattr(h,'CACHE_RECEIPT',h.digest(record))
    monkeypatch.setattr(h,'load_receipt',lambda i:stop if i=='4' else record)
    monkeypatch.setattr(h,'validate_descendants',lambda *a:None)
    m,_,_=configuration();m['budget']['preparation_ci_minutes_reserved_conservatively']=500
    m['_verified_resume_runs']=[]
    monkeypatch.setattr(h,'load_manifest',lambda *a:deepcopy(m))
    monkeypatch.setattr(h,'execution_contract',lambda *a:deepcopy(m))
    monkeypatch.setattr(h,'reconciled_resume_budget',lambda *a:deepcopy(m))
    all_runs=runs+[parent,stop_run]
    monkeypatch.setattr(h,'pages',lambda *a:all_runs)
    failed=dict(job_record(),conclusion='failure',steps=[
        dict(name='Bounded PSP foundation pipeline',conclusion='failure'),
        dict(name='At most one funded historical successor',conclusion='skipped')])
    monkeypatch.setattr(h,'completed_job_reads',lambda rs:{str(r['id']):[failed if str(r['id'])=='4' else job_record()] for r in rs})
    prior=[{'id':str(r['id']),'head_sha':r['head_sha'],'conclusion':r['conclusion']} for r in all_runs]
    policy=dict(operation_id='operation',execution_commit='new-commit',resume_from=dict(prior_history=prior,operation_started_at='2026-10-22T06:00:00Z',approved_jobs_sha256=h.digest({})))
    out=h.cache_resume_budget(deepcopy(m),policy,'2026-10-22T06:40:00Z')
    assert out['budget']['preparation_ci_minutes_reserved_conservatively']==699
    assert out['budget']['max_cycles']==35
    stop['rpc_confirmed']=False
    with pytest.raises(ValueError,match='STOP changed'):h.cache_resume_budget(deepcopy(m),policy,'2026-10-22T06:40:00Z')
