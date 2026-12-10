from datetime import date
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
import runtime
from reconcile import identify,complete_numbered,save_agenda
from dates import parliamentary_date
from thematic_relevance import evaluate_context
from sync_thematic_relevance import entities
from sync_changes import events_from_text,relevance_for_print
from identity import preserve_event_ids


def test_foundation_default_off_and_standalone_apply_gate(monkeypatch,capsys):
    import run_sync
    monkeypatch.delenv('PSP_FOUNDATION_ENABLED',raising=False)
    assert run_sync.main([])==0
    assert 'sync_foundation' not in json.loads(capsys.readouterr().out)['stages']
    call=Mock(side_effect=AssertionError('No DB access while disabled'))
    monkeypatch.setattr(run_sync,'rpc',call)
    assert run_sync.main(['--mode','foundation','--apply'])==1
    call.assert_not_called()


def test_foundation_failure_does_not_break_calendar_and_uses_shared_lease(monkeypatch):
    import run_sync
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test-only')
    monkeypatch.setattr(run_sync,'NORMAL',['sync_calendar'])
    rpc=Mock(side_effect=[1,True,None]);monkeypatch.setattr(run_sync,'rpc',rpc)
    calendar=Mock(return_value=None)
    foundation=Mock(side_effect=ValueError('synthetic schema error'))
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda stage:SimpleNamespace(run_shared=foundation) if stage=='sync_foundation' else SimpleNamespace(main=calendar))
    monkeypatch.setattr(run_sync.requests,'post',Mock(return_value=SimpleNamespace(raise_for_status=lambda:None)))
    monkeypatch.setattr(runtime,'prune_cache',Mock())
    assert run_sync.main(['--apply'])==1
    foundation.assert_called_once();calendar.assert_called_once()
    assert [c.args[2] for c in rpc.call_args_list]==['monitor_schema_version','acquire_sync_lease','release_sync_lease']


def response(body=b'original',status=200,content_type='text/html'):
    result=requests.Response();result.status_code=status;result._content=body;result.headers['Content-Type']=content_type
    result.url='https://www.psp.cz/test';return result


def test_source_failure_never_returns_cached_success(monkeypatch):
    get=Mock(return_value=response());monkeypatch.setattr(runtime,'source_request',get)
    assert runtime.source_get('https://www.psp.cz/test').content==b'original'
    monkeypatch.setenv('SOURCE_CACHE_SECONDS','0');get.side_effect=requests.Timeout()
    with pytest.raises(requests.Timeout):runtime.source_get('https://www.psp.cz/test')
    assert runtime.STATS['failed']==1


def test_hash_changes_under_same_url_and_304_reuses_content(monkeypatch):
    monkeypatch.setenv('SOURCE_CACHE_SECONDS','0')
    first=response();first.headers['ETag']='v1'
    get=Mock(side_effect=[first,response(status=304),response(b'changed')]);monkeypatch.setattr(runtime,'source_request',get)
    a=runtime.source_get('https://www.psp.cz/test');b=runtime.source_get('https://www.psp.cz/test');c=runtime.source_get('https://www.psp.cz/test')
    assert a.content==b.content
    assert a.headers['X-Content-SHA256']!=c.headers['X-Content-SHA256']
    assert get.call_args_list[1].kwargs['headers']['If-None-Match']=='v1'


def test_source_budget_is_bounded(monkeypatch):
    monkeypatch.setenv('MAX_SOURCE_REQUESTS','0')
    with pytest.raises(RuntimeError,match='budget'):runtime.source_get('https://www.psp.cz/test')


def test_redirect_cannot_leave_official_sources(monkeypatch):
    redirect=response(status=302);redirect.headers['Location']='https://untrusted.invalid/document'
    get=Mock(return_value=redirect);monkeypatch.setattr(runtime,'source_request',get)
    with pytest.raises(ValueError,match='official'):runtime.source_get('https://www.psp.cz/test')
    assert get.call_count==1 and get.call_args.kwargs['allow_redirects'] is False


def test_official_redirect_is_bounded_and_followed(monkeypatch):
    redirect=response(status=302);redirect.headers['Location']='/document'
    get=Mock(side_effect=[redirect,response()]);monkeypatch.setattr(runtime,'source_request',get)
    assert runtime.source_get('https://www.psp.cz/test').content==b'original'
    assert get.call_count==2 and '_redirect_depth' not in get.call_args.kwargs
    assert runtime.source_checked('https://www.psp.cz/test')>0


def test_document_rotation_uses_document_not_author_link(monkeypatch):
    import legislative_enrich as enrich
    from bs4 import BeautifulSoup
    row=BeautifulSoup('<tr><td>1</td><td><a href="/author">Author</a></td><td><a href="/document">Document</a></td></tr>','html.parser').tr
    checked=Mock(return_value=42);monkeypatch.setattr(enrich,'source_checked',checked)
    assert enrich.document_priority(row)==42
    checked.assert_called_once_with('https://www.psp.cz/document')


def test_changed_document_url_without_budget_preserves_prior_text(monkeypatch):
    import legislative_enrich as enrich
    html='<main><h2>Písemné pozměňovací návrhy</h2><table><tr><td>1</td><td>Autor</td><td><a href="/new.docx">Dokument</a></td><td>Popis</td><td>18. 9. 2026</td></tr></table></main>'
    monkeypatch.setattr(enrich,'fetch',lambda url:html)
    old={'id':'psp:amend:83:1','document_url':'https://www.psp.cz/old.docx','raw_text':'Saved successful text'}
    _,amendments=enrich.parse_print('83','Tisk', {old['id']:old},enrich.HydrationBudget(0))
    assert all(amendments[0][k]==v for k,v in old.items())
    assert amendments[0]['metadata']['pending_document_url']=='https://www.psp.cz/new.docx'


def test_unknown_plenary_time_is_not_invented():
    from sync_plenary import parse_next_time
    assert parse_next_time('Přerušeno do 18. 9. 2026')==(date(2026,9,18),None)


def test_real_plenary_nested_descriptions_reconcile_once(monkeypatch):
    import sync_plenary
    html=(Path(__file__).parent/'fixtures/psp_plenary_31.html').read_text(encoding='utf-8')
    monkeypatch.setattr(sync_plenary,'fetch',lambda url:html)
    event,items=sync_plenary.detail('31','https://public.psp.cz/sqw/text/ischuze.sqw?o=10&s=31',[],date(2026,9,20),date(2026,10,14),'plenary:31')
    assert event and len(items)==15
    assert len({item['id'] for item in items})==len(items)
    old=[{**item,'id':'legacy:'+str(i)} for i,item in enumerate(items)]
    restored=identify(event['id'],items,old)
    assert [item['id'] for item in restored]==[item['id'] for item in old]


def test_real_psp_unnumbered_programme_fixture():
    from sync_agenda import programme_rows
    from sync_committee_originals import programme
    lines=json.loads((Path(__file__).parent/'fixtures/psp_291030_lines.json').read_text(encoding='utf-8'))
    assert programme(lines)==[]
    rows=programme_rows(lines)
    assert len(rows)==4 and rows[1]=='Novela Občanského zákoníku – vládní návrh'
    assert not any('VÁLKOVÁ' in x for x in rows)


def test_calendar_wrong_date_or_error_page_is_not_success():
    from sync_calendar import validate_calendar
    validate_calendar('<h1>Akce 29. září 2026</h1>',date(2026,9,29))
    for html in ['<h1>Akce 28. září 2026</h1>','<h1>Údržba</h1>']:
        with pytest.raises(ValueError):validate_calendar(html,date(2026,9,29))


def test_headings_alone_do_not_advance_legislative_status():
    from legislative_enrich import status_from
    assert status_from('1. čtení 2. čtení 3. čtení')=='V PSP'


def test_http_200_maintenance_page_does_not_replace_print(monkeypatch):
    import legislative_enrich as enrich
    monkeypatch.setattr(enrich,'fetch',lambda url:'<main><h1>Probíhá údržba</h1></main>')
    with pytest.raises(ValueError,match='legislative history'):enrich.parse_print('83','Existing title')


def test_real_public_event_has_relevance_without_agenda():
    text='Odborná konference Od podezření ke konkrétním krokům: spolupráce mezi finančními institucemi v boji proti finanční kriminalitě podle AMLR a PSR'
    assert context_level(text)=='potential'
    assert context_level('Finančně gramotná a podnikavá škola 2026')=='none'


def test_parse_cache_does_not_cache_failure():
    producer=Mock(side_effect=[[],['valid']])
    assert runtime.memo('x',producer)==[]
    assert runtime.memo('x',producer)==['valid']
    assert runtime.memo('x',producer)==['valid']
    assert producer.call_count==2


def test_pagination_handles_server_limit_below_requested_size(monkeypatch):
    get=Mock(side_effect=[SimpleNamespace(raise_for_status=lambda:None,json=lambda:[{'id':'a'}]),SimpleNamespace(raise_for_status=lambda:None,json=lambda:[{'id':'b'}]),SimpleNamespace(raise_for_status=lambda:None,json=lambda:[])])
    monkeypatch.setattr(runtime.requests,'get',get)
    assert [x['id'] for x in runtime.get_all('https://db.test','fake','events?select=id')]==['a','b']
    assert [dict(c.kwargs['params'])['offset'] for c in get.call_args_list]==[0,1,2]


def test_date_bounds_survive_pagination(monkeypatch):
    get=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:[]))
    monkeypatch.setattr(runtime.requests,'get',get)
    runtime.get_all('https://db.test','fake','events?select=id&event_date=gte.2026-09-18&event_date=lte.2026-10-09')
    assert [v for k,v in get.call_args.kwargs['params'] if k=='event_date']==['gte.2026-09-18','lte.2026-10-09']


def test_unchanged_write_skips_ingestion_timestamps(monkeypatch):
    monkeypatch.setattr(runtime,'get_all',lambda *args:[{'id':'a','title':'A','event_time':'09:00:00','last_seen_at':'old'}])
    post=Mock();monkeypatch.setattr(runtime.requests,'post',post)
    assert runtime.upsert_changed('https://db.test','fake','events',[{'id':'a','title':'A','event_time':'09:00','last_seen_at':'new'}])==0
    post.assert_not_called()


def test_agenda_identity_survives_reordering_and_title_correction():
    old=[{'id':'legacy:1','title':'Taxi','print_no':'83'},{'id':'legacy:2','title':'Různé'}]
    new=[{'title':'Různé','position':1},{'title':'Novela taxislužby','print_no':'83','position':2}]
    assert [x['id'] for x in identify('event',new,old)]==['legacy:2','legacy:1']
    assert not complete_numbered([{'position':1},{'position':3}])


def test_reconcile_failure_has_no_delete_fallback(monkeypatch):
    monkeypatch.setattr(requests,'post',Mock(side_effect=requests.Timeout()))
    delete=Mock();monkeypatch.setattr(requests,'delete',delete)
    with pytest.raises(requests.Timeout):save_agenda('https://db.test','fake','event',[{'title':'Taxi'}],[],True)
    delete.assert_not_called()


def test_agenda_fetch_failure_never_calls_reconcile(monkeypatch):
    import sync_committee_originals as original
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    monkeypatch.setattr(runtime,'today',lambda:date(2026,11,5))
    monkeypatch.setattr(original,'prague_today',lambda:date(2026,11,5))
    event={'id':'event','event_date':'2026-11-05','event_type':'výbor','source_url':'https://www.psp.cz/sqw/text/text2.sqw?idd=1'}
    monkeypatch.setattr(original,'get_json',lambda api,key,path:[] if path.startswith('category_rules') else [dict(event)])
    written=[]
    def upsert(api,key,table,rows):
        assert table=='events'
        for row in rows:
            assert (row['id'],row['event_date'],row['source_url'])==(event['id'],event['event_date'],event['source_url'])
            assert row['raw']['invitation_status']=='retry'
            assert not row['raw'].get('invitation_programme_checked_at')
            written.append(row)
    monkeypatch.setattr(original,'upsert_changed',upsert)
    post=Mock(side_effect=AssertionError('No agenda RPC after failed fetch'))
    monkeypatch.setattr(requests,'post',post)
    monkeypatch.setattr(original,'fetch_lines',Mock(side_effect=requests.Timeout()))
    save=Mock();monkeypatch.setattr(original,'replace_items',save)
    original.main();save.assert_not_called()
    post.assert_not_called();assert len(written)==1


def test_print_relevance_is_used_without_agenda_or_amendments():
    assert relevance_for_print('83',[{'entity_id':'PSP:83','entity_type':'print','score':9}],[],[])==(9,'high')


def test_lifecycle_ids_ignore_wording_and_use_official_dates():
    from sync_changes import add
    a=[];b=[]
    add(a,set(),'83','Podpis prezidenta','17. 9. 2026','old wording','https://www.psp.cz/',9,'high')
    add(b,set(),'83','Podpis prezidenta','17. 9. 2026','new wording','https://www.psp.cz/',9,'high')
    assert a[0]['id']==b[0]['id']
    assert a[0]['occurred_at'].startswith('2026-09-17')
    assert parliamentary_date('31. 2. 2026') is None
    assert parliamentary_date('17. 9. 2026 v 14:30:00').endswith('+02:00')
    assert parliamentary_date('17. 12. 2026 v 14:30:00').endswith('+01:00')
    assert parliamentary_date('19. 10. 2026 22:07:05')=='2026-10-19T22:07:05+02:00'
    assert parliamentary_date('20. 10. 2026 19:34:38')=='2026-10-20T19:34:38+02:00'
    assert parliamentary_date('19. 10. 2026')=='2026-10-19T12:00:00+02:00'


def context_level(text):
    return evaluate_context([{'id':'public','text':text,'url':'https://www.psp.cz/examples'}],complete=True)['regulatory_level']


@pytest.mark.parametrize('text,expected',[
    ('Jazyková zkouška pro řidiče taxislužby','potential'),
    ('Výuka jazyka na základních školách','thematic'),
    ('Autentizace platební transakce','potential'),
    ('Umělá inteligence ve finančním sektoru','potential'),
    ('Reklama a sponzoring sportovních akcí','thematic'),
    ('Novela daně z hazardních her','potential'),
    ('Věkové omezení pro prodej energetických nápojů','potential'),
    ('PPWR obaly v online obchodě','potential'),
])
def test_contextual_relevance_is_a_lead_without_a_normative_proof(text,expected):
    assert context_level(text)==expected


def test_agenda_uses_structured_print_number_and_institution():
    ev=[{'id':'e','institution':'PSP','period':10,'title':'Výbor'}]
    items=[{'id':'i','event_id':'e','title':'Bod 2','print_no':'83'}]
    prints=[{'id':'p','institution':'PSP','period':10,'print_no':'83','title':'Taxislužba'}, {'id':'s','institution':'Senát','period':10,'print_no':'83','title':'Nesouvisející zákon'}]
    entity=next(x for x in entities(ev,items,prints,[]) if x[0]=='agenda_item')
    assert 'Taxislužba' in entity[2] and 'Nesouvisející' not in entity[2]


def test_linked_amendment_relevance_reaches_agenda_but_not_sibling_amendments():
    event={'id':'e','institution':'PSP','period':10}
    item={'id':'i','event_id':'e','title':'Zákon o silničním provozu','print_no':'83'}
    printed={'id':'PSP:83','institution':'PSP','print_no':'83','title':'Zákon o silničním provozu'}
    amendments=[{'id':'a','institution':'PSP','print_no':'83','raw_text':'Jazykové zkoušky řidičů taxislužby'},
        {'id':'b','institution':'PSP','print_no':'83','raw_text':'Technická legislativní oprava'}]
    corpus={(kind,id):text for kind,id,text in entities([event],[item],[printed],amendments)}
    assert context_level(corpus['agenda_item','i'])=='potential'
    assert context_level(corpus['print','PSP:83'])=='potential'
    assert context_level(corpus['amendment','b'])=='none'


def test_public_aliases_merge_but_committee_identity_is_not_reassigned():
    a={'id':'a','title':'Konference','event_type':'konference','source_url':'https://www.psp.cz/zprava/1','event_date':'2026-09-18'}
    b={**a,'id':'b','source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=2'}
    assert len(preserve_event_ids([a,b],[]))==1
    c={**b,'event_type':'výbor'}
    assert preserve_event_ids([c],[{**c,'id':'legacy'}])[0]['id']=='b'


def test_pipeline_default_does_not_access_network(capsys):
    import run_sync
    assert run_sync.main([])==0
    assert json.loads(capsys.readouterr().out)['writes'] is False


def test_pipeline_stops_on_failed_stage_and_releases_lease(monkeypatch,tmp_path):
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    rpc=Mock(side_effect=lambda api,key,name,payload:1 if name=='monitor_schema_version' else True)
    monkeypatch.setattr(run_sync,'rpc',rpc)
    monkeypatch.setattr(run_sync,'NORMAL',['first','failed','must_not_run'])
    called=[]
    def stage(name):
        def main():
            called.append(name)
            if name=='failed':raise ValueError('Source parse failed')
        return SimpleNamespace(main=main)
    monkeypatch.setattr(run_sync.importlib,'import_module',stage)
    post=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None))
    monkeypatch.setattr(run_sync.requests,'post',post)
    assert run_sync.main(['--apply'])==1
    assert called==['first','failed']
    assert post.call_args.kwargs['json']['status']=='partial'
    assert rpc.call_args.args[2]=='release_sync_lease'
    assert json.loads((tmp_path/'last-run.json').read_text(encoding='utf-8'))['status']=='partial'


def test_public_source_failure_allows_independent_ingestion_and_stored_evidence_projection(monkeypatch):
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    monkeypatch.setattr(run_sync,'rpc',Mock(side_effect=lambda api,key,name,args: True if name=='acquire_sync_lease'else 1))
    monkeypatch.setattr(run_sync,'NORMAL',['sync_plenary','sync_senate','sync_committee_originals','sync_changes'])
    called=[]
    def stage(name):
        def main():
            called.append(name)
            if name=='sync_plenary':raise runtime.SourceUnavailable('Public source circuit open')
        return SimpleNamespace(main=main)
    monkeypatch.setattr(run_sync.importlib,'import_module',stage)
    post=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None));monkeypatch.setattr(run_sync.requests,'post',post)
    assert run_sync.main(['--apply'])==1
    assert called==['sync_plenary','sync_senate','sync_committee_originals','sync_changes']
    report=post.call_args.kwargs['json']
    assert report['status']=='partial'
    assert report['stats']['stages'][-1]['status']=='success'


def test_calendar_retries_transport_but_not_open_host_circuit(monkeypatch):
    import sync_calendar as calendar
    get=Mock(side_effect=[requests.Timeout(),response()]);monkeypatch.setattr(calendar,'source_get',get)
    monkeypatch.setattr(calendar.time,'sleep',Mock())
    assert calendar.fetch('https://public.psp.cz/test')=='original'
    assert get.call_count==2
    get.reset_mock();get.side_effect=runtime.SourceUnavailable('circuit open')
    with pytest.raises(runtime.SourceUnavailable):calendar.fetch('https://public.psp.cz/test')
    assert get.call_count==1


def test_plenary_exhausted_transport_is_classified_only_at_source_boundary(monkeypatch):
    import sync_plenary as plenary
    get=Mock(side_effect=requests.Timeout());monkeypatch.setattr(plenary,'source_get',get)
    monkeypatch.setattr(plenary.time,'sleep',Mock())
    with pytest.raises(runtime.SourceUnavailable) as exc:plenary.fetch(plenary.OVERVIEW)
    assert isinstance(exc.value.__cause__,requests.Timeout)
    assert get.call_count==3


def test_plenary_preserves_proposal_source_and_prefers_actual_approved_link(monkeypatch):
    import sync_plenary as p
    monkeypatch.setattr(p,'fetch',lambda url:'''<main>
      <a href="ischuze.sqw?o=10&s=35&pozvanka=1">Návrh pořadu</a>
      <a href="ischuze.sqw?o=10&s=34&pozvanka=1">Návrh pořadu</a>
      <a href="ischuze.sqw?o=10&s=34">Schválený pořad</a>
      <a href="ischuze.sqw?o=9&s=99">Jiné období</a>
      <a href="https://example.org/sqw/text/ischuze.sqw?o=10&s=98">Cizí zdroj</a>
      </main>''')
    assert p.active_meetings()==[('35',p.BASE+'/sqw/text/ischuze.sqw?o=10&s=35&pozvanka=1'),('34',p.BASE+'/sqw/text/ischuze.sqw?o=10&s=34')]


def test_plenary_proposal_keeps_official_evidence_and_not_found_is_not_empty_success(monkeypatch):
    import sync_plenary as p
    url=p.BASE+'/sqw/text/ischuze.sqw?o=10&s=35&pozvanka=1'
    monkeypatch.setattr(p,'fetch',lambda url:'<main><h1>Návrh pořadu 35. schůze</h1><p>Od 14. 10. 2026, 09:00</p><ol class="boxed-list"><li><p class="desc">Zákon o státních zaměstnancích /sněmovní tisk 76/8/</p></li></ol></main>')
    event,items=p.detail('35',url,[],date(2026,10,7),date(2026,10,31),'existing-id')
    assert event['id']=='existing-id' and event['event_date']=='2026-10-14'
    assert event['raw']['agenda_state']=='proposed' and event['source_url']==url
    assert len(items)==1 and items[0]['print_no']=='76' and items[0]['source_url']==url
    monkeypatch.setattr(p,'fetch',lambda url:'<main>Schůze nenalezena.</main>')
    with pytest.raises(ValueError,match='not found'):p.detail('35',url,[],date(2026,10,7),date(2026,10,31),'existing-id')


def test_calendar_next_overlap_recovers_missed_day_without_losing_other_events(monkeypatch,capsys):
    import sync_calendar as calendar
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    monkeypatch.setenv('LOOKBACK_DAYS','0');monkeypatch.setattr(calendar,'LOOKAHEAD',1)
    monkeypatch.setattr(calendar,'prague_today',lambda:date(2026,10,10))
    monkeypatch.setattr(calendar,'weeks',lambda *args:[])
    unavailable={date(2026,10,10)};stored={}
    def day(d):
        if d in unavailable:raise requests.Timeout('source timeout')
        return [{'id':'event:'+d.isoformat(),'event_date':d.isoformat(),'source_url':'https://public.psp.cz/'+d.isoformat()}]
    monkeypatch.setattr(calendar,'parse_day',day)
    monkeypatch.setattr(calendar,'upsert_changed',lambda api,key,table,rows:stored.update({r['id']:r for r in rows}))
    calendar.main();first=json.loads(capsys.readouterr().out)
    assert first['days_verified']==['2026-10-11'] and first['fetch_failures']==1
    unavailable.clear();calendar.main();second=json.loads(capsys.readouterr().out)
    assert second['days_verified']==['2026-10-10','2026-10-11'] and second['fetch_failures']==0
    assert len(stored)==2
    calendar.main();capsys.readouterr();assert len(stored)==2


def test_cleanup_error_still_releases_lease(monkeypatch,capsys):
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    rpc=Mock(side_effect=lambda api,key,name,payload:1 if name=='monitor_schema_version' else True)
    monkeypatch.setattr(run_sync,'rpc',rpc);monkeypatch.setattr(run_sync,'NORMAL',[])
    monkeypatch.setattr(run_sync.requests,'post',Mock(return_value=SimpleNamespace(raise_for_status=lambda:None)))
    monkeypatch.setattr(runtime,'prune_cache',Mock(side_effect=OSError('Cache unavailable')))
    assert run_sync.main(['--apply'])==0
    assert rpc.call_args.args[2]=='release_sync_lease'
    output=capsys.readouterr()
    assert json.loads(output.out)['status']=='success'
    assert json.loads(output.err)=={'cleanup':'failed','operation':'prune_cache','error_type':'OSError'}


def test_workflows_have_one_writer_and_no_push_sync():
    import yaml
    workflows=Path(__file__).parents[1]/'.github/workflows'
    assert not (workflows/'legislative_enrichment.yml').exists()
    data=yaml.safe_load((workflows/'sync.yml').read_text(encoding='utf-8-sig'))
    triggers=data.get('on',data.get(True))
    assert 'push' not in triggers and triggers['schedule']==[{'cron':'45 5 * * 0'}]
    assert data['concurrency']['cancel-in-progress'] is False
    job=data['jobs']['sync']
    assert job['timeout-minutes']==20
    setup=int(job['env']['DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS'])
    processing=int(job['env']['MAX_SYNC_SECONDS'])
    assert setup==300 and processing==660
    assert job['timeout-minutes']*60-setup-processing==240
    steps=job['steps']
    # Converter installation occurs before the runner acquires its shared lease.
    assert next(i for i,s in enumerate(steps) if s.get('name')=='Local document converters') < next(
        i for i,s in enumerate(steps) if s.get('name')=='Bounded pipeline')
    lease=(workflows.parents[1]/'supabase/migrations/20260917210807_safe_incremental_sync.sql').read_text(encoding='utf-8')
    assert "now()+interval '12 minutes'" in lease
    cleanup=60;active=processing-cleanup  # MAX_SYNC_SECONDS already includes cleanup.
    assert active==600 and active+cleanup<12*60  # Entire run fits unchanged lease.



def test_failed_plenary_still_runs_scoped_relevance(monkeypatch):
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    monkeypatch.setattr(run_sync,'rpc',Mock(side_effect=lambda api,key,name,args: True if name=='acquire_sync_lease'else 1))
    monkeypatch.setattr(run_sync,'NORMAL',['sync_plenary','sync_senate','sync_thematic_relevance','sync_changes'])
    calls=[]
    def stage(name):
        def main(**kw):
            calls.append((name,kw))
            if name=='sync_plenary':raise runtime.SourceUnavailable('circuit open')
            if name=='sync_thematic_relevance':return {'entities_deferred_unverified':2}
        return SimpleNamespace(main=main)
    monkeypatch.setattr(run_sync.importlib,'import_module',stage)
    post=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None));monkeypatch.setattr(run_sync.requests,'post',post)
    assert run_sync.main(['--apply'])==1
    assert [x[0] for x in calls]==['sync_plenary','sync_senate','sync_thematic_relevance','sync_changes']
    assert calls[2][1]['stage_status']=={'sync_plenary':'failed','sync_senate':'success'}
    assert post.call_args.kwargs['json']['stats']['stages'][2]['status']=='partial'
