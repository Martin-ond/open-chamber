from copy import deepcopy
import pytest
from pass_c_preflight import provenance_risks,source_inventory
from pass_c_simulation import MemoryAPI,simulate_job
from result_work import manifest,RESULT_DOCUMENT
from test_result_completion import snapshot,campaign,NOW


def evidence():
    url='https://www.psp.cz/sqw/text/orig2.sqw?idd=12'
    return dict(psp_documents=[{'id':'doc','case_id':'case'}],
        psp_document_versions=[dict(id='v',document_id='doc',extraction_state='read',content_sha256='hash',metadata={'source_url':url})],
        psp_source_references=[dict(id='source',canonical_url=url)],
        psp_source_links=[dict(id='link',source_id='source',document_id='doc',evidence={'version_id':'v','content_sha256':'hash'})])


def test_missing_version_link_exact_proof_is_plan_only_and_never_repaired():
    s=evidence();before=deepcopy(s)
    rows=provenance_risks(s,{'case'})
    assert rows[0]['state']=='AUTO_REPAIRABLE_WITH_EXACT_EVIDENCE'
    assert s==before


@pytest.mark.parametrize('mode',['hash','missing','ambiguous'])
def test_uncertain_provenance_remains_blocker(mode):
    s=evidence()
    if mode=='hash':s['psp_source_links'][0]['evidence']['content_sha256']='other'
    elif mode=='missing':s['psp_source_links'][0]['evidence']={}
    else:s['psp_document_versions'].append({**s['psp_document_versions'][0],'id':'v2'})
    assert provenance_risks(s,{'case'})[0]['state']=='HARD_BLOCKER'


def test_existing_version_link_preserved_and_source_identity_checked():
    s=evidence();s['psp_source_links'].append(dict(id='vl',source_id='source',version_id='v',evidence={}))
    assert provenance_risks(s,{'case'})[0]['state']=='SAFE'
    s['psp_source_references'][0]['canonical_url']='https://www.psp.cz/other'
    assert provenance_risks(s,{'case'})[0]['state']=='REVIEW_REQUIRED'


@pytest.mark.parametrize('proof',[{'version_id':'another'},{'content_sha256':'wrong'}])
def test_existing_version_link_does_not_hide_conflicting_evidence(proof):
    s=evidence();s['psp_source_links'].append(dict(id='vl',source_id='source',version_id='v',evidence=proof))
    assert provenance_risks(s,{'case'})[0]['state']=='HARD_BLOCKER'


def test_source_unavailable_has_explicit_retry_path_not_fabricated_cached_body():
    s=evidence();s['psp_cases']=[]
    jobs=[dict(id=str(i),job_type='discover_debate',payload={'url':f'https://www.psp.cz/stenprot/1.html#p{i}'},
        state='retry',last_error_code='SourceUnavailable',available_at=NOW) for i in range(2)]
    r=source_inventory(s,jobs)
    assert r['unique_request_urls']==1 and r['duplicate_url_jobs']==1
    assert all(j['path']=='retry_backoff_with_exception_inventory' for j in r['jobs'])
    assert all(j['stored_version'] is None for j in r['jobs'])


def test_offline_handler_uses_existing_result_logic_without_source_fetch_or_mutation():
    s=snapshot();before=deepcopy(s);plan=manifest(s,campaign(s),NOW)
    task=next(j for j in plan['jobs'] if j['job_type']==RESULT_DOCUMENT)
    r=simulate_job(s,task,NOW)
    assert r['error'] is None and r['final_confirmed']
    assert s==before


def test_simulation_cannot_claim_or_dispatch_work():
    api=MemoryAPI({})
    for operation in ('acquire_sync_lease','psp_claim_scoped_job','psp_apply_discovery'):
        with pytest.raises(AssertionError):api.rpc(operation,{})
