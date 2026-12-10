import json
from unittest.mock import Mock
import pytest
import backup_application as backup

def setup(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','private-test-key')
    rpc=Mock(side_effect=[1,True,None]);monkeypatch.setattr(backup,'rpc',rpc)
    monkeypatch.setattr(backup,'foundation_available',Mock(return_value=False))
    return rpc

def test_backup_requires_stable_data_and_releases_lease(monkeypatch,tmp_path,capsys):
    rpc=setup(monkeypatch)
    calls=0
    def get(*args):
        nonlocal calls
        calls+=1
        return [] if calls<=len(backup.TABLES) else [{'id':'changed-private-data'}]
    monkeypatch.setattr(backup,'get_all',get)
    with pytest.raises(RuntimeError,match='Data changed'):backup.export(tmp_path/'export')
    assert rpc.call_args.args[2]=='release_sync_lease'
    assert not (tmp_path/'export').exists()
    assert 'private' not in capsys.readouterr().out

def test_backup_exports_only_named_application_tables(monkeypatch,tmp_path,capsys):
    setup(monkeypatch)
    read=Mock(return_value=[]);monkeypatch.setattr(backup,'get_all',read)
    folder=tmp_path/'export';backup.export(folder)
    data=json.loads((folder/'application.json').read_text(encoding='utf-8'))
    assert set(data['tables'])==set(backup.TABLES)
    assert data['format_version']==2 and len(data['tables'])==13 and read.call_count==26
    assert 'private-test-key' not in (folder/'application.json').read_text()+capsys.readouterr().out
    assert set(json.loads((folder/'manifest.json').read_text()))=={'application.json','schema.sql','migration.sql'}

def test_busy_lease_does_not_export_or_release_other_owner(monkeypatch,tmp_path):
    rpc=setup(monkeypatch);rpc.side_effect=[1,False]
    read=Mock();monkeypatch.setattr(backup,'get_all',read)
    with pytest.raises(RuntimeError,match='busy'):backup.export(tmp_path/'export')
    read.assert_not_called()
    assert rpc.call_count==2


def test_foundation_backup_includes_all_new_tables_and_sql(monkeypatch,tmp_path):
    setup(monkeypatch)
    monkeypatch.setattr(backup,'foundation_available',Mock(return_value=True))
    read=Mock(return_value=[]);monkeypatch.setattr(backup,'get_all',read)
    monkeypatch.setattr(backup,'heavy_export',Mock(return_value=([],{})))
    verify=Mock();monkeypatch.setattr(backup,'verify_heavy',verify)
    folder=tmp_path/'export';backup.export(folder)
    data=json.loads((folder/'application.json').read_text(encoding='utf8'))
    assert data['format_version']==2 and len(data['tables'])==25 and read.call_count==46
    assert verify.call_count==2
    assert data['foundation_schema']==backup.FOUNDATION
    assert set(backup.FOUNDATION['migrations'])<=set(json.loads((folder/'manifest.json').read_text()))
    heavy=[c for c in read.call_args_list if c.args[2].startswith('psp_amendments?')]
    assert len(heavy)==0
    assert all(not c.kwargs for c in read.call_args_list if not c.args[2].startswith('psp_amendments?'))


def test_heavy_backup_pagination_preserves_every_row_even_with_server_cap(monkeypatch):
    import runtime
    rows=[{'id':str(i),'source_metadata':{'audit':{'evidence':'preserved'}}} for i in range(127)]
    calls=[]
    def get(url,**kw):
        params=dict(kw['params']);calls.append(params)
        assert params['limit']==50 and kw['timeout']==40
        start=params['offset']
        return Mock(json=lambda:rows[start:start+min(params['limit'],37)],raise_for_status=lambda:None)
    monkeypatch.setattr(runtime.requests,'get',get)
    assert backup.read_table('https://db.test','secret','psp_amendments','id','export')==rows
    assert [p['offset'] for p in calls]==[0,37,74,111,127]


def test_backup_http_diagnostics_redact_body_and_credential(monkeypatch,capsys):
    import requests
    response=requests.Response();response.status_code=500
    response._content=b'{"code":"57014","message":"private-source-data secret-key"}'
    monkeypatch.setattr(backup,'get_all',Mock(side_effect=requests.HTTPError('private-error',response=response)))
    with pytest.raises(requests.HTTPError):backup.read_table('https://db.test','secret-key','psp_amendments','id','export')
    output=capsys.readouterr().out
    assert '57014' in output and '500' in output and 'psp_amendments' in output
    assert 'private' not in output and 'secret-key' not in output


def test_schema_probe_never_treats_auth_or_server_failure_as_legacy(monkeypatch):
    import requests
    response=requests.Response();response.status_code=403;response._content=b'{}'
    monkeypatch.setattr(backup.requests,'get',Mock(return_value=response))
    with pytest.raises(requests.HTTPError):backup.foundation_available('https://db.test','test-only')
    response.status_code=404;response._content=b'{"code":"PGRST205"}'
    assert backup.foundation_available('https://db.test','test-only') is False
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true')
    with pytest.raises(RuntimeError):backup.foundation_available('https://db.test','test-only')
