from unittest.mock import Mock
import pytest
from processing_queue import make_job, ProcessingQueue


def test_enqueue_identity_is_stable_and_version_sensitive():
    a = make_job('scope', 'document', 'doc', 'extract', 'hash1', now='2026-09-01T00:00:00Z')
    b = make_job('scope', 'document', 'doc', 'extract', 'hash1')
    c = make_job('scope', 'document', 'doc', 'extract', 'hash2')
    assert a['id'] == b['id'] != c['id']
    assert a['state'] == 'pending'


def test_budget_and_failure_are_visible_without_sensitive_exception_text():
    job = {'id': 'job', 'lease_owner': 'owner', 'job_type': 'extract'}
    rpc = Mock(side_effect=[[job], True])
    queue = ProcessingQueue(rpc)
    def fail(_):
        raise ValueError('private request details')
    assert queue.process(0, {'extract': fail}) == 0
    rpc.assert_not_called()
    assert queue.process(1, {'extract': fail}) == 1
    assert rpc.call_args.args == ('psp_finish_job', {'p_id': 'job', 'p_owner': 'owner', 'p_state': 'retry', 'p_error_code': 'ValueError'})


def test_stale_owner_cannot_report_success():
    with pytest.raises(RuntimeError, match='lease lost'):
        ProcessingQueue(Mock(return_value=False)).finish({'id': 'job', 'lease_owner': 'old'}, 'completed')


def test_evidence_worker_retries_without_saving_partial_replacement(monkeypatch):
    import legislative_evidence as evidence
    job = {'id': 'job', 'case_id': 'case', 'lease_owner': 'owner', 'job_type': 'case_evidence'}
    rpc = Mock(side_effect=[[job], True])
    save = Mock()
    monkeypatch.setattr(evidence, 'collect', Mock(side_effect=ValueError('source incomplete')))
    evidence.process_evidence_jobs(ProcessingQueue(rpc), Mock(return_value={'metadata': {'known': True}}), save, 1)
    save.assert_not_called()
    assert rpc.call_args.args[1]['p_state'] == 'retry'
