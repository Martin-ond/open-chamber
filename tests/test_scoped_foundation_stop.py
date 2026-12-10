"""Exercise scoped runner -> real worker loop -> RPC confirmation boundary."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

import run_foundation as runner
from foundation_worker import Store, Worker


def test_regular_selection_excludes_stopped_case_discovery_across_revisions_only():
    rows = [dict(id=f'{case}-{revision}-{kind}', case_id=f'psp:10:print:{case}',
        job_type=kind, state='pending', available_at='2026-10-19', enqueued_at='2026-10-19')
        for case in (189, 222, 341) for revision in ('old', 'new')
        for kind in ('discover_case', 'discover_document')]
    before = deepcopy(rows)
    selected = Store(None, lambda _: rows).eligible({'discover_case', 'discover_document'}, '2026-10-19')
    assert set(selected) == {r['id'] for r in rows if r['job_type']=='discover_document' or r['case_id']=='psp:10:print:341'}
    assert rows == before  # No rewriting retry/provenance/history to exclude work.


def test_regular_selection_retains_exact_version_holds_across_job_revisions():
    from foundation_worker import HELD_INTERPRETATION_VERSIONS, MAX_DISCOVERY_RPC_BYTES
    assert len(HELD_INTERPRETATION_VERSIONS) == 8
    rows = [dict(id=f'{version}-{revision}', job_type='interpret_document',
        payload={'version_id': version}, state='retry', available_at='2026-10-19',
        enqueued_at='2026-10-19', document_id='same-document')
        for version in HELD_INTERPRETATION_VERSIONS for revision in ('old', 'new')]
    # Same document/new immutable version and other work remain eligible.
    allowed = [dict(rows[0], id='new-version', payload={'version_id': 'other-version'}),
        dict(rows[0], id='extract', job_type='extract_document')]
    rows += allowed
    before = deepcopy(rows)
    selected = Store(None, lambda _: rows).eligible({'interpret_document', 'extract_document'}, '2026-10-19')
    assert set(selected) == {'new-version', 'extract'}
    assert rows == before
    assert MAX_DISCOVERY_RPC_BYTES == 750_000


@pytest.mark.parametrize('job_type', ['discover_case', 'discover_document'])
def test_discovery_size_uses_exact_requests_wire_body_and_keeps_payload(monkeypatch, job_type):
    import foundation_worker
    payload = {'psp_amendment_metadata_deltas': [{'id': 'pn', 'changes': {'text': 'Příloha'},
        'expected': {'text': {'present': True, 'value': 'old'}}, 'audit_append': {'old': 'preserved'}}]}
    current = dict(id='job', job_type=job_type, lease_owner='owner')
    before = deepcopy(payload)
    args = dict(p_job='job', p_owner='owner', p_payload=payload, p_finish=True)
    wire = requests.Request('POST', 'https://example.invalid', json=args).prepare().body
    rpc = Mock(return_value=True)
    store = Store(rpc, None)
    monkeypatch.setattr(foundation_worker, 'MAX_DISCOVERY_RPC_BYTES', len(wire)-1)
    with pytest.raises(foundation_worker.Blocked, match='discovery_rpc_size_limit_exceeded'):
        store.commit(current, payload)
    rpc.assert_not_called()
    assert store.write_metrics == [] and payload == before
    monkeypatch.setattr(foundation_worker, 'MAX_DISCOVERY_RPC_BYTES', len(wire))
    assert store.commit(current, payload) is True
    rpc.assert_called_once_with('psp_apply_processing_delta', args)
    assert store.write_metrics[0]['payload_bytes'] == len(wire)
    assert payload == before


class ScopedMemory(Store):
    def __init__(self, failure=None):
        self.jobs = {identity: dict(id=identity, case_id='case', document_id=identity,
            job_type='extract_document', input_version='input', scope_id='scope',
            state='pending', attempts=0, available_at=0, payload={}, lease_owner=None)
            for identity in ('first', 'fault', 'next', 'outside')}
        self.claims = []
        self.events = []
        self.writes = {}
        self.failure = failure
        self.now = 0
        super().__init__(self.call, lambda _: pytest.fail('Unexpected read'))

    def one(self, table, identity):
        assert table == 'psp_processing_jobs'
        return deepcopy(self.jobs[identity])

    def call(self, name, args):
        self.events.append((name,deepcopy(args)))
        if name == 'psp_claim_scoped_job':
            for identity in args['p_ids']:
                row = self.jobs[identity]
                if row['state'] in ('pending','retry') and row['available_at'] <= self.now and row['job_type'] in args['p_types']:
                    row.update(state='running', lease_owner=args['p_owner'], attempts=row['attempts']+1)
                    self.claims.append(identity)
                    return [deepcopy(row)]
            return []
        if name == 'psp_apply_processing':
            identity = args['p_job']
            assert self.jobs[identity]['lease_owner'] == args['p_owner']
            if identity == 'fault' and self.failure:
                return self.failure()
            self.writes[identity] = deepcopy(args['p_payload'])
            self.jobs[identity].update(state='completed', lease_owner=None)
            return True
        if name == 'psp_fail_processing':
            row = self.jobs[args['p_id']]
            assert row['lease_owner'] == args['p_owner']
            row.update(state=args['p_state'], last_error_code=args['p_error_code'], lease_owner=None)
            if args['p_state'] == 'retry':
                row['available_at'] = self.now + min(86400, 60 * 2**min(row['attempts'],10))
            return True
        raise AssertionError(name)


class BoundaryWorker(Worker):
    def extract_document(self, current):
        # Keep the actual claim/commit/exception loop; isolate extraction parsing.
        if current['id'] == 'fault' and getattr(self.store, 'source_outage', False):
            self.get('https://www.psp.cz/sqw/text/orig2.sqw?idd=1')
        if current['id'] == 'next' and getattr(self.store, 'advance_past_first_retry', False):
            self.store.now = 121
        self.store.commit(current, {'psp_document_versions': [{'id': current['id']}]})


def test_oversize_discovery_is_blocked_and_next_independent_job_can_complete():
    import foundation_worker
    store = ScopedMemory()
    store.jobs['fault']['job_type'] = store.jobs['next']['job_type'] = 'discover_case'
    class DiscoveryBoundary(Worker):
        def discover_case(self, current):
            text = 'x' * foundation_worker.MAX_DISCOVERY_RPC_BYTES if current['id']=='fault' else 'small'
            self.store.commit(current, {'psp_documents': [{'id': current['id'], 'text': text}]})
    before = deepcopy(store.jobs['outside'])
    result = DiscoveryBoundary(store, Mock(), seconds=30).run(job_ids=['fault', 'next'], stop_on_technical=True)
    assert store.claims == ['fault', 'next']
    assert store.jobs['fault']['state'] == 'blocked'
    assert store.jobs['fault']['last_error_code'] == 'discovery_rpc_size_limit_exceeded'
    assert store.jobs['fault']['lease_owner'] is None
    assert set(store.writes) == {'next'}
    assert store.jobs['outside'] == before
    assert not result['technical_errors']
    DiscoveryBoundary(store, Mock(), seconds=30).run(job_ids=['fault'])
    assert store.claims == ['fault', 'next']  # No unchanged automatic retry.


@pytest.mark.parametrize('failure_kind', ['empty', 'http500', 'timeout', 'invalid_json'])
def test_unconfirmed_rpc_stops_even_without_scoped_stop_option(failure_kind):
    from rpc_response import InvalidRPCResponse
    failures = {'empty': lambda: None, 'http500': http_500,
        'timeout': raising(requests.Timeout('RPC timeout')),
        'invalid_json': raising(InvalidRPCResponse('Invalid RPC JSON'))}
    store = ScopedMemory(failures[failure_kind])
    result = BoundaryWorker(store, Mock(), seconds=30).run(job_ids=['first', 'fault', 'next'])
    assert store.claims == ['first', 'fault']
    assert set(store.writes) == {'first'}
    assert result['technical_errors']


def scoped_execute(monkeypatch, store, **kwargs):
    monkeypatch.setattr(runner, 'synchronize', lambda *a, **k: pytest.fail('No registry refresh for content'))
    monkeypatch.setattr(runner, 'schedule', lambda *a, **k: pytest.fail('No watchdog'))
    monkeypatch.setattr(runner, 'record', lambda *a, **k: {'failed_jobs': [], 'runtime': k['metrics']})
    return runner.execute(Mock(), store, kwargs.pop('fetch', Mock()),
        bootstrap_drain=True, content_phase='content',
        content_job_ids=['first', 'fault', 'next'], worker_factory=BoundaryWorker, **kwargs)


def http_500():
    response = requests.Response()
    response.status_code = 500
    raise requests.HTTPError('Synthetic database HTTP 500', response=response)


def raising(error):
    def fail():
        raise error
    return fail


@pytest.mark.parametrize('failure', [
    http_500,
    lambda: None,
    lambda: False,
    raising(ValueError('Stale amendment metadata delta')),
    raising(RuntimeError('Audit entry conflict')),
    raising(ValueError('Provenance identity conflict')),
], ids=['rpc-http-500', 'rpc-empty', 'rpc-false', 'cas', 'integrity', 'provenance'])
def test_scoped_batch_stops_before_claiming_next_and_retains_prior_commits(monkeypatch, failure):
    store = ScopedMemory(failure)
    result = scoped_execute(monkeypatch, store)
    assert store.claims == ['first', 'fault']
    assert set(store.writes) == {'first'}
    assert store.jobs['first']['state'] == 'completed'
    assert store.jobs['fault']['state'] == 'running'
    assert store.jobs['fault']['lease_owner'] is not None
    assert result['uncertain_write'] is True
    assert not any(e[0]=='psp_fail_processing'for e in store.events)
    assert store.jobs['next']['state'] == store.jobs['outside']['state'] == 'pending'
    assert store.jobs['next']['attempts'] == store.jobs['outside']['attempts'] == 0
    assert all(not j['lease_owner']for k,j in store.jobs.items()if k!='fault')
    assert result['status'] == 'failed' and runner.exit_code(result) == 1
    assert result['diagnostics']['runtime']['processing']['technical_errors']
    assert [w['confirmed'] for w in store.write_metrics] == [True, False]


def test_source_outage_keeps_retry_and_allows_other_explicit_independent_jobs(monkeypatch):
    store = ScopedMemory()
    store.source_outage = True
    def fetch(_):
        raise requests.Timeout('Synthetic PSP source outage')
    result = scoped_execute(monkeypatch, store, fetch=fetch)
    assert store.claims == ['first', 'fault', 'next']
    assert set(store.writes) == {'first', 'next'}
    assert store.jobs['fault']['state'] == 'retry'
    assert store.jobs['fault']['last_error_code'] == 'Timeout'
    assert store.jobs['fault']['attempts'] == 1
    assert store.jobs['fault']['available_at'] == 120
    assert store.jobs['outside']['state'] == 'pending'
    assert not result['diagnostics']['runtime']['processing']['technical_errors']


def test_standard_source_retry_can_only_reenter_after_existing_deadline(monkeypatch):
    store = ScopedMemory()
    store.source_outage = store.advance_past_first_retry = True
    def fetch(_):
        raise requests.Timeout('Synthetic PSP source outage')
    result = scoped_execute(monkeypatch, store, fetch=fetch, clock=lambda: store.now)
    assert store.claims == ['first', 'fault', 'next', 'fault']
    assert store.jobs['fault']['attempts'] == 2
    assert store.jobs['fault']['available_at'] == 361
    assert store.jobs['outside']['attempts'] == 0
    assert not result['diagnostics']['runtime']['processing']['technical_errors']


def test_normal_foundation_does_not_enable_scoped_stop(monkeypatch):
    monkeypatch.setattr(runner, 'synchronize', lambda *a, **k: {'publication_error': None})
    monkeypatch.setattr(runner, 'schedule', lambda *a, **k: {})
    monkeypatch.setattr(runner, 'record', lambda *a, **k: {'failed_jobs': []})
    factory = Mock()
    factory.return_value.run.return_value = {'technical_errors': []}
    runner.execute(Mock(), SimpleNamespace(), Mock(), worker_factory=factory)
    factory.return_value.run.assert_called_once_with()


@pytest.mark.parametrize('failure', [http_500, lambda: None,
    raising(ValueError('Provenance identity conflict'))], ids=['http-500', 'unconfirmed', 'provenance'])
def test_scoped_technical_stop_still_saves_result_and_releases_main_lease(monkeypatch, failure):
    import bootstrap_io
    import foundation_extract
    import run_sync
    import runtime
    store = ScopedMemory(failure)
    rpc_calls = []
    saved = []
    pruned = []
    for key, value in {'PSP_FOUNDATION_ENABLED': 'true', 'PSP_PROCESSING_ENABLED': 'true',
        'SUPABASE_URL': 'https://example.invalid', 'SUPABASE_SERVICE_ROLE_KEY': 'test-only'}.items():
        monkeypatch.setenv(key, value)
    def rpc(api, key, name, args):
        assert name in ('acquire_sync_lease', 'release_sync_lease')
        rpc_calls.append((name, args['p_owner']))
        return True
    monkeypatch.setattr(run_sync, 'rpc', rpc)
    monkeypatch.setattr(bootstrap_io, 'CachedStore', lambda api: store)
    monkeypatch.setattr(runner, 'Worker', BoundaryWorker)
    # execute's default factory was bound at import; inject the real loop explicitly.
    execute = runner.execute
    monkeypatch.setattr(runner, 'execute', lambda *a, **k: execute(*a, **k, worker_factory=BoundaryWorker))
    monkeypatch.setattr(runner, 'synchronize', lambda *a, **k: pytest.fail('No source synchronization'))
    monkeypatch.setattr(runner, 'schedule', lambda *a, **k: pytest.fail('No watchdog'))
    monkeypatch.setattr(runner, 'record', lambda *a, **k: {'failed_jobs': [], 'runtime': k['metrics']})
    monkeypatch.setattr(foundation_extract, 'ocr_available', lambda: False)
    monkeypatch.setattr(runner, 'save', lambda value: saved.append(deepcopy(value)))
    monkeypatch.setattr(runtime, 'prune_cache', lambda: pruned.append(True))
    assert runner.main(['--apply', '--bootstrap-drain', '--content-phase', 'content',
        '--content-job-ids', '["first","fault","next"]']) == 1
    assert [n for n, _ in rpc_calls] == ['acquire_sync_lease', 'release_sync_lease']
    assert rpc_calls[0][1] == rpc_calls[1][1]
    assert pruned == [True]
    assert saved[-1]['status'] == 'failed' and saved[-1]['cleanup_errors'] == []
    assert store.claims == ['first', 'fault'] and set(store.writes) == {'first'}


def test_uncertain_rpc_does_not_write_global_reporting_scope(monkeypatch):
    store=ScopedMemory(lambda:None)
    monkeypatch.setattr(runner,'record',lambda *a,**k:pytest.fail('No reporting mutation after uncertain RPC'))
    result=runner.execute(Mock(),store,Mock(),bootstrap_drain=True,content_phase='content',
        content_job_ids=['first','fault','next'],worker_factory=BoundaryWorker)
    assert result['status']=='failed' and result['uncertain_write']
    assert result['diagnostics']['scope']=='uncertain_write_stop'
    assert store.claims==['first','fault'] and set(store.writes)=={'first'}
    assert not any(e[0]=='psp_fail_processing'for e in store.events)
