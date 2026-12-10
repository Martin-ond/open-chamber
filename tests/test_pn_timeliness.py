"""Regressions for the existing source reader and PN queues; no external I/O."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock
import requests
import pytest
import runtime
import hashlib
import time
import legislative_enrich as enrich
from amendment_interpretation import amendment_summary

CENTRAL='<main><h1>Písemné pozměňovací návrhy</h1><table><a href="/sqw/ppn.sqw?ct=98&amp;o=10">98</a><a href="/sqw/ppn.sqw?o=10&amp;ct=321">321</a></table></main>'


def cache_central(body=None,age=3600,digest=None):
    body=body or CENTRAL.encode()
    with runtime.cache_db() as db:
        db.execute('insert into sources values (?,?,?,?,?,?,?)',
            (enrich.PN_INDEX,body,'text/html; charset=utf-8',None,None,time.time()-age,digest or hashlib.sha256(body).hexdigest()))


@pytest.mark.parametrize('message,reason',[
    ('Source cooldown: Timeout','cooldown'),
    ('Source host unavailable after three consecutive network failures; retry next run','host_circuit'),
    ('Source time reserve exhausted; preserve cleanup budget','time_reserve')])
def test_stale_inventory_remains_partial_preserves_pn_and_recovers(monkeypatch,message,reason):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    cache_central()
    before=enrich.source_checked(enrich.PN_INDEX)
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.setenv('PRINT_CHECK_LIMIT','0')
    old={'id':'old-pn','raw_text':'last verified PN text'};writes=[]
    monkeypatch.setattr(enrich,'get',lambda api,key,path:[old] if path.startswith('amendments?') else [])
    monkeypatch.setattr(enrich,'fetch',Mock(side_effect=[runtime.SourceUnavailable(message),CENTRAL]))
    monkeypatch.setattr(enrich,'parse_print',lambda no,*a,**k:({},[{'id':'pn:'+no}]))
    monkeypatch.setattr(enrich,'upsert',lambda *a:writes.extend(a[-1]))
    def hydrate(api,key,rows,*a):
        assert next(r for r in rows if r['id']=='old-pn')==old
        return len(rows),0
    monkeypatch.setattr(enrich,'hydrate_pending',hydrate)
    with runtime.regular_io():first=enrich.main()
    assert first['pn_inventory']['state']=='STALE'
    assert first['pn_inventory']['failure']['deferral']==reason
    assert first['pn_register_coverage']==dict(expected=None,checked=2,incomplete=None,source_complete=False,complete=False)
    assert {r['id'] for r in writes}=={'pn:98','pn:321'}
    assert enrich.source_checked(enrich.PN_INDEX)==before
    with runtime.regular_io():second=enrich.main()
    assert second['pn_inventory']['state']=='FRESH' and second['pn_register_coverage']['complete']


@pytest.mark.parametrize('body,age,digest',[
    (None,8*86400,None),(None,-30,None),(None,3600,'0'*64),
    (b'<h1>Access rejected</h1>',3600,None),
    (b'<main><h1>Other page</h1><a href="/sqw/ppn.sqw?ct=98&o=10">98</a></main>',3600,None),
    ('<h1>Písemné pozměňovací návrhy</h1><a href="/sqw/ppn.sqw?ct=98&o=9">98</a>'.encode(),3600,None)])
def test_unverified_expired_wrong_period_or_changed_cache_is_not_inventory(body,age,digest):
    cache_central(body,age,digest)
    assert enrich.stale_central_amendment_prints()==(set(),None)


def test_inventory_cannot_be_fabricated_from_navigation_or_wrong_hosts():
    html=CENTRAL.replace('</main>','<a href="https://other.invalid/sqw/ppn.sqw?ct=777&o=10">777</a><a href="/sqw/historie.sqw?t=888&o=10">888</a></main>')
    assert enrich.parse_central_amendment_prints(html)=={'98','321'}
    with pytest.raises(ValueError):enrich.parse_central_amendment_prints('<h1>Písemné pozměňovací návrhy</h1>')


def test_known_source_error_metadata_does_not_serialize_private_exception_body():
    r=requests.Response();r.status_code=503
    try:raise requests.HTTPError('private body',response=r)
    except requests.HTTPError as cause:
        try:raise runtime.SourceUnavailable('deferred') from cause
        except runtime.SourceUnavailable as error:
            error.response=r;details=enrich.pn_source_failure(error,enrich.PN_INDEX)
    assert details['http_status']==503 and details['cause_type']=='HTTPError'
    assert 'private body' not in str(details)


def test_database_unavailability_cannot_be_replaced_by_stale_source_inventory(monkeypatch):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.setattr(enrich,'get',lambda *a:[])
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',Mock(side_effect=runtime.DatabaseUnavailable('blocked')))
    cache=Mock(side_effect=AssertionError('No stale fallback for DB failure'))
    monkeypatch.setattr(enrich,'stale_central_amendment_prints',cache)
    with runtime.regular_io(),pytest.raises(runtime.DatabaseUnavailable):enrich.main()
    cache.assert_not_called()


def test_new_publication_precedes_bulk_discovery_but_unknown_registry_stays_pending():
    from types import SimpleNamespace
    from foundation_watchdog import prioritize_current
    rows=[dict(id='bulk',document_id='329',job_type='extract_document'),
          dict(id='new',document_id='347',job_type='discover_document'),
          dict(id='stub',document_id='348',job_type='discover_document')]
    before=deepcopy(rows)
    def read(q):
        if q.startswith('psp_cases'):return [dict(id='c347',psp_type='known'),dict(id='c348',psp_type='unknown')]
        if q.startswith('psp_amendments'):return []
        return [dict(id='329',first_detected_at='2026-10-28'),
                dict(id='347',case_id='c347',published_on='2026-10-29'),
                dict(id='348',case_id='c348',published_on='2026-10-30')]
    store=SimpleNamespace(read=read,current_priority_turn=0,regular_input_priority=True)
    assert prioritize_current(store,rows,['bulk','new','stub'],'2026-11-01T12:00:00Z',set())==['new','bulk']
    assert store.regular_input_deferrals['stub']['reason']=='registry_metadata_not_ready'
    assert rows==before


def test_registry_stub_deferral_is_reported_without_claim_write_or_checkpoint_mutation():
    from types import SimpleNamespace
    from foundation_watchdog import prioritize_current
    from foundation_worker import Worker
    rows=[dict(id='pending',document_id='347',job_type='discover_document',state='pending')]
    before=deepcopy(rows)
    rpc=Mock(side_effect=AssertionError('No claim or write for missing prerequisite'))
    def read(q):
        if q.startswith('psp_cases'):return [dict(id='c347',psp_type='unknown')]
        if q.startswith('psp_amendments'):return []
        return [dict(id='347',case_id='c347',published_on='2026-10-29')]
    store=SimpleNamespace(read=read,rpc=rpc,current_work_priority=True,regular_input_priority=True)
    store.eligible=lambda *a:prioritize_current(store,rows,['pending'],'2026-11-01T12:00:00Z',set())
    result=Worker(store,Mock(side_effect=AssertionError('No fetch')),follow_events=True).run()
    assert result['processed']==0 and result['input_deferrals'][0]['reason']=='registry_metadata_not_ready'
    assert rows==before
    rpc.assert_not_called()


@pytest.mark.parametrize('regular',[False,True])
def test_regular_completed_revision_reads_are_batched_without_changing_historical_selection(regular):
    from foundation_worker import Store
    from foundation_identity import stable_key
    from urllib.parse import unquote
    cases=[dict(id='case:'+str(i),metadata_hash='v',first_detected_at='2020-01-01',psp_type='known') for i in range(120)]
    rows=[dict(id='job:'+str(i),case_id=c['id'],job_type='discover_case',state='pending',
               available_at='2026-01-01',enqueued_at='2026-01-01',input_version=stable_key('watchdog','v','initial'),
               payload={'reason':'bounded_active_case_watchdog'}) for i,c in enumerate(cases)]
    before=deepcopy(rows);queries=[]
    def read(q):
        if q.startswith('psp_cases?'):return cases
        if q.startswith(('psp_documents?','psp_amendments?')):return []
        if 'state=eq.completed' in q:
            queries.append(q);decoded=unquote(q)
            if ('"case:0"' in decoded if regular else decoded.endswith('case_id=eq.case:0')):
                return [dict(case_id='case:0',completed_at='2026-10-30T00:00:00Z')]
            return []
        return rows
    rpc=Mock(side_effect=AssertionError('Selection must not write or claim'))
    # Historical cycles also use current_work_priority for their write reserve.
    # That shared flag must not opt them into the new regular selector.
    store=Store(rpc,read);store.current_work_priority=True;store.regular_input_priority=regular
    selected=store.eligible({'discover_case'},'2026-11-01T12:00:00Z')
    assert set(selected)=={r['id'] for r in rows[1:]} # Same stale watchdog revision rejected.
    assert len(queries)==(3 if regular else 120)
    assert rows==before;rpc.assert_not_called()


def test_historical_write_reserve_flag_does_not_change_processing_report_shape():
    from types import SimpleNamespace
    from foundation_worker import Worker
    rpc=Mock(side_effect=AssertionError('No RPC'))
    store=SimpleNamespace(rpc=rpc,current_work_priority=True,regular_input_priority=False)
    result=Worker(store,Mock(),seconds=0).run()
    assert 'input_deferrals' not in result and result['processed']==0
    rpc.assert_not_called()


def response(body=b'official'):
    r=requests.Response();r.status_code=200;r._content=body;r.headers['Content-Type']='text/plain';return r


def test_source_failure_is_counted_once_across_retries_and_stage_wrappers(monkeypatch):
    monkeypatch.setattr(runtime,'source_request',Mock(side_effect=requests.Timeout()))
    for _ in range(3):
        with pytest.raises(requests.Timeout) as e:runtime.source_get('https://www.psp.cz/test')
        runtime.record_failure(e.value)
    assert runtime.STATS['failed']==1
    assert runtime.STATS['request_errors']==3
    monkeypatch.setattr(runtime,'source_request',Mock(return_value=response()))
    runtime.source_get('https://www.psp.cz/test')
    assert runtime.STATS['failed']==0


def test_repeated_source_failure_is_still_reported_in_each_independent_stage(monkeypatch):
    monkeypatch.setattr(runtime,'source_request',Mock(side_effect=[requests.Timeout(),requests.Timeout()]))
    for stage in range(2):
        before=runtime._failure_reports
        with pytest.raises(requests.Timeout) as e:runtime.source_get('https://www.psp.cz/shared')
        runtime.record_failure(e.value)
        assert runtime._failure_reports-before==1
    assert runtime.STATS['failed']==1


def test_host_has_one_serialized_cooldown_probe_within_existing_budgets(monkeypatch):
    clock=[0.0]
    monkeypatch.setattr(runtime.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(runtime,'_started',0)
    monkeypatch.setattr(runtime,'_last_source_request',0)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0');monkeypatch.setenv('SOURCE_TRANSPORT','curl')
    transport=Mock(side_effect=[requests.Timeout(),requests.Timeout(),requests.Timeout(),response()])
    monkeypatch.setattr(runtime,'curl_request',transport)
    for n in range(3):
        with pytest.raises(requests.Timeout):runtime.source_get(f'https://www.psp.cz/{n}')
    with pytest.raises(runtime.SourceUnavailable):runtime.source_get('https://www.psp.cz/independent')
    assert transport.call_count==3 and runtime.STATS['requests']==3
    clock[0]=31
    assert runtime.source_get('https://www.psp.cz/independent').content==b'official'
    assert transport.call_count==4 and runtime.STATS['requests']==4
    # Another host remains independent, without clearing the original circuit.
    transport.side_effect=None;transport.return_value=response()
    runtime.source_get('https://www.senat.cz/independent')
    assert transport.call_count==5


def test_failed_probe_does_not_create_repeated_half_open_traffic(monkeypatch):
    clock=[31.0];monkeypatch.setattr(runtime.time,'monotonic',lambda:clock[0]);monkeypatch.setattr(runtime,'_started',0)
    monkeypatch.setattr(runtime,'_last_source_request',0)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0');monkeypatch.setenv('SOURCE_TRANSPORT','curl')
    runtime._host_failures['www.psp.cz']=3;runtime._host_opened['www.psp.cz']=0
    transport=Mock(side_effect=requests.Timeout());monkeypatch.setattr(runtime,'curl_request',transport)
    with pytest.raises(requests.Timeout):runtime.source_get('https://www.psp.cz/probe')
    clock[0]=100
    with pytest.raises(runtime.SourceUnavailable):runtime.source_get('https://www.psp.cz/other')
    assert transport.call_count==1


def test_cooldown_probe_cannot_bypass_request_budget(monkeypatch):
    clock=[31.0];monkeypatch.setattr(runtime.time,'monotonic',lambda:clock[0]);monkeypatch.setattr(runtime,'_started',0)
    runtime._host_failures['www.psp.cz']=3;runtime._host_opened['www.psp.cz']=0
    monkeypatch.setenv('MAX_SOURCE_REQUESTS','0')
    transport=Mock();monkeypatch.setattr(runtime,'curl_request',transport)
    with pytest.raises(RuntimeError,match='budget'):runtime.source_get('https://www.psp.cz/probe')
    transport.assert_not_called()


def test_new_child_is_selected_before_old_snapshot_without_bypassing_claims():
    from test_scoped_foundation_stop import ScopedMemory,BoundaryWorker
    store=ScopedMemory()
    store.jobs={k:v for k,v in store.jobs.items() if k in ('first','next')}
    selections=[]
    def eligible(types,now):
        selections.append(1)
        return sorted((k for k,v in store.jobs.items() if v['state']=='pending'),key=lambda k:k!='child')
    store.eligible=eligible
    class ParentWorker(BoundaryWorker):
        def extract_document(self,current):
            super().extract_document(current)
            if current['id']=='first':
                store.jobs['child']={**deepcopy(store.jobs['next']),'id':'child','document_id':'child','job_type':'interpret_document'}
        def interpret_document(self,current):self.store.commit(current,{})
    # Give the parent the first turn; its newly enqueued child was absent from the snapshot.
    def initial(types,now):
        if not selections:selections.append(1);return ['first','next']
        return eligible(types,now)
    store.eligible=initial
    result=ParentWorker(store,Mock(),seconds=30,max_jobs=3,follow_events=True).run()
    assert store.claims==['first','child','next']
    assert result['processed']==3 and not result['technical_errors']


def test_current_priority_reselection_preserves_the_fourth_historical_turn():
    from types import SimpleNamespace
    from foundation_watchdog import prioritize_current
    rows=[{'id':'fresh','document_id':'new','job_type':'interpret_document'},
          {'id':'old','document_id':'old','job_type':'interpret_document'}]
    def read(q):
        return [] if q.startswith('psp_cases') else [{'id':'new','published_on':'2026-10-20'}, {'id':'old','published_on':'2020-01-01'}]
    store=SimpleNamespace(read=read,current_priority_turn=3)
    assert prioritize_current(store,rows,['fresh','old'],'2026-10-20T12:00:00Z',set())==['old','fresh']


def test_new_pn_submission_precedes_recent_bulk_inventory_and_keeps_fair_old_turn():
    from types import SimpleNamespace
    from foundation_watchdog import prioritize_current
    rows=[{'id':str(i),'document_id':'inventory','job_type':'interpret_document'} for i in range(20)]
    rows += [dict(id='pn',document_id='new-pn',job_type='extract_document'),
             dict(id='old',document_id='old',job_type='extract_document')]
    def read(q):
        if q.startswith('psp_cases'):return []
        if q.startswith('psp_amendments'):return [dict(document_id='new-pn',submitted_at='2026-10-19T15:36:09Z')]
        return [dict(id='inventory',first_detected_at='2026-10-15'),dict(id='new-pn'),dict(id='old')]
    store=SimpleNamespace(read=read,current_priority_turn=0)
    result=prioritize_current(store,rows,[r['id'] for r in rows],'2026-10-21T06:20:00Z',set())
    assert result[0]=='pn' and result[3]=='old'
    assert set(result)=={r['id'] for r in rows}
    store.current_priority_turn=1
    rows[20]['job_type']='interpret_document'
    assert prioritize_current(store,rows,[r['id'] for r in rows],'2026-10-21T06:20:00Z',set())[0]=='pn'


def test_st174_current_revision_and_watchdog_contract_are_filtered_without_writes():
    from foundation_worker import Store
    from foundation_identity import stable_key
    case='psp:10:print:174'
    base=dict(case_id=case,job_type='discover_case',state='pending',available_at='2026-10-21',enqueued_at='2026-10-21',payload={})
    rows=[dict(base,id='old',input_version='old'),dict(base,id='current',input_version='current'),
          dict(base,id='watchdog',input_version='epoch',payload=dict(reason='bounded_active_case_watchdog',case_metadata_hash='current')),
          dict(base,id='legacy-valid',input_version=stable_key('watchdog','current','initial'),payload=dict(reason='bounded_active_case_watchdog')),
          dict(base,id='legacy-stale',input_version='old-epoch',payload=dict(reason='bounded_active_case_watchdog'))]
    before=deepcopy(rows)
    def read(q):
        if q.startswith('psp_cases'):return [dict(id=case,metadata_hash='current')]
        if 'state=eq.completed' in q:return []
        return rows
    store=Store(Mock(side_effect=AssertionError('No writes')),read)
    assert set(store.eligible({'discover_case'},'2026-10-21'))=={'current','watchdog','legacy-valid'}
    assert rows==before


def test_missing_pn_discovery_and_ready_children_respect_fourth_history_turn():
    from types import SimpleNamespace
    from foundation_watchdog import prioritize_current
    rows=[dict(id='history',document_id='old',job_type='interpret_document'),
          dict(id='st174',case_id='psp:10:print:174',job_type='discover_case')]
    rows += [dict(id='sd'+str(sd),document_id='sd'+str(sd),job_type=kind) for sd,kind in
             [(2040,'interpret_document'),(2043,'extract_document'),(2044,'interpret_document'),(2098,'extract_document')]]
    def read(q):
        if q.startswith('psp_amendments'):return [dict(document_id='sd'+str(sd),submitted_on='2026-10-20') for sd in (2040,2043,2044,2098)]
        return []
    store=SimpleNamespace(read=read,current_priority_turn=3)
    result=prioritize_current(store,rows,[r['id'] for r in rows],'2026-10-21T12:00:00Z',{'psp:10:print:174'})
    # Existing 3:1 fairness prevents continuous urgent arrivals starving old work.
    assert result==['history','st174','sd2040','sd2043','sd2044','sd2098']
    store.current_priority_turn=0
    rotated=prioritize_current(store,rows,[r['id'] for r in rows],'2026-10-21T12:00:00Z',{'psp:10:print:174'})
    assert rotated==['st174','sd2040','sd2043','history','sd2044','sd2098']


def test_interpretation_refreshes_selection_and_leaves_write_reserve_unclaimed():
    from test_scoped_foundation_stop import ScopedMemory,BoundaryWorker
    store=ScopedMemory();store.current_work_priority=True
    store.jobs={k:v for k,v in store.jobs.items() if k in ('first','next')}
    store.jobs['first']['job_type']='interpret_document'
    ticks=[0];selections=[]
    def eligible(*args):
        selections.append(1)
        return ['first','next'] if len(selections)==1 else ['next']
    store.eligible=eligible
    class TimedWorker(BoundaryWorker):
        def interpret_document(self,current):
            self.store.commit(current,{})
            ticks[0]=150
    result=TimedWorker(store,Mock(),seconds=180,max_jobs=100,follow_events=True,clock=lambda:ticks[0]).run()
    assert store.claims==['first'] and len(selections)==2
    assert store.jobs['next']['state']=='pending' and store.jobs['next']['attempts']==0
    assert result['processed']==1 and not result['failed_sources']


def test_register_parser_retains_identity_when_content_is_unavailable(monkeypatch):
    html='<main><h1>Písemné pozměňovací návrhy k sněmovnímu tisku 321</h1><table><tr><th>Číslo</th><th>Předkladatel</th><th>Dokument</th><th>Popis</th><th>Předloženo</th></tr><tr><td>2012</td><td>Michaela Šebelová</td><td><a href="/sqw/text/orig2.sqw?idd=281265">soubor.docx</a></td><td></td><td>15. 10. 2026 v 11:37:59</td></tr></table></main>'
    monkeypatch.setattr(enrich,'fetch',lambda _:html)
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    monkeypatch.setattr(enrich,'extract_document_text',Mock(side_effect=AssertionError('No extraction during identity scan')))
    _,rows=enrich.parse_print('321','',amendment_only=True)
    assert len(rows)==1 and rows[0]['amendment_no']=='2012'
    assert rows[0]['submitted_at'] and rows[0]['proposer']=='Michaela Šebelová'
    assert rows[0]['document_url'].endswith('idd=281265') and not rows[0]['raw_text']


def test_central_timeout_is_unknown_not_empty_and_next_scan_catches_up(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    monkeypatch.setattr(enrich,'get',lambda *a:[])
    monkeypatch.setattr(enrich,'hydrate_pending',lambda *a:(0,0))
    central=Mock(side_effect=[requests.Timeout(),{'98','321'}]);monkeypatch.setattr(enrich,'discover_central_amendment_prints',central)
    parse=Mock(side_effect=lambda no,*a,**k:({},[dict(id='pn:'+no)]))
    monkeypatch.setattr(enrich,'parse_print',parse);write=Mock();monkeypatch.setattr(enrich,'upsert',write)
    first=enrich.main()['pn_register_coverage']
    assert first==dict(expected=None,checked=0,incomplete=None,source_complete=False,complete=False)
    second=enrich.main()['pn_register_coverage']
    assert second==dict(expected=2,checked=2,incomplete=0,source_complete=True,complete=True)
    assert {c.args[0] for c in parse.call_args_list}=={'98','321'}


def test_register_identity_scan_is_not_truncated_by_history_limit(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.setenv('PRINT_CHECK_LIMIT','2');monkeypatch.setenv('PN_PRINT_WORKERS','1')
    monkeypatch.setattr(enrich,'get',lambda *a:[])
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{str(n) for n in range(1,35)})
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    calls=[];writes=[]
    def parse(no,title,existing,budget,*,amendment_only=False):
        calls.append((no,amendment_only));assert budget is None
        return {'id':'PSP:'+no,'metadata':{}},[{'id':'pn:'+no,'raw_text':None}]
    monkeypatch.setattr(enrich,'parse_print',parse)
    monkeypatch.setattr(enrich,'upsert',lambda *a:writes.extend(a[-1]))
    def hydrate(*args):
        assert len([c for c in calls if c[1]])==34
        return 34,0
    monkeypatch.setattr(enrich,'hydrate_pending',hydrate)
    enrich.main()
    assert calls[:34]==[(str(n),True) for n in range(1,35)]
    assert len([c for c in calls if not c[1]])==2
    assert len({w['id'] for w in writes if w['id'].startswith('pn:')})==34


def test_failed_registers_remain_incomplete_and_next_scan_recovers_without_losing_old_pn(monkeypatch):
    import runtime
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.setenv('PRINT_CHECK_LIMIT','0')
    old={'id':'old-pn','raw_text':'last verified text','metadata':{'content_hash':'unchanged'}}
    monkeypatch.setattr(enrich,'get',lambda api,key,path:[old] if path.startswith('amendments?') else [])
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{str(n) for n in range(1,33)})
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    failed=True;calls=[];writes=[]
    def parse(no,*args,**kwargs):
        calls.append(no)
        if failed and int(no)<=14:
            if no=='1':raise runtime.SourceUnavailable('Source cooldown: Timeout')
            if no=='2':raise runtime.SourceUnavailable('Source host unavailable after three consecutive network failures; retry next run')
            if no=='3':raise runtime.SourceUnavailable('Source time reserve exhausted; preserve cleanup budget')
            try:raise requests.Timeout('sensitive body must not be serialized')
            except requests.Timeout as cause:raise runtime.SourceUnavailable('Official source unavailable; deferred with cooldown') from cause
        return {},[{'id':'pn:'+no}]
    monkeypatch.setattr(enrich,'parse_print',parse)
    monkeypatch.setattr(enrich,'upsert',lambda *a:writes.extend(a[-1]))
    def hydrate(api,key,rows,*args):
        assert next(r for r in rows if r['id']=='old-pn')==old
        return len(rows),0
    monkeypatch.setattr(enrich,'hydrate_pending',hydrate)
    first=enrich.main()
    assert first['pn_register_coverage']==dict(expected=32,checked=18,incomplete=14,source_complete=True,complete=False)
    details=first['pn_register_failures']
    assert len(details)==14 and [r['deferral'] for r in details[:3]]==['cooldown','host_circuit','time_reserve']
    assert details[3]['cause_type']=='Timeout' and 'sensitive body' not in str(details)
    assert len(calls)==32 and len({w['id'] for w in writes})==18
    failed=False;calls.clear();writes.clear()
    second=enrich.main()
    assert len(calls)==32 and len({w['id'] for w in writes})==32
    assert second['pn_register_coverage']['complete'] and not second['pn_register_failures']


@pytest.mark.parametrize('sd,expected,excluded',[
    ('2012','vracejí do zákona možnost prodeje','Vládní návrh zákona ruší'),
    ('2013','pravidla ověření věku','Za tím účelem se do části')])
def test_official_pn_extract_leads_with_proposed_change(sd,expected,excluded):
    raw=(Path(__file__).parent/'fixtures'/'interpretation'/f'pn{sd}.txt').read_text(encoding='utf-8')
    result=amendment_summary(raw,'https://www.psp.cz/source',f'version-{sd}')
    assert expected in result['text'] and not result['text'].startswith(excluded)
    assert result['basis']=='proposed_change' and result['limited']
    assert all(quote in ' '.join(raw.split()) for quote in result['quotes'])
    assert result['version_id']==f'version-{sd}'
    if sd=='2013':assert 'při předání zásilky' in result['text'] and 'Za tím účelem' not in result['text']
