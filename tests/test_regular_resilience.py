"""Regular-only regressions; no external HTTP, DB writes or workflow dispatch."""
import json
import signal
import os
import shutil
import subprocess
from copy import deepcopy
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
import runtime
import run_sync
import run_foundation


def response(status=200,body=None):
    r=requests.Response();r.status_code=status;r.url='https://db.test/rest/v1/test'
    r._content=json.dumps(body).encode();r.headers['Content-Type']='application/json'
    return r


@pytest.fixture
def regular(monkeypatch):
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test-only')
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true')
    monkeypatch.setenv('PSP_PROCESSING_ENABLED','true')
    monkeypatch.delenv('PSP_HISTORICAL_COMPLETION_POLICY',raising=False)
    monkeypatch.delenv('HISTORY_OPERATION',raising=False)
    monkeypatch.setattr(runtime.time,'sleep',lambda _:None)


@pytest.mark.parametrize('status',[402,429,502,503,504])
def test_database_unavailability_latches_without_retry_or_further_source_io(monkeypatch,regular,status):
    transport=Mock(return_value=response(status));monkeypatch.setattr(requests.sessions.Session,'request',transport)
    with runtime.regular_io():
        with pytest.raises(runtime.DatabaseUnavailable):runtime.get_all('https://db.test','fake','psp_cases?select=id')
        with pytest.raises(runtime.DatabaseUnavailable):requests.post('https://db.test/rest/v1/rpc/release_sync_lease')
        with pytest.raises(runtime.DatabaseUnavailable):runtime.source_get('https://www.psp.cz/document')
    assert transport.call_count==1


def test_uncertain_mutation_is_not_replayed(monkeypatch,regular):
    transport=Mock(side_effect=requests.Timeout());monkeypatch.setattr(requests.sessions.Session,'request',transport)
    with runtime.regular_io():
        with pytest.raises(runtime.DatabaseUnavailable) as error:requests.post('https://db.test/rest/v1/rpc/commit')
        assert error.value.uncertain_write
        with pytest.raises(runtime.DatabaseUnavailable):requests.post('https://db.test/rest/v1/rpc/commit')
    assert transport.call_count==1


def test_transient_psp_error_retries_once_then_caches_unchanged_source(monkeypatch,regular):
    source=Mock(side_effect=[requests.Timeout(),response(200,{'source':'fixture'})]);monkeypatch.setattr(runtime,'source_request',source)
    with runtime.regular_io():
        a=runtime.source_get('https://www.psp.cz/document');b=runtime.source_get('https://www.psp.cz/document')
    assert a.content==b.content and source.call_count==2
    assert runtime.STATS['failed']==0 and runtime.STATS['requests']==2


@pytest.mark.parametrize('reader',['fetch','fetch_bytes'])
def test_regular_pn_adapter_does_not_repeat_shared_retry_or_sleep_on_cooldown(monkeypatch,regular,reader):
    import legislative_enrich as enrich
    source=Mock(side_effect=requests.Timeout())
    monkeypatch.setattr(runtime,'source_request',source)
    sleeps=Mock();monkeypatch.setattr(runtime.time,'sleep',sleeps)
    read=getattr(enrich,reader);url='https://www.psp.cz/sqw/ppn.sqw?o=10&ct=115'
    with runtime.regular_io():
        with pytest.raises(runtime.SourceUnavailable) as error:read(url)
        assert isinstance(error.value.__cause__,requests.Timeout)
        assert source.call_count==2
        sleeps.assert_called_once_with(1) # Shared bounded backoff only.
        sleeps.reset_mock()
        with pytest.raises(runtime.SourceUnavailable,match='Source cooldown'):read(url)
        assert source.call_count==2
        sleeps.assert_not_called()


def test_nonregular_pn_adapter_keeps_its_existing_retry_contract(monkeypatch):
    import legislative_enrich as enrich
    monkeypatch.setattr(runtime,'_regular_active',False)
    read=Mock(side_effect=[requests.Timeout(),requests.Timeout(),response(200,{'ok':True})])
    monkeypatch.setattr(enrich,'source_get',read)
    sleeps=Mock();monkeypatch.setattr(enrich.time,'sleep',sleeps)
    assert enrich.fetch('https://www.psp.cz/fixture')
    assert read.call_count==3 and sleeps.call_count==2


def test_pn_registry_failure_details_reach_existing_diagnostic_report(monkeypatch,regular):
    details=[{'print_no':'115','deferral':'cooldown','http_status':None}]
    sync_stages(monkeypatch,{'legislative_enrich':lambda:{
        'pn_register_coverage':{'expected':32,'checked':18,'complete':False},
        'pn_register_failures':details,'pn_inventory':{'state':'STALE'}}})
    assert run_sync.main(['--apply'])==1
    result=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert result['operational_status']=='PARTIAL'
    assert result['stats']['stages'][0]['pn_register_failures']==details
    assert result['stats']['stages'][0]['pn_inventory']['state']=='STALE'


def test_failed_document_cooldown_survives_next_run_but_does_not_fake_fresh_data(monkeypatch,regular):
    source=Mock(return_value=response(404));monkeypatch.setattr(runtime,'source_request',source)
    for _ in range(2):
        with runtime.regular_io():
            with pytest.raises(runtime.SourceUnavailable):runtime.source_get('https://www.psp.cz/missing')
    assert source.call_count==1
    # Time alone may admit a later probe; no immutable/HOLD input is rebound.
    with runtime.cache_db() as db:db.execute('update source_failures set retry_after=0')
    source.return_value=response(200,{'restored':True})
    with runtime.regular_io():assert runtime.source_get('https://www.psp.cz/missing').status_code==200
    assert source.call_count==2


def test_one_http_failure_cooldown_does_not_block_an_independent_url(monkeypatch,regular):
    session=SimpleNamespace(get=Mock(side_effect=[response(404),response(200,{'official':'ok'})]))
    monkeypatch.setattr(runtime,'_source_session',session)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    with runtime.regular_io():
        with pytest.raises(runtime.SourceUnavailable):runtime.source_get('https://www.psp.cz/unavailable')
        assert runtime.source_get('https://www.psp.cz/independent').status_code==200
    assert not runtime._host_failures and session.get.call_count==2


def test_shared_network_circuit_keeps_other_official_host_independent(monkeypatch,regular):
    session=SimpleNamespace(get=Mock(side_effect=[requests.Timeout(),requests.Timeout(),requests.Timeout(),response(200,{'official':'ok'})]),close=Mock())
    monkeypatch.setattr(runtime,'_source_session',session)
    monkeypatch.setattr(requests,'Session',lambda:SimpleNamespace(get=session.get,close=Mock()))
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    with runtime.regular_io():
        for path in ('first','second'):
            with pytest.raises(runtime.SourceUnavailable):runtime.source_get('https://www.psp.cz/'+path)
        assert runtime.source_get('https://public.psp.cz/independent').status_code==200
    assert session.get.call_count==4


def test_source_retry_never_borrows_last_stage_time_reserve(monkeypatch,regular):
    source=Mock(side_effect=requests.Timeout());monkeypatch.setattr(runtime,'source_request',source)
    monkeypatch.setenv('MAX_SYNC_SECONDS','100')
    with runtime.regular_io():
        with pytest.raises(runtime.SourceUnavailable):runtime.source_get('https://www.psp.cz/slow')
    assert source.call_count==1


def test_cooldown_without_new_observation_exponentially_defers_repeated_unavailable_document(monkeypatch,regular):
    source=Mock(return_value=response(404));monkeypatch.setattr(runtime,'source_request',source)
    delays=[]
    for _ in range(3):
        with runtime.regular_io():
            with pytest.raises(runtime.SourceUnavailable):runtime.source_get('https://www.psp.cz/permanent')
        with runtime.cache_db() as db:
            count,after=db.execute('select failures,retry_after from source_failures').fetchone();delays.append(after-runtime.time.time())
            db.execute('update source_failures set retry_after=0')
    assert count==3 and delays[0]>86000 and delays[1]>172000 and delays[2]>345000


def test_one_committee_timeout_preserves_old_programme_and_does_not_block_second_committee(monkeypatch,regular):
    import sync_committee_originals as original
    import reconcile
    monkeypatch.setattr(runtime,'today',lambda:date(2026,11,5))
    monkeypatch.setattr(original,'prague_today',lambda:date(2026,11,5))
    events=[{'id':str(i),'event_date':f'2026-11-0{5+i}','event_type':'výbor','source_url':'https://www.psp.cz/sqw/text/text2.sqw?idd='+str(i)} for i in range(2)]
    old={'id':'old','event_id':'0','title':'Previously verified programme','position':1,'annotation':'Preserve annotation'}
    items={'old':deepcopy(old)};event_writes=[]
    def get(api,key,path):
        if path.startswith('category_rules'):return []
        if path.startswith('agenda_items'):
            return [deepcopy(r) for r in items.values() if r['event_id']==path.split('event_id=eq.')[1]]
        assert path.startswith('events?');return deepcopy(events)
    monkeypatch.setattr(original,'get_json',get)
    def upsert(api,key,table,rows):
        assert table=='events'
        for e in rows:
            expected=next(r for r in events if r['id']==e['id'])
            assert (e['event_date'],e['source_url'])==(expected['event_date'],expected['source_url'])
            event_writes.append(deepcopy(e))
    monkeypatch.setattr(original,'upsert_changed',upsert)
    monkeypatch.setattr(original,'fetch_lines',Mock(side_effect=[requests.Timeout(),['1. Fixture programme']]))
    monkeypatch.setattr(original,'programme',lambda _: [{'position':1,'title':'Fixture'}])
    monkeypatch.setattr(__import__('public_agenda'),'enrich_public_events',lambda *a:None)
    def post(url,**kwargs):
        assert url.endswith('/rpc/reconcile_agenda')
        p=kwargs['json'];assert p['p_event_id']=='1'
        assert all(r['event_id']=='1' for r in p['p_items'])
        items.update({r['id']:deepcopy(r) for r in p['p_items']})
        return SimpleNamespace(raise_for_status=lambda:None)
    monkeypatch.setattr(reconcile.requests,'post',post)
    saves=Mock(wraps=original.replace_items);monkeypatch.setattr(original,'replace_items',saves)
    original.main();assert saves.call_count==1 and saves.call_args.args[2]['id']=='1'
    assert saves.call_args.args[2]['event_date']=='2026-11-06'
    assert items['old']==old and len(items)==2
    assert next(e for e in event_writes if e['id']=='0')['raw']['invitation_status']=='retry'
    assert runtime.STATS['failed']==1


@pytest.mark.parametrize('runner,file',[(run_sync,'last-run.json'),(run_foundation,'foundation-run.json')])
def test_402_before_lease_creates_diagnostic_and_next_invocation_can_recover(monkeypatch,regular,runner,file):
    transport=Mock(return_value=response(402));monkeypatch.setattr(requests.sessions.Session,'request',transport)
    assert runner.main(['--apply'])==1
    data=json.loads((Path(__import__('os').environ['SYNC_STATE_DIR'])/file).read_text())
    assert data['operational_status']=='BLOCKED' and data['http_status']==402
    assert transport.call_count==1
    transport.return_value=response(200,True)
    with runtime.regular_io():assert requests.get('https://db.test/rest/v1/probe').status_code==200


def test_regular_foundation_restarts_after_quota_restored_without_a_retry_of_the_failed_request(monkeypatch,regular):
    transport=Mock(return_value=response(402));monkeypatch.setattr(requests.sessions.Session,'request',transport)
    assert run_foundation.main(['--apply'])==1
    processing=Mock(return_value={'status':'completed','diagnostics':{'fixture':'safe bounded result'}})
    monkeypatch.setattr(run_foundation,'execute',processing)
    transport.return_value=response(200,True)
    assert run_foundation.main(['--apply'])==0
    result=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'foundation-run.json').read_text())
    assert result['operational_status']=='COMPLETE' and 'http_status' not in result
    assert processing.call_count==1


@pytest.mark.parametrize('runner,file',[(run_sync,'last-run.json'),(run_foundation,'foundation-run.json')])
def test_summary_handles_missing_and_interrupted_files_offline(regular,runner,file,capsys):
    assert runner.main(['--summary'])==0
    path=Path(__import__('os').environ['SYNC_STATE_DIR'])/file
    assert json.loads(path.read_text())['operational_status']=='FAILED'
    path.write_text(json.dumps({'status':'running','confirmed_fixture':'keep'}))
    assert runner.main(['--summary'])==0
    assert json.loads(path.read_text())['confirmed_fixture']=='keep'
    assert 'incomplete' in capsys.readouterr().out.lower()


def sync_stages(monkeypatch,stages):
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','false')
    monkeypatch.setattr(run_sync,'NORMAL',list(stages))
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda name:SimpleNamespace(main=stages[name]))
    monkeypatch.setattr(run_sync,'rpc',lambda api,key,name,payload:name!='sync_lease_owned')
    monkeypatch.setattr(requests,'post',Mock(return_value=response(201)))


def test_committee_outage_does_not_block_independent_stage_or_turn_partial_green(monkeypatch,regular):
    calls=[]
    def committee():raise runtime.SourceUnavailable('Fixture committee unavailable')
    sync_stages(monkeypatch,{'sync_committee_originals':committee,'sync_senate':lambda:calls.append('senate')})
    assert run_sync.main(['--apply'])==1
    assert calls==['senate']
    data=json.loads((Path(__import__('os').environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert data['status']=='partial' and data['operational_status']=='PARTIAL'


def test_incomplete_pn_register_remains_partial_even_without_transport_error(monkeypatch,regular):
    sync_stages(monkeypatch,{'legislative_enrich':lambda:{'pn_register_coverage':{'complete':False,'expected':3,'checked':2}}})
    assert run_sync.main(['--apply'])==1


@pytest.mark.parametrize('feed_result', ['COMPLETE', 'PARTIAL', 'failed', 'unconfirmed'])
def test_plenary_deferral_is_separate_from_confirmed_feed(monkeypatch, regular, feed_result):
    import short_collect
    import sync_stop_gate as gate

    stages = ['legislative_evidence', 'sync_changes']
    monkeypatch.setattr(run_sync, 'COLLECTION', stages)
    monkeypatch.setattr(runtime, 'STATS', dict(runtime.STATS))
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'workflow_dispatch')
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    monkeypatch.delenv('PSP_SYNC_RESUME_AFTER', raising=False)
    monkeypatch.delenv('PN_RECOVERY_INPUTS', raising=False)
    monkeypatch.setattr(short_collect, 'previous_checkpoint', lambda *_: {})
    checkpoint = {'points': {'point-1': {'read': False}}}

    def plenary(_api, _key, _now, report, *, feed_reserve):
        assert feed_reserve == 20
        runtime.record_failure(requests.ConnectTimeout('Offline transcript'))
        report['unverified']['plenary:point-1'] = 'ConnectTimeout'
        report['checkpoint'].update(plenary=checkpoint, plenary_checked_at='2026-12-10T06:15:00Z')

    def feed():
        if feed_result == 'failed':
            raise runtime.SourceUnavailable('Offline feed read')
        if feed_result == 'unconfirmed':
            error = runtime.DatabaseUnavailable('Unconfirmed feed write')
            error.uncertain_write = True
            raise error
        return {'feed': {'status': feed_result}}

    monkeypatch.setattr(short_collect, 'collect_plenary', plenary)
    sync_stages(monkeypatch, {'legislative_evidence': lambda: None, 'sync_changes': feed})
    rows = []
    for identity in (2, 3):
        monkeypatch.setenv('GITHUB_RUN_ID', str(identity))
        assert run_sync.main(['--mode', 'collect', '--apply']) == 1
        if feed_result == 'unconfirmed':
            assert run_sync.main(['--safety-verdict']) == 1
            requests.post.assert_not_called()
            return
        assert run_sync.main(['--safety-verdict']) == 0
        stored = requests.post.call_args.kwargs['json']
        assert stored['status'] == 'partial'
        assert stored['stats']['coverage_checkpoint']['plenary'] == checkpoint
        rows.append({**stored, 'run_id': stored['stats']['diagnostics']['github_run_id'],
                     'stages': stored['stats']['stages']})

    runs = [{'id': 2}, {'id': 3}]
    if feed_result == 'COMPLETE':
        gate.assess(runs, rows)
        for row in rows:
            receipts = {stage['stage']: stage for stage in row['stages']}
            assert receipts['plenary_live']['status'] == 'partial'
            assert receipts['plenary_live']['failures'] == 1
            assert receipts['plenary_live']['entities_deferred_unverified'] == 1
            assert receipts['sync_changes']['status'] == 'success'
            assert receipts['sync_changes']['failures'] == 0
            assert receipts['sync_changes']['feed']['status'] == 'COMPLETE'
    else:
        gate.assess(runs[:1], rows[:1])
        with pytest.raises(gate.SyncStopped) as stopped:
            gate.assess(runs, rows)
        assert stopped.value.gate_reason == 'two_consecutive_critical_feed_failures'


@pytest.mark.parametrize('stop_at',['pn_documents','sync_calendar','uncertain_write'])
def test_collect_budget_receipt_hands_off_only_confirmed_coverage(monkeypatch,regular,stop_at):
    import short_collect
    import sync_calendar
    from daily_budget import DailyBudgetStop

    verified_day='2026-12-08'
    pending_day='2026-12-09'
    monkeypatch.setenv('GITHUB_EVENT_NAME','workflow_dispatch')
    monkeypatch.delenv('GITHUB_ACTIONS',raising=False)
    monkeypatch.delenv('PSP_SYNC_RESUME_AFTER',raising=False)
    monkeypatch.setenv('PN_RECOVERY_INPUTS','{"mode":"collect","with_pn_content":true}')
    stages=['legislative_enrich','sync_changes','sync_calendar']
    monkeypatch.setattr(run_sync,'MONITORING',stages)
    monkeypatch.setattr(run_sync,'COLLECTION',stages)
    monkeypatch.setattr(run_sync,'previous_stage_reports',lambda *_:[])

    def stop():
        if stop_at=='uncertain_write':
            error=runtime.DatabaseUnavailable('Unconfirmed document write')
            error.uncertain_write=True
            raise error
        runtime._daily_budget.stopped=True
        raise DailyBudgetStop('DAILY_WRITE_ACK_TIME_STOP')

    def enrich():
        runtime.stage_progress().update(confirmed_registers=['47','64'],
            pn_register_pending={'301':{'reason':'host_circuit'}})

    def feed():
        runtime.stage_progress()['feed']={'status':'COMPLETE'}

    def calendar():
        if stop_at=='sync_calendar':
            sync_calendar.main()
        else:
            runtime.stage_progress()['calendar_coverage']={'days_verified':[verified_day],
                                                          'days_unverified':[pending_day]}

    monkeypatch.setattr(sync_calendar,'prague_today',lambda:date.fromisoformat(pending_day))
    monkeypatch.setattr(sync_calendar,'LOOKAHEAD',0)
    monkeypatch.setenv('LOOKBACK_DAYS','0')
    monkeypatch.setattr(sync_calendar,'weeks',lambda *_:[])
    monkeypatch.setattr(sync_calendar,'parse_day',lambda _:[])
    monkeypatch.setattr(sync_calendar,'save_events',lambda *_:stop())
    monkeypatch.setattr(run_sync,'process_daily_documents',lambda **_:stop())
    sync_stages(monkeypatch,dict(zip(stages,(enrich,feed,calendar))))
    saved=[]
    monkeypatch.setattr(requests,'post',lambda url,**kw:(saved.append(kw['json']),response(201))[1])
    monkeypatch.setattr(short_collect,'latest_receipt_field',lambda _a,_k,mode,field:
        saved[-1]['stats'][field] if saved and mode=='collect' else {})

    assert run_sync.main(['--mode','collect','--apply'])==1
    verdict=run_sync.main(['--safety-verdict'])
    if stop_at=='uncertain_write':
        report=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text(encoding='utf8'))
        assert report['uncertain_write'] is True
        assert verdict==1 and not saved
        return
    assert verdict==0 and len(saved)==1
    record=saved[0]
    assert record['status']=='partial'
    assert record['stats']['stages'][1]['feed']['status']=='COMPLETE'
    coverage=record['stats']['coverage_checkpoint']
    assert coverage['registers']==['47','64'] and coverage['register_pending']=={'301':{'reason':'host_circuit'}}
    verified=[] if stop_at=='sync_calendar' else [verified_day]
    assert coverage['calendar']==verified and coverage['calendar_pending']==[pending_day]
    resumed=short_collect.previous_checkpoint('https://db.test','offline')
    assert list(resumed['calendar'])==verified and list(resumed['calendar_pending'])==[pending_day]


def test_interruption_preserves_prior_stage_and_releases_only_owned_lease(monkeypatch,regular):
    def terminate():signal.getsignal(signal.SIGTERM)(signal.SIGTERM,None)
    sync_stages(monkeypatch,{'sync_calendar':lambda:None,'sync_plenary':terminate})
    releases=[];monkeypatch.setattr(run_sync,'rpc',lambda api,key,name,payload:releases.append((name,payload)) or name!='sync_lease_owned')
    assert run_sync.main(['--apply'])==1
    data=json.loads((Path(__import__('os').environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert data['error_type']=='InterruptedError' and data['stats']['stages'][0]['stage']=='sync_calendar'
    assert data['operational_status']=='FAILED'
    release=next(x for x in releases if x[0]=='release_sync_lease')
    assert releases[-1][0]=='sync_lease_owned' and releases[1][1]['p_owner']==release[1]['p_owner']


def test_scoped_incremental_upsert_after_partial_run_never_fetches_entire_table_or_duplicates(monkeypatch,regular):
    stored={};reads=[];writes=[]
    def get(api,key,path):reads.append(path);return list(stored.values())
    def post(url,**kw):
        writes.extend(kw['json']);stored.update({r['id']:r for r in kw['json']});return response(201)
    monkeypatch.setattr(runtime,'get_all',get);monkeypatch.setattr(requests,'post',post)
    row={'id':'one','title':'Confirmed','last_seen_at':'yesterday'}
    with runtime.regular_io():assert runtime.upsert_changed('https://db.test','fake','amendments',[row])==1
    with runtime.regular_io():assert runtime.upsert_changed('https://db.test','fake','amendments',[dict(row,last_seen_at='today')])==0
    assert len(writes)==1 and len(stored)==1 and all('id=in.' in query for query in reads)


def test_regular_foundation_partial_is_nonzero_but_historical_entry_is_untouched(monkeypatch,regular):
    def partial(args):run_foundation.save({'status':'partial'});return 0
    monkeypatch.setattr(run_foundation,'_main',partial)
    assert run_foundation.main(['--apply'])==1
    monkeypatch.setenv('HISTORY_OPERATION','active-historical-completion-20261023')
    monkeypatch.setattr(runtime,'regular_io',lambda:pytest.fail('No historical behavior change'))
    assert run_foundation.main(['--apply'])==0


def test_lease_busy_is_blocked_not_complete_and_does_not_run_stages(monkeypatch,regular):
    monkeypatch.setattr(run_sync,'rpc',lambda api,key,name,payload:1 if name=='monitor_schema_version' else False)
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda _:pytest.fail('No stages without lease'))
    assert run_sync.main(['--apply'])==1


def test_regular_sync_keeps_cleanup_failure_non_green(monkeypatch,regular):
    sync_stages(monkeypatch,{'sync_calendar':lambda:None})
    def rpc(api,key,name,payload):
        if name=='release_sync_lease':raise requests.Timeout()
        return True
    monkeypatch.setattr(run_sync,'rpc',rpc)
    assert run_sync.main(['--apply'])==1
    result=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert result['operational_status']=='FAILED' and result['cleanup_errors'][0]['operation']=='release_sync_lease'


def test_regular_foundation_keeps_completed_work_but_never_claims_complete_after_cleanup_error(monkeypatch,regular):
    def failed_cleanup(args):run_foundation.save({'status':'completed','cleanup_errors':[{'operation':'release_sync_lease'}]});return 1
    monkeypatch.setattr(run_foundation,'_main',failed_cleanup)
    assert run_foundation.main(['--apply'])==1
    result=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'foundation-run.json').read_text())
    assert result['status']=='completed' and result['operational_status']=='FAILED'


def test_regular_sync_reserves_cleanup_time_instead_of_starting_late_stage(monkeypatch,regular):
    later=Mock()
    def first():runtime._started-=421
    sync_stages(monkeypatch,{'sync_calendar':first,'sync_plenary':later})
    monkeypatch.setenv('MAX_SYNC_SECONDS','480')
    assert run_sync.main(['--apply'])==1
    later.assert_not_called()
    result=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert result['operational_status']=='PARTIAL' and result['stats']['stages'][-1]['reason']=='time_reserve'


def test_workflow_opt_in_preserves_historical_converter_branch():
    sync=Path('.github/workflows/sync.yml').read_text();foundation=Path('.github/workflows/foundation.yml').read_text()
    assert "PSP_REGULAR_RESILIENCE: 'true'" in sync
    assert "inputs.history_operation == '' && 'true' || 'false'" in foundation
    historical=foundation.split('if [ -n "$HISTORY_OPERATION" ]; then',1)[1].split('\n          else',1)[0]
    assert 'ensure-document-tools' not in historical and 'apt-get update' not in historical
    assert 'cancel-in-progress: false' in sync


def test_existing_document_tools_skip_apt_entirely(tmp_path):
    git_bash=Path('C:/Program Files/Git/bin/bash.exe')
    bash=str(git_bash) if git_bash.exists() else shutil.which('bash')
    if not bash:pytest.skip('Bash is unavailable; Linux converter check pending')
    tools=tmp_path/'bin';tools.mkdir()
    for name,body in {'pdftotext':'exit 0','antiword':'exit 0','tesseract':'echo ces',
                      'sudo':'echo Unexpected-install >&2; exit 99'}.items():
        file=tools/name;file.write_bytes(('#!/bin/sh\n'+body+'\n').encode());file.chmod(0o755)
    posix=('/'+tools.drive[0].lower()+tools.as_posix()[2:]) if tools.drive else tools.as_posix()
    command='export PATH="'+posix+'":/usr/bin:/bin; bash scripts/ensure-document-tools.sh'
    result=subprocess.run([bash,'-c',command],capture_output=True,text=True,encoding='utf8',errors='replace',timeout=15)
    assert result.returncode==0,result.stderr


@pytest.mark.parametrize('seconds',[None,'300'])
def test_converter_install_budget_is_regular_by_default_and_explicit_for_ci(tmp_path,seconds):
    git_bash=Path('C:/Program Files/Git/bin/bash.exe')
    bash=str(git_bash) if git_bash.exists() else shutil.which('bash')
    if not bash:pytest.skip('Bash is unavailable')
    tools=tmp_path/'bin';tools.mkdir()
    bodies={'pdftotext':'exit 0','antiword':'exit 0',
            'tesseract':'test -f "$TOOLS_STATE" && echo ces',
            'sudo':'touch "$TOOLS_STATE"',
            'timeout':'printf "%s\\n" "$1" > "$TOOLS_LIMIT"; shift; exec "$@"'}
    for name,body in bodies.items():
        file=tools/name;file.write_bytes(('#!/bin/sh\n'+body+'\n').encode());file.chmod(0o755)
    posix=lambda p:('/'+p.drive[0].lower()+p.as_posix()[2:]) if p.drive else p.as_posix()
    limit=tmp_path/'limit';env=dict(os.environ,TOOLS_STATE=posix(tmp_path/'installed'),TOOLS_LIMIT=posix(limit))
    env.pop('DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS',None)
    if seconds:env['DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS']=seconds
    command='export PATH="'+posix(tools)+'":/usr/bin:/bin; bash scripts/ensure-document-tools.sh'
    run=subprocess.run([bash,'-c',command],env=env,capture_output=True,text=True,timeout=15)
    assert run.returncode==0,run.stderr
    assert limit.read_text().strip()==(seconds or '60')+'s'
    env['DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS']='9999'
    assert subprocess.run([bash,'-c',command],env=env,capture_output=True,timeout=15).returncode==2
