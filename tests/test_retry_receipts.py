from copy import deepcopy
from types import SimpleNamespace
import pytest
from bootstrap_execution import digest
from processing_input import processing_input, stamp, verify, revisions
from processing_evidence_audit import EvidenceAudit, verified_new_events
from retry_receipts import collect, omit_confirmed
from test_processing_evidence_audit import setup, confirmed, URL


def retry_fixture():
    before,campaign,audit,args=setup()
    args['p_payload']['psp_source_references'][0]['source_metadata']['content_sha256']=audit.fetched[URL]
    after=confirmed(before,audit,args)
    after['psp_processing_jobs'][0].update(state='retry')
    after['psp_processing_jobs'][0]['payload']['state_entered_at']='2026-10-03T20:00:00Z'
    retry=EvidenceAudit(after,campaign)
    retry.retry_receipts=deepcopy(audit.receipts)
    retry.admit(after['psp_processing_jobs'][0],after)
    retry.fetched_source(URL,SimpleNamespace(content=b'official transcript',text='<p>Transcript</p>'))
    return before,after,audit,retry,args


def test_retry_metadata_after_confirmed_writes_preserves_guard():
    before,after,audit,retry,args=retry_fixture()
    for n in range(3):
        after['psp_processing_jobs'][0]['payload'].update(state_entered_at=str(n),first_retry_at='first',blocked_since=None)
        assert verified_new_events(before,after,retry.cases,audit.receipts)
    result=omit_confirmed(retry,args)
    assert result['p_payload']['psp_parliamentary_events']==[]
    assert len(retry.reused_receipts)==1
    assert args['p_payload']['psp_parliamentary_events']  # not mutated


@pytest.mark.parametrize('field',['case_id','document_id','amendment_id','input_version','job_type','id'])
def test_identity_change_denies_receipt(field):
    _,_,_,retry,args=retry_fixture()
    proof=next(iter(retry.retry_receipts.values()));job=deepcopy(retry.job);job[field]='wrong'
    with pytest.raises(ValueError):verify(proof,job,job.get('case_id'))


@pytest.mark.parametrize('change',['source_hash','source_parser','revision','payload','row','missing_source','link','result'])
def test_retry_semantic_and_provenance_change_denied(change,monkeypatch):
    _,_,_,retry,args=retry_fixture();proof=next(iter(retry.retry_receipts.values()))
    if change=='source_hash':retry.fetched[URL]='changed'
    if change=='source_parser':retry.before_refs[proof['sources'][0]['source_id']]['parser_version']='new'
    if change=='revision':monkeypatch.setattr('processing_input.revisions',lambda:{'parser':'new'})
    if change=='payload':retry.job['payload']['substantive_parameter']=True
    if change=='row':retry.rows[proof['event_id']]['metadata']['outcome']='rejected'
    if change=='missing_source':retry.fetched.clear()
    if change=='link':retry.before_links.clear()
    if change=='result':args['p_payload']['psp_parliamentary_events'][0]['metadata']['outcome']='rejected'
    with pytest.raises(ValueError):omit_confirmed(retry,args)


def test_hash_tamper_and_wrong_rpc_job_rejected():
    _,_,_,retry,args=retry_fixture();proof=next(iter(retry.retry_receipts.values()))
    proof['processing_input']['sources'][0]['source_sha256']='other'
    with pytest.raises(ValueError):omit_confirmed(retry,args)
    _,_,_,retry,args=retry_fixture();args['p_job']='other'
    with pytest.raises(ValueError):omit_confirmed(retry,args)


def test_legacy_upgrade_requires_exact_code_and_input():
    _,_,_,retry,args=retry_fixture();proof=next(iter(retry.retry_receipts.values()))
    proof.pop('processing_input');proof.pop('processing_input_sha256')
    with pytest.raises(ValueError,match='verified code'):omit_confirmed(retry,args)
    retry.legacy_retry_code_verified=True
    assert not omit_confirmed(retry,args)['p_payload']['psp_parliamentary_events']
    assert proof['processing_input_sha256']


def test_scope_keeps_nested_queue_named_evidence_and_unknown_keys():
    job=dict(id='j',job_type='discover_debate',payload={'state_entered_at':'x','evidence':{'state_entered_at':'real'}})
    first=processing_input(job,[], 'case')
    job['payload']['state_entered_at']='y'
    assert processing_input(job,[],'case')==first
    job['payload']['evidence']['state_entered_at']='changed'
    assert processing_input(job,[],'case')!=first


def test_same_source_referenced_multiple_times_has_one_identity_conflict_fails():
    from processing_input import source_inputs
    ref=dict(id='s',canonical_url=URL,parser_version='parser',source_metadata={'content_sha256':'sha'})
    assert source_inputs([ref,deepcopy(ref)])==source_inputs([ref])
    other=deepcopy(ref);other['source_metadata']['content_sha256']='conflict'
    with pytest.raises(ValueError):source_inputs([ref,other])


def test_st67_97_confirmed_pn_deltas_resume_without_rewrite(monkeypatch):
    from foundation_worker import Store
    import metadata_delta
    from test_metadata_delta import large_payload
    originals,payload=large_payload()
    _,_,_,retry,event_args=retry_fixture()
    payload.update(event_args['p_payload'])
    plan=metadata_delta.result_write_plan
    monkeypatch.setattr(metadata_delta,'result_write_plan',lambda p:plan(p,max_rows=1))
    persisted=deepcopy(originals);calls=[]
    task={**retry.job,'lease_owner':'owner'}
    def rpc(name,args):
        calls.append(deepcopy(args))
        for d in args['p_payload'].get('psp_amendment_metadata_deltas',[]):
            meta=persisted[d['id']]['source_metadata'];meta.update(d['changes'])
            meta['result_check_audit'].update(d['audit_append'])
        return True
    store=Store(rpc,lambda _:[],processing_rpc='psp_apply_processing_v2')
    def budget():
        if len(calls)==98:raise RuntimeError('Processing budget exhausted')
    with pytest.raises(RuntimeError,match='budget'):store.commit_result_chunks(task,payload,budget)
    done={d['id'] for c in calls for d in c['p_payload'].get('psp_amendment_metadata_deltas',[])}
    assert len(done)==97 and not any(c['p_finish'] for c in calls)
    proposed=deepcopy(originals)
    for d in payload['psp_amendment_metadata_deltas']:
        proposed[d['id']]['source_metadata'].update(d['changes'])
        proposed[d['id']]['source_metadata']['result_check_audit'].update(d['audit_append'])
    resumed=metadata_delta.compact_amendments({'psp_amendments':list(proposed.values()),**event_args['p_payload']},persisted)
    resumed=omit_confirmed(retry,{'p_job':task['id'],'p_payload':resumed})['p_payload']
    calls.clear();store.commit_result_chunks(task,resumed)
    assert not any(c['p_payload'].get('psp_parliamentary_events') for c in calls)
    remaining={d['id'] for c in calls for d in c['p_payload'].get('psp_amendment_metadata_deltas',[])}
    assert len(remaining)==55 and not remaining&done
    assert calls[-1]['p_finish']
    again=metadata_delta.compact_amendments({'psp_amendments':list(proposed.values())},persisted)
    assert not again.get('psp_amendment_metadata_deltas')
