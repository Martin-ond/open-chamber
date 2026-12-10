"""Targeted incremental replay: existing adapters/queues, no external writes."""
from copy import deepcopy
from datetime import date,datetime,timedelta,timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import time
import hashlib
import requests
import pytest
import runtime
import content_completeness as content
import legislative_enrich as pn
import public_agenda as public
import senate_sync
from senate import INDEX,UNASSIGNED,PENDING_RSS,history_url

FIX=Path(__file__).parent/'fixtures'
NOW='2026-11-04T22:00:00+00:00'


def test_old_st111_text_is_retained_reverification_not_missing_extraction():
    content.reset()
    rows=[dict(id='psp:amend:111:'+sd,document_url='https://www.psp.cz/sqw/text/orig2.sqw?idd='+idd,
        raw_text='Existing verified stored text',metadata={'document_status':'read','document_checked_at':checked})
        for sd,idd,checked in [('1947','280660','2026-10-26T06:20:51Z'),('2017','281288','2026-10-25T06:20:12Z')]]
    before=deepcopy(rows);pn.hydrate_pending('unused','unused',rows,0)
    assert rows==before
    for row in rows:
        gap=content.observations(row['id'])[0]
        assert gap['state']=='UNVERIFIED' and gap['stored_text'] is True
        assert gap['reason']=='stored_text_reverification_deferred'
        assert gap['queue_state']=='PENDING_REVERIFICATION' and gap['last_successful_at']


def test_incremental_replay_discovery_budget_new_arrival_then_canonical_extraction(monkeypatch):
    # A low-relevance parent is never a discovery filter. Durable identities survive
    # the budget and age; a new publication between runs joins the same queue.
    old='2026-09-28T15:54:29+02:00';rows={}
    for n in range(20):rows[str(n)]=dict(id=str(n),document_url='https://www.psp.cz/sqw/text/orig2.sqw?idd='+str(n+1),submitted_at=old)
    reads=[]
    monkeypatch.setattr(pn,'extract_document_text',lambda url:(reads.append(url) or 'A sufficiently long exact fixture text describing a proposed amendment.'))
    monkeypatch.setattr(pn,'upsert',lambda a,k,t,patch:rows.update({r['id']:deepcopy(r) for r in patch}))
    assert pn.hydrate_pending('unused','unused',list(rows.values()),12)==(20,12)
    assert sum(not r.get('raw_text') for r in rows.values())==8
    rows['new']=dict(id='new',document_url='https://www.psp.cz/sqw/text/orig2.sqw?idd=300',submitted_at=NOW)
    pn.hydrate_pending('unused','unused',list(rows.values()),12)
    for _ in range(3):pn.hydrate_pending('unused','unused',list(rows.values()),12)
    assert len(rows)==21 and all(r.get('raw_text') for r in rows.values())
    assert len(reads)==21 and len(set(reads))==21
    # Exercise the actual canonical worker and idempotent version/child creation.
    from test_foundation_worker import setup_doc
    from foundation_worker import Worker
    from docx import Document
    store,task=setup_doc();store.regular_input_priority=True
    task['payload']={'origin':'regular_sync'}
    buf=BytesIO();doc=Document();doc.add_paragraph(rows['new']['raw_text']);doc.save(buf)
    fetch=Mock(return_value=SimpleNamespace(content=buf.getvalue()))
    worker=Worker(store,fetch,now=lambda:NOW)
    worker.extract_document(task);worker.extract_document(task)
    assert fetch.call_count==1 and len(store.tables['psp_document_versions'])==1
    children=list(store.tables['psp_processing_jobs'].values())
    # Daily content publication is independent of result interpretation.
    assert len(children)==2 and all(j['payload']['origin']=='regular_sync' for j in children)
    assert sum(j['payload'].get('reason')=='content_analysis_refresh' for j in children)==1


def test_document_circuit_does_not_suppress_html_discovery(monkeypatch):
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    transport=Mock(side_effect=[requests.Timeout(),requests.Timeout(),requests.Timeout(),SimpleNamespace(status_code=200)])
    monkeypatch.setattr(runtime,'_source_session',SimpleNamespace(get=transport))
    for i in range(3):
        with pytest.raises(requests.Timeout):runtime.source_request('https://public.psp.cz/sqw/text/orig2.sqw?idd=1')
    with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://public.psp.cz/sqw/text/orig2.sqw?idd=1')
    assert runtime.source_request('https://public.psp.cz/zprava/22953').status_code==200
    assert transport.call_count==4


def test_281687_transport_mirror_uses_layout_and_does_not_bypass_rejection(monkeypatch):
    public_url='https://public.psp.cz/sqw/text/orig2.sqw?idd=281687'
    calls=[]
    def read(url,**kwargs):
        calls.append(url);assert kwargs=={'preserve_layout':True}
        if url==public_url:raise requests.Timeout('fixture transport timeout')
        return ['PROGRAM','10:30 Zahajeni','13:00 Konec']
    monkeypatch.setattr(public,'document_lines',read)
    lines,resolved=public.programme_lines(public_url)
    assert len(public.public_programme(lines))==2 and resolved.startswith('https://www.psp.cz/')
    assert len(calls)==2
    blocked=Mock(side_effect=runtime.SourceRejected('fixture rejection'))
    monkeypatch.setattr(public,'document_lines',blocked)
    with pytest.raises(runtime.SourceRejected):public.programme_lines(public_url)
    assert blocked.call_count==1


def test_public_retry_survives_calendar_window_and_keeps_one_identity(monkeypatch):
    import reconcile
    import sync_committee_originals as originals
    from urllib.parse import parse_qs
    now=[datetime(2026,11,5,12,tzinfo=timezone.utc)]
    monkeypatch.setattr(public,'programme_now',lambda:now[0])
    monkeypatch.setattr(runtime,'today',lambda:now[0].date())
    row=dict(id='known',institution='PSP',event_date='2026-09-01',event_type='kulaty stul',source_url='https://www.psp.cz/zprava/22953',raw={'invitation_status':'retry'})
    row['raw']['invitation_retry_sources']=[{'url':row['source_url'],'retry_after':(now[0]+timedelta(minutes=10)).isoformat()}]
    stored={row['id']:deepcopy(row)};items={};queries=[];writes=[]
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fixture')
    def get(a,k,q):
        queries.append(q)
        if q.startswith('category_rules?'):return []
        assert q.startswith('events?') # No checkpoint/processing-table read path.
        params=parse_qs(q.partition('?')[2]);assert params['institution']==['eq.PSP'] and params['status']==['eq.active']
        rows=list(stored.values())
        if 'or' in params:
            clauses=params['or'][0][1:-1].split(',')
            assert set(clauses)=={'raw->>invitation_status.eq.retry','raw->>invitation_status.eq.no_attachment',
                'raw->>invitation_programme_checked_at.is.null','event_date.gte.'+now[0].date().isoformat()}
            rows=[e for e in rows if e['raw'].get('invitation_status') in {'retry','no_attachment'}
                  or e['raw'].get('invitation_programme_checked_at') is None or e['event_date']>=now[0].date().isoformat()]
        else:
            for condition in params.get('event_date',[]):
                op,bound=condition.split('.',1)
                rows=[e for e in rows if e['event_date']>=bound] if op=='gte' else [e for e in rows if e['event_date']<=bound]
        return deepcopy(rows)
    def upsert(a,k,table,rows):
        assert table=='events'
        for e in rows:
            assert (e['id'],e['event_date'])==('known','2026-09-01')
            stored[e['id']]=deepcopy(e);writes.append(('events',e['id']))
    def post(url,**kwargs):
        assert url=='https://db.invalid/rest/v1/rpc/reconcile_agenda'
        p=kwargs['json'];assert p['p_event_id']=='known' and p['p_complete'] is False
        for item in p['p_items']:
            assert item['event_id']=='known'
            items[item['id']]=deepcopy(item)
        writes.append(('agenda','known'));return SimpleNamespace(raise_for_status=lambda:None)
    monkeypatch.setattr(runtime,'get_all',get)
    monkeypatch.setattr(public,'upsert_changed',upsert)
    monkeypatch.setattr(originals,'get_json',lambda *a:deepcopy(list(items.values())))
    monkeypatch.setattr(reconcile.requests,'post',post)
    page=SimpleNamespace(text='<main><h2>PROGRAM</h2><p>13:00 First block</p><p>14:00 Closing</p></main>')
    fetch=Mock(side_effect=[requests.Timeout('fixture retry'),page])
    monkeypatch.setattr(public,'source_get',fetch)
    for _ in range(2):public.main()
    fetch.assert_not_called();assert not items
    assert stored['known']['raw']['invitation_status']=='retry'
    assert not stored['known']['raw'].get('invitation_programme_checked_at')
    now[0]+=timedelta(minutes=11);public.main() # Actual ordinary selection, then timeout.
    assert fetch.call_count==1 and not items
    assert stored['known']['raw']['invitation_status']=='retry'
    assert not stored['known']['raw'].get('invitation_programme_checked_at')
    public.main() # Same old identity selected again and actually reconciled.
    assert fetch.call_count==2 and len(items)==2
    for _ in range(5):
        now[0]+=timedelta(hours=6);public.main()
    # Completed old work is no longer due; five further ordinary syncs neither
    # download it again nor create another event/agenda edition.
    assert len(stored)==1 and len(items)==2 and fetch.call_count==2
    assert (stored['known']['id'],stored['known']['event_date'])==('known','2026-09-01')
    assert stored['known']['raw']['invitation_programme_checked_at']
    assert {table for table,_ in writes}=={'events','agenda'} # No checkpoint can mark unfinished work complete.


def test_senate_disappeared_new_identity_is_retained_then_completed_without_duplicates():
    url=history_url('5758');attempts=[]
    def fetch(u):
        if u in (UNASSIGNED,INDEX):raise runtime.SourceUnavailable('fixture unavailable inventory')
        if u==PENDING_RSS:return '<rss><channel/></rss>'
        if 'rtyden' in u:return '<main><table/></main>'
        if 'akce_rss' in u:return '<rss><channel/></rss>'
        if u==url:
            attempts.append(u)
            if len(attempts)==1:raise runtime.SourceUnavailable('fixture timeout')
            return (FIX/'senate/history-5758-20261103.html').read_text(encoding='utf8')
        raise AssertionError(u)
    pending=[dict(url=url,first_detected_at=NOW,source_evidence=[{'url':INDEX,'source_hash':'fixture'}])]
    first=senate_sync.collect(fetch,[],[],date(2026,11,4),NOW,pending_details=pending,max_programmes=0)
    assert not first['legislative_prints'] and first['report']['legislation']['pending_details']
    second=senate_sync.collect(fetch,[],[],date(2026,11,5),'2026-11-05T22:00:00Z',pending_details=first['report']['legislation']['pending_details'],max_programmes=0)
    assert len(second['legislative_prints'])==1
    row=second['legislative_prints'][0];assert row['id']=='senat:15:print:303' and row['metadata']['psp_link']['id']=='psp:10:print:58'
    assert not second['report']['legislation']['pending_details']


def test_regular_origin_survives_age_without_changing_historical_selection():
    from foundation_history import current_ids
    row=dict(id='pending',job_type='interpret_document',document_id='old',enqueued_at='2026-09-01',payload={'origin':'regular_sync'})
    store=SimpleNamespace(read=lambda _:[],regular_input_priority=True)
    assert current_ids(store,[row],NOW)=={'pending'}
    store.regular_input_priority=False
    assert current_ids(store,[row],NOW)==set()


def test_regular_revision_readiness_never_claims_or_rewrites_obsolete_inputs():
    from foundation_worker import Store
    rows=[dict(id='stale',document_id='d',job_type='extract_document',state='pending',enqueued_at=NOW,available_at=NOW,payload={'document_metadata_hash':'old'}),
          dict(id='ready',document_id='d',job_type='extract_document',state='pending',enqueued_at=NOW,available_at=NOW,payload={'document_metadata_hash':'new'})]
    before=deepcopy(rows)
    def read(q):
        if q.startswith('psp_processing_jobs'):return rows
        if q.startswith('psp_documents'):return [{'id':'d','metadata_hash':'new'}]
        return []
    store=Store(Mock(side_effect=AssertionError('No claim/write')),read);store.regular_input_priority=True
    assert store.eligible({'extract_document'},NOW)==['ready']
    assert store.regular_selection_evidence['deferred']=={'obsolete_document_revision':1}
    assert rows==before


def test_source_cache_hash_and_original_verification_time_are_not_refreshed():
    url=INDEX;body=b'<main>Official index fixture</main>';checked=time.time()-300
    with runtime.cache_db() as db:db.execute('insert into sources values (?,?,?,?,?,?,?)',(url,body,'text/html',None,None,checked,hashlib.sha256(body).hexdigest()))
    text,proof=runtime.cached_source_text(url)
    assert 'fixture' in text and proof['checked_at']==checked and proof['state']=='STALE'
    with runtime.cache_db() as db:db.execute('update sources set hash=? where url=?',('changed',url))
    with pytest.raises(runtime.SourceUnavailable):runtime.cached_source_text(url)


def test_rejected_source_keeps_bounded_cooldown_without_immediate_probe(monkeypatch):
    now=time.time();url=INDEX
    with runtime.cache_db() as db:
        db.execute('create table source_failures(url text primary key,failures integer,retry_after real,reason text)')
        db.execute('insert into source_failures values (?,?,?,?)',(url,6,now+7*86400,'SourceRejected'))
    source=Mock(side_effect=AssertionError('Cooldown must not request source'))
    monkeypatch.setattr(runtime,'source_request',source)
    with pytest.raises(runtime.SourceUnavailable,match='cooldown'):runtime.regular_source_request(url)
    assert source.call_count==0
    retry=datetime.fromisoformat(runtime.source_retry_at(url)).timestamp()
    assert 86390<retry-now<86410


def test_publication_conflict_survives_cursor_and_regular_jobs_are_atomic(monkeypatch):
    import sync_foundation as sync
    from test_foundation_sync import Store,registry,BASE
    from psp_publications import parse_page
    page=parse_page((BASE/'publications-current-20261101.html').read_text(encoding='utf-8'))
    doc=deepcopy(next(d for d in page['documents'] if d['full_reference']=='347/0'))
    hint=deepcopy(page['case_hints'][doc['case_id']])
    store=Store()
    monkeypatch.setattr(sync,'discover_registry',lambda _:registry())
    def publication(documents,hints):
        return dict(documents=deepcopy(documents),case_hints=deepcopy(hints),checkpoint={'next_url':'next'},
                    source_complete=True,observed_ids=[d['id'] for d in documents],parser_version='test',error=None)
    # Persist a conflicting canonical value: it cannot be overwritten by a page hint.
    store.tables['psp_cases']={doc['case_id']:dict(id=doc['case_id'],period=10,print_no='347',title='Saved',
        psp_type='conflicting',lifecycle='unknown',processing_scope='active',scope_reasons=[],
        source_metadata={'history_url':hint['history_url']},metadata_hash='saved')}
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:publication([doc],{doc['case_id']:hint}))
    first=sync.synchronize(store,Mock(),regular=True)
    checkpoint=store.checkpoint(sync.PUBLICATIONS_SCOPE)
    assert not first['publications_complete'] and checkpoint['pending_documents'][0]['document']['id']==doc['id']
    assert doc['id'] not in store.tables.get('psp_documents',{})
    # The page has moved. The pending document/hint must still be replayed.
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:publication([],{}))
    again=sync.synchronize(store,Mock(),regular=True)
    assert again['publication_case_deferrals'] and store.checkpoint(sync.PUBLICATIONS_SCOPE)['pending_documents']
    store.tables['psp_cases'][doc['case_id']]['psp_type']=hint['psp_type']
    sync.synchronize(store,Mock(),regular=True)
    assert doc['id'] in store.tables['psp_documents']
    assert 'pending_documents' not in store.checkpoint(sync.PUBLICATIONS_SCOPE)
    jobs=deepcopy(store.tables['psp_processing_jobs'])
    assert jobs and all(j['payload']['origin']=='regular_sync' for j in jobs.values())
    sync.synchronize(store,Mock(),regular=True)
    assert store.tables['psp_processing_jobs']==jobs


def test_senate_cached_inventory_remains_partial_and_db_errors_do_not_fallback(monkeypatch):
    # A cached inventory can seed work, never certify current completeness.
    cached=Mock(return_value=((FIX/'senate/index-20261103.html').read_text(encoding='utf-8'),
                              {'state':'STALE','checked_at':123,'url':INDEX}))
    monkeypatch.setattr(runtime,'cached_source_text',cached)
    def fetch(url):
        if url==INDEX:raise runtime.SourceUnavailable('fixture cooldown')
        if 'rtyden' in url:return '<main><table/></main>'
        if 'rss' in url:return '<rss><channel/></rss>'
        raise runtime.SourceUnavailable('fixture unavailable')
    result=senate_sync.collect(fetch,[],[],date(2026,11,4),NOW,max_cases=0,max_programmes=0)
    report=result['report']['legislation']
    assert report['status']=='PARTIAL' and report['stale_inventory_sources']
    assert all(p['checked_at']==123 for p in report['stale_inventory_sources'])

    cached.reset_mock()
    def database_failed(url):raise runtime.DatabaseUnavailable('fixture DB stop')
    senate_sync.collect(database_failed,[],[],date(2026,11,4),NOW,max_cases=0,max_programmes=0)
    cached.assert_not_called()


def test_hydration_timeout_retains_text_and_never_claims_missing_content(monkeypatch):
    content.reset()
    row=dict(id='stored',document_url='https://www.psp.cz/sqw/text/orig2.sqw?idd=280660',raw_text='Verified stored text',
             metadata={'document_status':'read','document_checked_at':'2026-10-01T00:00:00Z'})
    patches=[]
    monkeypatch.setattr(pn,'extract_document_text',Mock(side_effect=requests.Timeout('fixture timeout')))
    monkeypatch.setattr(pn,'upsert',lambda *args:patches.extend(args[-1]))
    pn.hydrate_pending('unused','unused',[row],1)
    assert patches[0]['raw_text']==row['raw_text']
    assert patches[0]['metadata']['document_checked_at']==row['metadata']['document_checked_at']
    assert content.observations('stored')[0]['state']=='UNVERIFIED'
