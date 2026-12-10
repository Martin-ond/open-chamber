"""Only the exact productive cycle-limit STOP may renew the bounded epoch."""
from copy import deepcopy
from pathlib import Path
import json
from unittest.mock import Mock

import pytest
import foundation_history as h
from test_foundation_history import run_record,job_record
from test_history_cross_cycle_jobs import evidence


def configuration():
    source=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    addon=h.extension_addendum()
    policy=dict(operation_id=source['operation_id'],manifest_path=h.RESUME_MANIFEST,
        manifest_sha256=h.digest(source),execution_commit='new-approved-runtime',
        execution_addendum_path=h.EXT_ADDENDUM,execution_addendum_sha256=h.EXT_SHA,
        resume_from=deepcopy(addon['resume_from']),activation_backup_run_id='backup')
    return source,addon,policy


def test_exact_extension_preserves_source_guards_and_enforces_stricter_plan_cap():
    source,addon,policy=configuration();result=h.execution_contract(source,policy)
    assert h.digest(addon)=='6dd1183a2db061761e1cb349515dd7fa31f4e48e642e507aae10c05cbb4ddccd'
    assert result['conditional_source_validation_jobs']==source['conditional_source_validation_jobs']
    assert result['budget']['max_billed_actions_minutes']==980
    assert result['budget']['max_cycles']==19
    assert result['budget']['preparation_ci_minutes_reserved_conservatively']==828
    assert result['budget']['ocr_pages']==0 and result['budget']['workflow_timeout_minutes']==6
    assert len(addon['resume_from']['prior_history'])==120
    assert addon['lifetime_historical_cycles_max']==139


@pytest.mark.parametrize('field',['operation_id','manifest_sha256','manifest_path','execution_addendum_path','execution_addendum_sha256','resume_from'])
def test_identity_and_scope_cannot_be_transferred(field):
    source,_,policy=configuration();policy[field]='other'
    with pytest.raises(ValueError):h.extension_contract(source,policy)


def test_changed_addendum_is_rejected_before_processing(monkeypatch,tmp_path):
    addon=h.extension_addendum();addon['max_cycles']=20
    file=tmp_path/'changed.json';file.write_text(json.dumps(addon),encoding='utf8')
    monkeypatch.setattr(h,'EXT_ADDENDUM',str(file))
    with pytest.raises(ValueError,match='extension changed'):h.extension_addendum()


@pytest.mark.parametrize('inherited,preparation,cycles',[(810,18,19),(810,34,17),(816,18,18),(810,24,18)])
def test_verified_overhead_reduces_cycles_and_never_uses_unused_reserve(inherited,preparation,cycles):
    source,_,policy=configuration()
    result=h.extension_funding(h.extension_contract(source,policy),inherited,preparation)
    b=result['budget'];assert b['max_cycles']==cycles
    assert b['preparation_ci_minutes_reserved_conservatively']+cycles*8<=980
    assert source['budget']!=b


@pytest.mark.parametrize('inherited,preparation',[(809,18),(810,17),(973,18)])
def test_lost_floor_or_unfunded_successor_stops(inherited,preparation):
    source,_,policy=configuration()
    with pytest.raises(ValueError):h.extension_funding(h.extension_contract(source,policy),inherited,preparation)


def checkpoint(monkeypatch):
    runs,parent,policy,record=evidence(2)
    parent.update(id=int(h.EXT_PARENT),head_sha=h.EXT_HEAD,conclusion='failure',
        display_title=h.history_title(policy,'40574730508'))
    policy.update(execution_commit='new-approved-runtime',execution_addendum_path=h.EXT_ADDENDUM)
    proof=record['continuation_preflight_proof'];proof.update(run_id=h.EXT_PARENT,head=h.EXT_HEAD)
    record.update(run_id=h.EXT_PARENT,continuation_preflight_sha256=h.digest(proof))
    monkeypatch.setattr(h,'EXT_RECEIPT',h.digest(record));monkeypatch.setattr(h,'EXT_PROOF',h.digest(proof))
    monkeypatch.setattr(h,'EXT_POLICY',proof['policy_sha256'])
    return runs,parent,policy,record


def test_only_hash_bound_failed_parent_can_supply_completed_evidence(monkeypatch):
    runs,parent,policy,record=checkpoint(monkeypatch)
    assert h.admission_job_witness(record,parent,policy,runs+[parent])['jobs']


@pytest.mark.parametrize('fault',['run','sha','attempt','receipt','rpc','lease','path','parent','proof','other_policy'])
def test_uncertain_or_other_failed_parent_never_reuses_evidence(monkeypatch,fault):
    runs,parent,policy,record=checkpoint(monkeypatch)
    if fault=='run':parent['id']=1
    elif fault=='sha':parent['head_sha']='other'
    elif fault=='attempt':parent['run_attempt']=2
    elif fault=='receipt':record['extra']='changed'
    elif fault=='rpc':record['rpc_confirmed']=False
    elif fault=='lease':record['lease_released']=False
    elif fault=='path':parent['path']='other.yml'
    elif fault=='parent':parent['display_title']=h.history_title(policy,'other')
    elif fault=='proof':record['continuation_preflight_proof']['jobs']={}
    elif fault=='other_policy':policy['execution_addendum_path']=h.CACHE_ADDENDUM
    with pytest.raises(ValueError):h.admission_job_witness(record,parent,policy,runs+[parent])


def renewal_evidence(monkeypatch):
    source,addon,policy=configuration();epoch=[];jobs={}
    for index in range(35):
        rid=h.EXT_PARENT if index==34 else str(100+index)
        run=run_record(rid);run.update(head_sha=h.EXT_HEAD,created_at=f'2026-10-22T06:{index:02}:00Z',display_title=h.history_title(policy,str(99+index)))
        job=job_record();job['completed_at']='2026-10-22T06:23:00Z'
        if index==34:
            run['conclusion']='failure';job['conclusion']='failure'
            job['steps']=[dict(name='Bounded PSP foundation pipeline',conclusion='success'),
                dict(name='At most one funded historical successor',conclusion='failure')]
        epoch.append(run);jobs[rid]=[job]
    record=dict(state='READY',rpc_confirmed=True,lease_released=True,approved_jobs={},
        lineage=[str(r['id']) for r in epoch[:-1]],confirmed_prior_minutes=802,
        independently_reconciled_effects=['st277'])
    stop=dict(state='STOP',reason='ValueError: No funded successor reservation')
    addon['resume_from']['prior_history']=[dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in epoch]
    monkeypatch.setattr(h,'extension_addendum',lambda:addon)
    monkeypatch.setattr(h,'EXT_RECEIPT',h.digest(record))
    monkeypatch.setattr(h,'load_receipt',lambda *args:stop if len(args)>1 else record)
    monkeypatch.setattr(h,'validate_descendants',Mock())
    monkeypatch.setattr(h,'verify_reconciled_effect',Mock())
    monkeypatch.setattr(h,'admission_job_witness',Mock())
    monkeypatch.setattr(h,'pages',lambda *args:list(reversed(epoch)))
    monkeypatch.setattr(h,'completed_job_reads',lambda *args:jobs)
    monkeypatch.setattr(h,'extension_preparation',lambda *args:18)
    return source,policy,record,stop,epoch,jobs


def test_renewal_recomputes_prior_costs_preserves_failed_reserve_and_completed_frontier(monkeypatch):
    source,policy,record,_,_,_=renewal_evidence(monkeypatch)
    result=h.extension_resume_budget(source,policy,'2026-10-30T00:00:00Z')
    assert result['budget']['preparation_ci_minutes_reserved_conservatively']==828
    assert result['budget']['max_cycles']==19
    assert result['_repair_witness'] is record and result['_reconciled_effects']==['st277']
    h.verify_reconciled_effect.assert_called_once()


def test_changed_stop_and_unknown_rpc_cannot_renew(monkeypatch):
    source,policy,record,stop,_,_=renewal_evidence(monkeypatch)
    stop['reason']='ValueError: unconfirmed RPC'
    with pytest.raises(ValueError,match='predecessor'):h.extension_resume_budget(source,policy,'2026-10-30T00:00:00Z')
    h.verify_reconciled_effect.assert_not_called()


def test_changed_parent_cost_or_processing_failure_stops_before_new_work(monkeypatch):
    source,policy,_,_,_,jobs=renewal_evidence(monkeypatch)
    jobs[h.EXT_PARENT][0]['steps'][0]['conclusion']='failure'
    with pytest.raises(ValueError,match='failure or cost'):h.extension_resume_budget(source,policy,'2026-10-30T00:00:00Z')


@pytest.mark.parametrize('new_backup,expected',[(False,18),(True,34)])
def test_real_ci_cost_and_optional_backup_are_counted_without_reset(monkeypatch,new_backup,expected):
    _,_,policy=configuration();parent=dict(created_at='2026-10-27T20:00:00Z')
    backup=dict(id=9,status='completed',conclusion='success',created_at=
        '2026-10-28T03:15:00Z' if new_backup else '2026-10-27T03:15:00Z')
    monkeypatch.setattr(h,'gh',lambda path:backup)
    testjob=dict(job_record(),name='test')
    backupjob=dict(job_record(),name='backup')
    def pages(path,key):
        if path.startswith('actions/workflows/test.yml'):
            return [dict(id=1,head_sha=policy['execution_commit'],status='completed')]
        return [backupjob] if '/9/' in path else [testjob]
    monkeypatch.setattr(h,'pages',pages)
    assert h.extension_preparation(policy,parent)==expected


def test_unfinished_ci_or_unknown_preparation_runner_is_stop(monkeypatch):
    _,_,policy=configuration();parent=dict(created_at='2026-10-27T20:00:00Z')
    reader=Mock(return_value=[dict(id=1,status='in_progress',head_sha=policy['execution_commit'])])
    monkeypatch.setattr(h,'pages',reader)
    with pytest.raises(ValueError,match='CI accounting'):h.extension_preparation(policy,parent)
    assert reader.call_count==1
