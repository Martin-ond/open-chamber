from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from io import BytesIO
from types import SimpleNamespace

import pytest
import requests

import short_collect as short
import sync_stop_gate


NOW=datetime(2026,12,9,12,15,tzinfo=timezone.utc)
RSS='''<rss><channel>
<item><title>114/4 Pozměňovací a jiné návrhy</title>
<link>https://www.psp.cz/sqw/historie.sqw?o=10&amp;t=114&amp;rss-cz=4</link>
<pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>PN 2000</title><link>https://www.psp.cz/sqw/sd.sqw?o=10&amp;cd=2000</link>
<pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>'''.encode()


def register(no,sd):
    return (f'<h1>Písemné pozměňovací návrhy k sněmovnímu tisku {no}</h1>'
            f'<table><tr><th>PN</th><th>Předkladatel</th><th>Dokument</th><th>Datum</th></tr>'
            f'<tr><td>{sd}</td><td>Test</td><td><a href="/sqw/text/orig2.sqw?idd=333">DOC</a></td>'
            '<td>Text</td><td>9. 12. 2026</td></tr></table>')


def test_stale_zip_and_rss_do_not_supply_individual_pn():
    docs=short.inventory.rss_documents(RSS,NOW)
    assert [(r['kind'],r['print_no'],r['suffix']) for r in docs]==[('amendment_summary','114','4')]
    report={'checkpoint':{'archive_pending':{}},'unverified':{},'sources':{},'pn_observations':[]}
    archive={'state':'OBSERVED','last_modified':format_datetime(NOW-timedelta(days=2)),
             'sha256':'snapshot','rows':{'2000':{'print_no':'114'}}}
    assert short.observe_archive(report,archive,({},'older'),NOW)==set()
    assert report['pn_observations']==[]
    assert report['unverified']=={'sd_zip':'stale_or_unavailable'}


def test_checkpoint_retries_failed_registry_and_rechecks_near_calendar(monkeypatch):
    class Clock(datetime):
        instant=NOW
        @classmethod
        def now(cls,tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(short,'datetime',Clock)
    monkeypatch.setenv('SUPABASE_URL','https://fixture.invalid')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fixture')
    calls=[];writes=[];saved={};receipts={}
    old={'sd_no':'2001','print_no':'120','official_sd_id':'32200','source_timestamp':None}
    snapshot={'state':'OBSERVED','last_modified':format_datetime(NOW),'sha256':'zip','rows':{'2001':old}}
    monkeypatch.setattr(short,'previous_checkpoint',lambda *_:deepcopy(receipts))
    monkeypatch.setattr(short.runtime,'get_all',lambda *_args,**_kwargs:[])
    monkeypatch.setattr(short.runtime,'source_get',lambda url:(calls.append(url),SimpleNamespace(content=RSS))[1])
    monkeypatch.setattr(short,'archive_baseline',lambda: (snapshot['rows'] if receipts else {},'prior'))
    monkeypatch.setattr(short.inventory,'load',lambda:(calls.append('zip'),snapshot)[1])
    monkeypatch.setattr(short.pn,'discover_central_amendment_prints',lambda:(calls.append('index'),{'114','120'})[1])
    monkeypatch.setattr(short.psp_registry,'cached_process_snapshot',lambda:{})
    monkeypatch.setattr(short.inventory,'process_priorities',lambda *_:({'114','120'},set(),set()))
    monkeypatch.setattr(short.inventory,'pending_registers',lambda:{})
    monkeypatch.setattr(short.inventory,'confirm_html',lambda *_:None)
    monkeypatch.setattr(short.inventory,'confirm_register',lambda *_:None)
    monkeypatch.setattr(short.calendar,'memo',lambda _,parse:parse())

    def page(url):
        calls.append(url)
        if 'k=202' in url:return '<h2>9. prosince 2026</h2>'
        day=Clock.instant.date()+(timedelta(days=1) if url.endswith('10') else timedelta())
        status='zrušena' if receipts else 'od 13:15'
        return (f'<h1>{day.day}. prosince 2026</h1><h3>Schůze výborů</h3>'
                f'<p>Výbor <a href="text/text2.sqw?idd=291524">č. 24</a> {status}</p>')

    def pn_page(url):
        calls.append(url)
        if 'ct=114' in url:
            if not receipts:raise requests.ConnectTimeout()
            return register('114','2020')
        return register('120','2002')

    def preimages(_,__,path):
        assert '&print_no=eq.' in path
        return [r for r in saved.values() if r['print_no']==path.split('=')[-1]]

    def write(_,__,table,rows):
        assert table=='amendments'
        writes.extend((table,r['amendment_no']) for r in rows)
        saved.update({r['id']:deepcopy(r) for r in rows})

    monkeypatch.setattr(short.calendar,'fetch',page)
    monkeypatch.setattr(short.calendar,'save_events',lambda rows,_:writes.extend(
        ('calendar',r['id'],r['status']) for r in rows))
    monkeypatch.setattr(short.pn,'fetch',pn_page)
    monkeypatch.setattr(short.pn,'get',preimages)
    monkeypatch.setattr(short.pn,'upsert',write)
    # Keep the optional history read a safe no-op in this source-outage replay.
    saved_attempt=short.attempt
    monkeypatch.setattr(short,'attempt',lambda report,source,fetch:
        None if source.startswith('history:') else saved_attempt(report,source,fetch))
    # Both slots are deliberately inside today's window so the same verified
    # day must be refreshed even if the weekly and RSS inventories are unchanged.
    first=short.main()
    stats=deepcopy(short.runtime.STATS['short_collect'])
    assert first['entities_deferred_unverified']==3
    assert first['pn_register_coverage']['unverified']==['114','120']
    assert first['pn_register_coverage']['complete'] is False
    assert first['calendar_coverage']['complete'] is False
    assert stats['checkpoint']['register_pending']['114']['reason']=='short_collect_deferred'
    assert stats['registers_verified']==[]
    assert ('amendments','2001') not in writes
    assert {r['verification'] for r in stats['pn_observations']}=={
        'print_publication','export_only','registry_observed'}
    assert len(calls)<=8
    receipts.update(stats['checkpoint'])
    receipts['calendar_pending']['2026-12-11']={'reason':'ConnectTimeout',
        'first_deferred_at':NOW.timestamp(),'last_deferred_at':NOW.timestamp()}
    calls.clear();writes.clear()
    Clock.instant=NOW+timedelta(hours=3)
    result=short.main()
    stats=short.runtime.STATS['short_collect']
    assert stats['registers_verified']==['114']
    assert result['pn_register_coverage']['unverified']==['120']
    assert '114' not in stats['checkpoint']['register_pending']
    assert all(r['kind']!='amendment_summary' for r in stats['pn_observations'])
    assert ('amendments','2020') in writes
    assert ('amendments','2002') not in writes
    assert ('calendar','psp:invite:291524','cancelled') in writes
    assert any(url.endswith('dx=20261211') for url in calls)
    assert len(calls)<=8


def test_db_write_error_propagates_and_does_not_confirm(monkeypatch):
    report={'checkpoint':{'registers':{},'archive_pending':{}},
            'pn_observations':[],'registers_verified':[]}
    monkeypatch.setattr(short,'print_preimages',lambda *_:{})
    def failed(*_):raise short.runtime.DatabaseUnavailable('commit not acknowledged')
    monkeypatch.setattr(short.pn,'upsert',failed)
    with pytest.raises(short.runtime.DatabaseUnavailable):
        short.collect_register('api','key','114',NOW,report,register('114','2020'))
    assert report['checkpoint']['registers']=={}
    assert report['pn_observations']==[]


@pytest.mark.parametrize('outcome',['acknowledged','prewrite_stop','unconfirmed'])
def test_short_calendar_write_reserves_acknowledgement_and_checkpoints_only_confirmed_day(monkeypatch,outcome):
    from daily_budget import DailyBudget,DailyBudgetStop
    from urllib3.response import HTTPResponse

    api='https://fixture.invalid'
    monkeypatch.setenv('SUPABASE_URL',api)
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fixture')
    monkeypatch.setattr(short.runtime,'get_all',lambda *_:[])
    monkeypatch.setattr(short.calendar,'fetch',lambda _:'fixture calendar')
    monkeypatch.setattr(short.calendar,'validate_calendar',lambda *_:None)
    monkeypatch.setattr(short.calendar,'parse_day',lambda *_a,**_k:[
        {'id':'fixture-event','event_date':'2026-12-09','status':'active'}])
    clock=[0]
    budget=DailyBudget(clock=lambda:clock[0],seconds=150,active_seconds=90,
                       reconcile_reports=True,active_write_timeout=(10,30))
    clock[0]=50 if outcome=='prewrite_stop' else 10
    report={'checkpoint':{'calendar':{},'calendar_pending':{}},
            'calendar_plan':[],'calendar_changes':{},'days_verified':[],'unverified':{}}
    sent=[]

    def request(session,method,url,**kwargs):
        assert kwargs['timeout']==60  # The same shared calendar writer as run #201.
        return session.send(requests.Request(method,url).prepare(),timeout=kwargs['timeout'])

    def send(_session,prepared,**kwargs):
        timeout=kwargs['timeout']
        sent.append((prepared.url,timeout.connect_timeout,timeout.read_timeout))
        if outcome=='unconfirmed':raise requests.ReadTimeout()
        response=requests.Response()
        response.status_code=201
        response.raw=HTTPResponse(body=BytesIO(b''),preload_content=False)
        return response

    monkeypatch.setattr(requests.sessions.Session,'request',request)
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    with budget.transport(api),short.runtime.regular_io():
        if outcome=='prewrite_stop':
            with pytest.raises(DailyBudgetStop,match='DAILY_WRITE_ACK_TIME_STOP'):
                short.check_calendar(api,'fixture',NOW.date(),NOW,report)
        elif outcome=='unconfirmed':
            with pytest.raises(short.runtime.DatabaseUnavailable) as error:
                short.check_calendar(api,'fixture',NOW.date(),NOW,report)
            assert error.value.uncertain_write
            with pytest.raises(short.runtime.DatabaseUnavailable):
                requests.post(api+'/rest/v1/events',timeout=60)
        else:
            short.check_calendar(api,'fixture',NOW.date(),NOW,report)

    assert sent==([] if outcome=='prewrite_stop' else [(api+'/rest/v1/events',10,30)])
    day='2026-12-09'
    if outcome=='acknowledged':
        assert report['days_verified']==[day] and not report['checkpoint']['calendar_pending']
    else:
        assert report['days_verified']==[] and not report['checkpoint']['calendar']
        assert report['checkpoint']['calendar_pending'][day]['reason']=='calendar_confirmation_pending'


def test_full_coverage_receipt_prevents_repeating_recent_register(monkeypatch):
    checked=NOW.isoformat()
    monkeypatch.setattr(short,'latest_receipt_field',lambda _,__,mode,___:
        {'finished_at':checked,'registers':['114'],'calendar':['2026-12-09']} if mode=='collect' else
        {'checkpoint':{'register_pending':{'114':{'reason':'timeout'}}}})
    state=short.previous_checkpoint('api','key')
    assert state['register_pending']=={}
    assert short.choose_registers({'114','120'},{'114','120'},set(),set(),{},state['registers'],
                                (NOW+timedelta(hours=1)).timestamp())==['120']
    local=NOW.astimezone(short.psp_registry.PRAGUE)
    assert short.choose_days(local,state['calendar'],set())[0]==local.date()
    evening=local.replace(hour=19)
    assert short.choose_days(evening,{},set())[0]==local.date()+timedelta(days=1)
    assert short.choose_days(evening,{},set(),[('19:30','active')])[0]==local.date()


def test_recent_timeout_survives_older_full_coverage_and_gets_next_calendar_turn(monkeypatch):
    day='2026-12-12'
    fail_at=(NOW+timedelta(hours=1)).timestamp()
    pending={'reason':'ConnectTimeout','first_deferred_at':fail_at,'last_deferred_at':fail_at}
    monkeypatch.setattr(short,'latest_receipt_field',lambda _,__,mode,___:
        {'finished_at':NOW.isoformat(),'registers':['114'],'calendar':[day]} if mode=='collect' else
        {'checkpoint':{'register_pending':{'114':pending},'calendar_pending':{day:pending}}})
    state=short.previous_checkpoint('api','key')
    assert state['register_pending']=={'114':pending}
    assert state['calendar_pending']=={day:pending}
    local=NOW.astimezone(short.psp_registry.PRAGUE)
    assert short.choose_days(local,state['calendar'],set(),pending=state['calendar_pending'])[1].isoformat()==day


def test_scoped_feed_reads_only_changed_print(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL','https://fixture.invalid')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fixture')
    paths=[]
    monkeypatch.setattr(short.sync_changes,'get',lambda _,__,path:(paths.append(path),[])[1])
    monkeypatch.setattr(short.sync_changes,'upsert',lambda *args:0)
    assert short.sync_changes.main(print_nos={'114'})['feed']['status']=='SCOPED'
    assert len(paths)==4
    assert all('&print_no=in.(114)' in path for path in paths)


def test_scoped_feed_cannot_reset_full_feed_stop():
    runs=[{'id':i} for i in (1,2,3)]
    rows=[{'run_id':i,'status':'partial','finished_at':'now','message':mode,
           'stages':[{'stage':'short_collect','feed':{'status':'SCOPED'}}] if i==2 else []}
          for i,mode in enumerate(('collect','collect-lite','collect'),1)]
    with pytest.raises(sync_stop_gate.SyncStopped) as caught:
        sync_stop_gate.assess(runs,rows)
    assert caught.value.gate_reason=='two_consecutive_critical_feed_failures'
