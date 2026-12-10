"""Offline native-worker integration. Synthetic documents are not legal validation."""
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs
import json,time
import pytest,requests
from docx import Document
from foundation_worker import Store,Worker,DailySourceConflict
from foundation_store import FoundationStore
from sync_foundation import advance_pn
from test_pn_content_analysis import TEXT

NOW='2026-11-28T08:00:00+00:00'


class Native(Store):
    def __init__(self):
        self.tables={'psp_cases':{'psp:10:print:300':dict(id='psp:10:print:300',period=10,
            print_no='300',title='Synthetic bill',metadata_hash='case-v1',processing_scope='active',psp_type='bill',
            source_metadata={'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=300'})}}
        self.calls=[];self.before_commit=None
        super().__init__(self.call,self.query,processing_rpc='psp_apply_processing_v2')

    def query(self,q):
        table,_,query=q.partition('?');params=parse_qs(query)
        def match(row,k,v):
            if k in ('select','order','or','limit','offset'):return True
            value=row.get(k)
            if '->>'in k:
                parent,field=k.split('->>');value=row.get(parent,{}).get(field)
                if isinstance(value,bool):value=str(value).lower()
            if v.startswith('in.('):return str(value)in [s.strip('"')for s in v[4:-1].split(',')]
            return str(value)==v[3:]
        rows=[deepcopy(r)for r in self.tables.get(table,{}).values()if all(match(r,k,v[0])for k,v in params.items())]
        # Model actual PostgREST aliases used by the unchanged canonical reader.
        projection=params.get('select',['*'])[0]
        if projection!='*':
            for row in rows:
                for field in projection.split(','):
                    if ':'not in field:continue
                    alias,path=field.split(':',1);parts=path.replace('->>','->').split('->');value=row
                    for part in parts:value=value.get(part)if isinstance(value,dict)else None
                    row[alias]=value
        return rows

    def call(self,name,args):
        self.calls.append((name,deepcopy(args)))
        if name=='psp_claim_scoped_job':
            for identity in args['p_ids']:
                j=self.tables.get('psp_processing_jobs',{}).get(identity)
                eligible=j and (j['state']in ('pending','retry')or (j['state']=='running'and j['lease_until']<NOW))
                if eligible and j['job_type']in args['p_types']:
                    j.update(state='running',lease_owner=args['p_owner']);return [deepcopy(j)]
            return []
        if name=='psp_fail_processing':
            self.tables['psp_processing_jobs'][args['p_id']]['state']=args['p_state'];return True
        if name in ('psp_apply_discovery','psp_apply_processing_v2','psp_apply_processing_delta'):
            if self.before_commit and name.endswith('_v2'):self.before_commit(args)
            payload=args['p_payload']
            for table,rows in payload.items():
                if table=='psp_amendment_metadata_deltas':
                    for row in rows:self.tables['psp_amendments'][row['id']]['source_metadata'].update(deepcopy(row['changes']))
                    continue
                for r in rows:
                    old=self.tables.setdefault(table,{}).get(r['id'])
                    if table=='psp_processing_jobs'and old:continue
                    self.tables[table][r['id']]={**(old or {}),**deepcopy(r)}
            if name in ('psp_apply_processing_v2','psp_apply_processing_delta')and args.get('p_finish',True):
                self.tables['psp_processing_jobs'][args['p_job']]['state']='completed'
            return len(payload.get('psp_processing_jobs',[]))if name=='psp_apply_discovery'else True
        raise AssertionError(name)


def sources(numbers=(90001,),missing=False):
    html='<html><body><table><tr><th>Číslo</th><th>Předkladatel</th><th>Dokument</th><th>Popis</th><th>Datum</th></tr>'
    for number in numbers:
        html+=f'<tr><td>{number}</td><td>Autor</td><td><a href="text/orig2.sqw?idd={number}">DOCX</a></td><td>Úprava povinnosti</td><td>28.11.2026 08:00:00</td></tr>'
    html+='</table></body></html>'
    b=BytesIO();doc=Document();doc.add_paragraph(TEXT);doc.save(b)
    calls=[]
    def fetch(url):
        calls.append(url)
        r=requests.Response();r.status_code=200;r.url=url;r.encoding='utf-8';r.observed_at=NOW
        if '/ppn.sqw?'in url:r._content=html.encode()
        elif missing:raise requests.ConnectionError('offline')
        else:r._content=b.getvalue()
        return r
    return fetch,calls


def advance(s,fetch,state,registers=('300',)):
    return advance_pn(s,FoundationStore(s.rpc,s.read),fetch,registers,state,time.monotonic()+120)


def test_new_pn_native_read_analysis_thematic_and_unchanged_noop(monkeypatch):
    s=Native();fetch,calls=sources();state={}
    result=advance(s,fetch,state)
    assert result['admitted']==1 and result['ready_documents']==['psp:10:sd:90001:document']
    pn=s.tables['psp_amendments']['psp:10:sd:90001']
    versions=list(s.tables['psp_document_versions'].values())
    assert len(versions)==1 and versions[0]['extraction_state']=='read'
    assert versions[0]['metadata']['content_analysis']['document_version_id']==versions[0]['id']
    assert versions[0]['metadata']['source_url'].endswith('idd=90001')
    assert len([u for u in calls if '/orig2.sqw?'in u])==1
    import sync_thematic_relevance as topic
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setattr(topic,'get_all',lambda _a,_k,q:s.read(q))
    def write(_a,_k,_table,rows):
        for row in rows:s.tables.setdefault('monitor_alerts',{})[row['id']]=deepcopy(row)
        return len(rows)
    monkeypatch.setattr(topic,'upsert_changed',write)
    assessed=topic.publish_ready_content('https://db.test','offline',result['ready_documents'])
    current=[r for r in s.tables['monitor_alerts'].values()if r['alert_type']=='pn_relevance_assessment']
    assert len(current)==1 and current[0]['metadata']['pn_relevance']['model']=='thematic-v1'
    assert current[0]['metadata']['pn_relevance']['source_versions']
    assert assessed['pn_assessed']==1
    before=deepcopy(s.tables);before_calls=len(s.calls);calls.clear()
    assert not advance(s,fetch,{})['ready_documents']
    assert s.tables==before and len(s.calls)==before_calls
    assert all('/ppn.sqw?'in u for u in calls) # Verification, no repeated document/analysis.


def test_missing_origin_is_retryable_and_next_invocation_continues():
    s=Native();fetch,_=sources(missing=True)
    first=advance(s,fetch,{})
    assert first['admitted']==1 and not first['ready_documents']
    assert not s.tables.get('psp_document_versions')
    assert any(j['state']=='retry'for j in s.tables['psp_processing_jobs'].values())
    fetch,calls=sources();second=advance(s,fetch,{},registers=())
    assert second['admitted']==0 and second['ready_documents']
    assert len(s.tables['psp_amendments'])==1 and len(s.tables['psp_document_versions'])==1
    assert len([u for u in calls if '/orig2.sqw?'in u])==1


def test_split_admission_and_document_turn_survive_independent_invocations(monkeypatch):
    s=Native()
    fetch,calls=sources(numbers=(90001,90002))
    admission=advance_pn(s,FoundationStore(s.rpc,s.read),fetch,['300'],{},time.monotonic()+120,
                         admission_only=True)
    assert admission['admitted']==2
    assert all('/ppn.sqw?' in url for url in calls)
    assert not s.tables.get('psp_document_versions')
    assert all(j['job_type']=='discover_case' or j['state']=='pending'
               for j in s.tables['psp_processing_jobs'].values())

    def documents_only(url):
        assert '/ppn.sqw?' not in url
        return fetch(url)

    result=advance(s,documents_only,{},registers=())
    assert len(result['ready_documents'])==2
    assert len(s.tables['psp_document_versions'])==2

    import sync_thematic_relevance as thematic
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setattr(thematic,'get_all',lambda _api,_key,q:s.read(q))

    def write(_api,_key,table,rows):
        for row in rows:
            s.tables.setdefault(table,{})[row['id']]=deepcopy(row)
        return len(rows)

    monkeypatch.setattr(thematic,'upsert_changed',write)
    thematic.publish_ready_content('https://db.test','offline',result['ready_documents'])
    reads=[]

    def read(q):
        reads.append(q)
        return s.read(q)

    calls.clear()
    writes_before=deepcopy(s.tables)
    store=Store(s.rpc,read,processing_rpc='psp_apply_processing_v2')
    again=advance_pn(store,FoundationStore(s.rpc,s.read),documents_only,[],{},time.monotonic()+120)
    assert not again['ready_documents'] and not again['pending_documents'] and not calls
    assert s.tables==writes_before
    receipt_queries=[q for q in reads if q.startswith('monitor_alerts?')]
    assert len(receipt_queries)==1 and 'entity_id=in.' in receipt_queries[0]
    assert any(q.startswith('psp_processing_jobs?select=document_id,state&') for q in reads)
    s.tables['psp_cases']['psp:10:print:300']['source_metadata']['lifecycle']={'state':'changed'}
    published=[]
    advance_pn(s,FoundationStore(s.rpc,s.read),documents_only,[],{},time.monotonic()+120,on_ready=published.append)
    assert set(published)==set(result['ready_documents']) and not calls


def test_local_source_reserve_defers_discovery_without_technical_stop(monkeypatch):
    import runtime
    original=Worker.discover_case

    def deferred(_worker,_job):
        raise runtime.SourceStageDeferred('fixture source reserve')

    s=Native()
    fetch,_=sources()
    monkeypatch.setattr(Worker,'discover_case',deferred)
    first=advance_pn(s,FoundationStore(s.rpc,s.read),fetch,['300'],{},time.monotonic()+120,
                     admission_only=True)
    assert first['admitted']==0 and first['source_pending']==['psp:10:print:300']
    assert any(j['state']=='retry' for j in s.tables['psp_processing_jobs'].values())
    monkeypatch.setattr(Worker,'discover_case',original)
    second=advance_pn(s,FoundationStore(s.rpc,s.read),fetch,['300'],{},time.monotonic()+120,
                      admission_only=True)
    assert second['admitted']==1


def test_discovery_without_claim_is_reported_as_pending(monkeypatch):
    native=Native()
    fetch,_=sources()
    monkeypatch.setattr(Worker,'run',lambda *a,**kw:{'processed':0})
    result=advance_pn(native,FoundationStore(native.rpc,native.read),fetch,['300'],{},time.monotonic()+120,
                      admission_only=True)
    assert result['admitted']==0 and result['source_pending']==['psp:10:print:300']
    assert any(j['state']=='pending' for j in native.tables['psp_processing_jobs'].values())


@pytest.mark.parametrize('analysis_state,queue_state',[('PENDING','done'),('REVIEW_REQUIRED','pending')])
def test_unfinished_thematic_receipt_does_not_skip_publication(analysis_state,queue_state):
    from thematic_relevance import VERSION
    native=Native()
    fetch,calls=sources()
    doc_id=advance(native,fetch,{})['ready_documents'][0]
    version=next(iter(native.tables['psp_document_versions'].values()))
    identity=doc_id.removesuffix(':document')
    native.tables['monitor_alerts']={'receipt':{'entity_id':identity,'alert_type':'pn_relevance_assessment',
        'metadata':{'relevance_model':'thematic-v1','queue':{'state':queue_state},
                    'pn_relevance':{'version':VERSION,'state':analysis_state,
                                    'source_versions':[{'id':version['id'],'sha256':version['content_sha256']}]}}}}
    calls.clear()
    published=[]
    advance_pn(native,FoundationStore(native.rpc,native.read),fetch,[],{},time.monotonic()+120,on_ready=published.append)
    assert published==[doc_id] and not calls


def test_older_analysis_does_not_become_ready_after_no_progress_on_current_revision(monkeypatch):
    native=Native()
    fetch,_=sources()
    doc_id=advance(native,fetch,{})['ready_documents'][0]
    native.tables['psp_documents'][doc_id]['metadata_hash']='new-registry-revision'
    monkeypatch.setattr(Worker,'run',lambda *a,**kw:{'processed':0})
    result=advance(native,fetch,{},registers=())
    assert result['pending_documents']==[doc_id] and not result['ready_documents']


def test_metadata_commit_then_interrupt_resumes_without_discovery_replay(monkeypatch):
    s=Native();fetch,_=sources()
    original=Worker.run
    def interrupt_after_discovery(worker,*a,**kw):
        if kw.get('selector')is not None:raise InterruptedError('offline interruption')
        return original(worker,*a,**kw)
    monkeypatch.setattr(Worker,'run',interrupt_after_discovery)
    with pytest.raises(InterruptedError):advance(s,fetch,{})
    canonical=deepcopy(s.tables['psp_amendments'])
    monkeypatch.setattr(Worker,'run',original)
    result=advance(s,fetch,{},registers=())
    assert result['ready_documents'] and s.tables['psp_amendments']==canonical


@pytest.mark.parametrize('registry',['incomplete','unavailable'])
def test_integration_durable_job_survives_incomplete_current_registry(monkeypatch,registry):
    s=Native();fetch,calls=sources();original=Worker.run
    def interrupt(worker,*a,**kw):
        if kw.get('selector')is not None:raise InterruptedError('before content')
        return original(worker,*a,**kw)
    monkeypatch.setattr(Worker,'run',interrupt)
    with pytest.raises(InterruptedError):advance(s,fetch,{})
    canonical=deepcopy(s.tables['psp_amendments'])
    monkeypatch.setattr(Worker,'run',original)
    def current(url):
        if '/ppn.sqw?'in url:
            if registry=='unavailable':raise requests.ConnectionError('source offline')
            r=fetch(url);r._content=r.content.replace(b'<td>90001</td>',b'<td>?</td>');return r
        return fetch(url)
    r=advance(s,current,{})
    assert r['source_pending'] and r['ready_documents']==['psp:10:sd:90001:document']
    assert s.tables['psp_amendments']==canonical
    assert len(s.tables['psp_document_versions'])==1


def test_integration_committed_analysis_resumes_publication_without_reextracting(monkeypatch):
    import sync_thematic_relevance as topic
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    s=Native();fetch,calls=sources()
    def interrupted(_did):raise InterruptedError('after acknowledged analysis, before publication')
    with pytest.raises(InterruptedError):
        advance_pn(s,FoundationStore(s.rpc,s.read),fetch,['300'],{},time.monotonic()+120,on_ready=interrupted)
    versions=deepcopy(s.tables['psp_document_versions']);assert len(versions)==1
    monkeypatch.setattr(topic,'get_all',lambda _a,_k,q:s.read(q))
    writes=[]
    def write(_a,_k,table,rows):
        writes.extend((table,r['id'])for r in rows)
        for r in rows:s.tables.setdefault(table,{})[r['id']]=deepcopy(r)
        return len(rows)
    monkeypatch.setattr(topic,'upsert_changed',write)
    calls.clear()
    publish=lambda did:topic.publish_ready_content('https://db.test','offline',[did])
    r=advance_pn(s,FoundationStore(s.rpc,s.read),fetch,[],{},time.monotonic()+120,on_ready=publish)
    assert r['ready_documents'] and writes and calls==[]
    assert s.tables['psp_document_versions']==versions
    snapshot=deepcopy(s.tables);write_count=len(writes);rpc_count=len(s.calls)
    again=advance_pn(s,FoundationStore(s.rpc,s.read),fetch,[],{},time.monotonic()+120,on_ready=publish)
    assert not again['ready_documents'] and calls==[]
    assert s.tables==snapshot and len(writes)==write_count and len(s.calls)==rpc_count


@pytest.mark.parametrize('expired',[False,True])
def test_interrupted_native_claim_resumes_only_after_lease_expiry(monkeypatch,expired):
    s=Native();fetch,_=sources();original=Worker.run
    def interrupt(worker,*a,**kw):
        if kw.get('selector')is not None:raise InterruptedError('synthetic process termination')
        return original(worker,*a,**kw)
    monkeypatch.setattr(Worker,'run',interrupt)
    with pytest.raises(InterruptedError):advance(s,fetch,{})
    task=next(j for j in s.tables['psp_processing_jobs'].values()if j['job_type']=='extract_document')
    task.update(state='running',lease_owner='previous-owner',lease_until='2000-01-01T00:00:00Z'if expired else'2099-01-01T00:00:00Z')
    monkeypatch.setattr(Worker,'run',original)
    result=advance(s,fetch,{},registers=())
    assert bool(result['ready_documents'])is expired
    if not expired:
        assert task['lease_owner']=='previous-owner'and task['state']=='running'
        assert result['pending_documents']==[task['document_id']]


@pytest.mark.parametrize('number,scope',[(1776,'active'),(2003,'active'),(2099,'active'),(2109,'active'),(2091,'active'),(90001,'metadata_only')])
def test_hold_and_four_unresolved_identities_are_never_admitted(number,scope):
    s=Native();s.tables['psp_cases']['psp:10:print:300']['processing_scope']=scope
    fetch,calls=sources((number,));result=advance(s,fetch,{})
    assert result['blocked'] and not s.tables.get('psp_amendments') and not s.tables.get('psp_document_versions')
    assert not any('/orig2.sqw?'in u for u in calls)


def test_empty_thematic_delta_performs_no_catalogue_read(monkeypatch):
    import sync_thematic_relevance as topic
    monkeypatch.setattr(topic,'get_all',lambda *a:pytest.fail('No global read'))
    assert topic.main(only_entities=set())['pn_assessed']==0


def test_document_turn_accounts_cost_in_its_own_stage(monkeypatch,tmp_path):
    import runtime,run_sync,sync_foundation
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path))
    def step(_a,_k,progress,_end,**kwargs):
        runtime.DB_STATS['requests']+=2;runtime.DB_STATS['response_bytes']+=12
        return progress.setdefault('foundation',{'ready_documents':[]})
    monkeypatch.setattr(sync_foundation,'continue_pn',step)
    with runtime.regular_io():
        runtime._active_stage='pn_documents'
        runtime._stage_results['legislative_enrich']={'native_pn_handoff':True}
        row={'stage':'legislative_enrich','status':'success','seconds':0,
             'database':{k:0 for k in ('requests','response_bytes','seconds')}}
        result=run_sync.process_daily_documents()
        assert row['database']['requests']==row['database']['response_bytes']==0
        assert runtime.DB_STATS['requests']==2 and runtime.DB_STATS['response_bytes']==12
        assert result['resume_pending']==[]
        assert runtime._active_stage=='pn_documents'


def test_incomplete_registry_retains_unknown_without_canonical_writes():
    s=Native();base,_=sources()
    def incomplete(url):
        r=base(url);r._content=r.content.replace(b'<td>90001</td>',b'<td>?</td>');return r
    result=advance(s,incomplete,{})
    assert result['source_pending']==['psp:10:print:300']
    assert not s.calls and not s.tables.get('psp_amendments')


def test_normal_ingestion_does_not_requeue_legacy_text_hydration(monkeypatch):
    import runtime,legislative_enrich as enrich,pn_inventory,psp_registry
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    old={'id':'psp:amend:300:90001','print_no':'300','document_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=90001',
         'submitted_at':NOW,'metadata':{},'raw_text':None}
    monkeypatch.setattr(enrich,'get',lambda _a,_k,q:[old]if q.startswith('amendments?')else[])
    monkeypatch.setattr(psp_registry,'cached_process_snapshot',lambda **kw:{'process_metadata':{}})
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:set())
    monkeypatch.setattr(pn_inventory,'load',lambda:{})
    monkeypatch.setattr(pn_inventory,'plan',lambda *a:{'priority_prints':[],'html_comparisons':{}})
    monkeypatch.setattr(pn_inventory,'pending_registers',lambda:{})
    with runtime.regular_io():
        runtime._active_stage='legislative_enrich'
        runtime.stage_progress()['_native_pn_requested']=True
        result=enrich.main()
        assert result['native_pn_handoff'] and not result['resume_pending']
        assert enrich.hydrate_pending(None,None,[],1,progress=result)==(0,0)


def test_181_new_identities_resume_after_document_deadline(monkeypatch):
    import time
    s=Native();fetch,calls=sources(range(90001,90182));state={};clock=[0.0]
    monkeypatch.setattr(time,'monotonic',lambda:clock[0])
    original=Worker.run
    def bounded(worker,*a,**kw):
        outcome=original(worker,*a,**kw)
        if kw.get('selector')is not None:clock[0]+=2
        return outcome
    monkeypatch.setattr(Worker,'run',bounded)
    publisher=FoundationStore(s.rpc,s.read)
    first=advance_pn(s,publisher,fetch,['300'],state,clock[0]+1)
    assert first['admitted']==181 and len(s.tables['psp_amendments'])==181
    assert len(s.tables['psp_documents'])==181
    assert len(first['ready_documents'])==1 and len(first['pending_documents'])==180
    # Next invocation selects durable remaining jobs, without re-admission.
    second=advance_pn(s,publisher,fetch,[],{},clock[0]+1)
    assert second['admitted']==0 and second['ready_documents']==['psp:10:sd:90002:document']
    assert len(s.tables['psp_document_versions'])==2
    assert len([u for u in calls if '/orig2.sqw?'in u])==2


def test_source_cas_conflict_stops_before_canonical_mutation():
    s=Native();base,_=sources();count=0
    def fetch(url):
        nonlocal count
        count+=1
        if count==2:
            s.tables['psp_amendments']={'psp:10:sd:90001':{'id':'psp:10:sd:90001','case_id':'conflict'}}
        return base(url)
    with pytest.raises(RuntimeError,match='technical STOP'):advance(s,fetch,{})
    assert not s.tables.get('psp_documents') and not s.tables.get('psp_document_versions')
    assert not any('psp_amendments'in a.get('p_payload',{})for n,a in s.calls)


def test_unknown_acknowledgement_stops_without_retry_or_next_pn():
    from runtime import DatabaseUnavailable
    s=Native();fetch,_=sources((90001,90002))
    def lost_ack(args):raise requests.Timeout('synthetic acknowledgement lost')
    s.before_commit=lost_ack
    with pytest.raises(DatabaseUnavailable)as err:advance(s,fetch,{})
    assert err.value.uncertain_write
    assert len([n for n,a in s.calls if n=='psp_apply_processing_v2'])==1
    assert not any(n=='psp_fail_processing'for n,a in s.calls)
    assert not s.tables.get('psp_document_versions')


def test_safe_read_prewrite_stop_retains_metadata_and_retryable_content():
    from daily_budget import DailyBudgetStop
    s=Native();fetch,_=sources()
    def read_stop(args):
        if 'psp_document_versions'in args['p_payload']:raise DailyBudgetStop('synthetic safe read stop')
    s.before_commit=read_stop
    with pytest.raises(DailyBudgetStop):advance(s,fetch,{})
    assert len(s.tables['psp_amendments'])==1 and not s.tables.get('psp_document_versions')
    assert any(j['state']=='retry'for j in s.tables['psp_processing_jobs'].values())
    s.before_commit=None
    assert advance(s,fetch,{},registers=())['ready_documents']


def test_confirmed_metadata_prefix_resumes_and_restores_source_links(monkeypatch):
    import foundation_worker as native
    from daily_budget import DailyBudgetStop
    monkeypatch.setattr(native,'MAX_DISCOVERY_RPC_BYTES',12000)
    s=Native();fetch,_=sources(range(90001,90013));interrupted=False
    def stop_after_prefix(args):
        nonlocal interrupted
        if s.tables.get('psp_amendments') and not interrupted:
            interrupted=True;raise DailyBudgetStop('synthetic safe interruption')
    s.before_commit=stop_after_prefix
    with pytest.raises(DailyBudgetStop):advance(s,fetch,{})
    assert s.tables.get('psp_amendments')
    s.before_commit=None;advance(s,fetch,{})
    assert len(s.tables['psp_amendments'])==12 and len(s.tables['psp_documents'])==12
    for identity in s.tables['psp_amendments']:
        assert any(l.get('amendment_id')==identity for l in s.tables['psp_source_links'].values())


def test_new_document_reference_keeps_old_version_and_process_state():
    s=Native();fetch,_=sources();advance(s,fetch,{})
    old=deepcopy(s.tables['psp_document_versions'])
    pn=s.tables['psp_amendments']['psp:10:sd:90001']
    pn['official_sd_id']='confirmed-official-id'
    pn['source_metadata']['outcomes']=[{'state':'verified-existing-result'}]
    base,_=sources()
    changed=BytesIO();d=Document();d.add_paragraph(TEXT);d.add_paragraph('Nový doložený bod návrhu.');d.save(changed)
    def revised(url):
        r=base(url)
        if '/ppn.sqw?'in url:r._content=r.content.replace(b'idd=90001',b'idd=90002')
        else:r._content=changed.getvalue()
        return r
    result=advance(s,revised,{})
    assert result['admitted']==0 and result['ready_documents']
    assert len(s.tables['psp_amendments'])==1
    assert all(s.tables['psp_document_versions'][k]==v for k,v in old.items())
    assert s.tables['psp_amendments'][pn['id']]['source_metadata']['outcomes']==pn['source_metadata']['outcomes']
    assert s.tables['psp_amendments'][pn['id']]['official_sd_id']=='confirmed-official-id'


def test_document_turn_drains_multiple_existing_jobs_without_replaying_completed(monkeypatch):
    s=Native();base,calls=sources(numbers=(90001,90002));published=[]
    def fetch(url):
        if 'idd=90002' in url:assert published==['psp:10:sd:90001:document']
        return base(url)
    result=advance_pn(s,FoundationStore(s.rpc,s.read),fetch,['300'],{},time.monotonic()+120,on_ready=published.append)
    assert len(published)==2
    assert result['admitted']==2 and len(result['ready_documents'])==2
    assert len(s.tables['psp_document_versions'])==2
    before=deepcopy(s.tables);calls.clear();rpc_count=len(s.calls)
    # Existing read content awaits publication; it is not downloaded/extracted again.
    resumed=advance(s,fetch,{},registers=())
    assert len(resumed['ready_documents'])==2
    assert s.tables==before and len(s.calls)==rpc_count and calls==[]


def test_targeted_admission_reuses_existing_worker_and_does_not_enqueue_the_rest():
    store=Native()
    fetch,calls=sources(numbers=(2675,2682))
    def admit():
        return advance_pn(store,FoundationStore(store.rpc,store.read),fetch,['300'],{},time.monotonic()+120,
                          admission_only=True,targets={'psp:10:sd:2675'})
    result=admit()
    assert result['confirmed_amendments']==['psp:10:sd:2675']
    assert set(store.tables['psp_amendments'])=={'psp:10:sd:2675'}
    assert all('/ppn.sqw?' in url for url in calls)
    writes=len(store.calls)
    assert admit()['confirmed_amendments']==['psp:10:sd:2675']
    assert len(store.calls)==writes
