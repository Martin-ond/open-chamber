from copy import deepcopy


def test_full_source_update_does_not_resend_unchanged_audit_or_results():
    from metadata_delta import compact_amendments
    prior={'id':'pn','proposer':'Original','source_metadata':{
        'result_check_audit':{'proof':{'source':'official'}},'result_checks':{'committee':{'state':'review'}},
        'unknown':None,'source_url':'https://www.psp.cz/old'}}
    new=deepcopy(prior);new['proposer']='Corrected official name'
    new['source_metadata']['source_url']='https://www.psp.cz/new'
    row=compact_amendments({'psp_amendments':[new]},{'pn':prior})['psp_amendments'][0]
    assert row['source_metadata']=={'source_url':'https://www.psp.cz/new'}
    merged={**prior,**row,'source_metadata':{**prior['source_metadata'],**row['source_metadata']}}
    assert merged==new  # exact existing v2 top-level metadata merge


def test_full_source_update_cannot_bypass_audit_immutability():
    from metadata_delta import compact_amendments
    import pytest
    prior={'id':'pn','proposer':'old','source_metadata':{'result_check_audit':{'proof':'original'}}}
    changed={'id':'pn','proposer':'new','source_metadata':{'result_check_audit':{'proof':'replacement'}}}
    with pytest.raises(ValueError,match='audit mutation'):
        compact_amendments({'psp_amendments':[changed]},{'pn':prior})
import pytest
from metadata_delta import amendment_delta, compact_amendments


def row():
    return dict(id='a',case_id='c',source_metadata={'source_url':'https://www.psp.cz/source',
        'result_checks':{'committee':{'state':'PENDING PROCESSING'}},
        'result_check_audit':{'history':{'previous':{'evidence':'preserved'}}}})


def test_delta_preserves_history_and_sources_without_retransmission():
    old=row(); new=deepcopy(old)
    new['source_metadata']['result_checks']['committee']['reason']='checked new source'
    new['source_metadata']['result_check_audit']['next']={'previous':old['source_metadata']['result_checks']}
    delta=amendment_delta(old,new)
    assert set(delta['changes'])=={'result_checks'}
    assert set(delta['audit_append'])=={'next'}
    assert delta['expected']['result_checks']['value']==old['source_metadata']['result_checks']
    assert row()==old


@pytest.mark.parametrize('fault',['remove','replace'])
def test_audit_loss_or_mutation_fails_closed(fault):
    old=row(); new=deepcopy(old)
    if fault=='remove': del new['source_metadata']['result_check_audit']['history']
    else:new['source_metadata']['result_check_audit']['history']={}
    with pytest.raises(ValueError,match='audit mutation'):amendment_delta(old,new)


def test_unchanged_amendment_is_not_rewritten():
    old=row()
    assert compact_amendments({'psp_amendments':[old]}, {'a':old})=={'psp_amendments':[]}


def test_new_entities_or_nonmetadata_updates_use_existing_path():
    old=row();new={**old,'case_id':'other'}
    assert amendment_delta(old,new) is None
    assert compact_amendments({'psp_amendments':[old]}, {})=={'psp_amendments':[old]}


def test_missing_key_and_json_null_are_distinct():
    old=row();new=deepcopy(old);new['source_metadata']['optional']=None
    delta=amendment_delta(old,new)
    assert delta['expected']['optional']=={'present':False,'value':None}
    assert delta['changes']['optional'] is None


@pytest.mark.parametrize('stored,official',[
    ('2026-07-03T06:22:39+00:00','2026-07-03T08:22:39+02:00'),
    ('2026-06-05T07:17:09+00:00','2026-06-05T09:17:09+02:00'),
    ('2026-01-05T07:17:09Z','2026-01-05T08:17:09+01:00'),
])
def test_discovery_same_instant_uses_lossless_lazy_delta(stored,official):
    import json
    from types import SimpleNamespace
    from transcript_read_context import AuditHistory
    def forbidden():raise AssertionError('Historical audit must not be loaded')
    old=row();old['submitted_at']=stored
    old['source_metadata']['outcomes']=[{'canonical_event_id':'official','result':'accepted'}]
    old['source_metadata']['result_check_audit']=AuditHistory(SimpleNamespace(keys=frozenset({'history'}),read=forbidden))
    new=deepcopy(old);new['submitted_at']=official
    new['source_metadata']['result_checks']['committee']['reason']='new official inventory'
    new['source_metadata']['result_check_audit']['next']={'previous':old['source_metadata']['result_checks']}
    payload=compact_amendments({'psp_amendments':[new]},{'a':old})
    json.dumps(payload,allow_nan=False)
    assert payload['psp_amendments']==[]
    delta=payload['psp_amendment_metadata_deltas'][0]
    assert set(delta['changes'])=={'result_checks'}
    assert delta['expected']['result_checks']=={'present':True,'value':old['source_metadata']['result_checks']}
    assert set(delta['audit_append'])=={'next'}
    # Exact confirmed replay emits no metadata/audit writes despite offset spelling.
    committed=deepcopy(old)
    committed['source_metadata'].update(deepcopy(delta['changes']))
    committed['source_metadata']['result_check_audit'].update(deepcopy(delta['audit_append']))
    assert compact_amendments({'psp_amendments':[new]},{'a':committed})=={'psp_amendments':[]}
    assert 'history' in committed['source_metadata']['result_check_audit']
    assert committed['source_metadata']['outcomes']==old['source_metadata']['outcomes']


@pytest.mark.parametrize('changed',['2026-07-03T08:22:40+02:00','2026-07-03T06:22:39',None,'invalid'])
def test_real_or_unproven_timestamp_change_is_not_metadata_only(changed):
    old=row();old['submitted_at']='2026-07-03T06:22:39+00:00'
    assert amendment_delta(old,{**old,'submitted_at':changed}) is None


def test_equivalent_timestamp_does_not_bypass_audit_conflict():
    old=row();old['submitted_at']='2026-07-03T06:22:39+00:00'
    new=deepcopy(old);new['submitted_at']='2026-07-03T08:22:39+02:00'
    new['source_metadata']['result_check_audit']['history']={'previous':'forged'}
    with pytest.raises(ValueError,match='audit mutation'):
        compact_amendments({'psp_amendments':[new]},{'a':old})


def large_payload():
    originals={};updated=[]
    for n in range(153):
        old=row();old['id']=f'a{n:03}';originals[old['id']]=old
        new=deepcopy(old)
        if n<152:
            new['source_metadata']['result_checks']={'committee':{'state':'REVIEW_REQUIRED'}}
            new['source_metadata']['result_check_audit']['new']={'previous':old['source_metadata']['result_checks']}
        updated.append(new)
    return originals,compact_amendments({'psp_amendments':updated,
        'psp_document_versions':[{'id':'v','document_id':'d','content_sha256':'hash','media_type':'application/pdf','metadata':{'interpreter_version':'test'}}]},originals)


def test_153_pn_only_changed_rows_are_bounded_and_deterministic():
    from metadata_delta import review_chunks
    _,payload=large_payload()
    chunks=review_chunks(payload)
    assert len(chunks)==19 and all(len(c)==8 for c in chunks)
    assert len({d['id'] for c in chunks for d in c})==152
    assert 'a152' not in {d['id'] for c in chunks for d in c}
    payload['psp_amendment_metadata_deltas'].reverse()
    assert review_chunks(payload)==chunks
    assert all(len(c)==1 for c in review_chunks(payload,max_bytes=1))


@pytest.mark.parametrize('failure_at',[2,10,20])
def test_chunk_failure_retry_preserves_audit_and_defers_document_completion(failure_at):
    from foundation_worker import Store
    originals,payload=large_payload();state=deepcopy(originals);confirmed=[];calls=[];finished=[]
    def rpc(name,args):
        calls.append(deepcopy(args))
        if len(calls)==failure_at:raise RuntimeError('simulated mid-write failure')
        for d in args['p_payload'].get('psp_amendment_metadata_deltas',[]):
            meta=state[d['id']]['source_metadata']
            for k,v in d['changes'].items():
                assert meta[k] in (d['expected'][k]['value'],v)
            meta.update(deepcopy(d['changes']))
            meta['result_check_audit'].update(deepcopy(d['audit_append']))
            confirmed.append(d['id'])
        if args['p_finish']:finished.append(args)
        else:assert 'psp_document_versions' not in args['p_payload']
        return True
    store=Store(rpc,lambda _:[],processing_rpc='psp_apply_processing_v2')
    job=dict(id='j',lease_owner='owner',job_type='interpret_document')
    with pytest.raises(RuntimeError,match='mid-write'):store.commit_review_chunks(job,payload)
    assert not finished
    for a in state.values():assert a['source_metadata']['result_check_audit']['history']==originals[a['id']]['source_metadata']['result_check_audit']['history']
    # A resumed worker loads current rows, not its stale in-memory pre-crash set.
    updated=deepcopy(originals)
    for d in payload['psp_amendment_metadata_deltas']:
        updated[d['id']]['source_metadata'].update(deepcopy(d['changes']))
        updated[d['id']]['source_metadata']['result_check_audit'].update(deepcopy(d['audit_append']))
    retry=compact_amendments({'psp_amendments':list(updated.values()),'psp_document_versions':payload['psp_document_versions']},state)
    assert not set(confirmed)&{d['id'] for d in retry.get('psp_amendment_metadata_deltas',[])}
    store.commit_review_chunks(job,retry)
    assert state==updated and len(finished)==1
    assert finished[0]['p_payload']['psp_document_versions']==payload['psp_document_versions']


@pytest.mark.parametrize('bad',['outcomes','event','duplicate'])
def test_coupled_or_ambiguous_payload_rejected_before_any_chunk(bad):
    from foundation_worker import Store
    _,payload=large_payload();calls=[]
    if bad=='outcomes':payload['psp_amendment_metadata_deltas'][-1]['changes']['outcomes']=[]
    if bad=='event':payload['psp_parliamentary_events']=[]
    if bad=='duplicate':payload['psp_amendment_metadata_deltas'].append(payload['psp_amendment_metadata_deltas'][0])
    store=Store(lambda *a:calls.append(a),lambda _:[],processing_rpc='psp_apply_processing_v2')
    with pytest.raises(ValueError):store.commit_review_chunks(dict(id='j',lease_owner='owner',job_type='interpret_document'),payload)
    assert not calls


def test_budget_stop_between_chunks_never_commits_document():
    from foundation_worker import Store
    _,payload=large_payload();calls=[]
    store=Store(lambda name,args:(calls.append(args) or True),lambda _:[],processing_rpc='psp_apply_processing_v2')
    def reserve():
        if len(calls)==2:raise RuntimeError('Processing budget exhausted')
    with pytest.raises(RuntimeError,match='budget'):
        store.commit_review_chunks(dict(id='j',lease_owner='owner',job_type='interpret_document'),payload,before_write=reserve)
    assert len(calls)==2 and not any(c['p_finish'] for c in calls)
    assert all(set(c['p_payload'])=={'psp_amendment_metadata_deltas'} for c in calls)


@pytest.mark.parametrize('coupled',[False,True])
def test_regular_interpretation_reuses_review_batches_only_when_independent(coupled):
    from foundation_worker import Store,Worker
    _,payload=large_payload();calls=[]
    if coupled:payload['psp_parliamentary_events']=[{'id':'event'}]
    store=Store(lambda name,args:calls.append(deepcopy(args)) or True,lambda _:[],processing_rpc='psp_apply_processing_v2')
    worker=Worker(store,lambda _:pytest.fail('network'),result_reconstruction=True)
    worker.commit(dict(id='j',lease_owner='owner',job_type='interpret_document'),payload)
    assert len(calls)==(1 if coupled else 20)
    assert calls[-1]['p_finish'] is True
    if not coupled:
        assert all(not c['p_finish'] for c in calls[:-1])
        assert [d for c in calls for d in c['p_payload'].get('psp_amendment_metadata_deltas',[])]==payload['psp_amendment_metadata_deltas']
        assert all('psp_document_versions' not in c['p_payload'] for c in calls[:-1])


def test_lost_ack_after_review_commit_resume_omits_confirmed_data():
    from foundation_worker import Store,Worker
    originals,payload=large_payload();state=deepcopy(originals);calls=[];lost=[False]
    def rpc(name,args):
        calls.append(deepcopy(args))
        for d in args['p_payload'].get('psp_amendment_metadata_deltas',[]):
            m=state[d['id']]['source_metadata']
            for k,v in d['changes'].items():assert m[k] in (d['expected'][k]['value'],v)
            m.update(deepcopy(d['changes']));m['result_check_audit'].update(deepcopy(d['audit_append']))
        if not lost[0]:lost[0]=True;raise TimeoutError('response lost after atomic commit')
        return True
    store=Store(rpc,lambda _:[],processing_rpc='psp_apply_processing_v2')
    worker=Worker(store,lambda _:pytest.fail('network'),result_reconstruction=True)
    task=dict(id='j',lease_owner='owner',job_type='interpret_document')
    with pytest.raises(TimeoutError):worker.commit(task,payload)
    assert store.write_metrics[-1]['confirmed'] is False
    updated=deepcopy(originals)
    for d in payload['psp_amendment_metadata_deltas']:
        m=updated[d['id']]['source_metadata'];m.update(deepcopy(d['changes']));m['result_check_audit'].update(deepcopy(d['audit_append']))
    retry=compact_amendments({'psp_amendments':list(updated.values()),'psp_document_versions':payload['psp_document_versions']},state)
    committed={d['id'] for d in calls[0]['p_payload']['psp_amendment_metadata_deltas']}
    assert not committed & {d['id'] for d in retry['psp_amendment_metadata_deltas']}
    worker.commit(task,retry)
    assert state==updated and sum(c['p_finish'] for c in calls)==1
