"""Admission evidence is complete, bounded, fresh and never retried."""
from copy import deepcopy
import json
import threading
from unittest.mock import Mock

import pytest
import foundation_history as h
from test_foundation_history import configuration, run_record, receipt


def runs(count):
    return [run_record(str(i)) for i in range(count)]


def test_slow_completed_reads_leave_room_for_fresh_guards(monkeypatch):
    # 24 independent 2s responses: sequential admission spends 48s here alone.
    # Six bounded waves spend 12s, retaining all pages and the 20s reserve.
    clock=[15.0]
    barrier=threading.Barrier(4,action=lambda:clock.__setitem__(0,clock[0]+2))
    calls=[];lock=threading.Lock()
    def response(command,**kwargs):
        assert kwargs['timeout']==20
        with lock:calls.append(command[-1])
        barrier.wait(timeout=5)
        return json.dumps({'jobs':[{'evidence':command[-1]}]})
    monkeypatch.setattr(h.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(h,'_deadline',60)
    monkeypatch.setattr(h.subprocess,'check_output',response)
    evidence=h.completed_job_reads(runs(24))
    assert len(evidence)==len(set(calls))==24 and clock[0]==27
    # Still perform uncached time-sensitive checks; do not consume the reserve.
    clock[0]+=10
    assert clock[0]+20<=h._deadline
    assert 15+24*2+10>60


def test_insufficient_reserve_sends_no_request_and_never_retries(monkeypatch):
    network=Mock()
    monkeypatch.setattr(h,'_deadline',60)
    monkeypatch.setattr(h.time,'monotonic',lambda:40.001)
    monkeypatch.setattr(h.subprocess,'check_output',network)
    with pytest.raises(ValueError,match='Historical preflight time reserve'):
        h.completed_job_reads(runs(8))
    network.assert_not_called()


@pytest.mark.parametrize('state',['in_progress','queued'])
def test_mutable_or_duplicate_evidence_is_rejected_before_read(monkeypatch,state):
    network=Mock();monkeypatch.setattr(h,'pages',network)
    with pytest.raises(ValueError):h.completed_job_reads([dict(run_record(),status=state)])
    with pytest.raises(ValueError):h.completed_job_reads([run_record(),run_record()])
    network.assert_not_called()


@pytest.mark.parametrize('error',[ValueError('Historical preflight time reserve'),TimeoutError('read timed out'),ValueError('Unconfirmed RPC')])
def test_admission_error_stops_before_history_or_dispatch(monkeypatch,tmp_path,error):
    manifest,policy,_=configuration()
    current=dict(run_record('2'),created_at='2026-10-22T06:21:00Z')
    previous=run_record('1');record=receipt()
    monkeypatch.setenv('GITHUB_RUN_ID','2');monkeypatch.setenv('GITHUB_SHA','commit')
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path))
    monkeypatch.setattr(h,'load_manifest',lambda _:deepcopy(manifest))
    monkeypatch.setattr(h,'validate',lambda *args:None)
    monkeypatch.setattr(h,'execution_contract',lambda m,p:m)
    monkeypatch.setattr(h,'gh',lambda q:current if q=='actions/runs/2' else {'workflow_runs':[current]})
    def pages(query,key):
        if query.startswith('actions/workflows/'):return [previous,current]
        raise error
    reader=Mock(side_effect=pages);monkeypatch.setattr(h,'pages',reader)
    monkeypatch.setattr(h,'load_receipt',lambda *args:record)
    history=Mock();dispatch=Mock();monkeypatch.setattr(h,'History',history);monkeypatch.setattr(h,'gh_post',dispatch)
    with pytest.raises(type(error),match=str(error)):
        h.prepare(json.dumps(policy))
    assert sum(call.args[0].startswith('actions/runs/1/jobs') for call in reader.call_args_list)==1
    history.assert_not_called();dispatch.assert_not_called()
    assert not (tmp_path/'foundation-history-preflight.json').exists()


def test_completed_read_results_are_fresh_on_next_admission(monkeypatch):
    reader=Mock(side_effect=lambda q,k:[{'revision':reader.call_count}])
    monkeypatch.setattr(h,'pages',reader)
    first=h.completed_job_reads(runs(2));second=h.completed_job_reads(runs(2))
    assert reader.call_count==4 and first!=second


def test_duplicate_receipt_read_is_local_only_and_original_guard_remains(monkeypatch):
    original=dict(state='STOP',rpc_confirmed=False,lease_released=True,
                  operation_id='op',manifest_sha256='m',approved_jobs={})
    confirmed=dict(state='READY',rpc_confirmed=True,lease_released=True,approved_jobs={})
    policy=dict(operation_id='op',manifest_sha256='m',execution_commit='commit',
                execution_addendum_path=h.CONTINUATION_ADDENDUM,
                resume_from=dict(approved_jobs_sha256=h.digest({}),prior_history=[],operation_started_at='2026-10-22T00:00:00Z',
                                 confirmed_failure_receipts={h.CONTINUATION_PARENT:h.digest(confirmed)},confirmed_continuation_failure_receipts={}))
    manifest=dict(conditional_source_validation_jobs=[],budget=dict(preparation_ci_minutes_reserved_conservatively=280,max_cycles=76))
    monkeypatch.setattr(h,'RECONCILED_RECEIPT',h.digest(original));monkeypatch.setattr(h,'CONTINUATION_RECEIPT',h.digest(confirmed))
    reader=Mock(side_effect=lambda identity,*args:deepcopy(original if identity==h.RECONCILED_PARENT else confirmed))
    monkeypatch.setattr(h,'load_receipt',reader);monkeypatch.setattr(h,'verify_reconciled_effect',Mock())
    monkeypatch.setattr(h,'validate_descendants',Mock());monkeypatch.setattr(h,'pages',lambda *args:[])
    for _ in range(2):
        # The intentionally wrong approved-set digest MUST still stop admission.
        with pytest.raises(ValueError,match='Exact productive continuation predecessor missing'):
            h.reconciled_resume_budget(deepcopy(manifest),policy,'2026-10-23T00:00:00Z')
    assert sum(call.args[0]==h.CONTINUATION_PARENT for call in reader.call_args_list)==2
