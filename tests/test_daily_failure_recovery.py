"""Offline regression for run44763476249; no source or production I/O."""
from datetime import datetime,timezone
import json,time
from pathlib import Path
from unittest.mock import Mock
import pytest
import runtime
import legislative_enrich as enrich

@pytest.mark.parametrize('future',[True,False])
def test_real_sqlite_cooldown_type_contract_and_hydration(monkeypatch,future):
    url='https://www.psp.cz/sqw/text/orig2.sqw?idd=100'
    until=time.time()+(3600 if future else -3600)
    with runtime.cache_db() as db:
        db.execute('create table source_failures (url text primary key, failures integer, retry_after real, reason text)')
        db.execute('insert into source_failures values (?,?,?,?)',(url,1,until,'ConnectTimeout'))
    # The real helper returns a UTC ISO string, not epoch seconds.
    retry=runtime.source_retry_at(url)
    assert isinstance(retry,str) and datetime.fromisoformat(retry).timestamp()==pytest.approx(until)
    extract=Mock(return_value='An exact official source fixture with sufficiently long amendment text.')
    write=Mock();monkeypatch.setattr(enrich,'extract_document_text',extract);monkeypatch.setattr(enrich,'document_info',lambda _: {})
    monkeypatch.setattr(enrich,'upsert',write)
    row={'id':'pn','document_url':url,'metadata':{'provenance':'preserve'}}
    with runtime.regular_io():result=enrich.hydrate_pending('https://db.test','offline',[row],1)
    assert result==(1,0 if future else 1)
    assert extract.call_count==write.call_count==(0 if future else 1)
    with runtime.cache_db() as db:
        assert db.execute('select retry_after from source_failures where url=?',(url,)).fetchone()[0]==until
    assert row=={'id':'pn','document_url':url,'metadata':{'provenance':'preserve'}}

from test_regular_resilience import regular,sync_stages,response
import run_sync


def test_real_cooldown_failure_history_and_lease_are_safe(monkeypatch,regular):
    protected={'analyses':500,'complete':246,'receipts':44,'hold':43,'source_window':'unverified'}
    before=dict(protected);calls=[]
    def broken():
        left='2026-11-20T16:00:00+00:00';right=1795180000.0
        return left>right
    sync_stages(monkeypatch,{'sync_calendar':lambda:calls.append('confirmed_prefix'),
                            'legislative_enrich':broken,'sync_changes':lambda:calls.append('must_not_run')})
    leases=[]
    monkeypatch.setattr(run_sync,'rpc',lambda a,k,name,payload:leases.append((name,payload)) or name!='sync_lease_owned')
    post=Mock(return_value=response(201));monkeypatch.setattr(run_sync.requests,'post',post)
    assert run_sync.main(['--apply'])==1
    saved=json.loads((Path(__import__('os').environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert saved['status']=='failed' and saved['operational_status']=='FAILED'
    assert saved['active_stage']=='legislative_enrich' and saved['error_type']=='TypeError'
    assert "'str' and 'float'"in saved['error_message']
    assert saved['traceback'][-1]['function']=='broken'
    stages=saved['stats']['stages']
    assert [(r['stage'],r['status'])for r in stages]==[('sync_calendar','success'),('legislative_enrich','failed'),('sync_changes','skipped')]
    assert stages[-1]['reason']=='upstream_failure'
    assert post.call_count==1 and post.call_args.kwargs['json']['status']=='partial'
    assert post.call_args.kwargs['json']['stats']['diagnostics']['error_type']=='TypeError'
    assert leases[-2][0]=='release_sync_lease' and leases[-1][0]=='sync_lease_owned'
    assert leases[1][1]==leases[-2][1] # release precisely the acquired owner
    assert calls==['confirmed_prefix'] and protected==before


@pytest.mark.parametrize('message',[
    'Bearer eyJsecret.payload.signature https://user:password@db.test/?apikey=secret',
    'password=secret token=secret',
    'A complete confidential document body '*1000,
    "bad field 'private-content' at postgres://owner:password@db/db",
],ids=['url','credentials','document','dsn'])
def test_untrusted_messages_and_payloads_are_never_logged(message):
    try:raise ValueError(message)
    except ValueError as exc:detail=run_sync.safe_exception(exc)
    assert detail['error_message']=='[redacted untrusted exception message]'
    wire=json.dumps(detail)
    assert 'eyJsecret'not in wire and 'password'not in wire and 'confidential'not in wire
    assert detail['traceback'][-1]['file']=='test_daily_failure_recovery.py'
    assert set(detail['traceback'][-1])=={'file','function','line'}
    assert '\\'not in detail['traceback'][-1]['file']


@pytest.mark.parametrize('uncertain',[False,True])
def test_database_failure_never_creates_reporting_retry(monkeypatch,regular,uncertain):
    error=runtime.DatabaseUnavailable('untrusted request data');error.uncertain_write=uncertain
    def broken():raise error
    sync_stages(monkeypatch,{'legislative_enrich':broken,'sync_changes':lambda:pytest.fail('No later work')})
    post=Mock();monkeypatch.setattr(run_sync.requests,'post',post)
    assert run_sync.main(['--apply'])==1
    assert post.call_count==0
    result=json.loads((Path(__import__('os').environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert result['uncertain_write']==uncertain and result['status']=='blocked'
    assert 'untrusted request data'not in json.dumps(result)


def test_reporting_failure_retains_primary_error_and_releases_lease(monkeypatch,regular):
    def broken():raise TypeError('untrusted payload')
    sync_stages(monkeypatch,{'legislative_enrich':broken})
    leases=[];monkeypatch.setattr(run_sync,'rpc',lambda a,k,name,payload:leases.append(name) or name!='sync_lease_owned')
    post=Mock(side_effect=RuntimeError('report failed'));monkeypatch.setattr(run_sync.requests,'post',post)
    assert run_sync.main(['--apply'])==1
    assert post.call_count==1 and leases[-1]=='release_sync_lease'
    # A failed cleanup is never falsely reported as verified success.
    saved=json.loads((Path(__import__('os').environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert saved['error_type']=='TypeError' and saved['cleanup_errors'][0]['operation']=='save_failure_continuation'


def test_setup_failure_before_first_stage_still_releases_lease(monkeypatch,regular):
    stages={name:lambda:pytest.fail('No phase before history read')for name in run_sync.NORMAL}
    sync_stages(monkeypatch,stages)
    monkeypatch.setattr(run_sync,'previous_stage_reports',Mock(side_effect=ValueError('private request body')))
    leases=[];monkeypatch.setattr(run_sync,'rpc',lambda a,k,name,payload:leases.append(name) or name!='sync_lease_owned')
    assert run_sync.main(['--apply'])==1
    result=json.loads((Path(__import__('os').environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert result['active_stage']=='setup' and result['error_type']=='ValueError'
    assert result['status']=='failed' and len(result['stats']['stages'])==len(stages)
    assert leases[-2:]==['release_sync_lease','sync_lease_owned']
    assert 'private request body'not in json.dumps(result)
