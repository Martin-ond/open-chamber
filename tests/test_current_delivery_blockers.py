"""Targeted replay of the Nov5 delivery failures; no production writes."""
from copy import deepcopy
from datetime import date,datetime,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import hashlib
import pytest
import requests
import documents
import public_agenda as public
import runtime
import senate_sync
from senate import INDEX,UNASSIGNED,PENDING_RSS,history_url,parse_index,parse_history
from foundation_worker import Store,Blocked,ProcessingUnconfirmed

FIX=Path(__file__).parent/'fixtures'
NOW='2026-11-05T17:00:00+00:00'


@pytest.mark.parametrize('idd,day,count',[
    ('281727','2026-11-12',5),('281687','2026-11-03',5),
    ('281714','2026-11-05',8),('292036','2026-11-05',7),
    ('292064','2026-11-10',9),('291932','2026-11-05',5)])
def test_six_programme_fixtures_extraction_rpc_storage_and_frontend_contract(monkeypatch,idd,day,count):
    import sync_committee_originals as originals
    import reconcile
    import content_completeness
    content_completeness.reset()
    path=next((FIX/'content-completeness').glob('psp-'+idd+'.*'))
    body=path.read_bytes();url='https://public.psp.cz/sqw/text/orig2.sqw?idd='+idd
    evidence=json.loads((FIX/'content-completeness/sources.json').read_text(encoding='utf8')).get(path.name)
    if evidence and evidence.get('sha256'):assert hashlib.sha256(body).hexdigest()==evidence['sha256']
    monkeypatch.setattr(documents,'source_get',lambda _:SimpleNamespace(content=body,headers={}))
    monkeypatch.setattr(documents,'memo',lambda key,fn:fn())
    monkeypatch.setattr(public,'source_get',Mock(side_effect=runtime.SourceUnavailable('Unrelated HTML cooldown')))
    event={'id':'event:'+idd,'event_date':day,'event_type':'seminar','event_time':'10:00',
           'title':'Modelovy kulaty stul o maloobchodu' if idd=='281727' else 'Fixture event',
           'source_url':'https://public.psp.cz/zprava/'+idd,
           'raw':{'invitation_status':'retry','invitation_sources':[url]}}
    stored={};saved=[]
    monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(deepcopy(rows)))
    monkeypatch.setattr(originals,'get_json',lambda *args:list(stored.values()))
    def post(endpoint,**kwargs):
        assert endpoint.endswith('/rpc/reconcile_agenda')
        p=kwargs['json'];assert p['p_event_id']==event['id']
        for item in p['p_items']:
            assert item['event_id']==event['id'] and item['source_url']==url
            assert item['status']=='active' and item['title'] and item['position']>0
            stored[item['id']]=deepcopy(item)
        return SimpleNamespace(raise_for_status=lambda:None)
    monkeypatch.setattr(reconcile.requests,'post',post)
    if idd=='291932':
        # This is a numbered committee invitation, handled by its existing path.
        lines=documents.document_lines(url,preserve_layout=True)
        rows=originals.programme(lines)
        for _ in range(2):originals.replace_items('https://offline.invalid','fixture',event,[],rows,url)
    else:
        for _ in range(2):
            public.enrich_public_events('https://offline.invalid','fixture',[event],[])
            event=saved[-1]
        assert event['raw']['invitation_sources']==[url]
        assert event['raw']['invitation_status']=='retry' # HTML remains unverified.
        if idd=='281727':
            assert event['event_time']=='10:00'
            assert event['raw']['invitation_time_conflict'] is True
            assert event['raw']['invitation_details']['start']=='13:00'
    assert len(stored)==count
    assert sorted(i['position'] for i in stored.values())==list(range(1,count+1))
    # These are exactly the active event_id/title/position/source fields consumed
    # by the existing frontend agenda_items query; no preview/UI mutation.
    assert len(json.loads(json.dumps(list(stored.values()))))==count


def test_known_attachment_is_not_blocked_by_different_failed_original(monkeypatch):
    monkeypatch.setenv('SOURCE_TRANSPORT','requests');monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    transport=Mock(side_effect=[requests.Timeout(),requests.Timeout(),requests.Timeout(),SimpleNamespace(status_code=200)])
    monkeypatch.setattr(runtime,'_source_session',SimpleNamespace(get=transport))
    broken='https://public.psp.cz/sqw/text/orig2.sqw?idd=1'
    for _ in range(3):
        with pytest.raises(requests.Timeout):runtime.source_request(broken)
    with pytest.raises(runtime.SourceUnavailable):runtime.source_request(broken)
    assert runtime.source_request(broken.replace('idd=1','idd=281727')).status_code==200
    assert transport.call_count==4


def test_current_retry_has_reserved_slot_without_expanding_batch(monkeypatch):
    monkeypatch.setattr(runtime,'today',lambda:date(2026,11,5))
    imminent=[dict(id=str(n),event_date='2026-11-06',raw={}) for n in range(20)]
    known=dict(id='known',event_date='2026-11-12',raw={'invitation_status':'retry','invitation_checked_at':'2026-11-03T00:00Z'})
    rows=public.invitation_batch(imminent+[known],10)
    assert known in rows[:10] and len(rows)==21


def test_actual_senate_index_303_307_is_durable_even_when_details_rejected():
    index=(FIX/'senate/index-20261105.html').read_text(encoding='utf8')
    targets={history_url(str(i)) for i in range(5758,5763)}
    assert targets<=set(parse_index(index))
    def fetch(url):
        if url==INDEX:return index
        if url==PENDING_RSS:return '<rss><channel/></rss>'
        raise runtime.SourceUnavailable('Source cooldown: SourceRejected')
    result=senate_sync.collect(fetch,[],[],date(2026,11,5),NOW,max_cases=1,max_programmes=0)
    pending=result['report']['legislation']['pending_details']
    assert targets<={r['url'] for r in pending}
    again=senate_sync.collect(fetch,[],[],date(2026,11,5),NOW,max_cases=1,max_programmes=0,pending_details=pending)
    assert len({r['url'] for r in again['report']['legislation']['pending_details']})==len(pending)
    assert any('SourceRejected' in e['error'] for e in result['report']['errors'])


def test_senate_cooldown_does_not_spend_detail_slot_or_advance_attempt():
    pending=[dict(url=history_url('5758'),attempted_at='2026-11-04T00:00Z')]
    calls=[]
    def fetch(url):
        calls.append(url)
        if url==INDEX:return (FIX/'senate/index-20261105.html').read_text(encoding='utf8')
        if url==history_url('5759'):return (FIX/'senate/history-300.html').read_text(encoding='utf8')
        raise runtime.SourceUnavailable('offline')
    r=senate_sync.collect(fetch,[],[],date(2026,11,5),NOW,max_cases=1,max_programmes=0,
        source_priority=lambda u:(u==history_url('5758'),0,u),pending_details=pending)
    assert history_url('5758') not in calls
    retained=next(x for x in r['report']['legislation']['pending_details'] if x['url']==history_url('5758'))
    assert retained['attempted_at']==pending[0]['attempted_at']


def test_verified_senate_inventory_cache_keeps_original_failure_and_pending_ids(monkeypatch):
    index=(FIX/'senate/index-20261105.html').read_text(encoding='utf8')
    monkeypatch.setattr(runtime,'cached_source_text',lambda url:(index,dict(source_url=url,state='STALE',checked_at=1,source_hash='verified-cache-hash')))
    def fetch(url):raise runtime.SourceUnavailable('Source cooldown: SourceRejected')
    r=senate_sync.collect(fetch,[],[],date(2026,11,5),NOW,max_cases=0,max_programmes=0)
    legislation=r['report']['legislation']
    assert {history_url(str(i)) for i in range(5758,5763)}<={x['url'] for x in legislation['pending_details']}
    assert legislation['status']=='PARTIAL'
    assert any('SourceRejected' in s['fetch_error'] and s['checked_at']==1 for s in legislation['stale_inventory_sources'])


def test_billing_independent_discovery_chunks_keep_ceiling_and_finish_last(monkeypatch):
    import foundation_worker as fw
    monkeypatch.setattr(fw,'MAX_DISCOVERY_RPC_BYTES',1200)
    current=dict(id='job',lease_owner='owner',job_type='discover_case')
    payload={'psp_source_references':[dict(id='source')],
        'psp_documents':[dict(id='d'+str(n),source_metadata={'text':'x'*400}) for n in range(12)],
        'psp_processing_jobs':[dict(id='child'+str(n),document_id='d'+str(n)) for n in range(12)],
        'psp_coverage_checks':[dict(id='coverage',state='complete')]}
    writes=[];store=Store(lambda name,args:(writes.append(deepcopy(args)) or True),None,'psp_apply_processing_v2')
    before=deepcopy(payload)
    store.commit_discovery_chunks(current,payload)
    assert len(writes)>2 and payload==before
    assert all(len(json.dumps(w).encode())<=1200 for w in writes)
    assert all(not w['p_finish'] and 'psp_coverage_checks' not in w['p_payload'] for w in writes[:-1])
    assert writes[-1]['p_finish'] and 'psp_coverage_checks' in writes[-1]['p_payload']
    assert sum(len(w['p_payload'].get('psp_documents',[])) for w in writes)==12


def test_discovery_invalid_row_is_rejected_before_any_prefix(monkeypatch):
    import foundation_worker as fw
    monkeypatch.setattr(fw,'MAX_DISCOVERY_RPC_BYTES',600)
    rpc=Mock(return_value=True);store=Store(rpc,None,'psp_apply_processing_v2')
    with pytest.raises(Blocked,match='size_limit'):
        store.commit_discovery_chunks(dict(id='j',lease_owner='o',job_type='discover_case'),
            {'psp_documents':[{'id':'fine'},{'id':'huge','text':'x'*1000}]})
    rpc.assert_not_called()


def test_uncertain_discovery_write_stops_before_finish(monkeypatch):
    import foundation_worker as fw
    monkeypatch.setattr(fw,'MAX_DISCOVERY_RPC_BYTES',600)
    rpc=Mock(side_effect=[True,False]);store=Store(rpc,None,'psp_apply_processing_v2')
    with pytest.raises(ProcessingUnconfirmed) as caught:
        store.commit_discovery_chunks(dict(id='j',lease_owner='o',job_type='discover_case'),
            {'psp_documents':[{'id':str(n),'text':'x'*300} for n in range(3)]})
    assert caught.value.foundation_rpc_unconfirmed and rpc.call_count==2
    assert all(not c.args[1]['p_finish'] for c in rpc.call_args_list)


def test_discovery_deadline_stops_between_confirmed_chunks(monkeypatch):
    import foundation_worker as fw
    monkeypatch.setattr(fw,'MAX_DISCOVERY_RPC_BYTES',600)
    rpc=Mock(return_value=True);store=Store(rpc,None,'psp_apply_processing_v2')
    def reserve():
        if rpc.call_count:raise TimeoutError('Processing budget exhausted')
    with pytest.raises(TimeoutError):
        store.commit_discovery_chunks(dict(id='j',lease_owner='o',job_type='discover_case'),
            {'psp_documents':[{'id':str(n),'text':'x'*300} for n in range(3)]},before_write=reserve)
    assert rpc.call_count==1 and not rpc.call_args.args[1]['p_finish']


def test_time_correction_requires_same_date_and_subject():
    event=dict(event_date='2026-11-12',title='Prodejní doba v maloobchodě o státních svátcích')
    doc=dict(text='Prodejní doba v maloobchodě o státních svátcích\n12. listopadu 2026 od 13.00 hodin')
    assert public.occurrence_time_evidence(event,doc)
    assert not public.occurrence_time_evidence({**event,'event_date':'2026-11-13'},doc)
    assert not public.occurrence_time_evidence({**event,'title':'Financování krizových linek'},doc)


def test_old_missing_text_and_616_pending_are_retained_without_duplicates():
    from pn_relevance import sync
    stored={}
    rows=[dict(id='pn'+str(n),print_no='210',amendment_no=str(n),period=10,
               submitted_at='2020-01-01',raw_text='readable previous input') for n in range(616)]
    rows.append(dict(id='psp:amend:210:1776',print_no='210',amendment_no='1776',period=10,
                     submitted_at='2020-01-01',document_url='https://www.psp.cz/sqw/text/orig2.sqw?idd=280043'))
    def read(path):return list(stored.values()) if path.startswith('monitor_alerts') else []
    for _ in range(2):
        sync(read,lambda rows:stored.update({r['id']:deepcopy(r) for r in rows}),rows,now=datetime(2026,11,5,tzinfo=timezone.utc))
    assessments=[r for r in stored.values() if r['alert_type']=='pn_relevance_assessment']
    assert len(assessments)==617
    old=next(r for r in assessments if r['entity_id']=='psp:10:sd:1776')
    assert old['metadata']['pn_relevance']['state']=='UNVERIFIED'
    assert old['metadata']['queue']['state'] in {'pending','waiting_evidence'}
    assert len({r['entity_id'] for r in assessments})==617


def test_current_oversized_block_gets_one_guarded_successor_without_changing_receipt():
    from foundation_watchdog import plan
    case=dict(id='psp:10:print:285',metadata_hash='current',processing_scope='active')
    old=dict(id='blocked',case_id=case['id'],job_type='discover_case',state='blocked',input_version='current',
             last_error_code='discovery_rpc_size_limit_exceeded',payload={'origin':'regular_sync'})
    before=deepcopy(old)
    result=plan([case],[old],now=datetime(2026,11,5,tzinfo=timezone.utc),limit=1)
    repair=result['jobs'][0]
    assert repair['payload']['supersedes_blocked_jobs']==['blocked'] and old==before
    assert repair['payload']['case_metadata_hash']=='current'
    assert not plan([case],[old,repair],limit=1)['jobs']
    assert not plan([case],[old,{**repair,'state':'blocked'}],limit=1)['jobs']
    assert not plan([case],[old],limit=0)['jobs']
    for error in ('stale_case_input','historical_ocr_forbidden','input_hold'):
        assert not plan([case],[{**old,'last_error_code':error}],limit=1)['jobs']
    assert not plan([case],[{**old,'payload':{}}],limit=1)['jobs']
