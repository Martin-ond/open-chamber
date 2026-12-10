from copy import deepcopy
import pytest
from result_local_work import independent_document
from result_work import manifest, refresh_manifest
from run_bulk_pass import result_candidate
from test_result_local_work import local_case, execute
from test_result_completion import campaign, NOW


def network_head(case, kind='discover_debate', identity='network'):
    return dict(id=identity,case_id=case,job_type=kind,state='pending',
                enqueued_at='2026-01-01T00:00:00Z',available_at='2026-01-01T00:00:00Z',payload={})


def fixture29():
    original=local_case();old=original['psp_cases'][0]['id']
    combined={t:[] for t in original};heads=[];markers=[]
    import json
    for n in range(29):
        # Regenerate canonical job IDs after changing each case identity.
        raw=json.dumps(original).replace(old,old+'x'+str(n))
        for table in ('psp_document_versions','psp_parliamentary_events'):
            for row in original[table]:raw=raw.replace(row['id'],row['id']+'x'+str(n))
        s=json.loads(raw)
        s['psp_processing_jobs']=[]
        tasks=manifest(s,campaign(s),NOW)['new_jobs']
        head=network_head(s['psp_cases'][0]['id'],
                          'discover_debate' if n<16 else 'discover_case','head'+str(n))
        s['psp_processing_jobs']=[head]+tasks
        heads.append(head);markers.extend(tasks)
        for t,rows in s.items():combined[t].extend(rows)
    return combined,heads,markers


def test_real_29_head_shape_selects_independent_document_without_removing_heads():
    s,heads,markers=fixture29();jobs=heads+markers;before=deepcopy(jobs)
    chosen,kind,decisions=result_candidate(jobs,s,{},135.440666105)
    assert chosen in markers and kind=='document_metadata'
    assert len([d for d in decisions if d['selection']=='ordered_case_head'])==29
    assert all(not d['allowed'] for d in decisions[:29])
    assert decisions[-1]['independence']['phase_inventory_closure'] is False
    assert jobs==before
    # Given sufficient reserve, old expensive work still wins, regardless of
    # how many light markers remain. No deferral or age reset is written.
    chosen,_,decisions=result_candidate(jobs,s,{},100)
    assert chosen==heads[0] and decisions[0]['enqueued_at']==heads[0]['enqueued_at']


@pytest.mark.parametrize('mutation', ['same_document','same_version','payload_dependency',
    'top_dependency','unknown_parameter','stale_revision','missing_content','missing_source',
    'not_intrinsic','procedural_predecessor','same_source'])
def test_no_dependency_or_unknown_input_bypass(mutation):
    s=local_case();j=s['psp_processing_jobs'][0];head=network_head(s['psp_cases'][0]['id'])
    if mutation=='same_document':head['document_id']=j['document_id']
    if mutation=='same_version':head['payload']['version_id']=j['payload']['version_id']
    if mutation=='payload_dependency':j['payload']['depends_on']=[head['id']]
    if mutation=='top_dependency':j['dependencies']=[head['id']]
    if mutation=='unknown_parameter':j['payload']['future_semantics']=True
    if mutation=='stale_revision':j['input_version']='stale'
    if mutation=='missing_content':s['psp_document_versions'][0].pop('extracted_text')
    if mutation=='missing_source':s['psp_document_versions'][0]['metadata'].pop('source_url')
    if mutation=='not_intrinsic':s['psp_documents'][0]['document_kind']='print_document'
    if mutation=='procedural_predecessor':head['job_type']='reconcile_result_case'
    if mutation=='same_source':head['payload']['url']=s['psp_document_versions'][0]['metadata']['source_url']
    s['psp_processing_jobs'].append(head)
    assert independent_document(j,s,[head]) is None


def test_pending_input_producer_outside_runnable_prefix_still_blocks():
    s=local_case();j=s['psp_processing_jobs'][0];head=network_head(s['psp_cases'][0]['id'])
    producer=dict(id='later-backoff',document_id=j['document_id'],state='retry',
                  job_type='extract_document',payload={})
    s['psp_processing_jobs'].append(producer)
    assert independent_document(j,s,[head]) is None
    producer['state']='completed'
    assert independent_document(j,s,[head])


def test_all_markers_preserve_phase_evidence_inventory_and_full_fixpoint():
    s=local_case();head=network_head(s['psp_cases'][0]['id'])
    s['psp_processing_jobs'].insert(0,head)
    initial=deepcopy(s);jobs=s['psp_processing_jobs'];completed=[]
    while True:
        chosen,_,_=result_candidate([j for j in jobs if j['state']=='pending'],s,{},159)
        if not chosen:break
        assert chosen['id'] not in completed
        completed.append(chosen['id'])
        plan=manifest(s,campaign(s),NOW)
        a,_,full,_=execute(s,chosen,False)
        b,store,fast,_=execute(s,chosen,True)
        assert a.writes==b.writes and full==fast
        assert refresh_manifest(plan,fast,campaign(s),NOW,store._result_dirty)==manifest(full,campaign(s),NOW)
        assert fast['psp_amendments']==initial['psp_amendments']
        assert fast['psp_parliamentary_events']==initial['psp_parliamentary_events']
        assert fast['psp_coverage_checks']==initial['psp_coverage_checks']
        s=fast;jobs=s['psp_processing_jobs']
    assert len(completed)==len(initial['psp_processing_jobs'])-1
    assert next(j for j in jobs if j['id']==head['id'])==head


def test_later_source_change_reopens_revision_not_silently_completed():
    s=local_case();j=s['psp_processing_jobs'][0]
    _,_,done,_=execute(s,j,True)
    version=next(v for v in done['psp_document_versions'] if v['id']==j['payload']['version_id'])
    # Discovery of another output changes document_task revision; final manifest
    # sees new work even though the initial marker was correctly completed.
    e=deepcopy(done['psp_parliamentary_events'][0]);e['id']='new-official-output'
    done['psp_parliamentary_events'].append(e)
    done['psp_event_cases'].append(dict(case_id=done['psp_cases'][0]['id'],event_id=e['id']))
    done['psp_event_documents'].append(dict(document_id=j['document_id'],event_id=e['id'],relationship='output'))
    version['metadata']['result_reconstruction_deferred']=True
    plan=manifest(done,campaign(done),NOW)
    assert any(x['document_id']==j['document_id'] and x['id']!=j['id'] for x in plan['new_jobs'] if x.get('document_id'))
    assert not independent_document(j,done,[])
