from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from foundation_worker import Store
from foundation_identity import stable_key
from result_work import manifest, position_role, RESULT_DOCUMENT, RESULT_CASE
from result_completion import ResultWorker, close_inventory, finalize_checks
from test_procedural_mapping import inputs
from test_foundation_worker import Memory

NOW='2026-09-28T22:00:00+00:00'


def snapshot():
    f,pn=inputs();case=f['documents'][0]['case_id']
    documents=deepcopy(f['documents'])
    for d in documents:d.setdefault('metadata_hash','h')
    versions=deepcopy(f['versions'])
    for v in versions:
        v.setdefault('media_type','application/pdf')
        v['metadata'].update(result_reconstruction_deferred=True,interpreter_version='pass-b',
                             summary={'text':'unchanged'},relevance={'score':7})
    return dict(psp_cases=[dict(id=case,processing_scope='active',source_metadata={})],
        psp_documents=documents,psp_document_versions=versions,psp_amendments=pn,
        psp_parliamentary_events=[f['event']],psp_event_cases=[dict(case_id=case,event_id=f['event']['id'])],
        psp_event_documents=[dict(document_id=documents[1]['id'],event_id=f['event']['id'],relationship='output')],
        psp_processing_jobs=[],psp_coverage_checks=[],psp_coverage_scopes=[dict(id=case+':amendments')])


def campaign(s):return dict(documents=[dict(id=d['id'],case_id=d['case_id']) for d in s['psp_documents']])


def memory(s):
    store=Memory()
    store.tables={t:{r.get('id',str(n)):deepcopy(r) for n,r in enumerate(rows)} for t,rows in s.items()}
    return store


def test_manifest_covers_both_phases_without_existing_queue_checks():
    s=snapshot()
    for a in s['psp_amendments']:a['source_metadata']={}
    plan=manifest(s,campaign(s),NOW)
    assert len(plan['phases'])==4
    assert {p['venue'] for p in plan['phases']}=={'committee','plenary'}
    assert {j['job_type'] for j in plan['new_jobs']}=={RESULT_DOCUMENT}
    assert not plan['complete']
    assert all(p['stored_state']=='NO_CHECK' for p in plan['phases'])


def test_deferred_committee_reuses_real_st246_parsers_without_pass_b(monkeypatch):
    s=snapshot();store=memory(s)
    plan=manifest(s,campaign(s),NOW)
    task=next(j for j in plan['new_jobs'] if j['job_type']==RESULT_DOCUMENT and j['payload']['role']=='REQUIRED_RESULT_SOURCE')
    task['lease_owner']='owner'
    worker=ResultWorker(store,lambda _:pytest.fail('stored source must not fetch'),now=lambda:NOW,follow_events=True)
    monkeypatch.setattr('foundation_worker.relevance',lambda *_:pytest.fail('PASS B relevance repeated'))
    monkeypatch.setattr('foundation_worker.amendment_summary',lambda *_:pytest.fail('PASS B summary repeated'))
    worker.reconstruct_result_document(task)
    assert all(a['source_metadata']['result_checks']['committee']['state']=='PENDING PROCESSING'
               for a in store.tables['psp_amendments'].values())
    worker.reconcile_result_case(dict(id='finalizer',job_type=RESULT_CASE,
        case_id=s['psp_cases'][0]['id'],lease_owner='owner'))
    for a in store.tables['psp_amendments'].values():
        assert a['source_metadata']['result_checks']['committee']['state']=='VERIFIED RESULT'
        assert a['source_metadata']['outcomes'][0]['state']=='committee_recommends_reject'
    v=store.tables['psp_document_versions'][task['payload']['version_id']]
    assert v['metadata']['summary']=={'text':'unchanged'} and v['metadata']['relevance']=={'score':7}
    assert v['metadata']['result_reconstruction_deferred'] is False
    assert v['metadata']['result_processing']['input_revision']==task['input_version']
    with pytest.raises(ValueError,match='cannot repeat'):worker.interpret_document(task)


def test_positions_roles_do_not_infer_outcome_from_category():
    s=snapshot();d=s['psp_documents'][1];e=s['psp_parliamentary_events'][0]
    assert position_role(d,[e],s['psp_document_versions'])[0]=='REQUIRED_RESULT_SOURCE'
    assert position_role(d,[])[0]=='REVIEW_REQUIRED'
    assert position_role({**d,'psp_type':'Stanovisko vlády'},[e])[0]=='NOT_REQUIRED_FOR_RESULT'
    assert position_role({**d,'document_kind':'written_amendment'},[e])[0]=='NOT_REQUIRED_FOR_RESULT'
    assert position_role(s['psp_documents'][0],[])[0]=='SUPPORTING_BUT_NON_TERMINAL'


def test_new_result_source_creates_acquisition_then_result_work():
    s=snapshot();s['psp_document_versions']=[]
    first=manifest(s,campaign(s),NOW)
    assert any(j['job_type']=='discover_document' for j in first['new_jobs'])
    assert not any(j['job_type']=='interpret_document' for j in first['new_jobs'])
    s['psp_document_versions']=snapshot()['psp_document_versions']
    after=manifest(s,campaign(s),NOW)
    assert any(j['job_type']==RESULT_DOCUMENT for j in after['new_jobs'])


def test_nullable_unextracted_version_is_missing_content_not_result():
    s=snapshot()
    for v in s['psp_document_versions']:
        v.update(extracted_text=None,extraction_state='pending')
    plan=manifest(s,campaign(s),NOW)
    assert any(j['job_type']=='discover_document' for j in plan['runnable'])
    assert not any(j['job_type']==RESULT_DOCUMENT for j in plan['runnable'])
    assert all(p['current_state']!='VERIFIED RESULT' for p in plan['phases'])
    assert not plan['complete']


def test_explicit_blocker_not_replaced_with_new_extraction():
    s=snapshot();s['psp_document_versions']=[];d=s['psp_documents'][1]
    s['psp_processing_jobs']=[dict(id='blocked',document_id=d['id'],job_type='extract_document',
        state='blocked',last_error_code='document_size_limit',available_at=NOW)]
    plan=manifest(s,campaign(s),NOW)
    assert 'blocked' in {j['id'] for j in plan['jobs']}
    assert not any(j.get('document_id')==d['id'] for j in plan['runnable'])


def test_unknown_pattern_consumed_as_review_without_outcome():
    s=snapshot();s['psp_event_documents']=[];store=memory(s)
    task=next(j for j in manifest(s,campaign(s),NOW)['new_jobs'] if j['job_type']==RESULT_DOCUMENT and j['payload']['role']=='REVIEW_REQUIRED')
    task['lease_owner']='owner'
    ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True).reconstruct_result_document(task)
    assert not any(a['source_metadata'].get('outcomes') for a in store.tables['psp_amendments'].values())
    version=store.tables['psp_document_versions'][task['payload']['version_id']]
    assert version['metadata']['result_processing']['role']=='REVIEW_REQUIRED'


def test_job_identity_ignores_audit_clock_and_unrelated_interpretation():
    s=snapshot();before=manifest(s,campaign(s),NOW)
    for a in s['psp_amendments']:a['source_metadata']['result_check_audit']={'new':{'changed_at':'later'}}
    after=manifest(s,campaign(s),'2026-09-28T22:01:00+00:00')
    assert [j['id'] for j in before['new_jobs']]==[j['id'] for j in after['new_jobs']]


def test_future_requires_actual_evidence_and_backoff_is_explicit():
    from phase_review import review
    a=dict(id='a',case_id='c',submitted_at='2026-09-01',source_metadata={})
    future=dict(amendment_id='a',venue='plenary',fact='phase_not_started',verified=True,
                as_of=NOW,source_url='https://www.psp.cz/official',quote='official stage')
    check=review(a,'plenary',{}, {},inventory_complete=False,not_yet_decided_evidence=future)
    assert check['state']=='NOT YET DECIDED'
    a['source_metadata']['result_checks']={'plenary':check}
    assert finalize_checks([a],{}, {},[],NOW)[0]['source_metadata']['result_checks']['plenary']['state']=='NOT YET DECIDED'
    check.pop('process_evidence');check['pending_jobs']=['retry']
    jobs=[dict(id='retry',state='retry',available_at='2026-09-30T00:00:00+00:00',last_error_code='ReadTimeout')]
    result=finalize_checks([a],{},{},jobs,NOW)[0]['source_metadata']['result_checks']['plenary']
    assert result['state']=='BLOCKED' and result['reason']=='source_retry_backoff'
    assert result['pending_jobs']==['retry'] and result['completion_evidence']['retry_backoff']


def test_inventory_needs_exhaustive_scoped_proof_and_processing():
    from test_result_source_inventory import PN,SOURCE,closed_inventory
    old=closed_inventory()
    observations=[c['closure'] for c in old['categories'].values()]
    old['categories']['transcript']['processed_sources']=['transcript']
    value=close_inventory(old,PN,'plenary',['e'],observations)
    assert value['state']=='complete'
    value=close_inventory(old,PN,'plenary',['later'],observations)
    # Existing stale closure must not remain CLOSED after input changes.
    assert value['state']!='complete'


def test_checked_unverifiable_needs_every_relevant_source():
    from phase_review import review
    from test_result_source_inventory import PN,SOURCE
    inspected=dict(state='checked',source_url=SOURCE['source_url'],sha256='hash',no_result_reason='Explicit PN scope, no unique decision')
    assert review(PN,'plenary',{'s':SOURCE},{'s':inspected},inventory_complete=True)['state']=='CHECKED / UNVERIFIABLE'
    assert review(PN,'plenary',{'s':SOURCE},{'s':inspected},inventory_complete=False)['state']!='CHECKED / UNVERIFIABLE'


def test_large_result_chunks_failure_resume_and_final_confirmation():
    from metadata_delta import result_write_plan, compact_amendments
    from test_metadata_delta import large_payload
    originals,payload=large_payload()
    for d in payload['psp_amendment_metadata_deltas']:
        d['changes']['outcomes']=[{'state':'not_votable','evidence':{'condition':'A accepted'}}]
        d['expected']['outcomes']={'present':False,'value':None}
    payload['psp_parliamentary_events']=[dict(id='source-decision')]
    prefix,chunks,final=result_write_plan(payload)
    assert len(chunks)==19 and all(len(c)==8 for c in chunks)
    assert prefix=={'psp_parliamentary_events':[dict(id='source-decision')]}
    calls=[];persisted=deepcopy(originals)
    def rpc(name,args):
        if len(calls)==3:raise RuntimeError('simulated mid-chunk failure')
        calls.append(deepcopy(args))
        for d in args['p_payload'].get('psp_amendment_metadata_deltas',[]):
            meta=persisted[d['id']]['source_metadata']
            meta.update(d['changes']);meta['result_check_audit'].update(d['audit_append'])
        return True
    store=Store(rpc,lambda _:[],processing_rpc='psp_apply_processing_v2')
    task=dict(id='job',lease_owner='owner')
    with pytest.raises(RuntimeError,match='mid-chunk'):store.commit_result_chunks(task,payload)
    assert calls and not any(c['p_finish'] for c in calls)
    assert sum('outcomes' in a['source_metadata'] for a in persisted.values())==16
    proposed=deepcopy(originals)
    for d in payload['psp_amendment_metadata_deltas']:
        meta=proposed[d['id']]['source_metadata'];meta.update(d['changes']);meta['result_check_audit'].update(d['audit_append'])
    retry=compact_amendments({'psp_amendments':list(proposed.values()),**final},persisted)
    assert len(retry['psp_amendment_metadata_deltas'])==136
    resumed=[];store.rpc=lambda name,args:(resumed.append(args) or True)
    store.commit_result_chunks(task,retry)
    assert sum(c['p_finish'] for c in resumed)==1 and resumed[-1]['p_finish']
    assert all('history' in a['source_metadata']['result_check_audit'] for a in persisted.values())


def test_fixed_point_finishes_without_repeating_pass_b_or_regenerating_jobs():
    s=snapshot();store=memory(s);base_call=store.call;ran=[]
    def rpc(name,args):
        result=base_call(name,args)
        if name=='psp_apply_processing' and args['p_finish']:
            store.tables['psp_processing_jobs'][args['p_job']]['state']='completed'
        return result
    store.rpc=rpc
    worker=ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True)
    for _ in range(10):
        view={t:list(rows.values()) for t,rows in store.tables.items()}
        plan=manifest(view,campaign(s),NOW)
        for j in plan['new_jobs']:store.tables['psp_processing_jobs'][j['id']]=deepcopy(j)
        if not plan['runnable']:
            assert plan['complete'];break
        task=plan['runnable'][0]
        assert task['id'] not in ran
        ran.append(task['id']);task['lease_owner']='owner'
        task['state']='running';store.tables['psp_processing_jobs'][task['id']]=deepcopy(task)
        worker.result_handlers[task['job_type']](task)
    else:pytest.fail('Fixpoint did not terminate')
    assert len(ran)==3  # definition, committee result, final case reconciliation
    assert all(j['state']=='completed' for j in store.tables['psp_processing_jobs'].values())
    for a in store.tables['psp_amendments'].values():
        assert set(a['source_metadata']['result_checks'])=={'committee','plenary'}
        assert not any(c['state']=='PENDING PROCESSING' for c in a['source_metadata']['result_checks'].values())


def test_light_snapshot_manifest_matches_full_content_model():
    from test_light_snapshot import API
    from light_snapshot import capture,processing_view
    s=snapshot();api=API();api.tables.update(deepcopy(s))
    for v in api.tables['psp_document_versions']:
        v.setdefault('extracted_text','')
    for a in api.tables['psp_amendments']:
        a.setdefault('source_metadata',{}).setdefault('result_check_audit',{})
    from result_work import manifest
    expected=manifest(api.tables,campaign(s),NOW)
    observed=manifest(processing_view(capture(api),api),campaign(s),NOW)
    assert observed==expected


def test_c_transcript_uses_same_voting_and_conditional_handlers():
    from foundation_worker import Worker
    from test_pn_vote_sequence import test_real_1435_106_is_global_88521_not_whole_bill_107
    assert ResultWorker.discover_debate is Worker.discover_debate
    test_real_1435_106_is_global_88521_not_whole_bill_107()


def test_manifest_selects_explicit_dependencies_but_not_unrelated_jobs():
    s=snapshot();case=s['psp_cases'][0]['id']
    s['psp_processing_jobs']=[dict(id='history',case_id=case,scope_id='s',job_type='discover_case',
        state='pending',available_at=NOW,payload={}),dict(id='other',case_id='other-case',scope_id='s',
        job_type='discover_case',state='pending',available_at=NOW,payload={})]
    plan=manifest(s,campaign(s),NOW)
    ids={j['id'] for j in plan['runnable']}
    assert 'history' in ids and 'other' not in ids
    assert not any(j['job_type']==RESULT_CASE for j in plan['new_jobs'])


def test_prepare_persists_once_and_obeys_integer_rpc_contract():
    from result_maintenance import prepare
    s=snapshot();calls=[]
    def rpc(name,args):
        assert name=='psp_apply_discovery'
        batch=args['p_payload']['psp_processing_jobs'];calls.append(batch)
        s['psp_processing_jobs'].extend(deepcopy(batch));return len(batch)
    store=SimpleNamespace(rpc=rpc,read=lambda q:deepcopy(s['psp_processing_jobs']))
    view,plan=prepare(store,s,campaign(s),NOW)
    count=len(calls)
    prepare(store,view,campaign(s),NOW)
    assert len(calls)==count and not plan['new_jobs']


def test_incremental_manifest_matches_full_graph_and_backoff_wakes(monkeypatch):
    from result_work import refresh_manifest
    from result_maintenance import prepare
    s=snapshot();c=campaign(s);original=manifest(s,c,NOW)
    task=original['new_jobs'][0]
    s['psp_processing_jobs']=[{**task,'state':'retry','available_at':'2026-09-28T22:02:00+00:00'}]
    before=manifest(s,c,NOW)
    partial=refresh_manifest(original,s,c,NOW,{s['psp_cases'][0]['id']})
    assert partial==before
    # Simulate a durable snapshot with all producers already checkpointed.
    s['psp_processing_jobs'].extend(before['new_jobs'])
    initial=manifest(s,c,NOW)
    store=SimpleNamespace(_result_plan=initial,_result_asof=NOW,_result_dirty=set(),
        rpc=lambda *_:pytest.fail('No new job expected'))
    later='2026-09-28T22:03:00+00:00'
    _,updated=prepare(store,s,c,later)
    assert task['id'] in {j['id'] for j in updated['runnable']}
    assert updated==manifest(s,c,later)


def test_ambiguous_versions_are_review_not_arbitrary_result_choice():
    s=snapshot();v=deepcopy(s['psp_document_versions'][1]);v['id']='competing';v['content_sha256']='b'*64
    s['psp_document_versions'].append(v);store=memory(s)
    task=next(j for j in manifest(s,campaign(s),NOW)['new_jobs'] if j['job_type']==RESULT_DOCUMENT and j['payload']['role']=='REQUIRED_RESULT_SOURCE')
    task['lease_owner']='owner'
    ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True).reconstruct_result_document(task)
    assert not any(a['source_metadata'].get('outcomes') for a in store.tables['psp_amendments'].values())


def test_changed_procedure_revision_has_atomic_successor_and_audit(monkeypatch):
    s=snapshot()
    task=next(j for j in manifest(s,campaign(s),NOW)['new_jobs'] if j['job_type']==RESULT_DOCUMENT and j['payload']['role']=='REQUIRED_RESULT_SOURCE')
    task['lease_owner']='owner'
    s['psp_document_versions'][0]['content_sha256']='changed-procedure-hash'
    store=memory(s);writes=[]
    monkeypatch.setattr(store,'commit',lambda current,payload,finish=True:writes.append((payload,finish)))
    ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW).reconstruct_result_document(task)
    assert len(writes)==1 and writes[0][1]
    payload=writes[0][0];successor=payload['psp_processing_jobs'][0]
    assert successor['id']!=task['id'] and successor['payload']['source_context']['source_versions']
    assert payload['psp_document_versions'][0]['metadata']['result_work_audit'][task['id']]['replacement_job_id']==successor['id']
    assert 'psp_amendments' not in payload


def test_discovery_does_not_resend_unchanged_pn_audit(monkeypatch):
    s=snapshot();store=memory(s);store.processing_rpc='psp_apply_processing_v2'
    writes=[];monkeypatch.setattr(store,'commit',lambda current,payload,finish=True:writes.append(payload))
    ResultWorker(store,lambda _:None).commit(dict(id='history',case_id=s['psp_cases'][0]['id'],job_type='discover_case'),
        {'psp_amendments':deepcopy(s['psp_amendments'])})
    assert writes==[{'psp_amendments':[]}]


def test_existing_outcome_enrichment_keeps_fact_exact_and_conflict_stops(monkeypatch):
    s=snapshot();a=s['psp_amendments'][0]
    old=dict(venue='committee',state='committee_recommends_reject',link_state='verified',evidence={'source_url':'https://www.psp.cz/example'})
    a['source_metadata']['outcomes']=[old];store=memory(s)
    monkeypatch.setattr(store,'commit',lambda current,payload,finish=True:True)
    worker=ResultWorker(store,lambda _:None,follow_events=False)
    proposed=deepcopy(a);proposed['source_metadata']['outcomes'][0]['evidence']['procedure']={'label':'B1'}
    worker.commit(dict(id='j',job_type=RESULT_CASE),{'psp_amendments':[proposed]})
    assert proposed['source_metadata']['outcomes']==[old]
    proposed['source_metadata']['outcomes'][0]['state']='committee_recommends_accept'
    with pytest.raises(ValueError,match='replace existing outcome'):
        worker.commit(dict(id='j',job_type=RESULT_CASE),{'psp_amendments':[proposed]})


def test_maintenance_c_reaches_fixpoint_and_releases_without_extra_window(monkeypatch,tmp_path):
    import run_bulk_pass as r
    s=snapshot()
    s['psp_source_references']=[]
    s['psp_source_links']=[dict(id='link'+v['id'],version_id=v['id']) for v in s['psp_document_versions']]
    store=memory(s);base_call=store.call;leases=[];snapshots=[];claims=[]
    def rpc(name,args):
        if name=='psp_apply_discovery':
            for j in args['p_payload']['psp_processing_jobs']:store.tables['psp_processing_jobs'].setdefault(j['id'],deepcopy(j))
            return len(args['p_payload']['psp_processing_jobs'])
        if name=='psp_claim_scoped_job':
            task=store.tables['psp_processing_jobs'][args['p_ids'][0]]
            assert task['state']=='pending';claims.append(task['id'])
            task.update(state='running',lease_owner=args['p_owner']);return [deepcopy(task)]
        result=base_call(name,args)
        if name=='psp_apply_processing' and args['p_finish']:store.tables['psp_processing_jobs'][args['p_job']]['state']='completed'
        return result
    store.rpc=rpc
    def snap(_):
        snapshots.append(True)
        if len(snapshots)>2:pytest.fail('Extra empty processing window')
        return {t:deepcopy(list(v.values())) for t,v in store.tables.items()}
    monkeypatch.setattr(r,'snapshot',snap)
    monkeypatch.setattr(r,'CachedStore',lambda _:store)
    monkeypatch.setattr(r,'inventory',lambda *_:[dict(id=d['id'],extracted=True,interpreted=True,blocked=False) for d in s['psp_documents']])
    monkeypatch.setattr(r,'verify_integrity',lambda *a,**k:{'pass':True})
    # Keep a fixed clock in the real result handlers for repeatable fixtures.
    monkeypatch.setattr(r,'worker_for',lambda phase,store,fetch,**kw:ResultWorker(store,fetch,now=lambda:NOW,follow_events=True,max_jobs=1))
    api=SimpleNamespace(rpc=lambda name,args:(leases.append(name) or True))
    report=r.run(api,campaign(s),'C',lambda _:pytest.fail('network'),None,tmp_path/'report.json',light_snapshots=False)
    assert report['result_completion']['complete']
    assert report['stop_reason']=='result_scope_complete'
    assert leases==['acquire_sync_lease','release_sync_lease'] and len(snapshots)==2
    assert len(claims)==len(set(claims))==3
    assert all(j['state']=='completed' for j in store.tables['psp_processing_jobs'].values())
