"""The exact zero-write WAITING checkpoint is never a general retry bypass."""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import foundation_history as h
from test_history_cross_cycle_jobs import evidence
from test_foundation_history import run_record,job_record


def configuration():
    source=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    addon=h.waiting_addendum()
    policy=dict(operation_id=addon['operation_id'],manifest_path=addon['manifest_path'],manifest_sha256=addon['manifest_sha256'],
                execution_commit='candidate-waiting-runtime',execution_addendum_path=h.WAITING_ADDENDUM,
                execution_addendum_sha256=h.WAITING_SHA,resume_from=deepcopy(addon['resume_from']),activation_backup_run_id='backup')
    return source,addon,policy


def test_new_contract_preserves_source_and_remaining_lifetime_cap():
    source,addon,policy=configuration();before=h.digest(source)
    result=h.execution_contract(source,policy)
    assert h.digest(source)==before and len(addon['resume_from']['prior_history'])==150
    assert addon['prior_policy']['execution_addendum_sha256']==h.FINAL_SHA
    assert result['budget']['max_cycles']==73 and result['budget']['max_billed_actions_minutes']==1600
    assert result['budget']['preparation_ci_minutes_reserved_conservatively']==1000
    assert 11+result['budget']['max_cycles']==84
    assert (h.CYCLE_WORK_SECONDS,h.CYCLE_RECEIPT_SECONDS,h.CYCLE_WRITE_RESERVE)==(200,230,90)
    assert result['conditional_source_validation_jobs']==source['conditional_source_validation_jobs']
    assert result['budget']['ocr_pages']==0


@pytest.mark.parametrize('key',['operation_id','manifest_path','manifest_sha256','execution_addendum_sha256','resume_from'])
def test_changed_approved_identity_is_rejected(key):
    source,_,policy=configuration();policy[key]='changed'
    with pytest.raises(ValueError):h.execution_contract(source,policy)


@pytest.mark.parametrize('inherited,preparation,cycles',[(972,34,73),(1000,34,70),(972,50,72)])
def test_funding_carries_all_costs_and_reduces_cycles(inherited,preparation,cycles):
    source,_,_=configuration();b=h.waiting_funding(source,inherited,preparation)['budget']
    assert b['max_cycles']==cycles
    assert b['preparation_ci_minutes_reserved_conservatively']==inherited+preparation
    assert inherited+preparation+cycles*8<=1600


@pytest.mark.parametrize('inherited,preparation',[(965,34),(966,33),(1559,34)])
def test_lost_floor_or_unfunded_successor_is_stop(inherited,preparation):
    source,_,_=configuration()
    with pytest.raises(ValueError):h.waiting_funding(source,inherited,preparation)


def checkpoint(monkeypatch):
    runs,parent,policy,record=evidence(2)
    parent.update(id=int(h.WAITING_PARENT),head_sha='dcaf97db9629a81837702e1dbcf3097bf3ccae69',display_title=h.history_title(policy,'40728175549'))
    policy.update(execution_commit='candidate-waiting-runtime',execution_addendum_path=h.WAITING_ADDENDUM)
    proof=record['continuation_preflight_proof'];proof.update(run_id=h.WAITING_PARENT,head=parent['head_sha'])
    record.update(run_id=h.WAITING_PARENT,state='WAITING',completed_this_cycle=[],continuation_preflight_sha256=h.digest(proof))
    monkeypatch.setattr(h,'WAITING_RECEIPT',h.digest(record));monkeypatch.setattr(h,'WAITING_PROOF',h.digest(proof));monkeypatch.setattr(h,'WAITING_POLICY',proof['policy_sha256'])
    return runs,parent,policy,record


def test_exact_confirmed_zero_progress_parent_can_reuse_completed_evidence(monkeypatch):
    runs,parent,policy,record=checkpoint(monkeypatch)
    assert h.admission_job_witness(record,parent,policy,runs+[parent])['jobs']


@pytest.mark.parametrize('fault',['id','sha','attempt','receipt','rpc','lease','proof','state','completed','parent','policy'])
def test_other_or_uncertain_waiting_parent_is_never_resumable(monkeypatch,fault):
    runs,parent,policy,record=checkpoint(monkeypatch)
    if fault=='id':parent['id']=1
    elif fault=='sha':parent['head_sha']='other'
    elif fault=='attempt':parent['run_attempt']=2
    elif fault=='receipt':record['changed']=True
    elif fault=='rpc':record['rpc_confirmed']=False
    elif fault=='lease':record['lease_released']=False
    elif fault=='proof':record['continuation_preflight_proof']['jobs']={}
    elif fault=='state':record['state']='STOP'
    elif fault=='completed':record['completed_this_cycle']=['unexpected']
    elif fault=='parent':parent['display_title']=h.history_title(policy,'other')
    elif fault=='policy':policy['execution_addendum_path']=h.FINAL_ADDENDUM
    with pytest.raises(ValueError):h.admission_job_witness(record,parent,policy,runs+[parent])


def renewal(monkeypatch):
    source,addon,policy=configuration();epoch=[];jobs={}
    for index in range(11):
        rid=h.WAITING_PARENT if index==10 else str(200+index)
        run=run_record(rid);run.update(head_sha=addon['prior_policy']['execution_commit'],created_at=f'2026-10-28T16:{index:02}:00Z',display_title=h.history_title(policy,str(199+index)))
        job=job_record();job['completed_at']='2026-10-22T06:23:00Z'
        if index==10:job['steps']=[dict(name='Bounded PSP foundation pipeline',conclusion='success'),dict(name='At most one funded historical successor',conclusion='success')]
        epoch.append(run);jobs[rid]=[job]
    epoch[-1]['display_title']=h.history_title(policy,'40728175549')
    record=dict(state='WAITING',rpc_confirmed=True,lease_released=True,approved_jobs={},lineage=[str(r['id']) for r in epoch[:-1]],confirmed_prior_minutes=958,completed_this_cycle=[],independently_reconciled_effects=['st277'])
    stop=dict(state='FINISHED',parent=h.WAITING_PARENT,reason='terminal_or_no_progress')
    addon['resume_from']['prior_history']=[dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in epoch]
    addon['parent_continuation_sha256']=h.digest(stop)
    monkeypatch.setattr(h,'waiting_addendum',lambda:addon);monkeypatch.setattr(h,'waiting_checkpoint',lambda *a:True)
    monkeypatch.setattr(h,'load_receipt',lambda *args:stop if len(args)>1 else record)
    monkeypatch.setattr(h,'validate_descendants',Mock());monkeypatch.setattr(h,'admission_job_witness',Mock())
    monkeypatch.setattr(h,'pages',lambda *args:list(reversed(epoch)));monkeypatch.setattr(h,'completed_job_reads',lambda *args:jobs)
    base=deepcopy(source);base['budget']['preparation_ci_minutes_reserved_conservatively']=928
    monkeypatch.setattr(h,'final_resume_budget',Mock(return_value=base));monkeypatch.setattr(h,'extension_preparation',lambda *args:34)
    return source,policy,record,stop,jobs


def test_full_carry_retains_last_eight_minutes_and_original_work(monkeypatch):
    source,policy,record,_,_=renewal(monkeypatch)
    result=h.resume_budget(source,policy,'2026-10-29T00:00:00Z')
    assert result['budget']['preparation_ci_minutes_reserved_conservatively']==1000
    assert result['budget']['max_cycles']==73
    assert result['_repair_witness'] is record and result['_reconciled_effects']==['st277']
    h.final_resume_budget.assert_called_once()


def test_uncertain_stop_or_cost_witness_cannot_resume(monkeypatch):
    source,policy,record,stop,_=renewal(monkeypatch)
    record['confirmed_prior_minutes']=957
    with pytest.raises(ValueError,match='cost witness'):h.waiting_resume_budget(source,policy,'2026-10-29T00:00:00Z')
    stop['reason']='Unconfirmed RPC'
    with pytest.raises(ValueError,match='continuation'):h.waiting_resume_budget(source,policy,'2026-10-29T00:00:00Z')


def test_failed_pipeline_never_becomes_waiting_successor(monkeypatch):
    source,policy,_,_,jobs=renewal(monkeypatch)
    jobs[h.WAITING_PARENT][0]['steps'][0]['conclusion']='failure'
    with pytest.raises(ValueError,match='processing or continuation'):h.waiting_resume_budget(source,policy,'2026-10-29T00:00:00Z')
