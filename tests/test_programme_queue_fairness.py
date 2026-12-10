"""Ordinary multi-run selection, captured writes only; no approved-ID shortcut."""
from copy import deepcopy
from datetime import date,datetime,timedelta,timezone
from types import SimpleNamespace
import requests
import public_agenda as public
import runtime
import sync_committee_originals as originals
import reconcile


def test_normal_pipeline_drains_more_than_batch_with_late_publication_and_timeout(monkeypatch):
    clock=[datetime(2026,11,5,12,tzinfo=timezone.utc)]
    monkeypatch.setattr(public,'programme_now',lambda:clock[0])
    monkeypatch.setattr(runtime,'today',lambda:clock[0].date())
    monkeypatch.setenv('PUBLIC_INVITATION_LIMIT','4')
    rows={str(i):dict(id=str(i),event_date='2026-11-12' if i<9 else '2026-08-01',
        event_type='seminar',source_url='https://public.psp.cz/zprava/'+str(i),raw={}) for i in range(14)}
    items={};attempts={};published=set(range(14))-{3};completed=set();batch_sizes=[]
    def upsert(a,k,t,values):
        assert t=='events' # No discovery/checkpoint or processing-job writes.
        for e in values:rows[e['id']]=deepcopy(e)
    monkeypatch.setattr(public,'upsert_changed',upsert)
    monkeypatch.setattr(originals,'get_json',lambda a,k,q:[v for v in items.values() if v['event_id']==q.split('event_id=eq.')[1]])
    def page(url):
        identity=int(url.rsplit('/',1)[1]);attempts[identity]=attempts.get(identity,0)+1
        if identity==2 and attempts[identity]==1:raise requests.Timeout('bounded timeout')
        if identity not in published:return SimpleNamespace(text='<main>No programme yet</main>')
        return SimpleNamespace(text='<main><h2>PROGRAM</h2><p>13:00 First block</p><p>14:00 Closing</p></main>')
    monkeypatch.setattr(public,'source_get',page)
    def post(url,**kw):
        p=kw['json'];completed.add(int(p['p_event_id']))
        for r in p['p_items']:items[r['id']]=deepcopy(r)
        return SimpleNamespace(raise_for_status=lambda:None)
    monkeypatch.setattr(reconcile.requests,'post',post)
    first_pending=None;trace=[]
    for turn in range(12):
        if turn==4:published.add(3) # Same old identity, newly available programme.
        public.enrich_public_events('https://unused.invalid','fixture',list(deepcopy(rows).values()),[])
        stats=runtime.STATS['public_programmes'];batch_sizes.append(stats['selected'])
        trace.append((turn+1,stats['selected'],stats['processed'],stats['waiting']))
        if turn==0:
            first_pending={k for k,e in rows.items() if public.programme_pending(e)}
            assert len(first_pending)>=10 and all(rows[k]['raw'].get('invitation_queued_at') for k in first_pending)
        clock[0]+=timedelta(hours=2)
    assert completed==set(range(14))
    assert len(items)==28 and batch_sizes[0]==4 and max(batch_sizes)<=4
    assert attempts[2]>=2 and attempts[3]>=2
    assert {str(i) for i in range(9,14)}<=set(rows) # Historical lane actually ran.
    assert all(e['raw'].get('invitation_programme_checked_at') for e in rows.values())
    assert runtime.STATS['public_programmes']['waiting']==0
    print('ordinary programme replay (run,selected,processed,waiting):',trace)
    # No discovery/checkpoint writer is called here: only exact events/agendas.


def test_cooldown_tail_retained_then_actually_selected(monkeypatch):
    now=datetime(2026,11,5,12,tzinfo=timezone.utc)
    monkeypatch.setattr(public,'programme_now',lambda:now)
    monkeypatch.setattr(runtime,'today',lambda:now.date())
    cold=dict(id='cold',event_date='2026-08-01',source_url='official',raw={
        'invitation_status':'retry','invitation_checked_at':'2026-08-01T00:00:00Z',
        'invitation_retry_sources':[{'url':'official','retry_after':(now+timedelta(minutes=10)).isoformat()}]})
    fresh=dict(id='fresh',event_date='2026-11-06',source_url='other',raw={})
    ordered=public.invitation_batch([cold,fresh],1)
    assert ordered[0]['id']=='fresh' and {e['id'] for e in ordered}=={'cold','fresh'}
    now+=timedelta(minutes=11)
    assert public.invitation_batch([fresh,cold],1)[0]['id']=='cold'


def test_pending_beats_revalidation_and_old_lane_cannot_starve(monkeypatch):
    now=datetime(2026,11,5,12,tzinfo=timezone.utc)
    monkeypatch.setattr(public,'programme_now',lambda:now)
    monkeypatch.setattr(runtime,'today',lambda:now.date())
    old=[dict(id='old'+str(i),event_date='2026-07-01',raw={'invitation_status':'retry','invitation_checked_at':'2026-10-01T00:00:00Z'}) for i in range(5)]
    review=dict(id='review',event_date='2026-11-05',raw={'invitation_status':'read','invitation_programme_checked_at':'2026-11-01T00:00:00Z','invitation_checked_at':'2026-11-01T00:00:00Z'})
    changed=dict(id='changed',event_date='2026-11-12',raw={'invitation_status':'retry','invitation_checked_at':'2026-11-01T00:00:00Z'})
    seen=set()
    for turn in range(5):
        new=[dict(id=f'new{turn}-{i}',event_date='2026-11-05',raw={'invitation_queued_at':now.isoformat()}) for i in range(12)]
        batch=public.invitation_batch(new+old+[review,changed],5)[:5]
        if turn==0:assert batch[0]['id']=='changed'
        for e in batch:
            seen.add(e['id']);e['raw']['invitation_checked_at']=(now+timedelta(minutes=turn)).isoformat()
        assert public.invitation_batch(list(reversed(new+old+[review,changed])),5)==public.invitation_batch(new+old+[review,changed],5)
    assert {e['id'] for e in old}<=seen


def test_both_entrypoints_retain_out_of_window_unattempted_and_no_attachment(monkeypatch):
    queries=[];old=dict(id='old',event_date='2026-01-01',raw={})
    def get(a,k,q):
        queries.append(q)
        return [deepcopy(old)] if 'invitation_programme_checked_at.is.null' in q else []
    assert public.retained_public_events('unused','unused',[],get)==[old]
    assert any('no_attachment' in q for q in queries)
    assert any('event_date.gte.' in q for q in queries)
    assert len(queries)==1 # One paginated union, not four copies of document text.


def test_html_cooldown_does_not_hide_ready_known_attachment(monkeypatch):
    now=datetime(2026,11,5,12,tzinfo=timezone.utc)
    e=dict(id='x',event_date='2026-11-12',source_url='page',raw={'invitation_status':'retry',
        'invitation_sources':['pdf'],'invitation_retry_sources':[{'url':'page','retry_after':(now+timedelta(hours=1)).isoformat()}]})
    assert public.programme_due(e,now)


def test_committee_entrypoint_retains_and_actually_drains_old_work(monkeypatch):
    now=datetime(2026,11,5,12,tzinfo=timezone.utc)
    monkeypatch.setattr(public,'programme_now',lambda:now)
    monkeypatch.setattr(runtime,'today',lambda:now.date())
    monkeypatch.setattr(originals,'prague_today',lambda:now.date())
    monkeypatch.setenv('PUBLIC_INVITATION_LIMIT','2')
    monkeypatch.setenv('SUPABASE_URL','https://unused.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fixture')
    events={str(i):dict(id=str(i),event_date='2026-08-01',event_type=next(iter(originals.TYPES)),
        source_url=f'https://public.psp.cz/sqw/text/text2.sqw?idd={i+100}',raw={}) for i in range(5)}
    saved=set()
    def get(a,k,q):
        if q.startswith('category_rules'):return []
        return deepcopy(list(events.values())) if 'invitation_programme_checked_at.is.null' in q or 'invitation_status.eq.retry' in q else []
    monkeypatch.setattr(originals,'get_json',get)
    def upsert(a,k,t,rows):
        assert t=='events'
        for e in rows:
            assert not any(k.startswith('_') for k in e)
            events[e['id']]=deepcopy(e)
    monkeypatch.setattr(originals,'upsert_changed',upsert)
    monkeypatch.setattr(originals,'fetch_lines',lambda url:['PROGRAM','1. First block','2. Closing','Predseda'])
    monkeypatch.setattr(originals,'replace_items',lambda a,k,e,r,rows,u:saved.add(e['id']))
    monkeypatch.setattr(public,'enrich_public_events',lambda *a:None)
    for turn in range(4):
        originals.main();now+=timedelta(minutes=1)
    assert saved==set(events) # All attempted through the ordinary main() path.
    assert runtime.STATS['committee_programmes']['selected']<=2



def test_committee_handoff_observes_acknowledged_item_and_stop_is_not_source_retry(monkeypatch):
    import pytest
    from daily_budget import DailyBudgetStop
    now=datetime(2026,11,22,12,tzinfo=timezone.utc)
    monkeypatch.setattr(public,'programme_now',lambda:now)
    monkeypatch.setattr(originals,'prague_today',lambda:now.date())
    monkeypatch.setattr(runtime,'today',lambda:now.date())
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    events={str(i):dict(id=str(i),event_date='2026-11-24',event_type='komise',
        source_url=f'https://public.psp.cz/sqw/text/orig2.sqw?idd={i}',raw={})for i in (1,2)}
    writes=[]
    def get(a,k,q):return []if q.startswith('category_rules?')else deepcopy(list(events.values()))
    monkeypatch.setattr(originals,'get_json',get)
    monkeypatch.setattr(public,'retained_public_events',lambda a,k,ev,get:ev)
    monkeypatch.setattr(originals,'fetch_lines',lambda u:['1. First block','V Praze dne'])
    monkeypatch.setattr(originals,'replace_items',lambda *a:None)
    monkeypatch.setattr(public,'enrich_public_events',lambda *a:pytest.fail('STOP must prevent later public batch'))
    def save(a,k,t,values):
        for e in values:events[e['id']]=deepcopy(e);writes.append(e['id'])
    monkeypatch.setattr(originals,'upsert_changed',save)
    def stop():
        assert events['1']['raw']['invitation_status']=='read'
        assert events['1']['raw']['invitation_programme_checked_at']
        assert not events['2']['raw']
        raise DailyBudgetStop('existing global budget stop')
    with runtime.item_handoffs(stop),pytest.raises(DailyBudgetStop):originals.main()
    assert writes==['1'] and not events['2']['raw']


def test_public_handoff_runs_after_save_before_next_event(monkeypatch):
    now=datetime(2026,11,22,12,tzinfo=timezone.utc)
    monkeypatch.setattr(public,'programme_now',lambda:now);monkeypatch.setattr(runtime,'today',lambda:now.date())
    events=[dict(id=str(i),event_date='2026-11-24',event_type='seminar',
        source_url=f'https://public.psp.cz/zprava/{i}',raw={})for i in (1,2)]
    saved={};order=[]
    def save(a,k,t,rows):
        for row in rows:saved[row['id']]=deepcopy(row)
    monkeypatch.setattr(public,'upsert_changed',save)
    monkeypatch.setattr(public,'source_get',lambda u:SimpleNamespace(text='<main>PROGRAM 13:00 First block 14:00 Closing</main>'))
    monkeypatch.setattr(originals,'replace_items',lambda *a:None)
    def handoff():
        current=str(len(order)+1)
        assert saved[current]['raw']['invitation_checked_at']
        if current=='1':assert '2'not in saved
        order.append(current)
    with runtime.item_handoffs(handoff):public.enrich_public_events('db','offline',events,[])
    assert order==['1','2']
