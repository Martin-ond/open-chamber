"""Offline regressions; synthetic text tests control flow, not official evidence."""
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
import pytest
from docx import Document
from foundation_worker import Worker,Blocked
from foundation_store import FoundationStore
from interpretation_refresh import DailyContentScope
from processing_queue import make_job
from test_foundation_worker import Memory
from test_pn_daily_reliability import fixture
from test_pn_content_analysis import TEXT
from daily_budget import DailyBudget,DailyBudgetStop

NOW='2026-11-19T08:00:00Z'


class Queue(Memory):
    def call(self,name,args):
        if name=='psp_apply_discovery':
            for j in args['p_payload']['psp_processing_jobs']:
                self.tables.setdefault('psp_processing_jobs',{}).setdefault(j['id'],deepcopy(j))
            return len(args['p_payload']['psp_processing_jobs'])
        if name=='psp_claim_scoped_job':
            for identity in args['p_ids']:
                j=self.tables['psp_processing_jobs'][identity]
                if j['state'] in ('pending','retry'):
                    j.update(state='running',lease_owner=args['p_owner']);return [deepcopy(j)]
            return []
        r=super().call(name,args)
        if name=='psp_apply_processing' and args['p_finish']:
            self.tables['psp_processing_jobs'][args['p_job']]['state']='completed'
        return r
    def eligible_for_ids(self,types,now,identities):
        return [i for i in identities if self.tables['psp_processing_jobs'][i]['state'] in ('pending','retry')]


def setup(cached):
    s=Queue();s.tables={'psp_amendments':{},'psp_documents':{},'psp_document_versions':{},'psp_processing_jobs':{},'psp_cases':{}}
    identities=[]
    for n in (2337,2342,837,452):
        a,d,v=fixture(n);identities.append(a['id'])
        a['case_id']=d['case_id']='psp:10:print:'+str(324 if n in (2337,2342) else 90 if n==837 else 97)
        d.update(title='PN',category='proposals',full_reference='SD '+str(n))
        s.tables['psp_cases'][a['case_id']]={'id':a['case_id'],'period':10,'psp_type':'law'}
        s.tables['psp_amendments'][a['id']]=a;s.tables['psp_documents'][d['id']]=d
        if cached or n in (2337,2342):s.tables['psp_document_versions'][v['id']]=v
        else:
            j=make_job('psp:10:registry','document',d['id'],'discover_document' if n==452 else 'extract_document',d['metadata_hash'],NOW)
            j.update(state='retry',attempts=1,available_at='2026-10-01T00:00:00Z')
            s.tables['psp_processing_jobs'][j['id']]=j
    # Real imported analyses use immutable versions; simulate 500 unrelated ones.
    for n in range(500):s.tables['psp_document_versions']['protected'+str(n)]={'id':'protected'+str(n),'document_id':'unrelated','metadata':{'content_analysis':{'version':'imported','value':n}}}
    s.tables['receipts']={'original':{'id':'original'}}
    s.tables['complete']={'original':{'id':'original','count':246}}
    s.tables['psp_processing_jobs']['unrelated-held']={'id':'unrelated-held','document_id':'psp:10:sd:2091:document','job_type':'extract_document','input_version':'unrelated','state':'pending','attempts':0}
    return s,identities


@pytest.mark.parametrize('cached',[True,False])
def test_automatic_children_content_only_and_idempotence(cached):
    s,ids=setup(cached);before=deepcopy(s.tables)
    pub=FoundationStore(s.rpc,s.read);scope=DailyContentScope(s,pub,ids,lambda:NOW)
    s.daily_content_scope=scope;s.regular_input_priority=True
    b=BytesIO();doc=Document();doc.add_paragraph(TEXT);doc.save(b)
    fetches=[]
    w=Worker(s,lambda url:(fetches.append(url) or SimpleNamespace(content=b.getvalue())),follow_events=True,result_reconstruction=False,now=lambda:NOW)
    result=w.run(selector=scope,stop_on_technical=True)
    assert not result['technical_errors']
    assert len(fetches)==(0 if cached else 3)
    assert all(any(v.get('metadata',{}).get('content_analysis') for v in s.tables['psp_document_versions'].values() if v.get('document_id')==i+':document') for i in ids)
    assert s.tables['receipts']==before['receipts'] and s.tables['complete']==before['complete']
    assert s.tables['psp_amendments']==before['psp_amendments']
    assert s.tables['psp_processing_jobs']['unrelated-held']==before['psp_processing_jobs']['unrelated-held']
    for k,v in before['psp_document_versions'].items():
        if k.startswith('protected'):assert s.tables['psp_document_versions'][k]==v
    assert w.run(selector=scope)['processed']==0


def test_scope_hold_cas_and_unrelated_job():
    s,ids=setup(True)
    with pytest.raises(ValueError,match='HOLD'):DailyContentScope(s,None,['psp:10:sd:2091'],lambda:NOW)
    scope=DailyContentScope(s,FoundationStore(s.rpc,s.read),ids,lambda:NOW)
    allowed=scope.scope_ids()
    assert scope(allowed+['unrelated'])==allowed
    s.tables['psp_documents'][ids[0]+':document']['metadata_hash']='drift'
    with pytest.raises(ValueError,match='CAS'):scope.scope_ids()


@pytest.mark.parametrize('payload',[
    {'psp_amendments':[{'id':'psp:10:sd:2337'}]},
    {'psp_parliamentary_events':[{'change_type':'vote'}]},
    {'psp_processing_jobs':[{'id':'result','document_id':'psp:10:sd:2337:document','job_type':'interpret_document','payload':{}}]},
])
def test_scope_forbids_result_writes_and_children(payload):
    s,ids=setup(True);s.daily_content_scope=DailyContentScope(s,FoundationStore(s.rpc,s.read),ids,lambda:NOW)
    with pytest.raises(Blocked):s.commit({'id':'test','document_id':ids[0]+':document','lease_owner':'local'},payload)
    assert not s.commits


def test_budget_ledgers_and_no_reset():
    b=DailyBudget()
    for _ in range(12):b.start(False)
    with pytest.raises(DailyBudgetStop):b.start(False)
    b.phase='reconcile';b.start(True);b.consume(2_000_000,True)
    with pytest.raises(DailyBudgetStop):b.start(True)
    assert b.requests==12 and b.db['reconcile']==2_000_000


@pytest.mark.parametrize('database,limit',[(True,12_000_000),(False,64_000_000)])
def test_byte_limits(database,limit):
    b=DailyBudget();b.consume(limit,database)
    with pytest.raises(DailyBudgetStop):b.consume(1,database)
    assert b.remaining(database)==0


def test_time_limit():
    tick=[0];b=DailyBudget(lambda:tick[0]);tick[0]=660
    with pytest.raises(DailyBudgetStop,match='TIME'):b.start(True)


def test_transport_counts_real_bodies_redirects_and_uncertain_post(monkeypatch):
    import requests
    from urllib3.response import HTTPResponse
    calls=[]
    def original(session,req,**kwargs):
        calls.append(req.url);assert kwargs['stream'] and not kwargs['allow_redirects']
        r=requests.Response();r.status_code=302 if 'redirect' in req.url else 200
        r.raw=HTTPResponse(body=BytesIO(b'body'),preload_content=False)
        return r
    monkeypatch.setattr(requests.sessions.Session,'send',original)
    b=DailyBudget();s=requests.Session()
    with b.transport('https://db.invalid'):
        for i in range(12):
            r=s.send(requests.Request('GET','https://www.psp.cz/redirect'+str(i)).prepare())
            assert r.content==b'body'
        with pytest.raises(DailyBudgetStop):s.send(requests.Request('GET','https://www.psp.cz/blocked').prepare())
        assert len(calls)==12 and b.http_bytes==48
        b.phase='reconcile'
        s.send(requests.Request('GET','https://db.invalid/rest/v1/psp_documents').prepare())
        assert b.db=={'active':0,'reconcile':4}
        with pytest.raises(DailyBudgetStop,match='WRITE'):s.send(requests.Request('POST','https://db.invalid/rest/v1/rpc/psp_apply_processing').prepare())
    b=DailyBudget();b.limits['active']=65536
    def enormous(session,req,**kwargs):
        r=original(session,req,**kwargs);r.headers['Content-Length']='65537';return r
    monkeypatch.setattr(requests.sessions.Session,'send',enormous)
    with b.transport('https://db.invalid'):
        with pytest.raises(DailyBudgetStop) as error:s.send(requests.Request('POST','https://db.invalid/rest/v1/rpc/psp_apply_processing').prepare())
        assert error.value.foundation_rpc_unconfirmed and not error.value.foundation_write_not_started


def test_native_reader_failure_defers_only_that_document(monkeypatch):
    import shutil
    s,ids=setup(False);scope=DailyContentScope(s,FoundationStore(s.rpc,s.read),ids,lambda:NOW)
    s.daily_content_scope=scope
    monkeypatch.setattr(shutil,'which',lambda _:None)
    w=Worker(s,lambda _:SimpleNamespace(content=bytes.fromhex('d0cf11e0')+b'fixture'),result_reconstruction=False)
    j=next(iter(s.tables['psp_processing_jobs'].values()))
    with pytest.raises(Blocked,match='required_converter'):w.extract_document(j)
    assert not s.commits


def test_execute_uses_live_selector_without_global_discovery(monkeypatch):
    import run_foundation as entry
    s,ids=setup(True)
    monkeypatch.setattr(entry,'synchronize',lambda *_a,**_k:pytest.fail('No global discovery'))
    monkeypatch.setattr(entry,'record',lambda *_a,**_k:pytest.fail('No global report'))
    def worker(store,fetch,**kwargs):return Worker(store,fetch,now=lambda:NOW,**kwargs)
    r=entry.execute(FoundationStore(s.rpc,s.read),s,lambda _:pytest.fail('No HTTP'),daily_pn_ids=ids,worker_factory=worker)
    assert r['diagnostics']['scope']=='daily_content_only'
    assert r['diagnostics']['runtime']['processing']['processed']==4


def test_uncertain_processing_never_sets_retry(monkeypatch):
    s,ids=setup(True);scope=DailyContentScope(s,FoundationStore(s.rpc,s.read),ids,lambda:NOW)
    s.daily_content_scope=scope
    w=Worker(s,lambda _:None,follow_events=True,now=lambda:NOW)
    def uncertain(_):
        e=RuntimeError('uncertain');e.foundation_rpc_unconfirmed=True;raise e
    w.interpret_document=uncertain
    result=w.run(selector=scope,stop_on_technical=True)
    assert result['uncertain_write'] and len(result['technical_errors'])==1
    assert s.finishes==[]


def test_entry_ignores_expired_history_only_in_daily_mode_and_reconciles(monkeypatch,tmp_path):
    import run_foundation as entry,runtime,run_sync
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true');monkeypatch.setenv('PSP_PROCESSING_ENABLED','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.setenv('PSP_HISTORICAL_COMPLETION_POLICY','{"enabled":true,"expires_at":"2000-01-01T00:00:00Z"}')
    monkeypatch.delenv('HISTORY_OPERATION',raising=False)
    calls=[]
    def rpc(api,key,name,args):
        calls.append((name,runtime._daily_budget.phase))
        return True if name=='acquire_sync_lease' else False if name=='sync_lease_owned' else None
    def execute(store,ps,fetch,**kwargs):
        assert kwargs['history'] is None and not kwargs['history_blocked']
        assert kwargs['daily_pn_ids']==['psp:10:sd:2337']
        ps.daily_content_scope=SimpleNamespace(existing_analysis={},expected_analysis={},initial_read_versions={})
        return {'status':'partial','diagnostics':{}}
    monkeypatch.setattr(run_sync,'rpc',rpc);monkeypatch.setattr(entry,'execute',execute)
    monkeypatch.setattr(runtime,'get_all',lambda *a,**kw:[])
    monkeypatch.setattr(runtime,'prune_cache',lambda:None)
    assert entry._main(['--apply','--daily-pn-ids=["psp:10:sd:2337"]'])==0
    assert calls==[('acquire_sync_lease','active'),('release_sync_lease','reconcile'),('sync_lease_owned','reconcile')]
    import json
    assert json.loads((tmp_path/'foundation-run.json').read_text(encoding='utf8'))['daily_acceptance']=='INCOMPLETE'
    assert runtime._daily_budget is None
    monkeypatch.setenv('HISTORY_OPERATION','expired-operation');calls.clear()
    with pytest.raises(ValueError,match='historical'):entry._main(['--apply','--daily-pn-ids','["psp:10:sd:2337"]'])
    assert calls==[]


def test_daily_incomplete_readback_cannot_promote_uncertain_failure(monkeypatch,tmp_path):
    import run_foundation as entry,runtime,run_sync,json
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true');monkeypatch.setenv('PSP_PROCESSING_ENABLED','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.delenv('HISTORY_OPERATION',raising=False)
    monkeypatch.setattr(run_sync,'rpc',lambda api,key,name,args:True if name=='acquire_sync_lease'else False if name=='sync_lease_owned'else None)
    def execute(store,ps,fetch,**kwargs):
        ps.daily_content_scope=SimpleNamespace(existing_analysis={},expected_analysis={},initial_read_versions={})
        return {'status':'failed','uncertain_write':True,'diagnostics':{}}
    monkeypatch.setattr(entry,'execute',execute);monkeypatch.setattr(runtime,'get_all',lambda *a,**k:[])
    monkeypatch.setattr(runtime,'prune_cache',lambda:None)
    assert entry._main(['--apply','--daily-pn-ids=["psp:10:sd:2337"]'])==1
    result=json.loads((tmp_path/'foundation-run.json').read_text(encoding='utf-8'))
    assert result['status']=='failed'and result['daily_acceptance']=='INCOMPLETE'
