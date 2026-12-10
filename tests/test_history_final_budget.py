"""One exact 1600-minute renewal; previous contracts remain unchanged."""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import foundation_history as h
from test_foundation_history import run_record,job_record
from test_history_cross_cycle_jobs import evidence


def configuration():
    source=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    addon=h.final_addendum()
    policy=dict(operation_id=source['operation_id'],manifest_path=h.RESUME_MANIFEST,
        manifest_sha256=h.digest(source),execution_commit='approved-final-runtime',
        execution_addendum_path=h.FINAL_ADDENDUM,execution_addendum_sha256=h.FINAL_SHA,
        resume_from=deepcopy(addon['resume_from']),activation_backup_run_id='backup')
    return source,addon,policy


def test_exact_plan_preserves_manifest_guards_and_stops_at_1600():
    source,addon,policy=configuration();before=h.digest(source)
    result=h.execution_contract(source,policy);b=result['budget']
    assert h.digest(source)==before and len(addon['resume_from']['prior_history'])==139
    assert b['max_billed_actions_minutes']==1600 and b['max_cycles']==84
    assert b['preparation_ci_minutes_reserved_conservatively']==924
    assert 924+84*8==1596
    assert b['ocr_pages']==0 and b['workflow_timeout_minutes']==6
    assert result['conditional_source_validation_jobs']==source['conditional_source_validation_jobs']
    assert h.EXT_ADDENDUM in h.REPAIR_ADDENDA and h.FINAL_ADDENDUM in h.REPAIR_ADDENDA


@pytest.mark.parametrize('key',['operation_id','manifest_path','manifest_sha256','execution_addendum_path','execution_addendum_sha256','resume_from'])
def test_authorization_cannot_transfer_to_other_scope(key):
    source,_,policy=configuration();policy[key]='other'
    with pytest.raises(ValueError):h.final_contract(source,policy)


def test_addendum_mutation_rejected(monkeypatch,tmp_path):
    _,addon,_=configuration();addon['max_reserved_minutes']=1601
    p=tmp_path/'bad.json';p.write_text(json.dumps(addon))
    monkeypatch.setattr(h,'FINAL_ADDENDUM',str(p))
    with pytest.raises(ValueError,match='supplement changed'):h.final_addendum()


@pytest.mark.parametrize('inherited,preparation,cycles',[(890,34,84),(891,34,84),(895,34,83),(890,50,82),(1558,34,1)])
def test_extra_costs_reduce_cycles_and_never_reclaim_floor(inherited,preparation,cycles):
    source,_,_=configuration();b=h.final_funding(source,inherited,preparation)['budget']
    assert b['max_cycles']==cycles
    assert inherited+preparation+cycles*8<=1600


@pytest.mark.parametrize('inherited,preparation',[(889,34),(890,33),(1559,34)])
def test_unfunded_or_lost_floor_is_stop(inherited,preparation):
    source,_,_=configuration()
    with pytest.raises(ValueError):h.final_funding(source,inherited,preparation)


def checkpoint(monkeypatch):
    runs,parent,policy,record=evidence(2)
    parent.update(id=int(h.FINAL_PARENT),head_sha=h.FINAL_HEAD,conclusion='failure',
        display_title=h.history_title(policy,'40606014931'))
    policy.update(execution_commit='approved-final-runtime',execution_addendum_path=h.FINAL_ADDENDUM)
    proof=record['continuation_preflight_proof'];proof.update(run_id=h.FINAL_PARENT,head=h.FINAL_HEAD)
    record.update(run_id=h.FINAL_PARENT,continuation_preflight_sha256=h.digest(proof))
    monkeypatch.setattr(h,'FINAL_RECEIPT',h.digest(record));monkeypatch.setattr(h,'FINAL_PROOF',h.digest(proof))
    monkeypatch.setattr(h,'FINAL_POLICY',proof['policy_sha256'])
    return runs,parent,policy,record


def test_exact_failed_parent_evidence_is_reusable(monkeypatch):
    runs,parent,policy,record=checkpoint(monkeypatch)
    assert h.admission_job_witness(record,parent,policy,runs+[parent])['jobs']


@pytest.mark.parametrize('fault',['id','sha','attempt','receipt','rpc','lease','proof','parent'])
def test_other_or_uncertain_parent_never_reuses_evidence(monkeypatch,fault):
    runs,parent,policy,record=checkpoint(monkeypatch)
    if fault=='id':parent['id']=1
    elif fault=='sha':parent['head_sha']='other'
    elif fault=='attempt':parent['run_attempt']=2
    elif fault=='receipt':record['changed']=True
    elif fault=='rpc':record['rpc_confirmed']=False
    elif fault=='lease':record['lease_released']=False
    elif fault=='proof':record['continuation_preflight_proof']['jobs']={}
    elif fault=='parent':parent['display_title']=h.history_title(policy,'other')
    with pytest.raises(ValueError):h.admission_job_witness(record,parent,policy,runs+[parent])


def renewal(monkeypatch):
    source,addon,policy=configuration();epoch=[];jobs={}
    for index in range(19):
        rid=h.FINAL_PARENT if index==18 else str(100+index)
        run=run_record(rid);run.update(head_sha=h.FINAL_HEAD,created_at=f'2026-10-28T00:{index:02}:00Z',display_title=h.history_title(policy,str(99+index)))
        job=job_record();job['completed_at']='2026-10-22T06:23:00Z'
        if index==18:
            run['conclusion']='failure';job['conclusion']='failure'
            job['steps']=[dict(name='Bounded PSP foundation pipeline',conclusion='success'),
                dict(name='At most one funded historical successor',conclusion='failure')]
        epoch.append(run);jobs[rid]=[job]
    record=dict(state='READY',rpc_confirmed=True,lease_released=True,approved_jobs={},
        lineage=[str(r['id']) for r in epoch[:-1]],confirmed_prior_minutes=882,
        independently_reconciled_effects=['st277'])
    stop=dict(state='STOP',reason='ValueError: No funded successor reservation')
    addon['resume_from']['prior_history']=[dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in epoch]
    monkeypatch.setattr(h,'final_addendum',lambda:addon);monkeypatch.setattr(h,'FINAL_RECEIPT',h.digest(record))
    monkeypatch.setattr(h,'load_receipt',lambda *args:stop if len(args)>1 else record)
    monkeypatch.setattr(h,'validate_descendants',Mock());monkeypatch.setattr(h,'verify_reconciled_effect',Mock())
    monkeypatch.setattr(h,'admission_job_witness',Mock());monkeypatch.setattr(h,'pages',lambda *args:list(reversed(epoch)))
    monkeypatch.setattr(h,'completed_job_reads',lambda *args:jobs)
    monkeypatch.setattr(h,'extension_preparation',lambda *args:34)
    return source,policy,record,stop,jobs


def test_full_carry_keeps_failed_reserve_and_confirmed_frontier(monkeypatch):
    source,policy,record,_,_=renewal(monkeypatch)
    result=h.resume_budget(source,policy,'2026-10-30T00:00:00Z')
    assert result['budget']['preparation_ci_minutes_reserved_conservatively']==924
    assert result['budget']['max_cycles']==84
    assert result['_repair_witness'] is record and result['_reconciled_effects']==['st277']
    h.verify_reconciled_effect.assert_called_once()


def test_rpc_uncertainty_never_becomes_retry(monkeypatch):
    source,policy,_,stop,_=renewal(monkeypatch);stop['reason']='Unconfirmed RPC'
    with pytest.raises(ValueError,match='predecessor'):h.final_resume_budget(source,policy,'2026-10-30T00:00:00Z')
    h.verify_reconciled_effect.assert_not_called()


def test_processing_failure_cannot_resume_as_cycle_cap(monkeypatch):
    source,policy,_,_,jobs=renewal(monkeypatch)
    jobs[h.FINAL_PARENT][0]['steps'][0]['conclusion']='failure'
    with pytest.raises(ValueError,match='failure or cost'):h.final_resume_budget(source,policy,'2026-10-30T00:00:00Z')
