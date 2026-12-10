import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
import content_completeness as content
import documents
import public_agenda as public
import runtime

FIX = Path(__file__).parent/'fixtures/content-completeness'
URL = 'https://public.psp.cz/sqw/text/orig2.sqw?idd=281687'


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    content.reset()
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path))
    monkeypatch.setattr(runtime,'STATS',dict(runtime.STATS,failed=0))


@pytest.mark.parametrize('flags,state',[
    ({},'UNVERIFIED'),
    ({'verified':True,'absence_verified':True},'NOT PUBLISHED'),
    ({'verified':True,'published':True},'MISSING'),
    ({'verified':True,'published':True,'extraction_failed':True},'EXTRACTION FAILED'),
    ({'verified':True,'published':True,'partial':True},'PARTIAL'),
    ({'verified':True,'published':True,'stored':True,'extracted':True},'COMPLETE'),
    ({'stored':True,'extracted':True},'UNVERIFIED'),
])
def test_scoped_states(flags,state):
    assert content.observe('a','programme',URL,**flags)['state']==state


def test_observation_deduplicates_and_does_not_infer_global_coverage():
    for _ in range(2):content.observe('a','programme',URL,verified=True,published=True)
    assert content.report()['checked']==1
    assert content.report()['status']=='PARTIAL'
    assert 'not_global' in content.report()['scope']


def pdf_response():
    data=(FIX/'psp-281687.pdf').read_bytes()
    assert hashlib.sha256(data).hexdigest()==json.loads((FIX/'sources.json').read_text(encoding='utf-8'))['psp-281687.pdf']['sha256']
    r=requests.Response();r.status_code=200;r._content=data;r.headers['Content-Type']='application/pdf'
    return r


def test_actual_281687_pdf_layout_retains_five_blocks(monkeypatch):
    monkeypatch.setattr(documents,'source_get',lambda _:pdf_response())
    rows=public.public_programme(documents.document_lines(URL,preserve_layout=True))
    assert len(rows)==5
    assert '10:30' in rows[0]['title'] and '13:00' in rows[-1]['title']
    assert any('BLOK I' in r['title'] for r in rows)
    assert any('BLOK II' in r['title'] for r in rows)
    assert any('Jana Modelova' in r['title'] for r in rows)


def event(identity='a'):
    return dict(id=identity,event_date='2026-11-03',event_type='kulatý stůl',
                source_url='https://public.psp.cz/zprava/22953',title='Kulatý stůl',raw={})


def test_actual_discovery_to_existing_agenda_rpc_is_idempotent(monkeypatch):
    import sync_committee_originals as originals
    r=Mock(text=(FIX/'psp-22953.html').read_text(encoding='utf8'))
    monkeypatch.setattr(public,'source_get',lambda _:r)
    monkeypatch.setattr(documents,'source_get',lambda _:pdf_response())
    saved=[];agendas={}
    monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(rows))
    monkeypatch.setattr(originals,'replace_items',lambda a,k,e,r,rows,u:agendas.update({e['id']:(rows,u)}))
    public.enrich_public_events('api','key',[event()],[])
    public.enrich_public_events('api','key',[saved[-1]],[])
    assert len(agendas)==1 and len(agendas['a'][0])==5 and agendas['a'][1]==URL
    assert saved[-1]['raw']['programme_availability']=='COMPLETE'
    assert saved[-1]['raw']['invitation_programme_checked_at']


def test_one_failed_attachment_preserves_old_text_and_processes_other(monkeypatch):
    import sync_committee_originals as originals
    monkeypatch.setattr(public,'source_get',lambda _:Mock(text='<main><a href="/bad.pdf">bad</a><a href="/good.pdf">good</a></main>'))
    def lines(url,**kwargs):
        if 'bad' in url:raise ValueError('Unreadable attachment')
        return ['PROGRAM','11:00 Zahájení','12:00 Diskuse']
    monkeypatch.setattr(public,'document_lines',lines)
    monkeypatch.setattr(public,'document_info',lambda _:dict(method='text'))
    saved=[];writes=Mock()
    monkeypatch.setattr(originals,'replace_items',writes)
    monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(rows))
    e=event();e['raw']['invitation_documents']=[dict(url='old',text='verified old')]
    public.enrich_public_events('api','key',[e],[])
    assert writes.call_count==1
    assert saved[0]['raw']['invitation_documents'][0]['text']=='verified old'
    assert saved[0]['raw']['programme_availability']=='PARTIAL'
    assert content.report()['counts']['EXTRACTION FAILED']==1


def test_timeout_is_unverified_and_preserves_programme(monkeypatch):
    monkeypatch.setattr(public,'source_get',Mock(side_effect=runtime.SourceUnavailable('Source cooldown: Timeout')))
    saved=[];monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(rows))
    e=event();e['raw']['invitation_documents']=[dict(url=URL,text='last verified')]
    public.enrich_public_events('api','key',[e],[])
    assert saved[0]['raw']['invitation_documents']==e['raw']['invitation_documents']
    assert content.report()['counts']=={'UNVERIFIED':1}


def test_database_402_is_not_retried_or_reported_as_source_absence(monkeypatch):
    monkeypatch.setattr(public,'source_get',Mock(side_effect=runtime.DatabaseUnavailable('402')))
    writes=Mock();monkeypatch.setattr(public,'upsert_changed',writes)
    with pytest.raises(runtime.DatabaseUnavailable):public.enrich_public_events('api','key',[event()],[])
    writes.assert_not_called()


def test_current_unprocessed_event_precedes_future_and_is_bounded(monkeypatch):
    from datetime import date
    monkeypatch.setattr(runtime,'today',lambda:date(2026,11,3))
    current=event();future=event('future');future['event_date']='2026-11-15'
    assert public.invitation_priority(current)<public.invitation_priority(future)


def test_no_attachment_is_not_claimed_not_published(monkeypatch):
    monkeypatch.setattr(public,'source_get',lambda _:Mock(text='<main>Detail akce</main>'))
    monkeypatch.setattr(public,'upsert_changed',lambda *args:None)
    public.enrich_public_events('api','key',[event()],[])
    assert content.report()['counts']=={'UNVERIFIED':1}


@pytest.mark.parametrize('identity,day,url,count',[
    ('45294','2026-11-04','https://www.senat.cz/xqw/webdav/pssenat/original/121605/102179',12),
    ('45514','2026-11-11','https://www.senat.cz/xqw/webdav/pssenat/original/121543/102130',11),
])
def test_real_senate_general_programmes_require_official_link_and_date(monkeypatch,identity,day,url,count):
    from sync_senate import event_programme
    lines=json.loads((FIX/('senate-'+identity+'-lines.json')).read_text(encoding='utf8'))
    monkeypatch.setattr(documents,'document_lines',lambda *a,**kw:lines)
    e=dict(id='senat:event:'+identity,title='Veřejná akce',event_date=day,raw={'programme_sources':[{'url':url}]})
    rows=event_programme(url,e,'2026-11-03T21:00:00+00:00')
    assert len(rows)==count and all(r['source_url']==url for r in rows.values())
    assert all(r['event_id']==e['id'] and r['print_no'] is None for r in rows.values())
    assert rows==event_programme(url,e,'2026-11-03T21:00:00+00:00')
    with pytest.raises(ValueError,match='date'):event_programme(url,{**e,'event_date':'2026-11-12'},'now')
    with pytest.raises(ValueError,match='linked'):event_programme(url,{**e,'raw':{}},'now')


def test_report_limits_diagnostic_payload_without_hiding_counts():
    for i in range(110):content.observe(str(i),'document',URL)
    report=content.report()
    assert report['checked']==110 and report['counts']['UNVERIFIED']==110
    assert len(report['gaps'])==100 and report['gaps_truncated']==10


def test_recovered_source_replaces_old_failure_not_last_verified_documents(monkeypatch):
    import sync_committee_originals as originals
    reads=Mock(side_effect=[runtime.SourceUnavailable('Source cooldown: Timeout'),Mock(text=(FIX/'psp-22953.html').read_text(encoding='utf8'))])
    monkeypatch.setattr(public,'source_get',reads)
    monkeypatch.setattr(documents,'source_get',lambda _:pdf_response())
    saved=[];monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(rows))
    monkeypatch.setattr(originals,'replace_items',Mock())
    public.enrich_public_events('api','key',[event()],[])
    assert content.report()['gaps'][0]['reason']=='source_cooldown'
    public.enrich_public_events('api','key',[saved[-1]],[])
    assert content.report()['status']=='COMPLETE'


def test_official_senate_detail_without_programme_has_only_scoped_absence():
    from bs4 import BeautifulSoup
    table=BeautifulSoup((FIX/'senate-45916.html').read_text(encoding='utf8'),'html.parser')
    assert '02.11.2026' in table.get_text()
    assert not any('webdav' in a['href'] for a in table.find_all('a',href=True))
    row=content.observe('senat:event:45916','programme','https://www.senat.cz/zpravodajstvi/akce.php?cinnost=jedna&id=45916',
                        verified=True,absence_verified=True)
    assert row['state']=='NOT PUBLISHED' and row['scope']=='observed_source_only'


def test_early_sync_summary_retains_content_diagnostic(monkeypatch,tmp_path):
    from run_sync import save_summary
    content.observe('a','programme',URL,verified=True,published=True)
    save_summary(dict(status='failed',error_type='DatabaseUnavailable'))
    result=json.loads((tmp_path/'last-run.json').read_text(encoding='utf8'))
    assert result['stats']['content_completeness']['counts']=={'MISSING':1}
