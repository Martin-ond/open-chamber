from copy import deepcopy
from datetime import datetime, timezone, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile
import hashlib
import json
import pytest

import foundation_pilot as pilot
from psp_registry import REGISTRY_URL

BASE = Path(__file__).parent/'fixtures/foundation'
NOW = datetime(2026, 9, 24, 13, tzinfo=timezone.utc)


def fixture_fetch(url):
    if url == REGISTRY_URL:
        data = BytesIO()
        with ZipFile(data, 'w') as archive:
            for name in ('tisky.unl', 'tisky_za.unl', 'druh_tisku.unl', 'stavy.unl', 'hist.unl'):
                archive.writestr(name, (BASE/name).read_text(encoding='utf8').encode('cp1250'))
        return SimpleNamespace(content=data.getvalue())
    number = url.rsplit('=', 1)[1]
    return SimpleNamespace(content=(BASE/f'pilot-history{number}.html').read_bytes())


def plan():
    return pilot.prepare(fixture_fetch, NOW.isoformat())


class Store:
    def __init__(self):
        self.tables = {}; self.calls = []
    def rpc(self, name, value):
        self.calls.append(name)
        if name == 'acquire_sync_lease': return True
        if name == 'release_sync_lease': return None
        assert name == 'psp_apply_discovery'
        for table, rows in value['p_payload'].items():
            assert table in pilot.TABLES
            target = self.tables.setdefault(table, {})
            for row in rows: target[row['id']] = deepcopy(row)
    def read(self, query):
        return list(self.tables.get(query.split('?')[0], {}).values())


def test_real_sources_agree_and_all_child_documents_have_two_provenances():
    data = plan(); payload = pilot.bundle(data, NOW.isoformat())
    assert len(data['cases']) == 3 and len(data['documents']) == 12
    assert [len(h['document_ids']) for h in data['histories']] == [5, 1, 6]
    assert {t: len(r) for t, r in payload.items()} == dict(zip(pilot.TABLES, (3,12,4,30,4,6,15)))
    for doc in data['documents']:
        assert len([r for r in payload['psp_source_links'] if r.get('document_id')==doc['id']]) == 2
    assert all(r['state']=='pending' for r in payload['psp_processing_jobs'])
    assert [(c['dimension'],c['status']) for c in payload['psp_coverage_checks'][-2:]] == [('content','unverified'),('interpretation','unverified')]
    manifest=json.loads((BASE/'pilot-manifest.json').read_text())
    for name, metadata in manifest['files'].items():
        assert hashlib.sha256((BASE/name).read_text(encoding='utf8').encode()).hexdigest()==metadata['sha256']


def test_exact_replay_preserves_queue_and_only_uses_approved_rpcs():
    data = plan(); store = Store()
    result = pilot.execute(data, pilot.digest(data), fixture_fetch, store.rpc, store.read, now=NOW)
    assert result['idempotent'] and result['legacy_writes'] is False
    assert result['backlog']['counts'] == {'pending': 15}
    assert store.calls == ['acquire_sync_lease','psp_apply_discovery','psp_apply_discovery','release_sync_lease']


@pytest.mark.parametrize('mode', ['bad_approval','expired','failed_source','changed_source','missing_history'])
def test_invalid_or_changed_source_never_reaches_database(mode):
    data=plan(); fetch=fixture_fetch; now=NOW; approval=pilot.digest(data)
    if mode=='bad_approval':approval='not-approved'
    if mode=='expired':now+=timedelta(days=2)
    if mode=='failed_source':fetch=Mock(side_effect=ValueError('source unavailable'))
    if mode=='changed_source':
        data['cases'][0]['title']='synthetic changed title';approval=pilot.digest(data)
    if mode=='missing_history':
        fetch=lambda url: fixture_fetch(url) if url==REGISTRY_URL else SimpleNamespace(content=b'<html>rejected</html>')
    rpc=Mock(side_effect=AssertionError('No DB calls allowed'))
    with pytest.raises(ValueError):pilot.execute(data,approval,fetch,rpc,Mock(),now=now)
    rpc.assert_not_called()


def test_truncated_db_response_stops_before_replay_and_releases_lease():
    data=plan();store=Store()
    with pytest.raises(ValueError,match='identity mismatch'):
        pilot.execute(data,pilot.digest(data),fixture_fetch,store.rpc,lambda _:[],now=NOW)
    assert store.calls==['acquire_sync_lease','psp_apply_discovery','release_sync_lease']


def test_busy_lease_cannot_write_or_release_another_owner():
    data=plan();rpc=Mock(return_value=False)
    with pytest.raises(RuntimeError,match='lease busy'):
        pilot.execute(data,pilot.digest(data),fixture_fetch,rpc,Mock(),now=NOW)
    assert rpc.call_count==1


@pytest.mark.parametrize('table,row', [('events', {'id':'unexpected'}),
    ('psp_documents', {'id':'extra'}), ('psp_document_versions', {'id':'extra'})])
def test_post_write_legacy_or_extra_foundation_entity_blocks_replay(table,row):
    data=plan();store=Store();original=store.rpc
    def rpc(name,value):
        result=original(name,value)
        if name=='psp_apply_discovery':store.tables.setdefault(table,{})[row['id']]=row
        return result
    with pytest.raises(ValueError):
        pilot.execute(data,pilot.digest(data),fixture_fetch,rpc,store.read,now=NOW)
    assert store.calls.count('psp_apply_discovery')==1
    assert store.calls[-1]=='release_sync_lease'


def test_existing_foundation_data_aborts_before_first_write():
    data=plan();store=Store();store.tables['psp_cases']={'existing':{'id':'existing'}}
    with pytest.raises(ValueError,match='Unexpected foundation'):
        pilot.execute(data,pilot.digest(data),fixture_fetch,store.rpc,store.read,now=NOW)
    assert store.calls==['acquire_sync_lease','release_sync_lease']


def test_no_io_default_and_global_gate_guard(monkeypatch,capsys):
    assert pilot.main([])==0
    assert json.loads(capsys.readouterr().out)['network'] is False
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true')
    with pytest.raises(ValueError,match='global foundation OFF'):
        pilot.main(['--apply','must-not-be-read.json','--approval-sha256','x'])


def test_budget_expiry_before_lease_is_not_a_partial_write():
    data=plan();rpc=Mock()
    ticks=iter([0,181])
    with pytest.raises(TimeoutError):
        pilot.execute(data,pilot.digest(data),fixture_fetch,rpc,Mock(),clock=lambda:next(ticks),now=NOW)
    rpc.assert_not_called()


def test_pilot_is_manual_only_and_scheduled_backup_cannot_activate_it():
    workflow=Path('.github/workflows/backup.yml').read_text()
    pilot_job=workflow.split('  foundation_pilot:',1)[1]
    assert "github.event_name == 'workflow_dispatch'" in pilot_job
    assert "inputs.operation == 'pilot-c'" in pilot_job
    assert "inputs.approval_sha256 != ''" in pilot_job
    assert "vars.PSP_FOUNDATION_ENABLED != 'true'" in pilot_job
    assert "PSP_FOUNDATION_ENABLED: 'false'" in pilot_job
    assert 'run_sync.py' not in workflow
    assert 'default: backup' in workflow
