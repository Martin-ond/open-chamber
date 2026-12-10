from copy import deepcopy
from unittest.mock import Mock
import pytest
import phase_review as phase
import result_completion as result
from foundation_identity import stable_key
from foundation_worker import job
from result_work import RESULT_CASE
from test_result_completion import snapshot, memory, NOW


def example(monkeypatch,conflict=False,missing=False):
    data=snapshot();case=data['psp_cases'][0];case['metadata_hash']='current-case'
    first,other=data['psp_amendments'];target=(first['id'],'committee')
    old=dict(state='PENDING PROCESSING',review_version=phase.REVIEW_VERSION,sources={},inspections={},
        pending_jobs=[],blocked_jobs=[],source_inventory_complete=False,source_review_complete=False)
    old['input_fingerprint']=stable_key(phase.REVIEW_VERSION,old)
    for a in data['psp_amendments']:
        a['source_metadata']={'result_checks':{'committee':deepcopy(old),'plenary':{'state':'VERIFIED RESULT','keep':'original'}}}
    if missing:del first['source_metadata']['result_checks']['committee']
    legacy=job('existing-scope','case',case['id'],'discover_case','old-case',NOW)
    legacy['state']='blocked';legacy['last_error_code']='stale_case_input'
    completed=job('existing-scope','document',data['psp_documents'][0]['id'],'extract_document','old-input',NOW)
    completed['state']='completed';completed['completed_at']=NOW
    data['psp_processing_jobs']=[legacy,completed]
    stage=dict(case_metadata_hashes={case['id']:case['metadata_hash']},targets=[dict(amendment_id=first['id'],
        case_id=case['id'],venue='committee',expected_fingerprint=None if missing else old['input_fingerprint'],
        expected_evidence_fingerprint=phase.review_evidence_fingerprint(None if missing else old))],source_date_conflicts=[],budget={})
    if conflict:
        doc=data['psp_documents'][1];version=next(v for v in data['psp_document_versions'] if v['document_id']==doc['id'])
        event=data['psp_parliamentary_events'][0]
        stage['source_date_conflicts']=[dict(document_id=doc['id'],version_id=version['id'],content_sha256=version['content_sha256'],
            document_adoption_date='2026-09-01',canonical_events=[dict(id=event['id'],occurred_on=event.get('occurred_on'))],reason='conflicting_resolution_dates')]
    monkeypatch.setattr(result,'phase_review_stage',lambda:deepcopy(stage))
    return data,stage,target


def context(data,stage):
    return result.phase_review_context(stage,data['psp_cases'][0],data['psp_amendments'],data['psp_document_versions'],
        {e['id']:e for e in data['psp_parliamentary_events']})


def project(data,ctx):
    docs={d['id']:d for d in data['psp_documents']};events={e['id']:e for e in data['psp_parliamentary_events']}
    changes=phase.reconcile(data['psp_amendments'],docs,{},events,data['psp_event_documents'],data['psp_processing_jobs'],[],NOW,
        case_event_ids=events,case=data['psp_cases'][0],planning_only=True,review_context=ctx)
    current={a['id']:deepcopy(a) for a in data['psp_amendments']};current.update({a['id']:a for a in changes})
    return result.finalize_checks(list(current.values()),docs,events,data['psp_processing_jobs'],NOW,planning_only=True,review_context=ctx)


def test_only_explicit_scope_omits_proven_obsolete_producers(monkeypatch):
    data,stage,target=example(monkeypatch);before=deepcopy(data)
    ctx=context(data,stage);rows=project(data,ctx)
    check=rows[0]['source_metadata']['result_checks']['committee']
    assert check['excluded_obsolete_producers'][0]['job_id']==data['psp_processing_jobs'][0]['id']
    assert check['excluded_obsolete_producers'][0]['preserved_state']=='blocked'
    assert rows[0]['source_metadata']['result_checks']['plenary']==before['psp_amendments'][0]['source_metadata']['result_checks']['plenary']
    assert len(rows)==1 and rows[0]['id']==target[0] and data==before
    assert check['state'] not in ('VERIFIED RESULT','CHECKED / UNVERIFIABLE','NOT YET DECIDED')
    legacy=project(data,None)
    assert data['psp_processing_jobs'][0]['id'] in legacy[0]['source_metadata']['result_checks']['committee']['blocked_jobs']


@pytest.mark.parametrize('variant',['running','current','unknown_watchdog','missing_revision'])
def test_running_current_and_unproven_revision_dependencies_remain(variant,monkeypatch):
    data,stage,_=example(monkeypatch);task=data['psp_processing_jobs'][0]
    if variant=='running':task['state']='running'
    elif variant=='current':task['input_version']='current-case'
    elif variant=='unknown_watchdog':task['payload']={'reason':'bounded_active_case_watchdog'}
    else:task['input_version']=None
    kept,excluded=phase.current_review_dependencies([task],data['psp_cases'][0])
    assert kept==[task] and excluded==[]


def test_dates_and_versions_are_reviewed_not_rewritten(monkeypatch):
    data,stage,_=example(monkeypatch,conflict=True);before=deepcopy(data)
    rows=project(data,context(data,stage));check=rows[0]['source_metadata']['result_checks']['committee']
    assert check['state']=='REVIEW REQUIRED' and check['reason']=='source_date_conflict_requires_review'
    assert check['source_review_conflicts']==stage['source_date_conflicts']
    assert check['source_inventory_complete'] is False and check['source_review_complete'] is False
    assert data==before


@pytest.mark.parametrize('drift',['case','phase','source','attempted_marker','version','canonical_date'])
def test_changed_stage_evidence_stops_without_writes(drift,monkeypatch):
    data,stage,_=example(monkeypatch,conflict=True)
    c=data['psp_amendments'][0]['source_metadata']['result_checks']['committee']
    if drift=='case':data['psp_cases'][0]['metadata_hash']='different'
    elif drift=='phase':c['input_fingerprint']='different'
    elif drift=='source':c['sources']={'unapproved':{'source_url':'https://www.psp.cz/new'}}
    elif drift=='attempted_marker':
        c.update(bounded_review_stage_sha256=result.PHASE_REVIEW_SHA,bounded_review_original_fingerprint=c['input_fingerprint'],state='CHECKED / UNVERIFIABLE')
    elif drift=='version':data['psp_document_versions'][1]['content_sha256']='different'
    else:data['psp_parliamentary_events'][0]['occurred_on']='2026-10-01'
    with pytest.raises(ValueError):context(data,stage)


def test_projection_is_idempotent_with_own_stage_witness(monkeypatch):
    data,stage,_=example(monkeypatch,conflict=True)
    first=project(data,context(data,stage))
    data['psp_amendments'][0]=deepcopy(first[0])
    second=project(data,context(data,stage))
    assert second==first


@pytest.mark.parametrize('missing',[False,True])
def test_existing_worker_commits_only_selected_phase_and_preserves_history(monkeypatch,missing):
    data,stage,target=example(monkeypatch,missing=missing);store=memory(data)
    previous=deepcopy(store.tables);case=data['psp_cases'][0]['id']
    worker=result.ResultWorker(store,lambda _:pytest.fail('Stored review must not fetch'),now=lambda:NOW)
    task=dict(id='bounded-finalizer',scope_id='existing-scope',job_type=RESULT_CASE,case_id=case,lease_owner='owner',
        payload=dict(result_only=True,review_stage_sha256=result.PHASE_REVIEW_SHA))
    worker.reconcile_result_case(task)
    assert store.commits and worker._phase_review_context is None
    for args in store.commits:
        assert {a['id'] for a in args['p_payload'].get('psp_amendments',[])}<={target[0]}
        assert not any(k in args['p_payload'] for k in ('psp_parliamentary_events','psp_document_versions','psp_cases','psp_documents'))
    assert store.tables['psp_processing_jobs']==previous['psp_processing_jobs']
    assert store.tables['psp_amendments'][data['psp_amendments'][1]['id']]==previous['psp_amendments'][data['psp_amendments'][1]['id']]
    assert store.tables['psp_amendments'][target[0]]['source_metadata']['result_checks']['plenary']==previous['psp_amendments'][target[0]]['source_metadata']['result_checks']['plenary']


def test_scope_proof_cannot_authorize_another_worker_operation(monkeypatch):
    data,stage,_=example(monkeypatch);store=memory(data)
    worker=result.ResultWorker(store,lambda _:pytest.fail('No fetch'),now=lambda:NOW)
    with pytest.raises(ValueError,match='other processing'):
        worker.commit(dict(job_type='extract_document',payload={'review_stage_sha256':result.PHASE_REVIEW_SHA}),{})
    assert store.commits==[]


def test_pinned_real_stage_scope_and_budget():
    stage=result.phase_review_stage()
    assert len(stage['targets'])==653 and len(stage['case_metadata_hashes'])==18
    assert len({(t['amendment_id'],t['venue']) for t in stage['targets']})==653
    assert len(stage['source_date_conflicts'])==19 and len(stage['separate_source_preparation'])==3
    assert stage['preserved']==dict(completed=1545,input_hold=156,ocr_blocked=108,source_exceptions=27)
    budget=stage['budget']
    assert sum(budget[k] for k in ('linux_ci_reserve','main_ci_reserve','backup_restore_reserve','bounded_result_run_reserve'))==64
    assert budget['incoming_reservation']+64==1540<=budget['existing_planning_cap']<budget['absolute_cap']


def test_source_preparation_is_exact_and_never_an_automatic_dispatch(monkeypatch):
    data,stage,_=example(monkeypatch)
    doc=data['psp_documents'][0];doc['source_metadata']['document_url']='https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct=246&ct1=2'
    url='https://www.psp.cz/eknih/2025ps/stenprot/031schuz/31-2.html#q168'
    source_job=job('existing-scope','document',doc['id'],'discover_document',doc['metadata_hash'],NOW)
    transcript=job('existing-scope','case',doc['case_id'],'discover_debate','debate-revision',NOW,{'url':url})
    data['psp_processing_jobs'] += [source_job,transcript]
    stage['separate_source_preparation']=[dict(document_id=doc['id'],source_url=doc['source_metadata']['document_url'],purpose='bounded_existing_document_discovery_no_ocr'),
        dict(case_id=doc['case_id'],source_url=url,purpose='resolve_exact_third_reading_transcript_not_whole_day'),
        dict(case_id=doc['case_id'],source_url='https://www.psp.cz/sqw/historie.sqw?o=10&t=246',purpose='fresh_pn_specific_future_phase_evidence_no_outcome_inference')]
    before=deepcopy(data)
    plan=result.bounded_phase_review_plan(data,NOW)
    assert data==before and plan['production_activation_authorized'] is False
    assert plan['safe_evidence_closures']==0 and plan['standalone_finalizer_dispatch_recommended'] is False
    assert len(plan['separate_source_preparation'])==3
    assert plan['separate_source_preparation'][0]['existing_job_ids']==[source_job['id']]
    assert plan['separate_source_preparation'][1]['existing_job_ids']==[transcript['id']]
    assert plan['separate_source_preparation'][2]['can_infer_completed_vote'] is False
    assert all(p['execution_authorized'] is False for p in plan['separate_source_preparation'])
    doc['source_metadata']['document_url']='https://www.psp.cz/changed'
    with pytest.raises(ValueError,match='binding'):result.bounded_phase_review_plan(data,NOW)


def test_pinned_stage_corruption_is_rejected_before_execution(tmp_path,monkeypatch):
    path=tmp_path/'stage.json';path.write_text('{}',encoding='utf8')
    monkeypatch.setattr(result,'PHASE_REVIEW_STAGE',str(path))
    with pytest.raises(ValueError,match='changed'):result.phase_review_stage()
