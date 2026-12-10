"""Measured offline transport regressions; never production traffic estimates."""
from copy import deepcopy
from urllib.parse import urlsplit,parse_qs
from types import SimpleNamespace
import json
import pytest
import requests
import runtime
from bootstrap_io import CachedStore
from run_sync import fair_stage_order,NORMAL

NOW='2026-11-19T08:00:00+00:00'


class QueueAPI:
    def __init__(self,n=1200):
        self.jobs={f'j{i:05}':dict(id=f'j{i:05}',job_type='extract_document',document_id='d',
            input_version='v1',state='pending',available_at=NOW,enqueued_at=NOW,payload={'provenance':'x'*400}) for i in range(n)}
        self.calls=[];self.bytes=0;self.fail=False
    def read(self,q):
        self.calls.append(q);table,_,query=q.partition('?');p=parse_qs(query)
        if table=='psp_processing_jobs':
            rows=list(self.jobs.values())
            if 'state' in p:rows=[j for j in rows if j['state'] in ('pending','retry','running')]
            if 'or' in p:rows=[j for j in rows if j['state'] in ('pending','retry')]
            if 'id' in p:
                v=p['id'][0];ids=v[4:-1].replace('"','').split(',') if v.startswith('in.') else [v[3:]]
                rows=[j for j in rows if j['id'] in ids]
        elif table=='psp_documents':rows=[{'id':'d','metadata_hash':'v1'}]
        else:rows=[]
        data=deepcopy(rows);self.bytes+=len(json.dumps(data).encode());return data
    def rpc(self,name,args):
        if name=='psp_claim_scoped_job':
            j=self.jobs[args['p_ids'][0]];j.update(state='running',lease_owner=args['p_owner']);return [deepcopy(j)]
        if name=='psp_apply_processing_v2':
            if args['p_finish']:self.jobs[args['p_job']]['state']='completed'
            for j in args['p_payload'].get('psp_processing_jobs',[]):self.jobs.setdefault(j['id'],deepcopy(j))
            if self.fail:raise requests.Timeout('isolated ambiguous write')
            return True
        raise AssertionError(name)


def measure_queue(enabled):
    api=QueueAPI();s=CachedStore(api);s.regular_queue_cache=enabled;chosen=[]
    for _ in range(16):
        identity=s.eligible({'extract_document'},NOW)[0];chosen.append(identity)
        current=s.rpc('psp_claim_scoped_job',{'p_owner':'00000000-0000-0000-0000-000000000001','p_ids':[identity],'p_types':['extract_document']})[0]
        s.commit(current,{})
    return api,s,chosen


def test_queue_bytes_drop_with_exact_same_confirmed_plan():
    old,_,before=measure_queue(False);new,_,after=measure_queue(True)
    assert before==after and old.jobs==new.jobs
    assert new.bytes<old.bytes/8
    assert sum('&state=in.' in q for q in new.calls)==1


def test_existing_completed_child_not_reopened_and_uncertain_rpc_invalidates():
    api=QueueAPI(1);api.jobs['done']={**api.jobs['j00000'],'id':'done','state':'completed'}
    s=CachedStore(api);s.regular_queue_cache=True;s.regular_queue_rows()
    current=s.rpc('psp_claim_scoped_job',{'p_owner':'local','p_ids':['j00000'],'p_types':['extract_document']})[0]
    s.commit(current,{'psp_processing_jobs':[{**api.jobs['done'],'state':'pending'}]})
    assert not s.regular_queue_rows() and api.jobs['done']['state']=='completed'
    api=QueueAPI(1);s=CachedStore(api);s.regular_queue_cache=True;s.regular_queue_rows();api.fail=True
    with pytest.raises(requests.Timeout):s.commit({'id':'j00000','lease_owner':'local'},{})
    assert s._regular_jobs is None


def test_stage_rotation_keeps_all_stages_and_dependency_order():
    history=[{'stages':[{'stage':s,'status':'skipped','reason':'time_reserve'} for s in ('legislative_evidence','sync_changes')]}]
    order=fair_stage_order(NORMAL,history)
    assert set(order)==set(NORMAL) and len(order)==len(NORMAL)
    assert order[0]=='legislative_enrich'
    assert all(order.index(s)<order.index('sync_thematic_relevance')for s in NORMAL if s not in ('sync_thematic_relevance','legislative_evidence','sync_changes'))
    assert order[:2]==['legislative_enrich','sync_changes']
    assert order.index('sync_thematic_relevance')<order.index('legislative_evidence')
    next_order=fair_stage_order(NORMAL,[{'stages':[{'stage':s,'status':'skipped','reason':'time_reserve'}for s in order[4:]]}])
    assert next_order[0]=='legislative_enrich'
    assert set(next_order)==set(NORMAL)
    assert next_order.index('sync_calendar')<next_order.index('sync_thematic_relevance')
    assert fair_stage_order(NORMAL,[])==['legislative_enrich']+[s for s in NORMAL if s!='legislative_enrich']


def test_stage_budget_defers_before_source_request_without_cooldown(monkeypatch):
    monkeypatch.setattr(runtime,'_regular_active',True);monkeypatch.setattr(runtime,'_stage_deadline',runtime.time.monotonic()-1)
    source=[];monkeypatch.setattr(runtime,'source_request',lambda *_a,**_k:source.append(1))
    with pytest.raises(runtime.SourceStageDeferred):runtime.regular_source_request('https://www.psp.cz/example')
    assert not source
    with runtime.cache_db() as db:assert db.execute('select count(*) from source_failures').fetchone()[0]==0


def test_regular_read_cache_invalidates_only_after_mutation_and_never_crosses_runs(monkeypatch):
    calls=[];data=[{'id':'a','value':1}]
    def send(session,method,url,**kwargs):
        method=method.upper()
        calls.append((method,url));r=requests.Response();r.status_code=200
        if method=='GET':body=data if dict(kwargs.get('params',[])).get('offset',0)==0 else []
        else:data[0]['value']=2;body=True
        r._content=json.dumps(body).encode();return r
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setattr(requests.sessions.Session,'request',send)
    with runtime.regular_io():
        assert runtime.get_all('https://db.test','key','a?select=*')[0]['value']==1
        n=len(calls);runtime.get_all('https://db.test','key','a?select=*');assert len(calls)==n
        requests.post('https://db.test/rest/v1/a',json={})
        assert runtime.get_all('https://db.test','key','a?select=*')[0]['value']==2
    with runtime.regular_io():
        runtime.get_all('https://db.test','key','a?select=*');assert runtime.DB_STATS['read_cache_hits']==0


def test_report_projects_only_needed_checkpoint_fields():
    from foundation_report import report
    calls=[]
    def read(q):calls.append(q);return []
    r=report(read)
    assert r['pn_content']['pn_with_content_analysis']==0
    assert not any('select=id,checkpoint,' in q for q in calls)
    assert all('payload' not in q or 'payload->>' in q for q in calls)


@pytest.mark.parametrize('durations',[
    [33.85,11.92,13.64,132.53,213.36,8.50,103.11,50,10],
    [32.29,10.39,11.07,133.25,193.80,15.68,88.44,50,10],
])
def test_recorded_stage_latency_replay_admits_evidence_changes_and_all_other_stages(monkeypatch,durations):
    import run_sync,importlib
    tick=[0.0];calls=[]
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true');monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test');monkeypatch.setenv('PSP_FOUNDATION_ENABLED','false')
    monkeypatch.setenv('MAX_SYNC_SECONDS','480')
    monkeypatch.setattr(runtime.time,'monotonic',lambda:tick[0])
    monkeypatch.setattr(run_sync,'rpc',lambda api,key,name,payload:name!='sync_lease_owned')
    monkeypatch.setattr(run_sync,'previous_stage_reports',lambda *_:[{'stages':[{'stage':s,'status':'skipped','reason':'time_reserve'}for s in ('legislative_evidence','sync_changes')]}])
    monkeypatch.setattr(runtime,'prune_cache',lambda:None)
    def response(*a,**kw):
        r=requests.Response();r.status_code=201;r._content=b'[]';return r
    monkeypatch.setattr(run_sync.requests,'post',response)
    modules={}
    for stage,duration in zip(NORMAL,[*durations[:7],15,*durations[7:]]):
        def work(stage=stage,duration=duration,**kwargs):
            calls.append(stage);spent=0
            while spent<duration:
                runtime.check_stage_source(10);tick[0]+=10;spent+=10
        modules[stage]=SimpleNamespace(main=work)
    original=importlib.import_module
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda name:modules[name] if name in modules or name=='sync_thematic_relevance' else original(name))
    monkeypatch.setattr(run_sync,'process_daily_documents',lambda *_:modules['pn_documents'].main())
    assert run_sync.main(['--apply'])==1 # Deferrals remain PARTIAL, not false completeness.
    assert set(calls)==set(NORMAL) and len(calls)==len(NORMAL)
    assert tick[0]<420


def test_composite_upsert_does_not_read_unrelated_relevance(monkeypatch):
    queries=[];writes=[]
    monkeypatch.setattr(runtime,'get_all',lambda api,key,q:(queries.append(q) or []))
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    def post(*a,**kw):
        writes.extend(kw['json']);r=requests.Response();r.status_code=201;r._content=b'';return r
    monkeypatch.setattr(requests,'post',post)
    row={'entity_type':'amendment','entity_id':'PN,1','client_name':'Client "A"','score':9}
    with runtime.regular_io():
        assert runtime.upsert_changed('https://db.test','key','client_relevance',[row],'entity_type,entity_id,client_name')==1
        assert runtime.upsert_changed('https://db.test','key','client_relevance',[row],'entity_type,entity_id,client_name')==0
    assert len(queries)==1 and '&or=' in queries[0] and writes==[row]


def test_light_version_selection_reloads_only_confirmed_changed_identity():
    class Versions(QueueAPI):
        def __init__(self):
            super().__init__(1);self.versions={f'v{i}':{'id':f'v{i}','extraction_state':'read','interpreter_version':'old'}for i in range(100)}
        def read(self,q):
            if not q.startswith('psp_document_versions?'):return super().read(q)
            self.calls.append(q);p=parse_qs(q.partition('?')[2]);ids=json.loads('['+p['id'][0][4:-1]+']')
            return [deepcopy(self.versions[i]) for i in ids]
        def rpc(self,name,args):
            if name=='psp_apply_processing_v2':
                for row in args['p_payload'].get('psp_document_versions',[]):self.versions[row['id']]['interpreter_version']=row['metadata']['interpreter_version']
            return super().rpc(name,args)
    api=Versions();s=CachedStore(api);s.regular_queue_cache=True
    q='psp_document_versions?select=id,extraction_state,interpreter_version:metadata->>interpreter_version&id=in.('+','.join('"v'+str(i)+'"'for i in range(100))+')'
    assert len(s.regular_selection_read(q))==100
    assert len(s.regular_selection_read(q))==100
    s.commit({'id':'j00000','lease_owner':'local'},{'psp_document_versions':[{'id':'v0','metadata':{'interpreter_version':'current'}}]})
    rows=s.regular_selection_read(q)
    version_reads=[x for x in api.calls if x.startswith('psp_document_versions?')]
    assert len(version_reads)==2
    assert parse_qs(version_reads[-1].partition('?')[2])['id']==['in.("v0")']
    assert next(v for v in rows if v['id']=='v0')['interpreter_version']=='current'
    assert s.regular_selection_read('psp_document_versions?select=*&id=in.("v0")')is None


def test_scoped_pn_hash_uses_lazy_audit_receipt_without_downloading_history():
    from interpretation_refresh import DailyContentScope
    from transcript_read_context import AuditHistory
    class Base:
        keys=frozenset({'old'})
        def __init__(self,sha):self.receipt={'row_hash':sha}
        def read(self):pytest.fail('No historic full-row download merely to pin CAS')
    row={'id':'PN','source_metadata':{'result_check_audit':AuditHistory(Base('a'*64))}}
    before=DailyContentScope.row_hash(row)
    assert before==DailyContentScope.row_hash(deepcopy(row))
    row['source_metadata']['result_check_audit']=AuditHistory(Base('b'*64))
    assert before!=DailyContentScope.row_hash(row)


@pytest.mark.parametrize('declared',[False,True])
def test_regular_streaming_budget_stops_without_replaying_mutation(monkeypatch,declared):
    from daily_budget import DailyBudget,DailyBudgetStop
    from urllib3.response import HTTPResponse
    from io import BytesIO
    calls=[]
    def send(session,req,**kw):
        calls.append(req.method)
        r=requests.Response();r.status_code=200
        r.raw=HTTPResponse(body=BytesIO(b'x'*70000),preload_content=False)
        if declared:r.headers['Content-Length']='70000'
        return r
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    b=DailyBudget(active_limit=65536,reconcile_limit=10)
    with b.transport('https://db.test'):
        with pytest.raises(DailyBudgetStop) as e:
            requests.Session().send(requests.Request('POST','https://db.test/rest/v1/rpc/apply').prepare())
        assert e.value.uncertain_write and e.value.foundation_rpc_unconfirmed
        with pytest.raises(DailyBudgetStop):
            requests.Session().send(requests.Request('POST','https://db.test/rest/v1/rpc/apply').prepare())
    assert calls==['POST'] and b.db['active']<=65536


def test_regular_budget_has_dedicated_cleanup_time_and_bytes():
    from daily_budget import DailyBudget,DailyBudgetStop
    tick=[0];b=DailyBudget(lambda:tick[0],active_seconds=420,seconds=480,active_limit=32_000_000,reconcile_limit=4_000_000)
    b.consume(32_000_000,True)
    with pytest.raises(DailyBudgetStop):b.start(True)
    tick[0]=421;b.phase='reconcile';b.start(True);b.consume(4_000_000,True)
    assert b.db=={'active':32_000_000,'reconcile':4_000_000}
    tick[0]=480
    with pytest.raises(DailyBudgetStop,match='TIME'):b.check()


@pytest.mark.parametrize('method',['PATCH','POST'])
def test_late_write_is_refused_before_transport_and_cleanup_keeps_its_reserve(monkeypatch,method):
    from daily_budget import DailyBudget,DailyBudgetStop
    from urllib3.response import HTTPResponse
    from io import BytesIO
    tick=[0];calls=[]
    def send(session,req,**kw):
        calls.append(req.method)
        r=requests.Response();r.status_code=200
        r.raw=HTTPResponse(body=BytesIO(b'[]'),preload_content=False)
        return r
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    b=DailyBudget(lambda:tick[0],seconds=660,active_seconds=600,reconcile_reports=True)
    with b.transport('https://db.test'):
        tick[0]=590
        with pytest.raises(DailyBudgetStop,match='WRITE_ACK_TIME') as err:
            requests.Session().send(requests.Request(method,'https://db.test/rest/v1/monitor_alerts').prepare(),timeout=60)
        assert calls==[] and not getattr(err.value,'uncertain_write',False)
        assert err.value.foundation_write_not_started
        b.phase='reconcile'
        requests.Session().send(requests.Request('POST','https://db.test/rest/v1/sync_runs').prepare(),timeout=15)
    assert calls==['POST'] and b.seconds==660 and b.active_seconds==600


def test_admitted_write_keeps_original_timeout_and_interruption_is_not_retried(monkeypatch):
    from daily_budget import DailyBudget
    tick=[0];calls=[]
    def send(session,req,**kw):
        calls.append(kw['timeout'])
        raise requests.ReadTimeout('offline')
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    b=DailyBudget(lambda:tick[0],seconds=660,active_seconds=600,reconcile_reports=True)
    with b.transport('https://db.test'):
        tick[0]=450
        with pytest.raises(requests.ReadTimeout)as err:
            requests.Session().send(requests.Request('PATCH','https://db.test/rest/v1/monitor_alerts').prepare(),timeout=60)
    assert len(calls)==1 and calls[0].connect_timeout==60 and calls[0].read_timeout==60
    assert err.value.uncertain_write and not err.value.foundation_write_not_started


@pytest.mark.parametrize('uncertain',[False,True])
def test_regular_runner_budget_failure_preserves_confirmed_checkpoint_and_no_false_success(monkeypatch,tmp_path,uncertain):
    import run_sync,json,daily_budget
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fixture')
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true');monkeypatch.delenv('HISTORY_OPERATION',raising=False)
    monkeypatch.setattr(run_sync,'NORMAL',['sync_calendar','sync_plenary'])
    monkeypatch.setattr(run_sync,'previous_stage_reports',lambda *a:[])
    reports=[]
    def report_post(url,**kw):
        assert url.endswith('/sync_runs') and runtime._daily_budget.phase=='reconcile'
        reports.append(kw['json']);r=requests.Response();r.status_code=201;r._content=b'';return r
    monkeypatch.setattr(requests,'post',report_post)
    calls=[];confirmed=[]
    def rpc(api,key,name,payload):
        calls.append((name,runtime._daily_budget.phase))
        return False if name=='sync_lease_owned' else True
    monkeypatch.setattr(run_sync,'rpc',rpc)
    def first():
        confirmed.append('committed-once')
        runtime._daily_budget.consume(100,True)
    def transport_stop(*args,**kwargs):
        error=daily_budget.DailyBudgetStop('DAILY_RESPONSE_BUDGET_STOP')
        runtime._daily_budget.stopped=True
        if uncertain:
            error.uncertain_write=True
            runtime.STATS['unconfirmed_alert_update']={'id':'alert-a','preimage_sha256':'a'*64,'postimage_sha256':'b'*64}
        raise error
    monkeypatch.setattr(requests.sessions.Session,'request',transport_stop)
    def second():
        # Exercise regular_io's real guard/latch, not an out-of-transport raise.
        requests.Session().request('POST'if uncertain else'GET','https://db.test/rest/v1/legislative_prints')
    original=run_sync.importlib.import_module
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda n:SimpleNamespace(main=first if n=='sync_calendar' else second) if n in run_sync.NORMAL else original(n))
    assert run_sync.main(['--apply'])==1
    r=json.loads((tmp_path/'last-run.json').read_text())
    assert r['status']!='success' and r['operational_status']!='COMPLETE'
    assert r['stats']['stages'][0]['stage']=='sync_calendar' and r['stats']['stages'][0]['status']=='success'
    if uncertain:
        assert not reports
        assert r['stats']['unconfirmed_alert_update']['id']=='alert-a'
    else:
        assert reports[0]['status']=='partial' and reports[0]['stats']['stages'][-1]['reason']=='response_budget'
        assert r['status']=='partial' and r['operational_status']=='PARTIAL'
    assert confirmed==['committed-once'] and calls[-2:]==[('release_sync_lease','reconcile'),('sync_lease_owned','reconcile')]
    assert r['stats']['budget']['db_bytes']['active']==100
    assert runtime._daily_budget is None


def test_regular_guard_budget_failure_invalidates_uncertain_write_cache(monkeypatch):
    from daily_budget import DailyBudget,DailyBudgetStop
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    def fail(*a,**kw):
        e=DailyBudgetStop('DAILY_RESPONSE_BUDGET_STOP');e.uncertain_write=True;raise e
    monkeypatch.setattr(requests.sessions.Session,'request',fail)
    b=DailyBudget();runtime._daily_budget=b
    try:
        with runtime.regular_io():
            runtime._read_cache['sentinel']='old'
            with pytest.raises(DailyBudgetStop):requests.post('https://db.test/rest/v1/rpc/apply')
            assert not runtime._read_cache
            with pytest.raises(DailyBudgetStop):runtime.regular_check()
    finally:runtime._daily_budget=None
