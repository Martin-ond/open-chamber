"""Focused offline regressions for run191; no production or browser I/O."""
from copy import deepcopy
from datetime import datetime,timezone,timedelta
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs
import json
import pytest,requests
import runtime
from daily_budget import DailyBudget,DailyStageDeferred
from foundation_worker import Store


def test_native_admission_uses_existing_receipts_without_historical_audit(monkeypatch):
    from test_incremental_pn_handoff import Native,sources,advance
    from test_light_snapshot import API
    import run_sync,sync_foundation
    s=Native();fetch,_=sources(range(90001,90030));advance(s,fetch,{})
    for a in s.tables['psp_amendments'].values():
        a['source_metadata']['result_check_audit']={'kept':{'quote':'x'*650000}}
    original=deepcopy(s.tables['psp_amendments'])
    for d in s.tables['psp_documents'].values():d['metadata_hash']='historical-registry-metadata'
    s.tables['psp_processing_jobs']={}
    class Receipts(API):
        def __init__(self):super().__init__();self.full=[];self.reads=[]
        def read(self,q):
            self.reads.append(q);rows=s.read(q)
            if parse_qs(q.partition('?')[2]).get('select')==['id']:rows=[{'id':r['id']}for r in rows]
            return self.account(rows)
        def rpc(self,name,args):
            if name=='psp_snapshot_fingerprints':
                self.tables={t:list(rows.values())for t,rows in s.tables.items()}
                return super().rpc(name,args)
            return s.rpc(name,args)
    api=Receipts()
    monkeypatch.setattr(runtime,'get_all',lambda _a,_k,q,**options:api.read(q))
    monkeypatch.setattr(run_sync,'rpc',lambda _a,_k,n,a:api.rpc(n,a))
    monkeypatch.setattr(runtime,'cached_source_response',lambda u:(fetch(u),{'checked_at':0}))
    monkeypatch.setattr(runtime,'source_checked',lambda u:0)
    monkeypatch.setattr(runtime,'source_get',fetch)
    result=sync_foundation.continue_pn('https://db.test','offline',{'confirmed_registers':['300']},__import__('time').monotonic()+120)
    assert result['admitted']==0 and s.tables['psp_amendments']==original
    # The consolidated turn inspects all 29 ready documents instead of yielding
    # after one. Even the whole turn transfers under 2% of the immutable audit.
    assert len(result['ready_documents'])==29
    assert not api.full and api.bytes<29*650000*.02
    print('PN_AUDIT_WIRE',{'synthetic_audit_bytes':29*650000,'response_bytes':api.bytes,'full_audit_reads':len(api.full)})
    assert not any(q.startswith('psp_amendments?select=*')for q in api.reads)


def test_stage_read_stop_releases_only_owned_claim_using_cleanup(monkeypatch):
    from urllib3.response import HTTPResponse
    seen=[]
    def send(session,request,**kw):
        seen.append(request.url)
        r=requests.Response();r.status_code=200;r.raw=HTTPResponse(body=BytesIO(b'true'),preload_content=False);return r
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    b=DailyBudget(reconcile_reports=True);b.begin_stage('discovery',1);b.stage_db_end=0
    monkeypatch.setattr(runtime,'_regular_active',True);monkeypatch.setattr(runtime,'_daily_budget',b)
    monkeypatch.setattr(runtime,'_regular_error',None)
    def wire(method,url,body=None):
        return requests.Session().send(requests.Request(method,url,json=body).prepare(),timeout=(5,15))
    s=Store(lambda name,args:wire('POST','https://db.test/rest/v1/rpc/'+name,args).json(),None)
    with b.transport('https://db.test'):
        with pytest.raises(DailyStageDeferred):wire('GET','https://db.test/rest/v1/psp_amendments')
        assert s.fail({'id':'owned','lease_owner':'owner','payload':{'pn_handoff':True}},'retry','daily_budget_stop')is True
    assert seen==['https://db.test/rest/v1/rpc/psp_fail_processing']
    assert b.phase=='active'and b.db['reconcile']==4 and not b.stopped


def test_backlog_registries_receive_turns_and_routine_is_not_starved():
    from pn_inventory import ordered_prints
    pending={'115':{'first_deferred_at':1},'300':{'first_deferred_at':10}}
    order=ordered_prints({'115','192','300','321','324'},[],lambda n:int(n),pending=pending,
                         canonical_pending=['300','321','324'])
    assert order[:2]==['300','192'] and order.index('115')>order.index('324')
    # Once300 is checked, untouched canonical backlog gets the next turn.
    order=ordered_prints({'300','321','324'},[],lambda n:100 if n=='300'else 0,
                         canonical_pending=['300','321','324'])
    assert order==['321','324','300']


def test_foundation_rpc_preserves_unrelated_daily_catalogue_cache(monkeypatch):
    calls=[]
    def wire(session,method,url,**kw):
        calls.append(url);r=requests.Response();r.status_code=200
        r._content=json.dumps([{'id':'PSP:1'}]if method.upper()=='GET'and not dict(kw.get('params')or[]).get('offset')else[]if method.upper()=='GET'else True).encode();return r
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setattr(requests.sessions.Session,'request',wire)
    with runtime.regular_io():
        query='legislative_prints?select=id'
        runtime.get_all('https://db.test','offline',query);before=len(calls)
        requests.post('https://db.test/rest/v1/rpc/psp_apply_processing_v2',json={'p_payload':{'psp_document_versions':[]}})
        runtime.get_all('https://db.test','offline',query)
        assert len(calls)==before+1


@pytest.mark.parametrize('rpc,uncertain',[('psp_snapshot_fingerprints',False),('psp_apply_processing_v2',True)])
def test_receipt_read_timeout_is_not_a_mutation_but_processing_still_stops(monkeypatch,rpc,uncertain):
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    def send(*a,**k):raise requests.Timeout('synthetic transport timeout')
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    def request(session,method,url,**kw):
        return session.send(requests.Request(method,url,json=kw.get('json')).prepare(),timeout=(5,15))
    monkeypatch.setattr(requests.sessions.Session,'request',request)
    b=DailyBudget(reconcile_reports=True)
    with b.transport('https://db.test'),runtime.regular_io():
        with pytest.raises(runtime.DatabaseUnavailable)as err:
            requests.post('https://db.test/rest/v1/rpc/'+rpc,json={})
        assert err.value.uncertain_write is uncertain


def test_feed_narrow_projection_keeps_evidence_and_never_makes_up_zero(monkeypatch):
    import sync_changes
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    queries=[]
    def read(_a,_k,q):
        queries.append(q)
        if q.startswith('legislative_prints?'):
            return [{'id':'PSP:1','print_no':'1','source_url':'https://www.psp.cz/',
                     'page_text_excerpt':'Exact source evidence','plenary_votes':None}]
        return []
    monkeypatch.setattr(sync_changes,'get',read);monkeypatch.setattr(sync_changes,'get_entity_rows',lambda *a,**k:[])
    monkeypatch.setattr(sync_changes,'upsert',lambda *a:0)
    def events(p,*args):
        assert p['metadata']=={'page_text_excerpt':'Exact source evidence'};return []
    monkeypatch.setattr(sync_changes,'events_from_text',events)
    assert sync_changes.main()['feed']=={'status':'COMPLETE','prints_checked':1,'observed_events':0,'changed_alerts':0}
    assert 'source_url,metadata&'not in queries[0]
    monkeypatch.setattr(sync_changes,'get',lambda *a:(_ for _ in ()).throw(DailyStageDeferred('reserve')))
    with pytest.raises(DailyStageDeferred):sync_changes.main() # Never return fake zero.


def test_pilot_expiry_blocks_automatic_before_any_database_or_source_work(monkeypatch,tmp_path):
    import run_sync
    now=datetime.now(timezone.utc)
    monkeypatch.setenv('PSP_SYNC_UNTIL',(now-timedelta(seconds=1)).isoformat())
    monkeypatch.setenv('PN_RECOVERY_INPUTS',json.dumps({'scheduler_slot':'sync-approved'}))
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path))
    monkeypatch.setattr(run_sync,'_main',lambda *a:pytest.fail('No production work after expiry'))
    assert run_sync.main(['--apply'])==0
    assert json.loads((tmp_path/'last-run.json').read_text())['reason']=='pilot_window_closed'
    monkeypatch.setenv('PSP_SYNC_UNTIL',(now+timedelta(days=8)).isoformat())
    assert run_sync.main(['--apply'])==1
    monkeypatch.setenv('PSP_SYNC_UNTIL',(now+timedelta(days=7)).isoformat())
    assert run_sync.pilot_window_open(now)
    monkeypatch.setenv('PN_RECOVERY_INPUTS','{"scheduler_slot":""}')
    assert run_sync.pilot_window_open(now+timedelta(days=9)) # Separately approved manual run.
