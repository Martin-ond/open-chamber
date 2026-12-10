from types import SimpleNamespace
from unittest.mock import Mock
from datetime import timedelta

import pytest
import runtime


def test_three_network_failures_stop_host_until_next_run_but_not_other_hosts(monkeypatch):
    import requests
    session=Mock();session.get.side_effect=[requests.ConnectTimeout() for _ in range(3)]+[Mock(status_code=200)]
    monkeypatch.setattr(runtime,'_source_session',session)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    for _ in range(3):
        with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/test')
    with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://www.psp.cz/another')
    assert session.get.call_count==3
    assert runtime.source_request('https://www.senat.cz/test').status_code==200


def test_success_resets_consecutive_network_failure_count(monkeypatch):
    import requests
    session=Mock();session.get.side_effect=[requests.ConnectTimeout(),Mock(status_code=200),requests.ConnectTimeout()]
    monkeypatch.setattr(runtime,'_source_session',session)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/test')
    runtime.source_request('https://www.psp.cz/test')
    with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/test')
    assert runtime._host_failures['www.psp.cz']==1


def test_open_circuit_does_not_count_as_network_request_or_serve_stale_cache(monkeypatch):
    import requests
    response=requests.Response();response.status_code=200;response._content=b'previous'
    monkeypatch.setattr(runtime,'source_request',Mock(side_effect=[response,runtime.SourceUnavailable()]))
    runtime.source_get('https://www.psp.cz/test')
    monkeypatch.setenv('SOURCE_CACHE_SECONDS','-1')
    with pytest.raises(runtime.SourceUnavailable):runtime.source_get('https://www.psp.cz/test')
    assert runtime.STATS['requests']==1
    assert runtime.STATS['request_errors']==0
    assert runtime.STATS['failed']==1


def test_official_print_title_is_inside_h1_not_status_subtitle(monkeypatch):
    import legislative_enrich as le
    monkeypatch.setattr(le,'fetch',lambda url:'<main><div class="page-title"><h1>Sněmovní tisk <a>290</a><br>Zpráva o měnové politice – léto 2026</h1><p class="subtitle">Stav projednávání ke dni: 19. září 2026</p></div></main>')
    row,_=le.parse_print('290','Sněmovní tisk 290')
    assert row['title']=='Zpráva o měnové politice – léto 2026'


def test_source_transport_reuses_session_and_spaces_requests(monkeypatch):
    session=Mock();factory=Mock(return_value=session)
    monkeypatch.setattr(runtime,'_source_session',None)
    monkeypatch.setattr(runtime,'_last_source_request',100)
    monkeypatch.setattr(runtime,'_started',100)
    monkeypatch.setattr(runtime.time,'monotonic',lambda:100.25)
    sleep=Mock();monkeypatch.setattr(runtime.time,'sleep',sleep)
    monkeypatch.setattr(runtime.requests,'Session',factory)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','1')
    runtime.source_request('https://www.psp.cz/a')
    runtime.source_request('https://www.psp.cz/b')
    assert factory.call_count==1
    assert session.get.call_count==2
    assert [c.args[0] for c in sleep.call_args_list]==[0.75,1]


def test_multi_day_invitation_dates_and_times_are_not_numbered_agenda():
    import json
    from pathlib import Path
    from sync_committee_originals import programme
    from sync_agenda import programme_rows
    lines=json.loads((Path(__file__).parent/'fixtures/psp_277164_lines.json').read_text(encoding='utf-8'))
    assert programme(lines)==[]
    rows=programme_rows(lines)
    assert any(x.startswith('21. 9. 2026') and 'Projednávání' in x for x in rows)
    assert any(x.startswith('22. 9. 2026') and 'Projednávání' in x for x in rows)
    assert any(x.startswith('23. 9. 2026') and 'Projednávání' in x for x in rows)
    assert not any('v. r.' in x or 'hodin' in x for x in rows)


def test_successful_retry_clears_unresolved_fetch_failure_but_keeps_attempt_count(monkeypatch):
    import requests
    response=requests.Response();response.status_code=200;response._content=b'good'
    response.headers['Content-Type']='text/html; charset=utf-8'
    monkeypatch.setattr(runtime,'source_request',Mock(side_effect=[requests.Timeout(),response]))
    with pytest.raises(requests.Timeout):runtime.source_get('https://www.psp.cz/test')
    assert runtime.STATS['failed']==1
    assert runtime.source_get('https://www.psp.cz/test').text=='good'
    assert runtime.STATS['failed']==0
    assert runtime.STATS['request_errors']==1


def test_declared_czech_encoding_overrides_wrong_guess_and_survives_cache(monkeypatch):
    import requests
    text='Sněmovní tisk 290 Zpráva o měnové politice'
    response=requests.Response();response.status_code=200
    response._content=text.encode('cp1250')
    response.headers['Content-Type']='text/html; charset=Windows-1250'
    monkeypatch.setattr(runtime,'source_request',Mock(return_value=response))
    monkeypatch.setattr(requests.Response,'apparent_encoding',property(lambda self:'iso8859_13'))
    assert runtime.source_get('https://www.psp.cz/test').text==text
    assert runtime.source_get('https://www.psp.cz/test').text==text
    assert runtime.source_encoding(b'<meta charset="windows-1250">','text/html')=='cp1250'
    assert runtime.source_encoding('čeština'.encode(),'text/html')=='utf-8'


def test_numbered_programme_does_not_absorb_attendee_list_or_signature():
    from sync_committee_originals import programme
    assert programme(['NÁVRH PROGRAMU','1. Sdělení předsedkyně','2. Metodika v praxi',
        '- informaci podá zástupce','Další pozvaní hosté (max. 1 zástupce za organizaci):',
        'Asociace škol','Jana Hanzlíková, v. r.','předsedkyně'])[-1]['title']=='Metodika v praxi - informaci podá zástupce'
    assert programme(['NÁVRH PROGRAMU','1. Prohlídka ústavu.',
        'Mgr. Ing. Lubomír WENZL v. r.','Předseda'])==[{'position':1,'title':'Prohlídka ústavu.'}]


def test_preflight_failure_replaces_stale_success_without_exception_details(monkeypatch,tmp_path,capsys):
    import json
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    (tmp_path/'last-run.json').write_text('{"status":"success"}')
    monkeypatch.setattr(run_sync,'rpc',Mock(side_effect=RuntimeError('private-request-details')))
    assert run_sync.main(['--apply'])==1
    report=(tmp_path/'last-run.json').read_text()
    assert json.loads(report)['status']=='failed'
    assert 'private-request-details' not in report+capsys.readouterr().out


def test_busy_lease_reports_skip_without_starting_pipeline(monkeypatch,tmp_path):
    import json
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    monkeypatch.setattr(run_sync,'rpc',Mock(side_effect=[1,False]))
    stage=Mock();monkeypatch.setattr(run_sync.importlib,'import_module',stage)
    assert run_sync.main(['--apply'])==0
    assert json.loads((tmp_path/'last-run.json').read_text())['status']=='skipped'
    stage.assert_not_called()


def test_watch_cursor_advances_without_content_changes(monkeypatch):
    old={'event_id':'e','lifecycle_state':'waiting_outcome','last_checked_at':'2026-09-17T12:00:00Z'}
    monkeypatch.setattr(runtime,'get_all',lambda *args:[old])
    post=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None))
    monkeypatch.setattr(runtime.requests,'post',post)
    row={**old,'last_checked_at':'2026-09-18T12:00:00Z'}
    assert runtime.upsert_changed('https://db.test','fake','event_watch_state',[row],'event_id')==1
    assert runtime.upsert_changed('https://db.test','fake','event_watch_state',[{**row,'last_checked_at':'2026-09-18T14:00:00+02:00'}],'event_id')==0
    assert post.call_count==1


def test_bulk_upsert_groups_fields_without_null_filling(monkeypatch):
    monkeypatch.setattr(runtime,'get_all',lambda *args:[])
    post=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None))
    monkeypatch.setattr(runtime.requests,'post',post)
    rows=[{'id':'a','title':'A'},{'id':'b','title':'B','summary':'Successful prior extraction'},{'id':'c','title':'C'}]
    assert runtime.upsert_changed('https://db.test','fake','amendments',rows)==3
    assert post.call_count==2
    for call in post.call_args_list:
        batch=call.kwargs['json']
        assert all(set(row)==set(batch[0]) for row in batch)
    assert 'summary' not in post.call_args_list[0].kwargs['json'][0]


def test_rejected_write_does_not_advance_snapshot_or_success_counts(monkeypatch):
    monkeypatch.setattr(runtime,'get_all',lambda *args:[])
    monkeypatch.setattr(runtime.requests,'post',Mock(side_effect=RuntimeError('HTTP 400')))
    with pytest.raises(RuntimeError):runtime.upsert_changed('https://db.test','fake','amendments',[{'id':'a'}])
    assert runtime.STATS['inserted']==0 and runtime.STATS['changed']==0
    assert runtime._snapshots[('https://db.test','amendments','id')]=={}


def test_joint_agenda_uses_psp_context_and_documents_are_rescored():
    from sync_thematic_relevance import entities
    values=list(entities([{'id':'e','institution':'PSP + Senát'}],
        [{'id':'i','event_id':'e','title':'Bod','print_no':'83'}],
        [{'id':'p','institution':'PSP','print_no':'83','title':'Taxislužba'}],[],
        [{'id':'d','title':'Usnesení','raw_text':'Platební transakce'}]))
    assert 'Taxislužba' in next(x[2] for x in values if x[0]=='agenda_item')
    assert 'Platební transakce' in next(x[2] for x in values if x[0]=='committee_document')


def test_failed_committee_attempt_rotates_without_claiming_success(monkeypatch):
    import sync_committee_watch as watch
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    old={'event_id':'e','lifecycle_state':'waiting_outcome','last_checked_at':'2026-09-17T10:00:00Z','metadata':{}}
    event={'id':'e','event_type':'výbor','event_date':str(runtime.today()-timedelta(days=1)),'source_url':'https://www.psp.cz/test'}
    def get(api,key,path):
        if path.startswith('event_watch_state'):return [old]
        if path.startswith('events?'):return [event]
        return []
    monkeypatch.setattr(watch,'get_json',get)
    monkeypatch.setattr(watch,'fetch',Mock(side_effect=RuntimeError('Source unavailable')))
    post=Mock();monkeypatch.setattr(watch,'post',post)
    watch.main()
    state=post.call_args_list[-1].args[3][0]
    assert state['last_checked_at']==old['last_checked_at']
    assert state['lifecycle_state']==old['lifecycle_state']
    assert state['metadata']['last_attempt_at']
    assert state['metadata']['last_check_status']=='partial'
    assert runtime.STATS['failed']>0


def test_history_date_matching_is_exact_not_substring(monkeypatch):
    import sync_committee_watch as watch
    monkeypatch.setattr(watch,'fetch',lambda url:'<p>Výbor projednal návrh dne 11. 11. 2026 <a href="tiskt.sqw?ct=83">usnesení</a></p>')
    assert watch.history_outcomes('83',{'organ_name':'Výbor','event_date':'2026-01-01'})[0]==[]


def test_workflow_cache_excludes_previous_run_summary():
    from pathlib import Path
    import yaml
    config=yaml.safe_load((Path(__file__).parents[1]/'.github/workflows/sync.yml').read_text(encoding='utf-8'))
    cache=[x for x in config['jobs']['sync']['steps'] if x.get('uses','').startswith('actions/cache/')]
    assert len(cache)==2
    assert all(x['with']['path']=='.sync-state/sources.sqlite' for x in cache)


def test_single_source_refresh_preserves_previously_known_aliases():
    from identity import preserve_event_ids
    row={'id':'a','title':'Conference','event_type':'konference','event_date':'2026-09-18','source_url':'https://www.psp.cz/zprava/1'}
    old={**row,'raw':{'source_aliases':[row['source_url'],'https://www.psp.cz/sqw/text/orig2.sqw?idd=2']}}
    assert preserve_event_ids([row],[old])[0]['raw']['source_aliases']==sorted(old['raw']['source_aliases'])


def test_public_alias_identity_is_independent_of_thread_completion_order():
    from identity import preserve_event_ids
    a={'id':'a','title':'Conference','event_type':'konference','event_date':'2026-09-18','source_url':'https://www.psp.cz/zprava/1'}
    b={**a,'id':'b','source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=2'}
    assert preserve_event_ids([b,a],[])==preserve_event_ids([a,b],[])
