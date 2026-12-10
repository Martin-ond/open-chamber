"""Reuse only immutable proofs made in the same job; fresh guards never cached."""
from copy import deepcopy
from datetime import timedelta
import json
from unittest.mock import Mock

import pytest
import foundation_history as h
from test_foundation_history import dispatch_environment,run_record,job_record


def prepared(monkeypatch,tmp_path):
    policy,record,dispatch=dispatch_environment(monkeypatch,tmp_path)
    manifest=h.execution_contract(h.load_manifest(policy),policy)
    current=h.gh('actions/runs/1')
    old=dict(run_record('0'),created_at='2026-10-22T09:00:00Z',display_title='PSP foundation')
    stamp=h.save_continuation_context(policy,manifest,current,[old],{}, {})
    record['continuation_preflight_sha256']=stamp
    record['continuation_preflight_proof']=json.loads((tmp_path/'foundation-history-preflight.json').read_text(encoding='utf8'))
    path=tmp_path/'foundation-history.json';path.write_text(json.dumps(record),encoding='utf8')
    pages=h.pages
    monkeypatch.setattr(h,'pages',lambda q,k:[old,current] if q.startswith('actions/workflows/foundation.yml/runs') else pages(q,k))
    # These costly proofs already passed admission. Calling them again is a bug.
    monkeypatch.setattr(h,'resume_budget',Mock(side_effect=AssertionError('Repeated immutable admission proof')))
    monkeypatch.setattr(h,'load_receipt',Mock(side_effect=AssertionError('Repeated completed artifact download')))
    return policy,record,dispatch,current,old


def test_slow_productive_cycle_reuses_proof_and_keeps_all_fresh_guards(monkeypatch,tmp_path):
    policy,record,dispatch,_,_=prepared(monkeypatch,tmp_path)
    elapsed=[0.0];gh,pages=h.gh,h.pages
    monkeypatch.setattr(h.time,'monotonic',lambda:elapsed[0])
    calls=[]
    def read(query):
        if elapsed[0]+20>h._deadline:raise ValueError('Historical preflight time reserve')
        elapsed[0]+=1.5;calls.append(query);return gh(query)
    def paged(query,key):
        read('active-read') if query.startswith('actions/runs?status=') else None
        elapsed[0]+=0.5;return pages(query,key)
    monkeypatch.setattr(h,'gh',read);monkeypatch.setattr(h,'pages',paged)
    h.verified_backup.side_effect=lambda now:elapsed.__setitem__(0,elapsed[0]+4) or 'backup'
    h.check_dispatch_leases.side_effect=lambda:elapsed.__setitem__(0,elapsed[0]+5)
    out=h.continue_once(json.dumps(policy))
    assert out['state']=='DISPATCH_ACKNOWLEDGED' and elapsed[0]<35
    assert len([q for q in calls if q=='active-read'])==10 # BOTH fresh five-state scans
    h.verified_backup.assert_called_once();h.check_dispatch_leases.assert_called_once()
    h.resume_budget.assert_not_called();h.load_receipt.assert_not_called()
    dispatch.assert_called_once();assert record['completed_this_cycle']


@pytest.mark.parametrize('fault',['file_missing','digest','stale','future','run','attempt','policy','old_rerun','old_cost_change','old_missing','new_prior','rpc','lease','backup','budget','duplicate','time'])
def test_same_cycle_proof_fails_closed_on_drift_or_fresh_guard_failure(monkeypatch,tmp_path,fault):
    policy,record,dispatch,current,old=prepared(monkeypatch,tmp_path)
    path=tmp_path/'foundation-history-preflight.json'
    proof=json.loads(path.read_text(encoding='utf8'))
    if fault=='file_missing':path.unlink()
    elif fault=='digest':proof['manifest']['budget']['max_cycles']=999;path.write_text(json.dumps(proof),encoding='utf8')
    elif fault in {'stale','future','run','attempt','policy'}:
        if fault in {'stale','future'}:proof['created_at']=(h.datetime.now(h.timezone.utc)+timedelta(seconds=-361 if fault=='stale' else 1)).isoformat()
        elif fault=='run':proof['run_id']='other'
        elif fault=='attempt':proof['run_attempt']=2
        else:policy['enabled']=False # exercise loader directly below
        path.write_text(json.dumps(proof),encoding='utf8');record['continuation_preflight_sha256']=h.digest(proof)
    elif fault=='old_rerun':old['run_attempt']=2
    elif fault=='old_cost_change':old['updated_at']='2026-10-22T10:01:00Z'
    elif fault=='old_missing':monkeypatch.setattr(h,'pages',lambda *a:[current])
    elif fault=='new_prior':
        original=h.pages;extra=dict(old,id='extra')
        monkeypatch.setattr(h,'pages',lambda q,k:[old,extra,current] if q.startswith('actions/workflows/foundation.yml/runs') else original(q,k))
    elif fault=='rpc':record['rpc_confirmed']=False
    elif fault=='lease':h.check_dispatch_leases.side_effect=ValueError('conflict')
    elif fault=='backup':h.verified_backup.side_effect=ValueError('unverified artifact')
    elif fault=='budget':monkeypatch.setattr(h,'successor_budget',Mock(side_effect=ValueError('budget exhausted')))
    elif fault=='duplicate':
        original=h.pages;child=dict(current,id=2,display_title=h.history_title(policy,'1'))
        monkeypatch.setattr(h,'pages',lambda q,k:[old,current,child] if q.startswith('actions/workflows/foundation.yml/runs') else original(q,k))
    elif fault=='time':
        original=h.gh;clock=[0.0];monkeypatch.setattr(h.time,'monotonic',lambda:clock[0])
        def slow(q):
            if clock[0]+20>h._deadline:raise ValueError('Historical preflight time reserve')
            clock[0]+=36;return original(q)
        monkeypatch.setattr(h,'gh',slow)
    (tmp_path/'foundation-history.json').write_text(json.dumps(record),encoding='utf8')
    if fault=='policy':
        with pytest.raises(ValueError):h.continuation_context(policy,current,[old,current],record,h.datetime.now(h.timezone.utc))
    else:
        try:assert h.continue_once(json.dumps(policy))['state'] in {'FINISHED','YIELD'}
        except (ValueError,FileNotFoundError):pass
    dispatch.assert_not_called()


def test_exact_repair_supplement_preserves_scope_and_reconciled_effect():
    from pathlib import Path
    source=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'));addon=h.continuation_addendum()
    policy=dict(operation_id=source['operation_id'],manifest_path=h.RESUME_MANIFEST,manifest_sha256=h.digest(source),
        execution_addendum_path=h.CONTINUATION_ADDENDUM,execution_addendum_sha256=h.digest(addon),resume_from=addon['resume_from'])
    effective=h.execution_contract(source,policy)
    assert effective['conditional_source_validation_jobs']==source['conditional_source_validation_jobs']
    assert addon['continuation_failure']['standard_confirmations_preserved']==156
    assert addon['resume_from']['run_id']=='40143107288' and addon['resume_from']['root_run_id']=='39982566454'
    assert len(addon['resume_from']['prior_history'])==20 and addon['reconciliation_proofs']==h.RECONCILIATION_FILES
    assert effective['budget']['ocr_pages']==0 and addon['max_cycles']==76
    assert 280+105+76*8==993
    assert h.digest(source)=='d0d8b54ca360bf18a00e72c0b3104adfd0db033b5eac6a88bdef8b67890d8b4c'


def test_reuses_completed_parent_cost_and_receipt_but_rereads_current_job(monkeypatch,tmp_path):
    policy,record,dispatch=dispatch_environment(monkeypatch,tmp_path)
    manifest=h.execution_contract(h.load_manifest(policy),policy)
    parent=dict(run_record('1'),created_at='2026-10-22T09:00:00Z',display_title=h.history_title(policy,'root'))
    current=dict(parent,id=2,status='in_progress',created_at='2026-10-22T10:00:00Z',display_title=h.history_title(policy,'1'))
    prior_receipt=deepcopy(record);prior_receipt.update(parent_run_id=None,lineage=[])
    cap=manifest['budget']['max_billed_actions_minutes']
    prior_receipt['remaining_after_reservation']=cap-112-8
    record.update(run_id='2',parent_run_id='1',lineage=['1'],confirmed_prior_minutes=118,remaining_after_reservation=cap-118-8)
    monkeypatch.setenv('GITHUB_RUN_ID','2');monkeypatch.setenv('HISTORY_PARENT','1')
    record['continuation_preflight_sha256']=h.save_continuation_context(policy,manifest,current,[parent],{'1':prior_receipt},{'1':[job_record()]})
    record['continuation_preflight_proof']=json.loads((tmp_path/'foundation-history-preflight.json').read_text(encoding='utf8'))
    (tmp_path/'foundation-history.json').write_text(json.dumps(record),encoding='utf8')
    active=dict(job_record(),status='in_progress',conclusion='',started_at='2026-10-22T10:00:00Z',completed_at=None)
    calls=[]
    def pages(q,key):
        calls.append(q)
        if q.startswith('actions/workflows/foundation.yml/runs'):return [parent,current]
        if q=='actions/runs/2/jobs?filter=all':return [active]
        if '/jobs?' in q:raise AssertionError('Completed cost downloaded again')
        return []
    monkeypatch.setattr(h,'pages',pages)
    monkeypatch.setattr(h,'gh',lambda q:current if q=='actions/runs/2' else {'workflow_runs':[dict(head_sha='commit',head_branch='main')]})
    monkeypatch.setattr(h,'resume_budget',Mock(side_effect=AssertionError('Repeated carried history proof')))
    monkeypatch.setattr(h,'load_receipt',Mock(side_effect=AssertionError('Repeated completed parent artifact')))
    out=h.continue_once(json.dumps(policy))
    assert out['confirmed_prior_minutes']==118
    assert 'actions/runs/2/jobs?filter=all' in calls
    dispatch.assert_called_once()


def test_dispatch_itself_always_keeps_full_confirmation_reserve(monkeypatch,tmp_path):
    policy,_,dispatch,_,_=prepared(monkeypatch,tmp_path)
    clock=[0.0];monkeypatch.setattr(h.time,'monotonic',lambda:clock[0])
    h.check_dispatch_leases.side_effect=lambda:clock.__setitem__(0,41)
    with pytest.raises(ValueError,match='dispatch confirmation time reserve'):h.continue_once(json.dumps(policy))
    dispatch.assert_not_called()


def test_receipts_preserve_original_hash_without_recursive_proof_growth(monkeypatch,tmp_path):
    policy,record,_,current,old=prepared(monkeypatch,tmp_path)
    original=deepcopy(record)
    h.save_continuation_context(policy,h.load_manifest(policy),current,[old],{'parent':record},{})
    proof=json.loads((tmp_path/'foundation-history-preflight.json').read_text(encoding='utf8'))
    assert record==original
    assert proof['receipt_sha256']['parent']==h.digest(original)
    assert 'continuation_preflight_proof' not in proof['receipts']['parent']
    assert proof['receipts']['parent']['approved_jobs']==original['approved_jobs']
