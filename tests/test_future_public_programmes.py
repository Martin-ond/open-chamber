"""Bounded programme delivery using official sources, never production writes."""
from copy import deepcopy
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import hashlib
import json
import pytest
import requests
import public_agenda as public
import documents
import runtime
import content_completeness as content

FIX=Path(__file__).parent/'fixtures/content-completeness'


def test_future_capacity_and_retained_retry_rotate_without_dropping_identities(monkeypatch):
    monkeypatch.setattr(runtime,'today',lambda:date(2026,11,5))
    past=[dict(id='old'+str(n),event_date='2026-09-23',raw={'invitation_status':'retry'}) for n in range(80)]
    current=[dict(id='future'+str(n),event_date='2026-11-12',raw={'invitation_status':'retry'}) for n in range(17)]
    recent=dict(id='crisis',event_date='2026-11-03',raw={'invitation_status':'retry'})
    rows=past+current+[recent];before={r['id'] for r in rows};seen=set()
    for turn in range(3):
        batch=public.invitation_batch(rows,10)
        assert {r['id'] for r in batch}==before and len(batch)==len(before)
        assert len([r for r in batch[:10] if r['event_date']>='2026-11-05'])==8
        assert len([r for r in batch[:10] if r['event_date']<'2026-11-05'])==2
        for row in batch[:10]:
            seen.add(row['id']);row['raw']['invitation_checked_at']=f'2026-11-05T10:{turn:02d}:00Z'
    assert {r['id'] for r in current}<=seen and 'crisis' in seen
    assert public.invitation_batch(list(reversed(rows)),10)==public.invitation_batch(rows,10)


def test_regular_entrypoint_replays_out_of_window_retry_and_deduplicates(monkeypatch):
    import sync_committee_originals as originals
    row=dict(id='past',event_date='2026-09-01',event_type='seminar',source_url='official',raw={'invitation_status':'retry'})
    monkeypatch.setenv('SUPABASE_URL','https://unused.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fixture')
    queries=[]
    def get(a,k,q):
        queries.append(q)
        if q.startswith('category_rules'):return []
        return [deepcopy(row)] if 'invitation_status.eq.retry' in q else []
    monkeypatch.setattr(originals,'get_json',get)
    collect=Mock();monkeypatch.setattr(public,'enrich_public_events',collect)
    originals.main()
    assert collect.call_args.args[2]==[row]
    assert any('invitation_status.eq.retry' in q for q in queries)


@pytest.mark.parametrize('page,idd,day',[
    ('22965','281727','2026-11-12'), ('22953','281687','2026-11-03')])
def test_programme_fixtures_map_to_exact_events_via_existing_rpc(monkeypatch,page,idd,day):
    import sync_committee_originals as originals
    import reconcile
    content.reset()
    name=f'psp-{idd}.pdf'
    data=(FIX/name).read_bytes()
    expected=json.loads((FIX/'sources.json').read_text(encoding='utf-8'))[name]['sha256']
    assert hashlib.sha256(data).hexdigest()==expected
    monkeypatch.setattr(public,'source_get',lambda _:Mock(text=(FIX/f'psp-{page}.html').read_text(encoding='utf-8')))
    monkeypatch.setattr(documents,'source_get',lambda _:Mock(content=data,headers={'Content-Type':'application/pdf'}))
    saved=[];items={};calls=[]
    monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(deepcopy(rows)))
    monkeypatch.setattr(originals,'get_json',lambda *a:list(items.values()))
    def post(url,**kwargs):
        payload=kwargs['json'];calls.append(deepcopy(payload))
        assert payload['p_event_id']=='event:'+page and payload['p_complete'] is False
        items.update({i['id']:i for i in payload['p_items']})
        return SimpleNamespace(raise_for_status=lambda:None)
    monkeypatch.setattr(reconcile.requests,'post',post)
    event=dict(id='event:'+page,event_date=day,event_type='seminar',source_url='https://public.psp.cz/zprava/'+page,
               raw={'invitation_status':'no_attachment'})
    now=[datetime(2026,11,5,12,tzinfo=timezone.utc)]
    monkeypatch.setattr(public,'programme_now',lambda:now[0])
    for _ in range(3):
        public.enrich_public_events('https://unused.invalid','fixture',[event],[]);event=saved[-1]
        now[0]+=timedelta(hours=6) # Genuine subsequent due revalidations.
    assert len(items)==5 and len(calls)==3
    assert all(i['source_url'].endswith('idd='+idd) for i in items.values())
    assert event['raw']['invitation_programme_checked_at'] and event['raw']['invitation_status']=='read'
    assert all('Pro vstup do budovy' not in i['title'] for i in items.values())


def test_existing_future_event_can_gain_inline_programme_without_attachment(monkeypatch):
    import sync_committee_originals as originals
    content.reset();writes=[];saved=[]
    monkeypatch.setattr(public,'source_get',lambda _:Mock(text='<main><h1>Event</h1><h2>PROGRAM</h2><p>13:00 Opening</p><p>14:00 Discussion</p></main>'))
    monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(deepcopy(rows)))
    monkeypatch.setattr(originals,'replace_items',lambda a,k,e,r,rows,u:writes.append((e['id'],rows,u)))
    event=dict(id='known',event_date='2026-11-12',event_type='seminar',source_url='https://public.psp.cz/zprava/22965',raw={'invitation_status':'no_attachment'})
    public.enrich_public_events('unused','unused',[event],[])
    assert len(writes[0][1])==2 and writes[0][0]=='known'
    assert saved[-1]['raw']['invitation_status']=='read' and saved[-1]['raw']['invitation_html']['source_hash']
    assert saved[-1]['raw']['programme_availability']=='COMPLETE'


def test_attachment_transport_failure_is_unverified_not_missing(monkeypatch):
    import sync_committee_originals as originals
    content.reset()
    monkeypatch.setattr(public,'source_get',lambda _:Mock(text='<main><a href="/test.pdf">Programme</a></main>'))
    monkeypatch.setattr(public,'programme_lines',Mock(side_effect=requests.Timeout('fixture')))
    saved=[];monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(deepcopy(rows)))
    writer=Mock();monkeypatch.setattr(originals,'replace_items',writer)
    public.enrich_public_events('unused','unused',[dict(id='known',event_date='2026-11-12',event_type='seminar',source_url='https://public.psp.cz/zprava/22965',raw={})],[])
    assert content.observations('known')[0]['state']=='UNVERIFIED'
    assert saved[-1]['raw']['programme_availability']=='UNVERIFIED'
    writer.assert_not_called()


def test_budget_deferral_is_durable_without_fabricating_a_source_attempt(monkeypatch):
    content.reset();saved=[]
    monkeypatch.setenv('PUBLIC_INVITATION_LIMIT','0')
    monkeypatch.setattr(public,'source_get',Mock(side_effect=AssertionError('No fetch budget')))
    monkeypatch.setattr(public,'upsert_changed',lambda a,k,t,rows:saved.extend(deepcopy(rows)))
    event=dict(id='new',event_date='2026-11-12',event_type='seminar',source_url='https://public.psp.cz/zprava/22965',raw={})
    public.enrich_public_events('unused','unused',[event],[])
    assert saved[-1]['raw']['invitation_status']=='retry'
    assert saved[-1]['raw']['programme_availability']=='UNVERIFIED'
    assert 'invitation_checked_at' not in saved[-1]['raw']
    assert saved[-1]['raw']['content_completeness'][0]['reason']=='bounded_invitation_budget'
