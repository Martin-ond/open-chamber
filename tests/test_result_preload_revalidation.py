from copy import deepcopy
import json
from pathlib import Path
import time
import pytest
from result_completion import ResultWorker, preserve_outcome_evidence
from metadata_delta import contains_evidence
from foundation_store import source_row
from test_result_evidence_boundary import committee_store, NOW
from test_transcript_read_context import ContextAPI
from bootstrap_io import CachedStore


CASES=json.loads((Path(__file__).parent/'fixtures/result-outcome-revalidation.json').read_text())


def proof_payload(new):
    ref=source_row(new['evidence']['source_url'],'plenary_transcript','parser',NOW)
    ref['source_metadata']['content_sha256']='5d5b5cdd5718c425608e80b3d65d3f4fbae86bbd0b9c2b6ea591577a0a621b3d'
    return dict(psp_parliamentary_events=[dict(id=new['canonical_event_id'],metadata=dict(outcome=new['state']))],
                psp_source_references=[ref])


@pytest.mark.parametrize('case',CASES,ids=lambda r:r['pn'])
def test_exact_production_evidence_revalidation_lossless_idempotent(case):
    old,new=deepcopy(case['old']),deepcopy(case['proposed'][0])
    payload=proof_payload(new)
    merged=preserve_outcome_evidence(old,new,payload)
    assert merged is not None and contains_evidence(merged,old)
    assert merged==old  # Final integrity audit requires exact old membership.
    assert payload==proof_payload(new)  # Fresh source proof is not rewritten.
    assert preserve_outcome_evidence(merged,new,payload)==merged
    payload['psp_source_references'][0]['last_verified_at']='later'
    assert preserve_outcome_evidence(merged,new,payload)==merged


@pytest.mark.parametrize('field,value',[('state','adopted'),('canonical_event_id','wrong'),
    ('label','wrong'),('vote_id','wrong'),('group_vote',True)])
def test_changed_fact_never_merged(field,value):
    old=deepcopy(CASES[0]['old']);new=deepcopy(CASES[0]['proposed'][0]);new[field]=value
    assert preserve_outcome_evidence(old,new,proof_payload(new)) is None


def test_changed_counts_source_or_missing_source_proof_denied():
    old=deepcopy(CASES[0]['old']);new=deepcopy(CASES[0]['proposed'][0])
    for mutation in ('count','source','missing'):
        candidate=deepcopy(new);payload=proof_payload(candidate)
        if mutation=='count':candidate['evidence']['vote_result']['yes']=99
        elif mutation=='source':candidate['evidence']['source_url']='https://wrong.invalid/'
        else:payload['psp_source_references']=[]
        assert preserve_outcome_evidence(old,candidate,payload) is None


@pytest.mark.parametrize('conflict',[False,True])
def test_worker_preserves_exact_outcome_for_final_audit(monkeypatch,conflict):
    from test_foundation_worker import Memory
    from foundation_worker import Worker
    from result_maintenance import verify_pass_c
    old=deepcopy(CASES[0]['old']);new=deepcopy(CASES[0]['proposed'][0])
    if conflict:new['state']='adopted'
    original=dict(id='pn',case_id='case',source_metadata=dict(outcomes=[old],result_checks={}))
    store=Memory();store.processing_rpc='psp_apply_processing_v2'
    store.tables={'psp_amendments':{'pn':deepcopy(original)}}
    payload=proof_payload(new)
    payload['psp_amendments']=[{**original,'source_metadata':{'outcomes':[new]}}]
    captured=[]
    monkeypatch.setattr(Worker,'commit',lambda self,current,payload,finish=True:captured.append(payload))
    task=dict(id='job',job_type='discover_debate',case_id='case')
    worker=ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW)
    if conflict:
        with pytest.raises(ValueError,match='replace existing outcome evidence'):worker.commit(task,payload)
        assert not captured
        return
    worker.commit(task,payload)
    assert not captured[0].get('psp_amendment_metadata_deltas')
    assert captured[0]['psp_source_references']==proof_payload(new)['psp_source_references']
    before=dict(psp_document_versions=[],psp_processing_jobs=[],psp_amendments=[original],psp_documents=[])
    assert verify_pass_c(before,{**before,'psp_amendments':payload['psp_amendments']},{'documents':[]})['prior_outcomes_preserved']


def test_real_document_preparation_preload_same_plan_no_heavy_history_reads():
    memory,task=committee_store()
    plans=[];measurements=[]
    for enabled in (False,True):
        api=ContextAPI();api.tables={t:list(deepcopy(rows).values()) for t,rows in memory.tables.items()}
        api.tables['psp_coverage_scopes']=[]
        api.tables['psp_processing_jobs']=[]
        store=CachedStore(api);store.heavy_reuse=True
        if not enabled:store.prepare_transcript=lambda _:None
        worker=ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW)
        payloads=[]
        worker.commit=lambda current,payload:payloads.append(payload)
        started=time.perf_counter();worker.reconstruct_result_document(deepcopy(task))
        elapsed=time.perf_counter()-started
        # Compare every field, including the original history. Materialize only
        # in the comparison harness, after measuring preparation requests.
        measurements.append(dict(preload=enabled,calls=api.calls,bytes=api.bytes,seconds=elapsed))
        from transcript_read_context import AuditHistory
        def plain(v):
            if isinstance(v,(dict,AuditHistory)):return {k:plain(x) for k,x in v.items()}
            if isinstance(v,list):return [plain(x) for x in v]
            return v
        assert not api.full
        plans.append(plain(payloads))
    assert plans[0]==plans[1]
    assert measurements[1]['calls']<measurements[0]['calls']/2
    print(json.dumps(measurements))
