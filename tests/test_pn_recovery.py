"""Deterministic local recovery simulations; network and production I/O forbidden."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit,parse_qs
import json
import os

import pytest
import requests
import runtime
import pn_inventory as inventory
import legislative_enrich as enrich
import run_sync


class Clock:
    def __init__(self):self.now=1000.
    def monotonic(self):return self.now
    def wall(self):return 1795258800.+self.now
    def advance(self,seconds):self.now+=seconds


@pytest.fixture
def clock(monkeypatch):
    c=Clock()
    monkeypatch.setattr(runtime.time,'monotonic',c.monotonic)
    monkeypatch.setattr(runtime.time,'time',c.wall)
    monkeypatch.setattr(runtime.time,'sleep',c.advance)
    monkeypatch.setattr(runtime,'_source_session',None)
    monkeypatch.setattr(runtime,'_stage_deadline',None)
    monkeypatch.setattr(runtime,'_started',c.now)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    monkeypatch.setenv('SOURCE_CACHE_SECONDS','0')
    monkeypatch.setenv('SOURCE_TRANSPORT','requests')
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    return c


def response(body=b'offline',status=200):
    r=requests.Response();r.status_code=status;r._content=body
    return r


def html(no):
    return ('<main><h1>Sněmovní tisk '+no+'</h1><table><tr><th>Číslo</th><th>Předkladatel</th>'
            '<th>Dokument</th><th>Popis</th><th>Datum</th></tr><tr><td>'+str(3000+int(no))+
            '</td><td>Offline author</td><td><a href="/sqw/text/orig2.sqw?idd='+str(90000+int(no))+
            '">PN.docx</a></td><td>Offline PN</td><td>21. 11. 2026</td></tr></table></main>')


def setup_discovery(monkeypatch,prints):
    rows={};writes=[]
    monkeypatch.setattr(enrich,'get',lambda _a,_k,q:list(rows.values())if q.startswith('amendments?')else[])
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:set(prints))
    monkeypatch.setattr(inventory,'load',lambda:{'state':'UNAVAILABLE'})
    def write(_a,_k,table,items):
        assert table=='amendments'
        for item in items:
            # Same volatile-field rule as runtime; this is an isolated write sink.
            old=rows.get(item['id'],{})
            project=lambda r:{k:v for k,v in r.items()if k not in runtime.VOLATILE}
            if project(old)!=project(item):writes.append(item['id'])
            rows[item['id']]=deepcopy(item)
    monkeypatch.setattr(enrich,'upsert',write)
    return rows,writes


@pytest.mark.parametrize('failures',[1,2,3])
def test_transient_then_success_or_one_half_open(monkeypatch,clock,failures):
    get=Mock(side_effect=[requests.ConnectTimeout('redact')]*failures+[response()])
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    with runtime.regular_io():
        for _ in range(failures):
            with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/sqw/ppn.sqw?o=10&ct=300')
        if failures==3:
            assert not runtime.source_ready('https://www.psp.cz/sqw/ppn.sqw?o=10&ct=324')
            with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://www.psp.cz/sqw/ppn.sqw?o=10&ct=324')
            assert get.call_count==3
            clock.advance(31)
        runtime.source_request('https://www.psp.cz/sqw/ppn.sqw?o=10&ct=324')
        assert not runtime._host_failures and not runtime._host_probed
    assert get.call_count==failures+1


def test_failed_half_open_stays_latched_no_probe_storm(monkeypatch,clock):
    get=Mock(side_effect=requests.ConnectTimeout('offline'));monkeypatch.setattr(requests.sessions.Session,'get',get)
    with runtime.regular_io():
        for _ in range(3):
            with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/a')
        clock.advance(31)
        with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/probe')
        clock.advance(300)
        for _ in range(10):
            assert not runtime.source_ready('https://www.psp.cz/other')
            with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://www.psp.cz/other')
    assert get.call_count==4


def test_stage_yield_does_not_consume_unsent_probe(monkeypatch,clock):
    runtime._host_failures['www.psp.cz']=3;runtime._host_opened['www.psp.cz']=clock.now-31
    get=Mock(return_value=response());monkeypatch.setattr(requests.sessions.Session,'get',get)
    with runtime.regular_io():
        monkeypatch.setattr(runtime,'_stage_deadline',clock.now+1)
        with pytest.raises(runtime.SourceStageDeferred):runtime.source_request('https://www.psp.cz/first',timeout=(10,12))
        assert not runtime._host_probed and not get.called
        runtime._stage_deadline=None
        runtime.source_request('https://www.psp.cz/next',timeout=(10,12))
    assert get.call_count==1


def test_blocked_retry_preserves_actual_connect_timeout_cause(monkeypatch,clock):
    runtime._host_failures['www.psp.cz']=2
    get=Mock(side_effect=requests.ConnectTimeout('SECRET connection details'))
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    url='https://www.psp.cz/sqw/ppn.sqw?o=10&ct=72'
    with runtime.regular_io():
        with pytest.raises(runtime.SourceUnavailable)as failure:runtime.source_get(url)
        assert isinstance(failure.value.__cause__,requests.ConnectTimeout)
        detail=enrich.pn_source_failure(failure.value,url)
        assert detail['deferral']=='host_circuit'and detail['cause_type']=='ConnectTimeout'
        assert 'SECRET'not in json.dumps(detail)
        assert runtime.source_diagnostics()['counts']['network_error']==1
        assert runtime.source_diagnostics()['counts']['circuit_opened']==1
        assert runtime.source_diagnostics()['counts']['circuit_deferred']==1
    assert get.call_count==1


def test_send_budget_denial_does_not_consume_probe(monkeypatch,clock):
    from daily_budget import DailyBudget,DailyStageDeferred
    budget=DailyBudget(clock=clock.monotonic);budget.begin_stage('legislative_enrich',['legislative_enrich'])
    budget.stage_http_end=0;monkeypatch.setattr(runtime,'_daily_budget',budget)
    runtime._host_failures['www.psp.cz']=3;runtime._host_opened['www.psp.cz']=clock.now-31
    wire=[]
    def get(session,url,**kw):
        budget.start(False);wire.append(url);return response()
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    with runtime.regular_io():
        with pytest.raises(DailyStageDeferred):runtime.source_request('https://www.psp.cz/a')
        assert not runtime._host_probed and not wire and budget.requests==0
        budget.end_stage();runtime.source_request('https://www.psp.cz/b')
    assert len(wire)==budget.requests==1


def test_cap_six_counts_real_calls_and_redirect_hops(monkeypatch,clock):
    get=Mock(return_value=response());monkeypatch.setattr(requests.sessions.Session,'get',get)
    with runtime.regular_io(),runtime.bounded_source_attempts(6)as ledger:
        for _ in range(6):runtime.source_request('https://www.psp.cz/a')
        with pytest.raises(runtime.SourceRecoveryDeferred):runtime.source_request('https://www.psp.cz/seventh')
        assert ledger['attempts']==get.call_count==6
    redirects=[]
    for target in ('next','last'):
        redirected=response(status=302);redirected.headers['Location']='https://www.psp.cz/'+target
        redirects.append(redirected)
    get.reset_mock();get.side_effect=redirects
    with runtime.regular_io(),runtime.bounded_source_attempts(2)as ledger:
        with pytest.raises(runtime.SourceRecoveryDeferred):runtime.source_get('https://www.psp.cz/redirect')
    assert get.call_count==ledger['attempts']==2
    assert all(call.kwargs['allow_redirects']is False for call in get.call_args_list)


def test_failed_url_cooldown_is_not_bypassed_or_refreshed(monkeypatch,clock):
    get=Mock(side_effect=requests.ConnectTimeout('offline'));monkeypatch.setattr(requests.sessions.Session,'get',get)
    url='https://www.psp.cz/sqw/ppn.sqw?o=10&ct=300'
    with runtime.regular_io():
        with pytest.raises(runtime.SourceUnavailable):runtime.source_get(url)
        retry=runtime.source_retry_at(url);before=get.call_count
        clock.advance(31)
        assert not runtime.source_ready(url)
        with pytest.raises(runtime.SourceUnavailable):runtime.source_get(url)
        assert get.call_count==before and runtime.source_retry_at(url)==retry
    clock.advance(901);get.side_effect=None;get.return_value=response()
    with runtime.regular_io():
        assert runtime.source_ready(url)
        runtime.source_get(url)
        assert runtime.source_retry_at(url)is None


def test_integrated_catch_up_respects_circuit_cap_confirmed_prefix_and_cooldown(monkeypatch,clock):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    prints={str(n)for n in range(1,15)};rows,writes=setup_discovery(monkeypatch,prints)
    unavailable=[True];calls=[]
    def get(session,url,**kw):
        no=parse_qs(urlsplit(url).query)['ct'][0];calls.append(no)
        if unavailable[0]:clock.advance(10);raise requests.ConnectTimeout('offline')
        return response(html(no).encode('utf8'))
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    p={'discovery_first':True}
    with runtime.regular_io():
        enrich._enrich_main(p)
        assert len(calls)==3 and len(inventory.pending_registers())==14 and not writes
        assert not p['pn_register_coverage']['complete']
        clock.advance(31);unavailable[0]=False
        enrich.recover_registers(p,6)
        assert p['pn_recovery']['attempts']==13 and len(p['confirmed_registers'])==13
        assert p['pn_recovery']['initial_limit']==6 and p['pn_recovery']['limit']is None
        assert len(calls)==16 and calls[3:].count('1')==0 # Actual failed URL still on15min cooldown.
        before=list(calls);enrich.recover_registers(p,6)
        assert calls==before
        assert len(writes)==len(set(writes))==13
        assert len(inventory.pending_registers())==1
    # Simulate a fresh process: only the existing source/parsed SQLite survives.
    runtime._host_failures.clear();runtime._host_opened.clear();runtime._host_probed.clear()
    clock.advance(901)
    second={'discovery_first':True}
    with runtime.regular_io():enrich._enrich_main(second)
    assert second['pn_register_coverage']['complete'] and not inventory.pending_registers()
    assert len(writes)==len(set(writes))==14 # Confirmed rows not rewritten on next scan.
    assert all(not r['metadata'].get('document_hydrated')for r in rows.values())


def test_current_pending_beats_zip_backlog_but_every_registry_remains(clock):
    inventory.defer_register('300','host_circuit');inventory.defer_register('324','time_reserve')
    first=inventory.pending_registers()['300']['first_deferred_at'];clock.advance(30)
    inventory.defer_register('300','cooldown')
    assert inventory.pending_registers()['300']['first_deferred_at']==first
    order=inventory.ordered_prints({'300','324','35'},['11'],lambda _:0,
                                   pending=inventory.pending_registers(),current={'300','324','35'})
    assert order[0]=='300' and order.index('324')<order.index('11')
    assert set(order)=={'300','324','35','11'}


def test_long_outage_recovery_adds_only_one_failed_probe_and_keeps_all_pending(monkeypatch,clock):
    _,writes=setup_discovery(monkeypatch,{str(n)for n in range(1,7)})
    calls=[]
    def get(session,url,**kw):
        calls.append(url);clock.advance(10);raise requests.ConnectTimeout('offline')
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    p={'discovery_first':True}
    with runtime.regular_io():
        enrich._enrich_main(p);assert len(calls)==3
        clock.advance(31);enrich.recover_registers(p,6)
        assert len(calls)==4 and p['pn_recovery']['attempts']==1
        assert not writes and not p['pn_register_coverage']['complete']
        assert len(inventory.pending_registers())==6


def test_recovery_never_weakens_hold_or_changes_attachment_fields(monkeypatch,clock):
    rows,writes=setup_discovery(monkeypatch,{'300'})
    old={'id':'psp:amend:300:3300','institution':'PSP','print_no':'300','amendment_no':'3300',
         'document_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=90300',
         'raw_text':'Existing verified text','summary':'Prior verified summary',
         'metadata':{'content_analysis':{'state':'validated','summary':'protected'},'HOLD43':'preserve',
                     'result_checks':{'plenary':{'content_certification':{'state':'COMPLETE'}}}}}
    rows[old['id']]=deepcopy(old);preserved=deepcopy(old)
    inventory.defer_register('300','host_circuit')
    monkeypatch.setattr(requests.sessions.Session,'get',lambda session,url,**kw:response(html('300').encode('utf8')))
    p={'pn_register_plan':['300'],'confirmed_registers':[],
       'pn_register_coverage':{'expected':1,'checked':0,'source_complete':True,'complete':False}}
    with runtime.regular_io():enrich.recover_registers(p,6)
    after=rows[old['id']]
    assert after['raw_text']==preserved['raw_text'] and after['document_url']==preserved['document_url']
    for key in ('content_analysis','HOLD43','result_checks'):assert after['metadata'][key]==preserved['metadata'][key]


def test_time_deferred_registers_persist_before_interrupt(monkeypatch,clock):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    _,writes=setup_discovery(monkeypatch,{'300','324'})
    monkeypatch.setattr(enrich,'parse_print',Mock(side_effect=runtime.SourceStageDeferred('reserve')))
    with pytest.raises(runtime.SourceStageDeferred):enrich._enrich_main({'discovery_first':True})
    assert set(inventory.pending_registers())=={'300','324'} and not writes


def test_existing_report_recovers_pending_after_disposable_cache_loss(monkeypatch,clock):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    previous=[{'started_at':'2026-11-21T10:50:42Z','stages':[{'stage':'legislative_enrich',
               'pn_register_failures':[{'print_no':'300','deferral':'host_circuit'}]}]}]
    pending=run_sync.prior_register_pending(previous)
    assert pending['300']['reason']=='host_circuit'
    inventory._save(10,{}) # Evict parsed cache, not production data.
    setup_discovery(monkeypatch,{'300','324'})
    calls=[]
    def parse(no,*a,**kw):calls.append(no);return {},[]
    monkeypatch.setattr(enrich,'parse_print',parse)
    p={'discovery_first':True,'pn_previous_pending':pending}
    enrich._enrich_main(p)
    assert calls==['300','324'] and p['pn_register_pending']=={}
    # A newer explicit empty report must not resurrect an older failed plan.
    latest={'started_at':'2026-11-21T11:00:00Z','stages':[{'stage':'legislative_enrich','pn_register_pending':{}}]}
    assert run_sync.prior_register_pending([latest,*previous])=={}


def test_trailing_23_failures_refresh_existing_pending_and_survive_report_restore(monkeypatch,clock):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    confirmed=['173','35','52','116','300','321','111']
    failed=['174','14','48','98','355','285','221','64','311','192','213','114',
            '324','210','46','232','270','235','222','115','58','69','47']
    setup_discovery(monkeypatch,set(confirmed+failed))
    monkeypatch.setattr(inventory,'ordered_prints',lambda *a,**k:confirmed+failed)
    def parse(no,*a,**kw):
        if no in failed:raise runtime.SourceUnavailable('Source host unavailable after three consecutive network failures; retry next run')
        return {},[]
    monkeypatch.setattr(enrich,'parse_print',parse)
    progress={'discovery_first':True};enrich._enrich_main(progress)
    assert progress['pn_register_coverage']=={'expected':30,'checked':7,'incomplete':23,'source_complete':True,'complete':False}
    assert progress['pn_register_pending']==inventory.pending_registers()
    assert set(progress['pn_register_pending'])==set(failed)
    report=json.loads(json.dumps({'started_at':'2026-11-21T16:22:26Z',
                                 'stages':[{'stage':'legislative_enrich',**run_sync.progress_fields(progress)}]}))
    inventory._save(10,{})
    inventory.restore_registers(run_sync.prior_register_pending([report]))
    assert set(inventory.pending_registers())==set(failed)
    assert not set(confirmed)&set(inventory.pending_registers())


@pytest.mark.parametrize('pending',[{}, {'174':{'reason':'source_error','first_deferred_at':1,'last_deferred_at':2}}])
def test_old_empty_or_partial_pending_dict_does_not_hide_saved_failures(pending):
    report={'started_at':'2026-11-21T16:22:26Z','stages':[{'stage':'legislative_enrich',
            'pn_register_pending':pending,'pn_register_failures':[{'print_no':'174','deferral':'source_error'},
                                                              {'print_no':'48','deferral':'host_circuit'}]}]}
    restored=run_sync.prior_register_pending([report])
    assert set(restored)=={'174','48'}and restored['48']['reason']=='host_circuit'
    if pending:assert restored['174']['first_deferred_at']==1
    cleared={'started_at':'2026-11-21T17:00:00Z','stages':[{'stage':'legislative_enrich','pn_register_pending':{}}]}
    assert run_sync.prior_register_pending([cleared,report])=={}


def test_zip_refresh_preserves_durable_register_pending(clock):
    from test_pn_inventory import snapshot
    inventory.defer_register('300','cooldown')
    first=inventory.pending_registers()
    inventory.plan(snapshot(),[])
    assert inventory.pending_registers()==first


def test_unknown_commit_stops_recovery_without_confirmation(monkeypatch,clock):
    setup_discovery(monkeypatch,{'300','324'})
    monkeypatch.setattr(requests.sessions.Session,'get',lambda session,url,**kw:response(html('300').encode()))
    write=Mock(side_effect=runtime.DatabaseUnavailable('unknown commit'))
    monkeypatch.setattr(enrich,'upsert',write)
    inventory.defer_register('300','host_circuit');inventory.defer_register('324','host_circuit')
    p={'pn_register_plan':['300','324'],'confirmed_registers':[],'pn_register_coverage':{'expected':2,'source_complete':True}}
    with runtime.regular_io(),pytest.raises(runtime.DatabaseUnavailable):enrich.recover_registers(p,6)
    assert write.call_count==1 and not p['confirmed_registers']
    assert set(inventory.pending_registers())=={'300','324'}
    assert p['pn_recovery']['attempts']==1


def test_mid_recovery_yield_keeps_confirmed_prefix_and_next_cycle_is_idempotent(monkeypatch,clock):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    _,writes=setup_discovery(monkeypatch,{'300','324'})
    original=enrich.upsert
    def write(*args):
        original(*args);runtime._stage_deadline=clock.now+1
    monkeypatch.setattr(enrich,'upsert',write)
    monkeypatch.setattr(requests.sessions.Session,'get',lambda session,url,**kw:
                        response(html(parse_qs(urlsplit(url).query)['ct'][0]).encode('utf8')))
    for no in ('300','324'):inventory.defer_register(no,'time_reserve')
    p={'pn_register_plan':['300','324'],'confirmed_registers':[],
       'pn_register_coverage':{'expected':2,'checked':0,'source_complete':True,'complete':False}}
    with runtime.regular_io(),pytest.raises(runtime.SourceStageDeferred):enrich.recover_registers(p,6)
    assert p['confirmed_registers']==['300'] and set(inventory.pending_registers())=={'324'}
    assert len(writes)==1 and not p['pn_register_coverage']['complete']
    runtime._stage_deadline=None;monkeypatch.setattr(enrich,'upsert',original)
    with runtime.regular_io():result=enrich._enrich_main({'discovery_first':True})
    assert result['pn_register_coverage']['complete']
    assert len(writes)==len(set(writes))==2


def test_proxy_configuration_and_error_chain_are_safe_without_dns(monkeypatch,clock):
    monkeypatch.setenv('HTTPS_PROXY','http://PRIVATE:SECRET@proxy.invalid:8080')
    monkeypatch.setenv('NO_PROXY','')
    session=requests.Session()
    info=runtime.source_client_diagnostic(session,'https://www.psp.cz/sqw/ppn.sqw')
    assert info['trust_env'] and info['proxy_selected'] and info['adapter_retries']==0
    session.trust_env=False
    assert not runtime.source_client_diagnostic(session,'https://www.psp.cz/a')['proxy_selected']
    failure=requests.ConnectTimeout('PRIVATE SECRET payload');failure.__cause__=OSError('sensitive DNS details')
    def get(*a,**k):raise failure
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    with runtime.regular_io():
        with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/sqw/ppn.sqw?o=10&ct=300&secret=PRIVATE')
        event=runtime.source_diagnostics()['events'][0]
    assert event['register_identity']=='ppn:10:300'
    assert event['observed_at'] and event['elapsed_seconds']>=0
    assert event['error_classes']==['ConnectTimeout','OSError']
    assert all(event[k]is None for k in ('dns_seconds','tcp_seconds','tls_seconds','connection_reused'))
    assert not any(x in json.dumps(event)for x in ['PRIVATE','SECRET','proxy.invalid','sensitive'])


@pytest.mark.parametrize('total',[480,660])
@pytest.mark.parametrize('unverified',[False,True])
@pytest.mark.parametrize('enabled',[False,True])
def test_existing_runner_uses_spare_time_only_when_explicitly_enabled(monkeypatch,clock,enabled,unverified,total):
    from test_regular_resilience import sync_stages
    monkeypatch.setenv('MAX_SYNC_SECONDS',str(total))
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('PN_REGISTER_RECOVERY_ATTEMPTS','6'if enabled else'0')
    seen=[];recoveries=[]
    def first():
        p=runtime.stage_progress()
        if 'pn_register_plan'in p:return p
        p.update(native_pn_handoff=True,pn_register_plan=['300'],confirmed_registers=[],resume_pending=['history','hydration'],
                 pn_register_coverage={'expected':1,'checked':0,'source_complete':True,'complete':False})
        return p
    def changes():clock.advance(360)
    def relevance(**kw):
        seen.append(kw)
        return {'entities_deferred_unverified':1}if unverified else{}
    def recover(p,limit,**kwargs):
        recoveries.append(limit)
        # Explicit recovery waits until the protected changes phase finishes.
        assert clock.now-runtime._started==360
        assert runtime._stage_deadline<=runtime._started+total-60-20
        p.update(pn_recovery={'limit':limit,'attempts':1},confirmed_registers=['300'],
                 relevance_verified={'amendment':['psp:amend:300:2350']},
                 pn_register_coverage={'expected':1,'checked':1,'source_complete':True,'complete':True})
        return p
    stages={'legislative_enrich':first,'sync_changes':changes,'pn_documents':lambda:None,'sync_thematic_relevance':relevance}
    sync_stages(monkeypatch,stages)
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda name:
                        SimpleNamespace(main=stages[name],recover_registers=recover)if name=='legislative_enrich'
                        else SimpleNamespace(main=stages[name]))
    monkeypatch.setattr(enrich,'recover_registers',recover)
    import sync_foundation
    monkeypatch.setattr(sync_foundation,'continue_pn',lambda a,k,p,d,**kw:p.setdefault('foundation',{'ready_documents':[]}))
    assert run_sync.main(['--apply'])==1 # Pending history/content is NOT silently complete.
    assert recoveries==([6]if enabled else[])
    assert len(seen)==1
    if enabled:assert any(k.get('only_entities')=={('amendment','psp:amend:300:2350')}for k in seen)
    saved=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    if enabled and unverified:
        record=next(r for r in saved['stats']['stages']if r['stage']=='sync_thematic_relevance')
        assert record['status']=='partial'and record['entities_deferred_unverified']==1
    assert saved['stats']['budget']['limits']['http_requests']==160
    assert saved['stats']['budget']['limits']['db_bytes']=={'active':32_000_000,'reconcile':4_000_000}


@pytest.mark.parametrize('value',['7','-1','bad'])
def test_invalid_recovery_cap_fails_before_lease(monkeypatch,clock,value):
    monkeypatch.setenv('PN_REGISTER_RECOVERY_ATTEMPTS',value)
    rpc=Mock();monkeypatch.setattr(run_sync,'rpc',rpc)
    with pytest.raises(ValueError):run_sync._main(['--apply'])
    assert not rpc.called


@pytest.mark.parametrize('cap',[0,7])
def test_attempt_context_rejects_unbounded_config(clock,cap):
    with pytest.raises(ValueError),runtime.bounded_source_attempts(cap):pass


@pytest.mark.parametrize('row',json.loads((Path(__file__).parent/'fixtures/pn-recovery-handoff.json').read_text(encoding='utf8'))['rows'],ids=lambda r:r['id'])
def test_recovered_identity_handoff_uses_existing_foundation_parser(row):
    # Real stored identity/URL projection, SYNTHETIC registry layout/body. No GET.
    from foundation_content import discover_amendments
    from foundation_identity import case_id
    from html import escape
    no=row['print_no'];pn=row['amendment_no']
    assert parse_qs(urlsplit(row['source_url']).query)=={'o':['10'],'ct':[no]}
    body=html(no).replace(str(3000+int(no)),pn)
    body=body.replace('/sqw/text/orig2.sqw?idd='+str(90000+int(no)),escape(row['document_url'],quote=True))
    result=discover_amendments(body,{'period':10,'id':case_id(10,no)},'2026-11-21T11:00:00Z')
    assert result['complete'] and result['amendments'][0]['id']=='psp:10:sd:'+pn
    assert result['amendments'][0]['case_id']==case_id(10,no)
    assert result['documents'][0]['source_metadata']['source_url']==row['document_url']
    assert result['amendments'][0]['source_metadata']['interpretation_state']=='pending'


def test_global_budget_stop_is_not_downgraded_to_source_failure(monkeypatch,clock):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    from daily_budget import DailyBudgetStop
    setup_discovery(monkeypatch,{'300','324'})
    monkeypatch.setattr(enrich,'parse_print',Mock(side_effect=DailyBudgetStop('DAILY_HTTP_REQUEST_STOP')))
    p={'discovery_first':True}
    with pytest.raises(DailyBudgetStop):enrich._enrich_main(p)
    assert set(inventory.pending_registers())=={'300','324'}
    assert not p['confirmed_registers']
    with runtime.regular_io(),pytest.raises(DailyBudgetStop):enrich.recover_registers(p,6)
    assert not p['confirmed_registers']


def test_all_twenty_one_verified_identity_urls_enqueue_existing_foundation_jobs():
    from foundation_worker import Worker
    from processing_queue import make_job
    from test_daily_scoped_pipeline import Queue
    from html import escape
    records=json.loads((Path(__file__).parent/'fixtures/pn-recovery-handoff.json').read_text(encoding='utf8'))['rows']
    store=Queue();store.regular_input_priority=True
    store.tables={k:{}for k in ('psp_cases','psp_amendments','psp_documents','psp_document_versions','psp_processing_jobs')}
    store.tables.update(protected={str(n):{'analysis':n}for n in range(500)},complete={'count':246},receipts={'count':44})
    preserved=deepcopy({k:store.tables[k]for k in ('protected','complete','receipts')})
    pages={};now='2026-11-21T11:00:00Z';calls=[]
    for no in {r['print_no']for r in records}:
        cid='psp:10:print:'+no;revision='offline-'+no
        url='https://www.psp.cz/sqw/historie.sqw?o=10&t='+no
        store.tables['psp_cases'][cid]=dict(id=cid,period=10,print_no=no,title='Offline layout',psp_type='law',
            processing_scope='active',metadata_hash=revision,source_metadata={'history_url':url})
        trs=''.join('<tr><td>'+r['amendment_no']+'</td><td>Fixture author</td><td><a href="'+escape(r['document_url'],quote=True)+
            '">PN.docx</a></td><td>Fixture description</td><td>21. 11. 2026</td></tr>'for r in records if r['print_no']==no)
        pages[url]='<main><table><tr><th>Číslo</th><th>Předkladatel</th><th>Dokument</th><th>Popis</th><th>Datum</th></tr>'+trs+'</table></main>'
    def fetch(url):
        calls.append(url);assert url in pages,'No attachment fetch in identity handoff'
        return SimpleNamespace(text=pages[url],content=pages[url].encode('utf8'))
    worker=Worker(store,fetch,now=lambda:now,max_jobs=100,follow_events=True)
    for case in list(store.tables['psp_cases'].values()):
        task=make_job('psp:10:registry','case',case['id'],'discover_case',case['metadata_hash'],now,{'origin':'regular_sync'})
        task.update(state='running',lease_owner='isolated');store.tables['psp_processing_jobs'][task['id']]=task
        worker.discover_case(task)
    expected={'psp:10:sd:'+r['amendment_no']for r in records}
    assert set(store.tables['psp_amendments'])==expected and len(expected)==21
    docs=store.tables['psp_documents']
    for aid in expected:
        a=store.tables['psp_amendments'][aid]
        assert a['document_id']in docs
        assert any(j.get('document_id')==a['document_id'] and j['job_type']in ('discover_document','extract_document')
                   for j in store.tables['psp_processing_jobs'].values())
    assert len(calls)==4 and not store.tables['psp_document_versions']
    assert {k:store.tables[k]for k in preserved}==preserved


@pytest.mark.parametrize('proxy', [None, 'http://proxy.invalid:8080'])
def test_client_diagnostic_real_session_proxy_configuration(proxy):
    session=requests.Session()
    session.trust_env=False  # Deterministic: do not consult developer proxy variables.
    if proxy:session.proxies={'https':proxy}
    before=dict(session.proxies)
    result=runtime.source_client_diagnostic(session,'https://www.psp.cz/sqw/ppn.sqw')
    assert result['proxy_selected'] is bool(proxy)
    assert result['trust_env'] is False
    assert session.proxies==before and session.trust_env is False
    json.dumps(result)
    session.close()


@pytest.mark.parametrize('settings', [Mock(), None, {}, {'proxies':Mock()}, {'proxies':None}, {'proxies':'invalid'}])
def test_client_diagnostic_unknown_proxy_is_not_direct(settings):
    session=Mock()
    session.merge_environment_settings.return_value=settings
    result=runtime.source_client_diagnostic(session,'https://www.psp.cz/sqw/ppn.sqw')
    assert result['proxy_selected'] is None
    assert result['trust_env'] is None
    json.dumps(result)
    session.get.assert_not_called()


@pytest.mark.parametrize('error', [AttributeError('unavailable'), TypeError('invalid settings'), ValueError('invalid URL')])
def test_client_diagnostic_failure_is_nonblocking(error):
    session=requests.Session();session.trust_env=False
    session.merge_environment_settings=Mock(side_effect=error)
    result=runtime.source_client_diagnostic(session,'https://www.psp.cz/sqw/ppn.sqw')
    assert result=={'trust_env':False,'proxy_selected':None}
    session.close()


@pytest.mark.parametrize('cooperative',[False,True])
@pytest.mark.parametrize('stop',['HTTP','DB','TIME'])
def test_recovered_same_plan_over_six_preserves_prefix_on_global_stop(monkeypatch,clock,stop,cooperative):
    from daily_budget import DailyBudget,DailyBudgetStop
    budget=DailyBudget(clock=clock.monotonic,requests_limit=8,active_limit=8,
                       seconds=8 if stop=='TIME' else 660)
    prints={str(n)for n in range(1,16)}|{'46','114','235'}
    rows,writes=setup_discovery(monkeypatch,prints)
    for no in prints:inventory.defer_register(no,'host_circuit')
    # Older pending entries were previously checked; the three never checked
    # registries must get real opportunities before this backlog.
    monkeypatch.setattr(enrich,'source_checked',lambda url:0 if parse_qs(urlsplit(url).query).get('ct',[''])[0]in {'46','114','235'} else 100)
    calls=[]
    def get(session,url,**kw):
        no=parse_qs(urlsplit(url).query)['ct'][0];calls.append(no)
        return response(html(no).encode('utf8'))
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    original=enrich.parse_print
    def parse(*args,**kwargs):
        budget.start(stop=='DB')
        result=original(*args,**kwargs)
        if stop=='DB':budget.consume(1,True)
        if stop=='TIME':clock.advance(1)
        return result
    monkeypatch.setattr(enrich,'parse_print',parse)
    p={'pn_register_plan':sorted(prints,key=int),'pn_register_failures':[
       {'print_no':n,'deferral':'host_circuit'}for n in prints],
       'pn_register_coverage':{'source_complete':True,'expected':len(prints)}}
    with runtime.regular_io(),pytest.raises(DailyBudgetStop):
        if cooperative:
            while True:enrich.recover_registers(p,6,cooperative=True)
        else:enrich.recover_registers(p,6)
    assert calls[:3]==['46','114','235']
    assert len(writes)==len(set(writes))==8
    assert p['pn_recovery']['attempts']==8 and p['pn_recovery']['limit']is None
    assert set(p['confirmed_registers']).isdisjoint(inventory.pending_registers())
    assert set(inventory.pending_registers())==prints-set(p['confirmed_registers'])
    assert not p['pn_register_coverage']['complete']
    # Existing report pending plus confirmed progress survive a new cycle.
    resumed=json.loads(json.dumps(p));resumed.pop('pn_recovery')
    monkeypatch.setattr(enrich,'parse_print',original)
    before=list(calls)
    with runtime.regular_io():enrich.recover_registers(resumed,6)
    assert not set(before)&set(calls[len(before):])
    assert set(resumed['confirmed_registers'])==prints and not inventory.pending_registers()
    assert len(writes)==len(set(writes))==len(prints)
    assert resumed['pn_register_coverage']['complete']


def test_failed_probe_does_not_release_initial_allowance(monkeypatch,clock):
    setup_discovery(monkeypatch,{'46','114','235'})
    for no in ('46','114','235'):inventory.defer_register(no,'host_circuit')
    monkeypatch.setattr(requests.sessions.Session,'get',Mock(side_effect=requests.ConnectTimeout('offline')))
    p={'pn_register_plan':['46','114','235']}
    with runtime.regular_io():enrich.recover_registers(p,6)
    assert p['pn_recovery']['limit']==6 and not p['pn_recovery']['checked']
    assert set(inventory.pending_registers())=={'46','114','235'}


@pytest.mark.parametrize('confirmed',['174','98,355,14'])
def test_recorded_plan_continues_after_successful_history_half_open(monkeypatch,clock,confirmed):
    prints=set('14 35 46 47 48 52 58 64 69 98 111 114 115 116 173 174 192 210 213 221 222 232 235 270 285 300 311 321 324 355'.split())
    _,writes=setup_discovery(monkeypatch,prints)
    done=confirmed.split(',');pending=prints-set(done)
    for no in pending:inventory.defer_register(no,'host_circuit')
    get=Mock(side_effect=requests.ConnectTimeout('transient'))
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    p={'pn_register_plan':sorted(prints,key=int),'confirmed_registers':done[:],
       'pn_register_failures':[{'print_no':n,'deferral':'host_circuit'}for n in pending],
       'pn_register_coverage':{'expected':30,'source_complete':True}}
    calls=[]
    def recovered(session,url,**kw):
        no=parse_qs(urlsplit(url).query).get('ct',[None])[0]
        if no:calls.append(no)
        return response(html(no).encode('utf8')if no else b'history')
    with runtime.regular_io():
        for _ in range(3):
            with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/sqw/historie.sqw')
        assert not runtime.source_ready('https://www.psp.cz/sqw/ppn.sqw?o=10&ct=46')
        clock.advance(31);monkeypatch.setattr(requests.sessions.Session,'get',recovered)
        runtime.source_request('https://www.psp.cz/sqw/historie.sqw')
        assert not runtime._host_failures and not runtime._host_probed
        enrich.recover_registers(p,6)
    assert len(calls)==len(writes)==len(pending)>6
    assert set(calls)==pending and not set(calls)&set(done)
    assert {'46','114','235'}<=set(calls)
    assert set(p['confirmed_registers'])==prints and not inventory.pending_registers()
    assert not p['pn_register_failures'] and p['pn_register_coverage']['complete']


def test_collect_assigns_the_one_half_open_request_to_highest_priority_register(monkeypatch,clock):
    _,writes=setup_discovery(monkeypatch,{'14','300'})
    get=Mock(side_effect=requests.ConnectTimeout('offline'))
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    pending=['300','14'] # active agenda print before numeric order
    progress={'pn_register_plan':sorted(pending,key=int),'_pn_register_order':pending,
              'confirmed_registers':[],'pn_register_coverage':{'source_complete':True,'expected':2},
              'pn_register_failures':[{'print_no':n,'deferral':'host_circuit'} for n in pending]}
    for no in pending:inventory.defer_register(no,'host_circuit')
    with runtime.regular_io():
        for _ in range(3):
            with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/sqw/historie.sqw')
        selected=enrich.priority_deferred_register(progress)
        assert selected[0]=='300' and not runtime.source_ready(selected[1])
        clock.advance(31)
        with pytest.raises(runtime.SourceUnavailable) as bypass:
            runtime.source_request('https://www.psp.cz/sqw/historie.sqw')
        assert bypass.value.host_circuit_deferred and get.call_count==3
        get.side_effect=None
        get.return_value=response(html('300').encode('utf-8'))
        enrich.recover_registers(progress,1,cooperative=True,only=selected[0])
        assert get.call_count==4 and progress['confirmed_registers']==['300']
        assert progress['pn_recovery']['attempts']==1 and progress['pn_register_coverage']['checked']==1
        assert not runtime._host_failures and not runtime._host_probed
    assert len(writes)==1 and not runtime._priority_source_probes


def test_collect_calendar_recovery_needs_acknowledged_upsert(monkeypatch,clock):
    from datetime import date
    import sync_calendar as calendar
    today=date(2026,12,8);tomorrow=date(2026,12,9);yesterday=date(2026,12,7)
    monkeypatch.setattr(calendar,'prague_today',lambda:today)
    monkeypatch.setattr(runtime,'reserve_source_probe',lambda _:True)
    all_days=[yesterday,tomorrow,today]
    progress={'_calendar_deferred':all_days,'calendar_coverage':{'days_requested':3,'days_verified':[]},
              '_calendar_rows':{'event':{'id':'event','raw':{'weekly':True},'event_time':'13:00'}}}
    assert calendar.priority_deferred_day(progress)==(today,calendar.day_url(today))
    monkeypatch.setattr(calendar,'parse_day',lambda _: [{'id':'event','raw':{'daily':True},'event_time':None}])
    writes=Mock(side_effect=runtime.DatabaseUnavailable('unknown database write'))
    monkeypatch.setattr(calendar,'save_events',writes)
    with pytest.raises(runtime.DatabaseUnavailable):calendar.recover_day(progress,today)
    assert progress['calendar_coverage']['days_verified']==[]
    writes.side_effect=None
    assert calendar.recover_day(progress,today)['status']=='verified'
    assert writes.call_args.args[0]==[{'id':'event','raw':{'weekly':True,'daily':True},'event_time':'13:00'}]
    assert progress['calendar_coverage']['days_verified']==[today.isoformat()]
