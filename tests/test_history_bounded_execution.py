"""Existing real handlers/worker/claims, with a finite in-memory Data API."""
from copy import deepcopy
from io import BytesIO
from urllib.parse import parse_qs,urlsplit
from types import SimpleNamespace
import json,time
import pytest
from docx import Document
import foundation_history as h
from foundation_worker import Store,Worker
from foundation_identity import stable_key
from test_foundation_worker import Memory

NOW='2026-10-24T04:00:00+00:00'

class BoundedMemory(Memory):
    def __init__(self):
        super().__init__();self.claims=[];self.queries=[]
    def query(self,q):
        self.queries.append(q)
        table,_,raw=q.partition('?');filters=parse_qs(raw)
        def matches(row,k,v):
            if k in {'select','order','limit','offset'}:return True
            if k=='or':return row['state'] in {'pending','retry'} and row['available_at']<=NOW
            if v.startswith('in.('):return str(row.get(k)) in [x.strip('"') for x in v[4:-1].split(',')]
            return str(row.get(k))==v[3:]
        return [deepcopy(r) for r in self.tables.get(table,{}).values() if all(matches(r,k,v[0]) for k,v in filters.items())]
    def call(self,name,args):
        if name=='psp_apply_discovery':
            tasks=args['p_payload']['psp_processing_jobs']
            for j in tasks:self.tables.setdefault('psp_processing_jobs',{}).setdefault(j['id'],deepcopy(j))
            return len(tasks)
        if name=='psp_claim_scoped_job':
            assert len(args['p_ids'])==1
            for identity in args['p_ids']:
                row=self.tables['psp_processing_jobs'][identity]
                if row['state'] in {'pending','retry'} and row['job_type'] in args['p_types']:
                    row.update(state='running',lease_owner=args['p_owner']);self.claims.append(identity);return [deepcopy(row)]
            return []
        result=super().call(name,args)
        if name=='psp_apply_processing' and args.get('p_finish',True):
            self.tables['psp_processing_jobs'][args['p_job']].update(state='completed',lease_owner=None)
        return result

def fixture(count=8):
    from foundation_worker import job as make_job
    store=BoundedMemory();roots=[]
    case=dict(id='case',period=10,print_no='114',processing_scope='active',metadata_hash='case-input',source_metadata={})
    store.tables['psp_cases']={'case':case}
    for i in range(count):
        identity='doc'+str(i);url='https://www.psp.cz/sqw/text/orig2.sqw?idd='+str(i)
        doc=dict(id=identity,case_id='case',full_reference='114/'+str(i),title='Text',document_kind='print_document',metadata_hash='input'+str(i),source_metadata={'source_url':url})
        store.tables.setdefault('psp_documents',{})[identity]=doc
        j=make_job('scope','document',identity,'extract_document',doc['metadata_hash'],NOW)
        store.tables.setdefault('psp_processing_jobs',{})[j['id']]=j
        roots.append(dict(job_id=j['id'],job_type=j['job_type'],case_id='case',document_id=identity,input_version=j['input_version'],payload={},entity_metadata_hash=doc['metadata_hash'],source_binding=h.source_binding(doc)))
    m=dict(selection_mode='bounded_snapshot_v2',conditional_source_validation_jobs=roots,allowed_descendants=dict(confirmed_parent_commit_only=True,job_types=['extract_document','interpret_document','revalidate_document'],same_case_only=True),budget={'max_billed_actions_minutes':1000})
    policy=dict(manifest_sha256=h.digest(m),operation_id='test-history')
    word=Document();word.add_paragraph('Navrhovaná úprava stanoví ověření věku při předání zásilky. '*15)
    blob=BytesIO();word.save(blob)
    fetch=lambda url:SimpleNamespace(content=blob.getvalue(),headers={'Content-Type':'application/vnd.openxmlformats-officedocument.wordprocessingml.document'})
    return store,m,policy,fetch

def test_real_extraction_interpretation_chain_across_bounded_cycles(monkeypatch):
    store,m,p,fetch=fixture();approved={r['job_id']:r for r in m['conditional_source_validation_jobs']};retained=set();total=set()
    for cycle in range(8):
        hist=h.History(m,p,approved,[],40+cycle*8,None,'backup');hist.retained=set(retained)
        worker=Worker(store,fetch,seconds=180,max_jobs=5,follow_events=True,now=lambda:NOW)
        hist.wrap(worker);result=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
        assert not result['technical_errors']
        total|=hist.completed;retained|=hist.completed|hist.retained;approved=deepcopy(hist.approved)
        if set(approved)<=retained:break
        assert hist.completed # no pretend progress/loop over unproductive cycles
    assert len(total)==16 and len(approved)==16 #8real text extractions+8real interpretations
    assert len(store.tables['psp_document_versions'])==8
    assert len(store.claims)==len(set(store.claims))==16
    assert all(v['metadata'].get('interpreter_version') for v in store.tables['psp_document_versions'].values())
    assert not any(q.startswith('psp_processing_jobs?') and '&or=' in q and '&id=in.' not in q for q in store.queries)

def test_drift_is_held_and_independent_content_still_completes():
    store,m,p,fetch=fixture(3);bad=m['conditional_source_validation_jobs'][0];store.tables['psp_documents'][bad['document_id']]['metadata_hash']='changed'
    hist=h.History(m,p,{r['job_id']:r for r in m['conditional_source_validation_jobs']},[],40,None,'b')
    worker=Worker(store,fetch,seconds=180,max_jobs=20,follow_events=True,now=lambda:NOW);hist.wrap(worker)
    r=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert bad['job_id'] in hist.input_holds and bad['job_id'] not in store.claims
    assert len(hist.completed)==4 and not r['technical_errors']
    assert store.tables['psp_processing_jobs'][bad['job_id']]['state']=='pending'


def test_legacy_binding_and_one_source_timeout_do_not_block_independent_history(monkeypatch):
    import requests
    from foundation_content import version
    store,m,p,fetch=fixture(3)
    roots=m['conditional_source_validation_jobs'];legacy=roots[0]
    data=fetch('legacy').content
    old=version(legacy['document_id'],data,'application/vnd.openxmlformats-officedocument.wordprocessingml.document',NOW)
    old.update(extraction_state='read',extracted_text='Previously verified text. '*10,
        metadata={'source_url':store.tables['psp_documents'][legacy['document_id']]['source_metadata']['source_url'],'audit':{'kept':True}})
    store.tables['psp_document_versions']={old['id']:deepcopy(old)}
    blocked=roots[1];bad_url=store.tables['psp_documents'][blocked['document_id']]['source_metadata']['source_url'];calls=[]
    def source(url):
        calls.append(url)
        if url==bad_url:raise requests.Timeout('individual source unavailable')
        return fetch(url)
    hist=h.History(m,p,{r['job_id']:r for r in roots},[],40,None,'backup')
    worker=Worker(store,source,seconds=180,max_jobs=10,follow_events=True,now=lambda:NOW);hist.wrap(worker)
    result=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert not result['technical_errors']
    assert calls.count(bad_url)==1
    assert legacy['job_id'] in hist.completed and len(hist.completed)==3 # retained bytes, independent extract + interpret
    assert store.tables['psp_document_versions'][old['id']]['metadata']['audit']=={'kept':True}
    assert store.tables['psp_document_versions'][old['id']]['extracted_text']==old['extracted_text']
    monkeypatch.setenv('GITHUB_RUN_ID','4')
    record=hist.receipt({'status':'partial','diagnostics':{'runtime':{'processing':result}},'processing_writes':[{'confirmed':True}]},True,store)
    assert blocked['job_id'] in record['deferred'] and record['state']=='PARTIAL'
    assert len(store.claims)==len(set(store.claims))==4

def test_empty_native_window_advances_without_rechecking_done_work():
    store,m,p,fetch=fixture(40)
    for r in m['conditional_source_validation_jobs'][:35]:store.tables['psp_processing_jobs'][r['job_id']]['state']='completed'
    hist=h.History(m,p,{r['job_id']:r for r in m['conditional_source_validation_jobs']},[],40,None,'b')
    worker=Worker(store,fetch,seconds=180,max_jobs=20,follow_events=True,now=lambda:NOW);hist.wrap(worker)
    worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert len(hist.completed)==10 and len(store.claims)==10

def test_selection_budget_is_cleared_and_reserve_is_not_spent(monkeypatch):
    store,m,p,fetch=fixture(1);hist=h.History(m,p,{r['job_id']:r for r in m['conditional_source_validation_jobs']},[],40,None,'b')
    def slow(*args):
        assert store.selection_deadline<=time.monotonic()+15
        raise TimeoutError('Historical selection read deadline exhausted')
    store.eligible_for_ids=slow
    worker=Worker(store,fetch,seconds=180,max_jobs=5,follow_events=True,now=lambda:NOW)
    with pytest.raises(TimeoutError):worker.run(selector=hist.bounded_selector(store,lambda:NOW))
    assert store.selection_deadline is None and store.claims==[]


def test_less_than_one_second_never_starts_database_read_or_returns_partial_page(monkeypatch):
    import runtime
    from unittest.mock import Mock
    get=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:[{'id':'confirmed-page'}]))
    monkeypatch.setattr(runtime.requests,'get',get)
    monkeypatch.setattr(runtime.time,'monotonic',lambda:14.787)
    with pytest.raises(runtime.SelectionReadBudgetExhausted):runtime.get_all('https://db.invalid','key','psp_processing_jobs',deadline=15)
    get.assert_not_called()
    ticks=iter([10,14.787]);monkeypatch.setattr(runtime.time,'monotonic',lambda:next(ticks))
    with pytest.raises(runtime.SelectionReadBudgetExhausted):runtime.get_all('https://db.invalid','key','psp_processing_jobs',deadline=15)
    assert get.call_count==1 # a verified page never becomes an incomplete successful read


@pytest.mark.parametrize('deadline,after,expected',[(15,15.01,'budget'),(15,12,'network'),(None,50,'network')])
def test_only_timeout_at_the_local_read_deadline_is_a_budget_yield(monkeypatch,deadline,after,expected):
    import runtime,requests
    clock=[10.0];monkeypatch.setattr(runtime.time,'monotonic',lambda:clock[0])
    def fail(*a,**k):clock[0]=after;raise requests.ReadTimeout('read timed out')
    monkeypatch.setattr(runtime.requests,'get',fail)
    with pytest.raises(runtime.SelectionReadBudgetExhausted if expected=='budget' else requests.ReadTimeout):
        runtime.get_all('https://db.invalid','key','psp_processing_jobs',deadline=deadline)


def test_budget_yield_does_not_swallow_http_or_rpc_errors(monkeypatch):
    import runtime,requests
    monkeypatch.setattr(runtime.time,'monotonic',lambda:10)
    def fail(*a,**k):raise requests.HTTPError('HTTP500')
    monkeypatch.setattr(runtime.requests,'get',fail)
    with pytest.raises(requests.HTTPError):runtime.get_all('https://db.invalid','key','psp_processing_jobs',deadline=15)
    store,m,p,_=fixture(1);root=m['conditional_source_validation_jobs'][0]
    root['enqueue_job']=deepcopy(store.tables['psp_processing_jobs'].pop(root['job_id']))
    hist=h.History(m,p,{root['job_id']:root},[],110,None,'backup')
    original=store.rpc
    def uncertain(name,args):
        if name=='psp_apply_discovery':raise requests.ReadTimeout('unknown write acknowledgement')
        return original(name,args)
    store.rpc=uncertain
    with pytest.raises(requests.ReadTimeout):hist.seed_missing(store)
    assert hist.seeded==[] and not hist.enqueued and store.claims==[]
    monkeypatch.setenv('GITHUB_RUN_ID','4')
    record=hist.receipt({'status':'failed','processing_writes':[]},True,store)
    assert record['state']=='STOP' and record['rpc_confirmed'] is False


def test_read_budget_resume_contract_preserves_exact_six_run_audit_and_all_work():
    from pathlib import Path
    m=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    a=json.loads(Path(h.READ_BUDGET_ADDENDUM).read_text(encoding='utf8'))
    p=dict(operation_id=m['operation_id'],manifest_path=h.RESUME_MANIFEST,manifest_sha256=h.digest(m),
        execution_addendum_path=h.READ_BUDGET_ADDENDUM,execution_addendum_sha256=h.digest(a),resume_from=a['resume_from'])
    out=h.execution_contract(m,p)
    assert out['conditional_source_validation_jobs']==m['conditional_source_validation_jobs']
    assert out['budget']['preparation_ci_minutes_reserved_conservatively']==112
    assert out['budget']['max_cycles']==107 and len(a['resume_from']['prior_history'])==6
    for key,value in [('run_id','other'),('confirmed_failure_receipts',{}),('approved_jobs_sha256','changed')]:
        bad=deepcopy(p);bad['resume_from'][key]=value
        with pytest.raises(ValueError):h.execution_contract(m,bad)


def test_worker_read_budget_yield_claims_nothing_and_does_not_complete_campaign(monkeypatch):
    from runtime import SelectionReadBudgetExhausted
    store,m,p,fetch=fixture(1);hist=h.History(m,p,{r['job_id']:r for r in m['conditional_source_validation_jobs']},[],110,None,'backup')
    def exhausted(*a):raise SelectionReadBudgetExhausted('reserve exhausted')
    store.eligible_for_ids=exhausted
    worker=Worker(store,fetch,seconds=180,max_jobs=5,follow_events=True,now=lambda:NOW);hist.wrap(worker)
    result=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert result['selection_budget_exhausted'] and not result['technical_errors']
    assert store.selection_deadline is None and store.claims==[] and not hist.completed
    monkeypatch.setenv('GITHUB_RUN_ID','4')
    record=hist.receipt({'status':'partial','processing_writes':[]},True,store)
    assert record['state']=='WAITING' and not h.receipt_progress(record,m)


def test_seed_budget_stops_incomplete_candidate_but_existing_jobs_and_next_cycle_progress(monkeypatch):
    from runtime import SelectionReadBudgetExhausted
    store,m,p,fetch=fixture(3);roots=m['conditional_source_validation_jobs']
    for root in roots[:2]:root['enqueue_job']=deepcopy(store.tables['psp_processing_jobs'].pop(root['job_id']))
    hist=h.History(m,p,{r['job_id']:r for r in roots},[],110,None,'backup')
    rows=store.rows;budget=[True]
    def bounded_rows(table,field,value):
        if budget[0] and table=='psp_processing_jobs' and value==roots[1]['document_id']:
            raise SelectionReadBudgetExhausted('reserve exhausted')
        return rows(table,field,value)
    store.rows=bounded_rows
    assert hist.seed_missing(store) is False
    assert hist.seeded==[roots[0]['job_id']] and roots[1]['job_id'] not in store.tables['psp_processing_jobs']
    assert roots[1]['job_id'] not in hist.deferred and roots[1]['job_id'] not in hist.completed
    worker=Worker(store,fetch,seconds=180,max_jobs=8,follow_events=True,now=lambda:NOW);hist.wrap(worker)
    result=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert not result['technical_errors'] and len(hist.completed)==4
    monkeypatch.setenv('GITHUB_RUN_ID','4')
    record=hist.receipt({'status':'partial','processing_writes':[{'confirmed':True}]},True,store)
    assert record['state']=='READY' and h.receipt_progress(record,m)
    next_history=h.History(m,p,deepcopy(hist.approved),hist.deferred,114,'4','backup')
    next_history.retained=set(hist.completed)|hist.retained;next_history.enqueued=set(hist.enqueued)
    budget[0]=False;assert next_history.seed_missing(store) is True
    next_worker=Worker(store,fetch,seconds=180,max_jobs=8,follow_events=True,now=lambda:NOW);next_history.wrap(next_worker)
    next_worker.run(selector=next_history.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert len(next_history.completed)==2 and len(store.claims)==len(set(store.claims))==6

@pytest.mark.parametrize('budget_exhausted',[False,True])
def test_historical_queue_mode_does_not_run_registry_or_watchdog(monkeypatch,budget_exhausted):
    import run_foundation as runner
    from unittest.mock import Mock
    monkeypatch.setattr(runner,'synchronize',lambda *a:pytest.fail('No recurring registry in historical cycle'))
    monkeypatch.setattr(runner,'schedule',lambda *a,**k:pytest.fail('No watchdog or interpreter upgrades'))
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[]})
    history=Mock();history.manifest={'selection_mode':'bounded_snapshot_v2'};history.input_holds={};history.work_deadline=None
    history.seed_missing.return_value=not budget_exhausted
    worker=Mock();worker.return_value.run.return_value={'technical_errors':[]}
    result=runner.execute(Mock(),SimpleNamespace(),Mock(),history=history,worker_factory=worker,page_ocr=Mock())
    assert result['status']==('partial' if budget_exhausted else 'completed')
    assert result['diagnostics']['runtime']['seed_read_budget_exhausted'] is budget_exhausted
    history.seed_missing.assert_called_once();assert worker.return_value.ocr_forbidden is True
    assert worker.return_value.page_ocr is None

def test_real_official_discovery_creates_canonical_pn_and_allowed_content_chain():
    from pathlib import Path
    from processing_queue import make_job
    store,m,p,word=fixture(0)
    case=store.tables['psp_cases']['case'];case.update(id='psp:10:print:145',print_no='145',source_metadata={'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=145'})
    store.tables['psp_cases']={case['id']:case}
    task=make_job('scope','case',case['id'],'discover_case',case['metadata_hash'],NOW)
    store.tables['psp_processing_jobs']={task['id']:task}
    root=dict(job_id=task['id'],job_type='discover_case',case_id=case['id'],document_id=None,input_version=task['input_version'],payload={},entity_metadata_hash=case['metadata_hash'],source_binding=h.source_binding(case))
    m['conditional_source_validation_jobs']=[root]
    html=Path('tests/fixtures/foundation/pilot-history145.html').read_text(encoding='utf8')
    fetch=lambda url:SimpleNamespace(content=html.encode(),text=html) if '/historie.sqw' in url else word(url)
    hist=h.History(m,p,{root['job_id']:root},[],40,None,'b')
    worker=Worker(store,fetch,seconds=180,max_jobs=8,follow_events=True,now=lambda:NOW);hist.wrap(worker)
    result=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert not result['technical_errors']
    assert len(store.tables['psp_amendments'])==18
    assert len(hist.completed)>=3 and len(store.tables['psp_document_versions'])>=1
    assert all(j['job_type'] in {'discover_case','extract_document','interpret_document'} for j in store.tables['psp_processing_jobs'].values())

def test_bounded_revalidation_child_is_not_dropped_by_content_only_filter():
    store,m,p,fetch=fixture(1);root=m['conditional_source_validation_jobs'][0]
    hist=h.History(m,p,{root['job_id']:root},[],40,None,'b')
    worker=Worker(store,fetch,seconds=180,max_jobs=1,follow_events=True,now=lambda:NOW)
    worker.history_revalidation_allowed=True;worker.history_content_only=True
    task=dict(store.tables['psp_processing_jobs'][root['job_id']],lease_owner='owner')
    child=dict(task,id=stable_key('psp:job','document','doc0','revalidate_document','input0'),job_type='revalidate_document')
    worker.commit(task,{'psp_processing_jobs':[child]})
    assert child['id'] in store.tables['psp_processing_jobs']

def test_resume_keeps_predecessor_audit_and_all_prior_cost(monkeypatch):
    from test_foundation_history import run_record,job_record
    old={'state':'WAITING','manifest_sha256':'old-manifest','rpc_confirmed':True,'lease_released':True}
    proof=dict(run_id='2',root_run_id='1',receipt_sha256=h.digest(old),manifest_sha256='old-manifest',execution_commit='commit',operation_started_at='2026-10-23T15:56:30Z')
    p=dict(resume_from=proof,operation_id='active-historical-completion-20261023',execution_commit='new-commit',execution_addendum_path='approved.json')
    m=dict(selection_mode='bounded_snapshot_v2',budget=dict(max_cycles=118,max_billed_actions_minutes=1000,preparation_ci_minutes_reserved_conservatively=40))
    previous=[dict(run_record(str(i)),display_title=h.history_title(p,'root' if i==1 else '1') if i<3 else 'PSP foundation') for i in (1,2,3)]
    monkeypatch.setattr(h,'Path',lambda *a:SimpleNamespace(read_text=lambda **k:json.dumps({'resume_from':proof})))
    monkeypatch.setattr(h,'load_receipt',lambda *a:deepcopy(old))
    monkeypatch.setattr(h,'pages',lambda path,key:previous if 'workflows/' in path else [job_record()])
    out=h.resume_budget(m,p,'2026-10-24T04:00:00Z')
    assert out['budget']['carried_processing_minutes']==18 # all3prior6minruns, including ordinary monitoring
    assert out['budget']['preparation_ci_minutes_reserved_conservatively']==58
    assert out['budget']['max_cycles']==117 and m['budget']['max_cycles']==118
    old['rpc_confirmed']=False
    with pytest.raises(ValueError,match='predecessor'):h.resume_budget(m,p,'2026-10-24T04:00:00Z')

def test_resume_first_successor_binds_old_parent_not_a_new_root():
    from test_foundation_history import run_record
    p=dict(operation_id='same-operation',execution_commit='new',resume_from={'run_id':'2'})
    r=dict(run_record('4'),head_sha='new',display_title=h.history_title(p,'2'))
    assert h.immediate_runs(p,[r],r,'2')==[r]
    with pytest.raises(ValueError):h.immediate_runs(p,[dict(r,display_title=h.history_title(p,'root'))],r,'root')
    with pytest.raises(ValueError):h.immediate_runs(p,[r,dict(r,id=5)],r,'2')


def test_signed_repair_contract_keeps_scope_and_only_the_exact_stopped_epoch():
    from pathlib import Path
    m=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    a=json.loads(Path(h.REPAIR_ADDENDUM).read_text(encoding='utf8'))
    p=dict(operation_id=m['operation_id'],manifest_path=h.RESUME_MANIFEST,manifest_sha256=h.digest(m),
        execution_addendum_path=h.REPAIR_ADDENDUM,execution_addendum_sha256=h.digest(a),resume_from=a['resume_from'])
    out=h.execution_contract(m,p)
    assert out['conditional_source_validation_jobs']==m['conditional_source_validation_jobs']
    assert out['budget']['preparation_ci_minutes_reserved_conservatively']==78
    assert out['budget']['max_cycles']==112
    for key,value in [('run_id','other'),('receipt_sha256','wrong'),('prior_history',[])]:
        bad=deepcopy(p);bad['resume_from'][key]=value
        with pytest.raises(ValueError):h.execution_contract(m,bad)


def test_repair_budget_charges_failed_cycle_without_making_failure_generally_acceptable(monkeypatch):
    from test_foundation_history import run_record,job_record
    store,m,_,_=fixture(1);roots={r['job_id']:r for r in m['conditional_source_validation_jobs']}
    receipt=dict(state='STOP',operation_id='active-historical-completion-20261023',manifest_sha256='same',
        rpc_confirmed=True,lease_released=True,approved_jobs=roots,retained_valid=[],completed_this_cycle=[],deferred=[])
    previous=[dict(run_record(str(i)),head_sha='old',display_title='PSP foundation history [active-historical-completion-20261023] after '+str(i-1),conclusion='failure' if i==2 else 'success') for i in (1,2)]
    proof=dict(run_id='2',root_run_id='1',receipt_sha256=h.digest(receipt),manifest_sha256='same',execution_commit='old',operation_started_at='2026-10-23T15:56:30Z',approved_jobs_sha256=h.digest(roots),
        prior_history=[dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in previous])
    p=dict(resume_from=proof,manifest_sha256='same',operation_id=receipt['operation_id'],execution_commit='new',execution_addendum_path=h.REPAIR_ADDENDUM)
    m['budget'].update(max_cycles=112,max_billed_actions_minutes=1000,preparation_ci_minutes_reserved_conservatively=78)
    monkeypatch.setattr(h,'Path',lambda *a:SimpleNamespace(read_text=lambda **k:json.dumps({'resume_from':proof})))
    monkeypatch.setattr(h,'load_receipt',lambda *a:deepcopy(receipt))
    monkeypatch.setattr(h,'pages',lambda path,key:previous if 'workflows/' in path else [dict(job_record(),conclusion='failure' if '/2/' in path else 'success')])
    out=h.resume_budget(m,p,'2026-10-24T04:00:00Z')
    assert out['budget']['carried_processing_minutes']==12
    assert out['budget']['preparation_ci_minutes_reserved_conservatively']==90
    assert out['_repair_witness']==receipt
    with pytest.raises(ValueError):h.cost(previous[-1],[dict(job_record(),conclusion='failure')])
    for key in ('rpc_confirmed','lease_released'):
        receipt[key]=False
        with pytest.raises(ValueError):h.resume_budget(m,p,'2026-10-24T04:00:00Z')
        receipt[key]=True


def test_first_repair_cycle_inherits_confirmed_completions_without_claiming_them(monkeypatch,tmp_path):
    from test_foundation_history import run_record
    store,m,_,fetch=fixture(2);roots={r['job_id']:r for r in m['conditional_source_validation_jobs']};first=next(iter(roots))
    store.tables['psp_processing_jobs'][first]['state']='completed'
    witness=dict(approved_jobs=roots,deferred=[],retained_valid=[first],completed_this_cycle=[],enqueued_valid=[],seeded_this_cycle=[],input_holds={})
    m['budget'].update(max_cycles=112,max_billed_actions_minutes=1000,preparation_ci_minutes_reserved_conservatively=104)
    p=dict(operation_id='active-historical-completion-20261023',execution_commit='new',execution_addendum_path=h.REPAIR_ADDENDUM,
        execution_addendum_sha256='approved',manifest_path=h.RESUME_MANIFEST,manifest_sha256=h.digest(m),not_before=NOW,resume_from={'run_id':'2','prior_history':[]})
    current=dict(run_record('5'),head_sha='new',display_title=h.history_title(p,'2'))
    monkeypatch.setenv('GITHUB_RUN_ID','5');monkeypatch.setenv('GITHUB_SHA','new');monkeypatch.setenv('HISTORY_PARENT','2')
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path))
    monkeypatch.setattr(h,'load_manifest',lambda _:deepcopy(m));monkeypatch.setattr(h,'validate',lambda *a:None)
    monkeypatch.setattr(h,'execution_contract',lambda m,p:m)
    monkeypatch.setattr(h,'resume_budget',lambda m,p,t,**kwargs:{**m,'_repair_witness':deepcopy(witness),'_verified_resume_runs':[dict(run_record('0'),head_sha='old')]})
    monkeypatch.setattr(h,'gh',lambda path:current if path=='actions/runs/5' else {'workflow_runs':[current]} if 'test.yml' in path else {})
    monkeypatch.setattr(h,'pages',lambda *a:[current]);monkeypatch.setattr(h,'monitoring_runs',lambda:[])
    monkeypatch.setattr(h,'check_monitoring',lambda *a,**k:None);monkeypatch.setattr(h,'verified_backup',lambda now:'backup')
    monkeypatch.setattr(h,'resume_activation_backup',lambda *a:None)
    hist=h.prepare(json.dumps(p));assert first in hist.retained
    context=json.loads((tmp_path/'foundation-history-preflight.json').read_text(encoding='utf8'))
    assert hist.continuation_context_sha256==h.digest(context)
    assert context['manifest']==hist.manifest and context['run_id']=='5'
    monkeypatch.setattr(h,'_deadline',None)
    worker=Worker(store,fetch,seconds=180,max_jobs=5,follow_events=True,now=lambda:NOW);hist.wrap(worker)
    result=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert not result['technical_errors'] and first not in store.claims and len(hist.completed)==2
    record=hist.receipt({'status':'partial','processing_writes':[]},True,store)
    assert record['continuation_preflight_proof']==context
    assert record['continuation_preflight_sha256']==h.digest(context)

def test_terminal_source_exceptions_are_finite_progress_not_fabricated_content(monkeypatch):
    from test_foundation_history import configuration,store_for_history
    m,p,root=configuration();m['selection_mode']='bounded_snapshot_v2'
    m['allowed_descendants']['job_types'].append('revalidate_document')
    hist=h.History(m,p,{'first':root},[],40,None,'backup');store=store_for_history()
    store.jobs['first']['state']='blocked'
    monkeypatch.setenv('GITHUB_RUN_ID','4')
    r=hist.receipt({'status':'partial','processing_writes':[]},True,store)
    assert r['state']=='PARTIAL' and r['completed_this_cycle']==[] and r['resolved_this_cycle']==['first']
    assert store.jobs['first']['state']=='blocked' # no retry reset

def test_regular_global_selection_is_unchanged_and_scoped_limit_fails_closed():
    store=BoundedMemory()
    with pytest.raises(ValueError,match='32'):store.eligible_for_ids({'extract_document'},NOW,[str(i) for i in range(33)])
    assert store.queries==[]

def test_exact_resume_supplement_cannot_be_used_as_an_unfunded_new_campaign():
    from pathlib import Path
    m=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    a=json.loads(Path(h.RESUME_ADDENDUM).read_text(encoding='utf8'))
    policy=dict(operation_id='active-historical-completion-20261023',manifest_path=h.RESUME_MANIFEST,
                manifest_sha256=h.digest(m),execution_addendum_path=h.RESUME_ADDENDUM,
                execution_addendum_sha256=h.digest(a),resume_from=a['resume_from'])
    assert h.execution_contract(m,policy)['budget']['max_cycles']==117
    for changes in ({'resume_from':None},{'operation_id':'different-campaign'}):
        with pytest.raises(ValueError,match='reset'):h.execution_contract(m,dict(policy,**changes))

def test_explicit_missing_jobs_are_seeded_in_small_batches_and_finish_across_cycles():
    store,m,p,fetch=fixture(20)
    for root in m['conditional_source_validation_jobs']:root['enqueue_job']=deepcopy(store.tables['psp_processing_jobs'][root['job_id']])
    store.tables['psp_processing_jobs']={};approved={r['job_id']:r for r in m['conditional_source_validation_jobs']};done=set();enqueued=set()
    for cycle in range(12):
        hist=h.History(m,p,approved,[],40+cycle*8,None,'b');hist.retained=set(done);hist.enqueued=set(enqueued)
        hist.seed_missing(store);assert len(hist.seeded)<=8
        worker=Worker(store,fetch,seconds=180,max_jobs=8,follow_events=True,now=lambda:NOW);hist.wrap(worker)
        result=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
        assert not result['technical_errors'] and hist.completed
        done|=hist.completed;enqueued|=hist.enqueued;approved=deepcopy(hist.approved)
        if set(approved)<=done:break
    assert len(done)==40 and len(store.tables['psp_document_versions'])==20
    assert len(store.claims)==len(set(store.claims))==40

def test_seed_never_rebinds_a_changed_source_or_mutates_original_job():
    store,m,p,fetch=fixture(1);root=m['conditional_source_validation_jobs'][0]
    root['enqueue_job']=deepcopy(store.tables['psp_processing_jobs'].pop(root['job_id']))
    store.tables['psp_documents'][root['document_id']]['source_metadata']['source_url']='https://www.psp.cz/changed'
    hist=h.History(m,p,{root['job_id']:root},[],40,None,'b');hist.seed_missing(store)
    assert root['job_id'] in hist.input_holds and not store.tables['psp_processing_jobs'] and not hist.seeded

def test_native_stale_case_filter_is_reported_as_input_hold_not_silent_no_work():
    from processing_queue import make_job
    store,m,p,fetch=fixture(0);case=store.tables['psp_cases']['case']
    task=make_job('scope','case','case','discover_case','old',NOW)
    store.tables['psp_processing_jobs']={task['id']:task}
    root=dict(job_id=task['id'],job_type='discover_case',case_id='case',document_id=None,input_version='old',payload={},entity_metadata_hash='old',source_binding=h.source_binding(case))
    m['conditional_source_validation_jobs']=[root];hist=h.History(m,p,{root['job_id']:root},[],40,None,'b')
    worker=Worker(store,fetch,seconds=180,max_jobs=5,follow_events=True,now=lambda:NOW)
    result=worker.run(selector=hist.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert result['processed']==0 and not store.claims and root['job_id'] in hist.input_holds
    assert hist.input_holds[root['job_id']]['source_binding_changed'] is False
    assert hist.input_holds[root['job_id']]['content_change']=='NOT_ESTABLISHED_BY_METADATA'

def test_resumed_first_cycle_requires_exact_fresh_backup_not_the_old_day_receipt():
    policy={'not_before':'2026-10-24T00:00:00Z','activation_backup_run_id':'new'}
    record={'id':'new','head_branch':'main','conclusion':'success','created_at':'2026-10-24T05:00:00Z'}
    h.resume_activation_backup(policy,record)
    for changes in ({'id':'old'},{'created_at':'2026-10-23T08:27:46Z'},{'conclusion':'failure'}):
        with pytest.raises(ValueError,match='backup'):h.resume_activation_backup(policy,dict(record,**changes))

def test_recent_pn_child_is_promoted_even_when_parent_case_was_historical():
    store,m,p,fetch=fixture(1);root=m['conditional_source_validation_jobs'][0]
    # Exercise the confirmed-payload admission boundary independently of source
    # formatting: a newly discovered PN carries its actual submitted date.
    root['job_type']='discover_case';root['document_id']=None;root['input_version']='case-input';root['entity_metadata_hash']='case-input';root['source_binding']=h.source_binding(store.tables['psp_cases']['case'])
    from foundation_worker import job
    task=job('scope','case','case','discover_case','case-input',NOW)
    task.update(state='running',lease_owner='owner');root['job_id']=task['id'];store.tables['psp_processing_jobs']={task['id']:task}
    hist=h.History(m,p,{root['job_id']:root},[],48,None,'b');worker=Worker(store,fetch,now=lambda:NOW);hist.wrap(worker);hist.active=task
    child=job('scope','document','doc0','extract_document','input0',NOW)
    payload={'psp_processing_jobs':[child],'psp_amendments':[{'id':'new-pn','case_id':'case','document_id':'doc0','submitted_at':NOW}]}
    store.rpc('psp_apply_processing',{'p_job':task['id'],'p_owner':'owner','p_payload':payload,'p_finish':True})
    assert hist.approved[child['id']]['lane']=='current_monitoring'

@pytest.mark.parametrize('setup_seconds',[45,85,105])
def test_job_wall_clock_reserves_real_slow_atomic_write_and_successor(monkeypatch,setup_seconds):
    from datetime import timedelta
    from test_foundation_history import run_record,job_record
    store,m,p,fetch=fixture(2);clock=[float(setup_seconds)]
    monkeypatch.setattr(time,'monotonic',lambda:clock[0])
    h0=h.History(m,p,{r['job_id']:r for r in m['conditional_source_validation_jobs']},[],197,None,'backup')
    job=dict(job_record(),started_at=NOW)
    h.bind_cycle_budget(h0,[job],now=h.instant(NOW)+timedelta(seconds=setup_seconds),clock=lambda:clock[0])
    call=store.rpc
    def slow_write(name,args):
        if name=='psp_apply_processing':clock[0]+=72.26 # actual documented confirmed RPC
        return call(name,args)
    store.rpc=slow_write
    store.history_work_deadline=h0.work_deadline;store.history_read_deadline=h0.work_deadline-90;store.history_admission_reserve=90
    worker=Worker(store,fetch,seconds=h0.work_deadline-clock[0],max_jobs=100,clock=lambda:clock[0],follow_events=True,now=lambda:NOW);h0.wrap(worker)
    r=worker.run(selector=h0.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert len(h0.completed)==1 and r['cycle_budget_exhausted'] and not r['technical_errors']
    assert clock[0]<=200 and len(store.claims)==1
    # Cleanup, exact state receipt, uploads and the full55second continuation
    # budget all fit before unchanged300second guard and360second timeout.
    clock[0]+=30
    monkeypatch.setenv('GITHUB_RUN_ID','4');record=h0.receipt({'status':'partial','processing_writes':[{'confirmed':True}]},True,store)
    assert record['state']=='READY' and record['rpc_confirmed'] and record['lease_released']
    assert any('select=id,state' in q for q in store.queries)
    clock[0]+=55
    assert clock[0]<300
    m['budget'].update(max_cycles=100,preparation_ci_minutes_reserved_conservatively=197)
    current=run_record('4');p['execution_commit']='commit'
    assert h.successor_budget(m,p,current,[],record,{'4':[job]},h.instant(NOW)+timedelta(seconds=clock[0]))==197
    # Existing real content chain continues next cycle without repeating extract.
    old=set(h0.completed);clock[0]=45
    h1=h.History(m,p,deepcopy(h0.approved),[],202,'4','backup');h1.retained=set(h0.retained)|old
    store.history_work_deadline=200;store.history_read_deadline=110
    worker=Worker(store,fetch,seconds=155,max_jobs=100,clock=lambda:clock[0],follow_events=True,now=lambda:NOW);h1.wrap(worker)
    worker.run(selector=h1.bounded_selector(store,lambda:NOW),stop_on_technical=True)
    assert h1.completed and not old&h1.completed and len(store.claims)==len(set(store.claims))


def test_cycle_deadline_never_claims_if_setup_already_spent_work_reserve(monkeypatch):
    import run_foundation as runner
    from unittest.mock import Mock
    store,m,p,fetch=fixture(1);hist=h.History(m,p,{r['job_id']:r for r in m['conditional_source_validation_jobs']},[],197,None,'backup')
    hist.work_deadline=200
    monkeypatch.setattr(time,'monotonic',lambda:150)
    result=runner.execute(Mock(),store,fetch,history=hist,clock=lambda:150)
    assert result['status']=='partial' and not store.claims and not hist.completed
    assert result['diagnostics']['runtime']['processing']['cycle_budget_exhausted']


def test_prewrite_budget_deferral_is_not_an_uncertain_rpc(monkeypatch):
    store,m,p,fetch=fixture(1);store.history_work_deadline=200
    monkeypatch.setattr(time,'monotonic',lambda:111)
    with pytest.raises(TimeoutError,match='Processing budget exhausted') as e:
        store.commit({'id':'unstarted'}, {})
    assert not getattr(e.value,'foundation_rpc_unconfirmed',False) and not store.write_metrics


def test_complete_state_projection_checks_every_identity_and_missing_state_stops(monkeypatch):
    store,m,p,fetch=fixture(233);ids=[r['job_id'] for r in m['conditional_source_validation_jobs']]
    rows=store.job_states(ids)
    assert {r['id'] for r in rows}==set(ids)
    assert len(store.queries)==3 and all('select=id,state&id=in.' in q for q in store.queries)
    hist=h.History(m,p,{r['job_id']:r for r in m['conditional_source_validation_jobs']},[],197,None,'backup')
    del store.tables['psp_processing_jobs'][ids[-1]]
    monkeypatch.setenv('GITHUB_RUN_ID','4')
    assert hist.receipt({'status':'partial','processing_writes':[]},True,store)['state']=='STOP'


def test_cycle_repair_pins_ten_prior_runs_and_processing_plus_continuation_receipts():
    from pathlib import Path
    m=json.loads(Path(h.RESUME_MANIFEST).read_text());a=json.loads(Path(h.CYCLE_TIME_ADDENDUM).read_text())
    p=dict(operation_id=m['operation_id'],manifest_path=h.RESUME_MANIFEST,manifest_sha256=h.digest(m),execution_addendum_path=h.CYCLE_TIME_ADDENDUM,execution_addendum_sha256=h.digest(a),resume_from=a['resume_from'])
    out=h.execution_contract(m,p)
    assert len(a['resume_from']['prior_history'])==10 and a['resume_from']['run_id']=='40101821381'
    assert out['budget']['max_cycles']==100 and out['budget']['preparation_ci_minutes_reserved_conservatively']==146
    assert out['conditional_source_validation_jobs']==m['conditional_source_validation_jobs']
    for key,value in [('confirmed_continuation_failure_receipts',{}),('approved_jobs_sha256','changed')]:
        bad=deepcopy(p);bad['resume_from'][key]=value
        with pytest.raises(ValueError):h.execution_contract(m,bad)


def test_read_expiry_during_historical_prewrite_validation_is_known_not_sent(monkeypatch):
    from runtime import SelectionReadBudgetExhausted
    from unittest.mock import Mock
    store,m,p,fetch=fixture(1);hist=h.History(m,p,{r['job_id']:r for r in m['conditional_source_validation_jobs']},[],197,None,'backup')
    transport=Mock(side_effect=AssertionError('Must not send processing RPC'))
    store.rpc=transport;hist.wrap(Worker(store,fetch))
    root=m['conditional_source_validation_jobs'][0];hist.active=store.tables['psp_processing_jobs'][root['job_id']]
    store.one=Mock(side_effect=SelectionReadBudgetExhausted('read-only prewrite expiry'))
    payload={'psp_processing_jobs':[dict(id='child',document_id=root['document_id'],job_type='extract_document',input_version='input0')]}
    with pytest.raises(SelectionReadBudgetExhausted) as error:store.commit(hist.active,payload)
    assert error.value.foundation_write_not_started and not getattr(error.value,'foundation_rpc_unconfirmed',False)
    transport.assert_not_called();assert not store.write_metrics
    # Same exception after entering the actual transport is still ambiguous.
    store,m,p,fetch=fixture(1);store.rpc=Mock(side_effect=SelectionReadBudgetExhausted('transport uncertainty'))
    with pytest.raises(SelectionReadBudgetExhausted) as error:store.commit({'id':'job','lease_owner':'owner'}, {})
    assert error.value.foundation_rpc_unconfirmed and store.write_metrics[0]['confirmed'] is False
