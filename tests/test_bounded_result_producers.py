from copy import deepcopy
import hashlib
import pytest
import result_completion as result
from result_work import manifest, RESULT_DOCUMENT, RESULT_CASE
from phase_review import review_evidence_fingerprint
from test_result_completion import snapshot, campaign, memory, NOW


def fixture(monkeypatch):
    data=snapshot();case=data['psp_cases'][0];case['metadata_hash']='sealed'
    task=next(j for j in manifest(data,campaign(data),NOW)['new_jobs']
              if j['job_type']==RESULT_DOCUMENT and j['payload']['role']=='REQUIRED_RESULT_SOURCE')
    task.update(state='running',lease_owner='test',case_id=case['id'])
    version=next(v for v in data['psp_document_versions'] if v['id']==task['payload']['version_id'])
    for a in data['psp_amendments']:
        a['source_metadata']['result_checks']={'committee':{},'plenary':{'state':'PENDING PROCESSING','keep':True}}
    target=data['psp_amendments'][0]
    stage=dict(producers=[dict(job_id=task['id'],revision_current=True,held=False,role='REQUIRED_RESULT_SOURCE',
        input_version=task['input_version'],case_id=case['id'],document_id=task['document_id'],version_id=version['id'],
        content_sha256=version['content_sha256'])],case_metadata_hashes={case['id']:'sealed'},source_date_conflicts=[],
        targets=[dict(amendment_id=target['id'],case_id=case['id'],venue='committee',expected_fingerprint=None,
                      expected_evidence_fingerprint=review_evidence_fingerprint({}))])
    stage['producers'][0]['extracted_text_sha256']=hashlib.sha256(version['extracted_text'].encode()).hexdigest()
    monkeypatch.setattr(result,'producer_stage',lambda:deepcopy(stage))
    data['psp_processing_jobs']=[deepcopy(task)]
    store=memory(data)
    worker=result.ResultWorker(store,lambda _:pytest.fail('No source requests'),now=lambda:NOW,follow_events=True)
    return data,stage,task,store,worker


def test_stored_producer_records_pn_fact_without_false_phase_completion(monkeypatch):
    data,stage,task,store,worker=fixture(monkeypatch);before=deepcopy(data)
    worker.reconstruct_bounded_producer(task)
    changed=store.tables['psp_amendments'][data['psp_amendments'][0]['id']]
    assert changed['source_metadata']['outcomes'][0]['state']=='committee_recommends_reject'
    assert changed['source_metadata']['outcomes'][0]['evidence']
    assert changed['source_metadata']['result_checks']['committee']['state']=='PENDING PROCESSING'
    assert changed['source_metadata']['result_checks']['plenary']==before['psp_amendments'][0]['source_metadata']['result_checks']['plenary']
    other=data['psp_amendments'][1]
    assert store.tables['psp_amendments'][other['id']]==other
    assert not getattr(worker,'_producer_context',None)
    assert all(not c['p_payload'].get('psp_processing_jobs') for c in store.commits)


@pytest.mark.parametrize('drift',['hash','unreadable','empty_text','text','case','revision','held','obsolete','review','completed','phase'])
def test_changed_or_blocked_input_stops_before_commit(monkeypatch,drift):
    data,stage,task,store,worker=fixture(monkeypatch)
    version=store.tables['psp_document_versions'][task['payload']['version_id']]
    if drift=='hash':version['content_sha256']='different'
    if drift=='unreadable':version['extraction_state']='unread'
    if drift=='empty_text':version['extracted_text']=''
    if drift=='text':version['extracted_text']+=' changed'
    if drift=='case':store.tables['psp_cases'][task['case_id']]['metadata_hash']='changed'
    if drift=='revision':task['input_version']='different'
    if drift=='held':stage['producers'][0]['held']=True
    if drift=='obsolete':stage['producers'][0]['revision_current']=False
    if drift=='review':stage['producers'][0]['role']='REVIEW_REQUIRED'
    if drift=='completed':task['state']='completed'
    if drift=='phase':store.tables['psp_amendments'][data['psp_amendments'][0]['id']]['source_metadata']['result_checks']['committee']={'state':'changed'}
    with pytest.raises(ValueError):worker.reconstruct_bounded_producer(task)
    assert not store.commits


def test_unapproved_descendants_are_recorded_but_not_enqueued(monkeypatch):
    data,stage,task,store,worker=fixture(monkeypatch)
    original=worker.result_document_payload
    def payload(*args):
        value=original(*args)
        value['psp_processing_jobs']=[dict(id='unapproved',job_type='discover_debate')]
        return value
    monkeypatch.setattr(worker,'result_document_payload',payload)
    worker.reconstruct_bounded_producer(task)
    assert 'unapproved' not in store.tables['psp_processing_jobs']
    meta=store.tables['psp_document_versions'][task['payload']['version_id']]['metadata']
    assert meta['bounded_result_deferred_jobs']['enqueued'] is False


def test_own_stage_replay_is_idempotent_and_restores_worker(monkeypatch):
    data,stage,task,store,worker=fixture(monkeypatch)
    worker.reconstruct_bounded_producer(task)
    before=deepcopy(store.tables['psp_amendments'])
    worker.reconstruct_bounded_producer(task)
    assert store.tables['psp_amendments']==before
    assert not getattr(worker,'_producer_context',None)


def test_existing_claim_loop_receives_only_sealed_producer_ids(monkeypatch):
    data,stage,task,store,worker=fixture(monkeypatch)
    stage['limits']={'source_jobs':1}
    prior=worker.result_handlers
    def run(**kwargs):
        assert kwargs=={'job_ids':[task['id']],'stop_on_technical':True}
        assert set(worker.result_handlers)=={RESULT_DOCUMENT}
        worker.result_handlers[RESULT_DOCUMENT](task)
        assert kwargs['job_ids']==[]
        with pytest.raises(ValueError,match='repeated'):worker.result_handlers[RESULT_DOCUMENT](task)
        return {'processed':0}
    monkeypatch.setattr(worker,'run',run)
    assert worker.run_bounded_producers()=={'processed':0}
    assert worker.result_handlers is prior


def test_sealed_roster_and_budget():
    stage=result.producer_stage()
    assert len(stage['producers'])==33 and len(stage['targets'])==87
    ready=[p for p in stage['producers'] if p['revision_current'] and p['role']!='REVIEW_REQUIRED']
    assert len(ready)==11 and len({p['case_id'] for p in ready})==6
    assert stage['budget']['total_after']==1476+6+6+16+36==1540
    assert stage['production_activation_authorized'] is False
