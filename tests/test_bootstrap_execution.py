from copy import deepcopy
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
import pytest
from bootstrap_io import MeasuredAPI,CachedStore
from bootstrap_execution import Selection,validate_manifest,execute


@pytest.mark.parametrize('failure',['read_budget','date_conflict','missing_event'])
def test_committed_job_is_not_client_confirmation_after_event_verification_failure(failure):
    """ST277 boundary: the database may commit before read-after-write fails."""
    from runtime import SelectionReadBudgetExhausted
    from unittest.mock import Mock
    state={'job':'running','versions':{'old':'immutable'},'outcomes':{'pn':'verified'},'audit':['prior']}
    before=deepcopy(state)
    def rpc(name,args):
        assert name=='psp_apply_processing_v2'
        state['job']='completed'  # models the already committed atomic database call
        return True
    def read(query):
        if failure=='read_budget':raise SelectionReadBudgetExhausted('post-write read reserve exhausted')
        if failure=='missing_event':return []
        return [{'id':'event','metadata':{'date_conflict':{'previous':'known','observed':'different'}}}]
    api=SimpleNamespace(read=read,rpc=Mock(side_effect=rpc))
    store=CachedStore(api);store.checkpoint=Mock()
    with pytest.raises((SelectionReadBudgetExhausted,ValueError)) as error:
        store.commit({'id':'job','lease_owner':'owner'}, {'psp_parliamentary_events':[{'id':'event'}]})
    assert state['job']=='completed'
    assert {k:v for k,v in state.items() if k!='job'}=={k:v for k,v in before.items() if k!='job'}
    assert error.value.foundation_rpc_unconfirmed
    assert len(store.write_metrics)==1 and not store.write_metrics[0]['confirmed']
    api.rpc.assert_called_once();store.checkpoint.assert_not_called()


@pytest.mark.parametrize('fault',[None,'date_conflict','work_deadline','database','rpc'])
def test_confirmed_historical_write_uses_reserved_verification_window_then_restores_admission(monkeypatch,fault):
    import foundation_worker
    from runtime import SelectionReadBudgetExhausted
    from unittest.mock import Mock
    clock=[107.0];monkeypatch.setattr(foundation_worker,'time',SimpleNamespace(monotonic=lambda:clock[0]))
    store=None
    def rpc(name,args):
        assert store.history_read_deadline==110 and store.selection_deadline==109
        if fault=='rpc':raise TimeoutError('uncertain transport')
        clock[0]=199.1 if fault=='work_deadline' else 179.26
        return True
    def read(query):
        assert store.history_read_deadline==200 and store.selection_deadline is None
        if clock[0]+2>store.history_read_deadline:raise SelectionReadBudgetExhausted('work end still binding')
        if fault=='database':raise RuntimeError('database failure')
        return [{'id':'event','metadata':{'date_conflict':True} if fault=='date_conflict' else {}}]
    api=SimpleNamespace(read=Mock(side_effect=read),rpc=Mock(side_effect=rpc))
    store=CachedStore(api);store.history_work_deadline=200
    store.history_read_deadline=110;store.selection_deadline=109
    current={'id':'job','lease_owner':'owner'};payload={'psp_parliamentary_events':[{'id':'event'}]}
    if fault:
        with pytest.raises((TimeoutError,ValueError,RuntimeError)) as error:store.commit(current,payload)
        assert error.value.foundation_rpc_unconfirmed and not store.write_metrics[-1]['confirmed']
    else:
        assert store.commit(current,payload) is True and store.write_metrics[-1]['confirmed']
        # The reservation cannot admit a second write after the first finishes.
        with pytest.raises(TimeoutError):store.commit(current,payload)
    assert store.history_read_deadline==110 and store.selection_deadline==109
    api.rpc.assert_called_once()
    if fault=='rpc':api.read.assert_not_called()


def test_normal_processing_does_not_get_historical_read_reservation():
    store=None
    def read(query):
        assert not hasattr(store,'history_read_deadline') and not hasattr(store,'selection_deadline')
        return [{'id':'event','metadata':{}}]
    store=CachedStore(SimpleNamespace(read=read,rpc=lambda *a:True))
    assert store.commit({'id':'job','lease_owner':'owner'},{'psp_parliamentary_events':[{'id':'event'}]})
    assert not hasattr(store,'history_read_deadline') and not hasattr(store,'selection_deadline')


class Session:
    def __init__(self,pages):self.pages=iter(pages);self.calls=[]
    def request(self,*args,**kwargs):
        self.calls.append(kwargs)
        rows,content_range=next(self.pages)
        return SimpleNamespace(content=b'[]',headers={'Content-Range':content_range},
                               raise_for_status=lambda:None,json=lambda:deepcopy(rows))


def test_exact_pagination_supports_server_cap_and_no_empty_final_get():
    session=Session([([{'id':'1'}],'0-0/2'),([{'id':'2'}],'1-1/2')])
    assert len(MeasuredAPI('https://example.invalid','unused',session).read('psp_cases?select=*'))==2
    assert len(session.calls)==2


def test_no_total_falls_back_to_empty_page():
    session=Session([([{'id':'1'}],'0-0/*'),([], '*/*')])
    assert len(MeasuredAPI('https://example.invalid','unused',session).read('psp_cases?select=*'))==1
    assert len(session.calls)==2


def test_changed_total_and_truncated_page_fail_closed():
    for pages in [([([{'id':'1'}],'0-0/2'),([], '*/2')]),([([{'id':'1'}],'0-0/2'),([{'id':'2'}],'1-1/3')])]:
        with pytest.raises(ValueError):MeasuredAPI('https://example.invalid','unused',Session(pages)).read('psp_cases?select=*')


def test_cache_deepcopies_invalidates_committed_tables_and_preserves_other_reads():
    calls=[]
    api=SimpleNamespace(read=lambda q:(calls.append(q) or [{'id':'a','metadata':{'known':True}}]),rpc=lambda n,a:True)
    store=CachedStore(api)
    value=store.one('psp_documents','a');value['metadata']['known']=False
    assert store.one('psp_documents','a')['metadata']['known']
    assert len(calls)==1
    store.rpc('psp_apply_processing_v2',{'p_job':'j','p_payload':{'psp_document_versions':[]}})
    store.one('psp_documents','a');assert len(calls)==1
    store.rpc('psp_apply_processing_v2',{'p_job':'j','p_payload':{'psp_documents':[]}})
    store.one('psp_documents','a');assert len(calls)==2


def fixture():
    from test_foundation_worker import Memory
    store=Memory()
    case={'id':'c','processing_scope':'active'}
    docs=[dict(id=f'd{i}',case_id='c',category='new_print',document_kind='print_document',metadata_hash='h',published_on='2026-09-01',source_metadata={}) for i in range(2)]
    jobs=[dict(id=f'j{i}',document_id=f'd{i}',job_type='extract_document',state='pending',available_at='2026-01-01T00:00:00+00:00',enqueued_at='2026-01-01T00:00:00+00:00') for i in range(2)]
    store.tables={'psp_cases':{'c':case},'psp_documents':{d['id']:d for d in docs},'psp_processing_jobs':{j['id']:j for j in jobs}}
    store.last_failure=None
    manifest={'mode':'pilot','expires_at':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),
        'documents':[{**d,'classification':'REQUIRED_FOR_ACTIVE_CASE'} for d in docs]}
    return store,manifest


def test_new_interpretation_precedes_preselected_extraction_and_backoff_is_preserved():
    store,manifest=fixture();selection=Selection(store,manifest)
    assert selection()==['j0']
    store.tables['psp_processing_jobs']['j0']['state']='completed'
    store.tables['psp_processing_jobs']['i']={**store.tables['psp_processing_jobs']['j0'],'id':'i','job_type':'interpret_document','state':'pending'}
    assert selection()==['i']
    store.tables['psp_processing_jobs']['j1']['available_at']='2099-01-01T00:00:00+00:00'
    assert selection()==[]


def test_scope_and_explicit_blockers_fail_closed():
    store,manifest=fixture();manifest['documents'][0]['classification']='ON_DEMAND'
    with pytest.raises(ValueError):Selection(store,manifest)
    store,manifest=fixture();store.tables['psp_processing_jobs']['j0']['state']='blocked'
    with pytest.raises(ValueError):Selection(store,manifest)
    manifest['documents'][0]['id']='psp:10:print:149:document:0'
    with pytest.raises(ValueError):validate_manifest(manifest)


def test_lease_reserve_and_repeated_failure_stop_selection():
    store,manifest=fixture();now=[0];selection=Selection(store,manifest,lambda:now[0]);now[0]=480
    assert selection()==[] and selection.reason=='budget_reserve'
    selection=Selection(store,manifest)
    for i in range(3):
        store.last_failure=(f'failure{i}','retry','HTTP_500');selection()
    assert selection.reason=='systematic_retry'


def test_two_no_progress_batches_stop_and_never_more_than_three(monkeypatch):
    import bootstrap_execution as module
    store,manifest=fixture();store.api=SimpleNamespace(calls=0,seconds=0);store.logical_reads=0;store.hits=0
    p=dict(extracted=[],interpreted=[],outcomes={},cases={'c':{'qa_readiness':'NOT_READY'}})
    monkeypatch.setattr(module,'progress',lambda *_:deepcopy(p))
    class Worker:
        def __init__(self,*a,**kw):self.jobs=[];self.timings={}
        def run(self,**kwargs):return {'technical_errors':[]}
    result=execute(store,None,manifest,worker_factory=Worker)
    assert len(result['batches'])==2 and result['stop_reason']=='no_progress'


def test_manifest_hard_caps():
    _,m=fixture();m['documents']=m['documents']*6
    with pytest.raises(ValueError):validate_manifest(m)


def test_optimized_io_produces_identical_worker_data_without_repeating_reads():
    from io import BytesIO
    from docx import Document
    from test_bootstrap_benchmark import module
    from foundation_worker import Worker
    doc=dict(id='d',case_id='c',title='PN',category='proposals',document_kind='written_amendment',source_metadata={'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'})
    tables={'psp_documents':[doc],'psp_cases':[{'id':'c'}],'psp_document_versions':[]}
    baseline=module.SnapshotStore(tables);backend=module.SnapshotStore(tables)
    api=SimpleNamespace(read=backend.query,rpc=lambda name,args:backend.local_rpc('psp_apply_processing',args))
    optimized=CachedStore(api)
    d=Document();d.add_paragraph('Pozměňovací návrh upravuje povinnost zveřejnění dokumentů a účinnost zákona.')
    binary=BytesIO();d.save(binary)
    task=dict(id='j',document_id='d',scope_id='c:amendments',input_version='v',lease_owner='o',payload={})
    for store,db in ((baseline,baseline),(optimized,backend)):
        w=Worker(store,lambda _:SimpleNamespace(content=binary.getvalue()),now=lambda:'2026-09-28T00:00:00+00:00',follow_events=True)
        w.extract_document(task)
        version=db.tables['psp_document_versions'][0]
        w.interpret_document({**task,'payload':{'version_id':version['id']}})
    assert baseline.tables==backend.tables
    assert len(backend.reads)<len(baseline.reads)


def test_job_failure_is_not_masked_by_cache_and_flushes_uncertain_state():
    def fail(*_):raise TimeoutError('database')
    store=CachedStore(SimpleNamespace(read=lambda _:[],rpc=fail))
    store.cached_read('psp_documents?select=*')
    with pytest.raises(TimeoutError):store.rpc('psp_apply_processing_v2',{'p_payload':{}})
    assert not store.cache and not store.entities


def test_request_budget_stops_before_claiming_more_work():
    import runtime
    store,manifest=fixture();selection=Selection(store,manifest)
    runtime.STATS['requests']=120
    assert selection()==[] and selection.reason=='request_budget'
    assert not selection.attempted
