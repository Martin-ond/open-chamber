"""Real parsers, interrupted delta writes, then the existing case finalizer."""
from copy import deepcopy
import json
import pytest
from result_completion import ResultWorker
from result_work import RESULT_CASE, RESULT_DOCUMENT, assemble, document_task, position_role, manifest
from test_foundation_worker import Memory
from test_pn83_67_result_mapping import BASE, COMMITTEE, NOW


def committee_store():
    case='psp:10:print:67'
    doc=dict(id=case+':document:13',case_id=case,category='positions',document_kind='print_document')
    version=dict(id='version67-13',document_id=doc['id'],extraction_state='read',media_type='application/pdf',
        content_sha256='8b14a5172f2bfe6d7a780662d813566dbaa00163f9e9322085c307baf82defe4',
        extracted_text=(BASE/'committee67-13.txt').read_text(encoding='utf8'),metadata=dict(source_url=COMMITTEE))
    event=dict(id='committee-event',body_id='psp:body-page:3500',body_name='committee',
               change_type='guarantor_position',occurred_on=None,metadata={})
    amendments=[]
    for n,sd in enumerate(json.loads((BASE/'st67-sd-identities.json').read_text())):
        amendments.append(dict(id='pn'+sd,sd_no=sd,case_id=case,submitted_on='2026-06-01',source_metadata=dict(
            result_checks={v:dict(state='PENDING PROCESSING',input_fingerprint='old',pending_jobs=['dependency'])
                           for v in ('committee','plenary')},
            result_check_audit={'historical':{'previous':{'preserved':sd}}} if n<113 else {})))
    store=Memory();store.processing_rpc='psp_apply_processing_v2'
    store.tables=dict(psp_documents={doc['id']:doc},psp_document_versions={version['id']:version},
        psp_amendments={a['id']:a for a in amendments},psp_parliamentary_events={event['id']:event},
        psp_event_documents={'r':dict(document_id=doc['id'],event_id=event['id'],relationship='output')})
    role,reason=position_role(doc,[event],[version])
    task=document_task(case+':amendments',doc,version,role,reason,[event],{doc['id']:doc},[version],NOW)
    task['lease_owner']='owner'
    return store,task


def delta_rpc(store, *, fail_after=None):
    """Use the production Store batching; emulate only the SQL CAS transaction."""
    confirmed=[]
    def rpc(name,args):
        payload=args['p_payload'];deltas=payload.get('psp_amendment_metadata_deltas',[])
        if deltas and fail_after is not None and len(confirmed)>=fail_after:
            raise RuntimeError('Processing budget exhausted')
        for d in deltas:
            meta=store.tables['psp_amendments'][d['id']]['source_metadata']
            for key,expected in d['expected'].items():
                assert (key in meta)==expected['present'] and meta.get(key)==expected['value']
        for d in deltas:
            meta=store.tables['psp_amendments'][d['id']]['source_metadata']
            meta.update(deepcopy(d['changes']))
            meta.setdefault('result_check_audit',{})
            for key,value in d['audit_append'].items():
                assert key not in meta['result_check_audit'] or meta['result_check_audit'][key]==value
                meta['result_check_audit'][key]=deepcopy(value)
            confirmed.append(d['id'])
        for table,rows in payload.items():
            if table=='psp_amendment_metadata_deltas':continue
            for row in rows:
                key=row.get('id') or str(sorted(row.items()))
                prior=store.tables.setdefault(table,{}).get(key,{})
                store.tables[table][key]={**prior,**deepcopy(row)}
                for field in ('metadata','source_metadata'):
                    if field in row:
                        store.tables[table][key][field]={**prior.get(field,{}),**deepcopy(row[field])}
        store.commits.append(deepcopy(args))
        return True
    store.rpc=rpc
    return confirmed


def source(worker,task):
    worker.reconstruct_result_document(task)


def open_source_plan(store,case):
    """Keep an independent canonical transcript and its producer open."""
    store.tables.setdefault('psp_cases',{}).setdefault(case,dict(id=case,source_metadata={}))['processing_scope']='active'
    pending=dict(id='unfinished-transcript',case_id=case,scope_id=case+':amendments',
        job_type='discover_debate',state='pending',available_at=NOW,input_version='original',
        payload=dict(url='https://www.psp.cz/eknih/2025ps/stenprot/unfinished.htm'))
    store.tables.setdefault('psp_processing_jobs',{})[pending['id']]=pending
    store.tables.setdefault('psp_parliamentary_events',{})['unfinished-event']=dict(
        id='unfinished-event',metadata=dict(evidence=dict(debate_url=pending['payload']['url'])))
    links=store.tables.setdefault('psp_event_cases',{})
    for identity in store.tables['psp_parliamentary_events']:
        links[identity]=dict(case_id=case,event_id=identity)
    for doc in store.tables.get('psp_documents',{}).values():doc.setdefault('metadata_hash','unchanged')
    view={t:list(store.tables.get(t,{}).values()) for t in (
        'psp_cases','psp_documents','psp_document_versions','psp_amendments',
        'psp_parliamentary_events','psp_event_cases','psp_event_documents',
        'psp_processing_jobs','psp_coverage_checks','psp_coverage_scopes')}
    # Campaign case identity; no extra document or source is synthesized in DB.
    plan=manifest(view,dict(documents=[dict(case_id=case)]),NOW)
    assert pending in plan['runnable'] and not plan['complete']
    return plan


def test_real_committee_partial_retry_finishes_then_reconciliation(monkeypatch):
    store,task=committee_store();before=deepcopy(store.tables['psp_amendments'])
    first=delta_rpc(store,fail_after=8)
    worker=ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True)
    # A source job must not invoke case reconciliation, even after partial writes.
    import phase_review
    reconcile=phase_review.reconcile
    monkeypatch.setattr(phase_review,'reconcile',lambda *a,**k:pytest.fail('source reconciled the case'))
    with pytest.raises(RuntimeError,match='budget exhausted'):source(worker,task)
    assert len(first)==8 and not any(c['p_finish'] for c in store.commits)
    retry=delta_rpc(store)
    worker.now=lambda:'2026-10-11T13:00:00Z'
    task['payload']['state_entered_at']='retry-clock'
    source(worker,task)
    assert len(retry)==144 and not set(first)&set(retry)
    assert store.commits[-1]['p_finish']
    rows=store.tables['psp_amendments']
    assert len(rows)==152
    assert all(a['source_metadata']['result_checks']['committee']['state']=='PENDING PROCESSING' for a in rows.values())
    assert sum(bool(a['source_metadata'].get('outcomes')) for a in rows.values())==122
    assert all(a['source_metadata']['result_checks']['plenary']==before[i]['source_metadata']['result_checks']['plenary'] for i,a in rows.items())
    stable=deepcopy(rows);replay=delta_rpc(store);source(worker,task)
    assert replay==[] and rows==stable
    monkeypatch.setattr(phase_review,'reconcile',reconcile)
    # Unconfirmed or conflicting facts never unlock early reconciliation.
    saved=deepcopy(rows)
    for a in rows.values():
        for outcome in a['source_metadata'].get('outcomes',[]):outcome['link_state']='candidate'
    assert not any(j['job_type']==RESULT_CASE for j in open_source_plan(store,'psp:10:print:67')['new_jobs'])
    rows.clear();rows.update(deepcopy(saved))
    outcome=next(a['source_metadata']['outcomes'][0] for a in rows.values() if a['source_metadata'].get('outcomes'))
    outcome['body_id']='PSP'
    with pytest.raises(ValueError,match='Verified result evidence conflict'):
        open_source_plan(store,'psp:10:print:67')
    rows.clear();rows.update(saved)
    plan=open_source_plan(store,'psp:10:print:67')
    scheduled=[j for j in plan['runnable'] if j['job_type']==RESULT_CASE]
    assert len(scheduled)==1
    assert scheduled==[j for j in open_source_plan(store,'psp:10:print:67')['runnable'] if j['job_type']==RESULT_CASE]
    finalizer={**scheduled[0],'lease_owner':'owner'}
    delta_rpc(store);worker.reconcile_result_case(finalizer)
    assert store.commits[-1]['p_finish']
    assert sum(a['source_metadata']['result_checks']['committee']['state']=='VERIFIED RESULT' for a in rows.values())==122
    assert all(a['source_metadata']['result_checks']['plenary']['state']!='VERIFIED RESULT' for a in rows.values())
    for identity,old in before.items():
        for key,value in old['source_metadata']['result_check_audit'].items():
            assert rows[identity]['source_metadata']['result_check_audit'][key]==value
    stable=deepcopy(rows);replay=delta_rpc(store);worker.reconcile_result_case(finalizer)
    assert replay==[] and rows==stable
    plan=open_source_plan(store,'psp:10:print:67')
    assert not any(j['job_type']==RESULT_CASE for j in plan['new_jobs'])
    assert store.tables['psp_processing_jobs']['unfinished-transcript']['state']=='pending'


@pytest.mark.parametrize('change',['hash','parser'])
def test_changed_semantic_input_reinspected(change,monkeypatch):
    store,task=committee_store();delta_rpc(store)
    worker=ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True)
    source(worker,task)
    if change=='hash':store.tables['psp_document_versions']['version67-13']['content_sha256']='changed'
    else:
        monkeypatch.setattr('foundation_worker.INTERPRETER','new-parser')
        monkeypatch.setattr('result_work.INTERPRETER','new-parser')
    changed=delta_rpc(store);source(worker,task)
    assert changed==[]  # stale task can only persist its exact successor
    replacement=next(iter(store.tables['psp_processing_jobs'].values()))
    assert replacement['input_version']!=task['input_version']
    source(worker,{**replacement,'lease_owner':'owner'})
    assert len(changed)==152  # every inspected PN, no stale inspection reuse
    assert not any(a['source_metadata']['result_checks']['committee']['state']=='VERIFIED RESULT'
                   for a in store.tables['psp_amendments'].values())


def test_ready_documents_precede_transcripts_and_case_heads_rotate():
    from run_bulk_pass import result_candidate
    jobs=[dict(id=identity,case_id=case,job_type=kind,state='pending',available_at=NOW,
               payload=dict(role='REQUIRED_RESULT_SOURCE')) for identity,case,kind in
          [('transcript','large','discover_debate'),('document','large',RESULT_DOCUMENT),
           ('other','small',RESULT_DOCUMENT)]]
    view=dict(psp_documents=[],psp_processing_jobs=jobs,psp_amendments=[],psp_event_cases=[])
    plan=assemble(view,NOW,['large','small'],[],[],[],jobs,[])
    assert [j['id'] for j in plan['runnable']]==['document','other','transcript']
    assert result_candidate(plan['runnable'],view,{},0)[0]['id']=='document'
    assert result_candidate(plan['runnable'],view,{'jobs':[dict(case_id='large')]},0)[0]['id']=='other'
    assert set(j['id'] for j in plan['jobs'])==set(j['id'] for j in jobs)
    # Rotate types among eligible case heads, never move a later dependency
    # ahead of its own case head merely because its handler was used less.
    remaining=[j for j in plan['runnable'] if j['id']!='document']
    assert result_candidate(remaining,view,{'jobs':[dict(case_id='finished',job_type=RESULT_DOCUMENT)]},0)[0]['id']=='transcript'
    assert result_candidate(plan['runnable'],view,{'jobs':[dict(case_id='finished',job_type=RESULT_DOCUMENT)]},0)[0]['id']=='document'
