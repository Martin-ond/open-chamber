from copy import deepcopy
import json
import pytest
from bootstrap_io import CachedStore
from light_snapshot import capture
from transcript_read_context import preload, AuditHistory, audit_append
from metadata_delta import compact_amendments
from phase_review import apply_review
from test_light_snapshot import API


class ContextAPI(API):
    def read(self,q):
        from urllib.parse import parse_qs, unquote
        table,_,query=q.partition('?');params=parse_qs(query)
        rows=self.tables[table]
        if params.get('case_id'):rows=[r for r in rows if r['case_id']==params['case_id'][0][3:]]
        if params.get('document_id'):
            expr=params['document_id'][0]
            ids=[expr[3:]] if expr.startswith('eq.') else expr[4:-1].replace('"','').split(',')
            rows=[r for r in rows if r['document_id'] in ids]
        if params.get('id'):
            expr=params['id'][0]
            ids=[expr[3:]] if expr.startswith('eq.') else expr[4:-1].replace('"','').split(',')
            rows=[r for r in rows if r['id'] in ids]
        if params.get('select')==['id']:rows=[{'id':r['id']} for r in rows]
        return self.account(rows)


@pytest.mark.parametrize('count',[3,23,42,152])
def test_same_result_plan_provenance_all_pn_without_historical_reads(count):
    api=ContextAPI();template=deepcopy(api.tables['psp_amendments'][0])
    api.tables['psp_amendments']=[{**deepcopy(template),'id':str(i)} for i in range(count)]
    store=CachedStore(api);store.heavy_reuse=True
    preload(store,None,'c')
    lightweight=store.rows('psp_amendments','case_id','c')
    full=deepcopy(api.tables['psp_amendments'])
    def plan(rows):
        changes=[apply_review(a,'plenary',dict(state='REVIEW REQUIRED',input_fingerprint='new'), 'now') for a in rows]
        return compact_amendments({'psp_amendments':changes},{a['id']:a for a in rows})
    assert plan(lightweight)==plan(full)
    assert len(plan(lightweight)['psp_amendment_metadata_deltas'])==count
    assert not api.full
    assert all(a['source_metadata']['result_check_audit'].base.values is None for a in lightweight)
    assert json.loads(json.dumps(plan(lightweight)))==plan(full)
    assert compact_amendments({'psp_amendments':lightweight},{a['id']:a for a in lightweight})=={'psp_amendments':[]}


def context():
    api=ContextAPI();store=CachedStore(api);store.heavy_reuse=True;preload(store,None,'c')
    row=store.one('psp_amendments','67')
    return api,store,row,row['source_metadata']['result_check_audit']


@pytest.mark.parametrize('corrupt',[False,True])
def test_pn_write_refresh_admission_real_audit_and_noop_resume(corrupt):
    from light_snapshot import verify
    from test_light_snapshot import CAMPAIGN
    from run_bulk_pass import result_complexity, result_admission
    api=ContextAPI();before=capture(api)
    # Apply the same independent current-state update / audit append shape.
    row=api.tables['psp_amendments'][0]
    row['source_metadata']['result_checks']['plenary']['state']='REVIEW REQUIRED'
    row['source_metadata']['result_check_audit']['confirmed']={'state':'REVIEW REQUIRED'}
    store=CachedStore(api);store.heavy_reuse=True;preload(store,None,'c')
    refreshed=store.rows('psp_amendments','case_id','c')
    view={**before,'psp_amendments':refreshed}
    calls=api.calls
    complexity=result_complexity({'case_id':'c'},view)
    assert complexity=='unknown' and api.calls==calls and not api.full
    assert not result_admission(121,{},'discover_debate',complexity)['allowed']
    assert all(r['source_metadata']['result_check_audit'].base.values is None for r in refreshed)
    if corrupt:row['source_metadata']['result_check_audit']['old']={'evidence':'lost'}
    after=capture(api,before)
    if corrupt:
        with pytest.raises(ValueError,match='audit history'):verify(before,after,CAMPAIGN)
        return
    assert verify(before,after,CAMPAIGN)['result_audit_preserved']
    assert api.full==[('psp_amendments','67')]
    # Reopening the existing store from confirmed canonical state produces no
    # PN delta; no synthetic historical receipt or second write is required.
    resumed=CachedStore(api);resumed.heavy_reuse=True;preload(resumed,None,'c')
    rows=resumed.rows('psp_amendments','case_id','c')
    assert compact_amendments({'psp_amendments':deepcopy(rows)},{r['id']:r for r in rows})=={'psp_amendments':[]}


def test_explicit_history_access_is_targeted_and_receipt_verified():
    api,store,row,history=context()
    assert history['old']==api.tables['psp_amendments'][0]['source_metadata']['result_check_audit']['old']
    assert api.full==[('psp_amendments','67')]
    history['old']['evidence']='local mutation cannot modify historical cache'
    assert history['old']['evidence']=='x'*800_000
    assert len(api.full)==1


def test_changed_authoritative_row_rejected_on_targeted_history_read():
    api,store,row,history=context()
    api.tables['psp_amendments'][0]['source_metadata']['result_check_audit']['old']['evidence']='corrupt'
    with pytest.raises(ValueError,match='changed after receipt'):history['old']


def test_history_cannot_be_removed_overwritten_or_serialized_as_partial_data():
    api,store,row,history=context()
    with pytest.raises(ValueError,match='removal'):del history['old']
    with pytest.raises(ValueError,match='mutation'):history['old']={'wrong':True}
    with pytest.raises(TypeError):json.dumps(row)
    with pytest.raises(ValueError,match='mutation'):audit_append(history,{})


def test_append_copy_replay_and_failure_cache_invalidation():
    api,store,row,history=context()
    result=dict(state='REVIEW REQUIRED',input_fingerprint='new')
    updated=apply_review(row,'plenary',result,'now')
    payload=compact_amendments({'psp_amendments':[updated]},{row['id']:row})
    api.rpc=lambda *args:True
    store.call('psp_apply_processing_delta',{'p_payload':payload})
    persisted=store.one('psp_amendments',row['id'])
    assert persisted==updated and not api.full
    assert compact_amendments({'psp_amendments':[apply_review(persisted,'plenary',result,'later')]},{row['id']:persisted})=={'psp_amendments':[]}
    store.call('psp_apply_processing_delta',{'p_payload':payload})
    assert store.one('psp_amendments',row['id'])==updated
    def fail(*args):raise RuntimeError('chunk failed')
    api.rpc=fail
    with pytest.raises(RuntimeError):store.call('psp_apply_processing_delta',{'p_payload':payload})
    assert not store.entities and not store.cache


def test_wrong_case_receipt_denied():
    api=ContextAPI();store=CachedStore(api);store.heavy_reuse=True
    original=api.rpc
    def wrong(name,args):
        response=original(name,args)
        response['rows'][0]['projection']['case_id']='other'
        return response
    api.rpc=wrong
    with pytest.raises(ValueError,match='identity/case'):preload(store,None,'c')


def test_identity_projection_does_not_inherit_two_row_heavy_page_limit():
    from test_bootstrap_execution import Session
    from bootstrap_io import MeasuredAPI
    session=Session([([{'id':str(i)} for i in range(152)],'0-151/152')])
    api=MeasuredAPI('https://invalid','unused',session,page_sizes={'psp_amendments':2})
    assert len(api.read('psp_amendments?select=id&case_id=eq.c'))==152
    assert len(session.calls)==1 and dict(session.calls[0]['params'])['limit']==500


def test_changed_historical_base_is_not_compared_as_equal_receipt():
    api,store,row,history=context()
    other=deepcopy(history)
    # A different base, even for the same identity, requires actual values.
    from transcript_read_context import AuditBase
    other.base=AuditBase(api,history.base.receipt)
    assert audit_append(history,other)=={}
    assert len(api.full)==2


def test_batch_versions_preserves_every_document_and_avoids_n_plus_one():
    api=ContextAPI()
    api.tables['psp_documents']=[dict(id='d'+str(i),case_id='c',category='proposals') for i in range(152)]
    api.tables['psp_document_versions']=[dict(id='v'+str(i),document_id='d'+str(i),extracted_text='exact text '+str(i),metadata={}) for i in range(151)]
    store=CachedStore(api);store.heavy_reuse=True;preload(store,None,'c')
    calls=api.calls
    observed=[]
    for doc in api.tables['psp_documents']:
        observed+=store.rows('psp_document_versions','document_id',doc['id'])
    assert observed==api.tables['psp_document_versions']
    assert api.calls==calls  # Includes an empty document and 151 full texts.
    store.rows('psp_amendments','id','67')
    assert api.calls==calls
    preload(store,None,'c')
    assert api.calls==calls+1  # Fresh PN membership only; immutable versions reused.
    store.invalidate({'psp_document_versions'})
    assert not any(k[0]=='psp_document_versions' for k in store.entities)
    assert not any(q.startswith('psp_document_versions?') for q in store.cache)


def test_regular_foundation_reads_lazy_pn_without_case_wide_full_read():
    api=ContextAPI();template=deepcopy(api.tables['psp_amendments'][0])
    api.tables['psp_amendments']=[{**deepcopy(template),'id':str(i)} for i in range(152)]
    queries=[];read=api.read
    def limited(q):
        queries.append(q)
        assert not q.startswith('psp_amendments?select=*')
        return read(q)
    api.read=limited
    store=CachedStore(api);store.heavy_reuse=True;store.lazy_amendments=True
    rows=store.rows('psp_amendments','case_id','c')
    assert len(rows)==152 and not api.full
    assert all(isinstance(r['source_metadata']['result_check_audit'],AuditHistory) for r in rows)
    full=deepcopy(api.tables['psp_amendments'])
    def plan(values):
        return compact_amendments({'psp_amendments':[
            apply_review(a,'plenary',dict(state='REVIEW REQUIRED',input_fingerprint='current'),'now') for a in values
        ]},{a['id']:a for a in values})
    assert plan(rows)==plan(full)
    calls=api.calls
    assert store.one('psp_amendments','10')==rows[10]
    assert api.calls==calls
    assert compact_amendments({'psp_amendments':deepcopy(rows)},{r['id']:r for r in rows})=={'psp_amendments':[]}
    store.invalidate()
    api.tables['psp_amendments'][10]['source_metadata']['new_evidence']='confirmed'
    assert store.one('psp_amendments','10')['source_metadata']['new_evidence']=='confirmed'
