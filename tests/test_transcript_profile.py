import importlib.util
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location('transcript_profile',Path(__file__).resolve().parents[1]/'scripts/profile-transcripts.py')
profile=importlib.util.module_from_spec(spec);spec.loader.exec_module(profile)


@pytest.mark.parametrize('name',['psp_apply_processing_v2','psp_apply_processing_delta','psp_claim_scoped_job','psp_fail_processing','psp_apply_discovery'])
def test_production_processing_rpcs_forbidden(name):
    api=profile.ReadOnlyAPI('https://example.invalid','test')
    with pytest.raises(AssertionError):api.rpc(name,{})
    assert api.calls==0


def test_benchmark_plans_never_write_or_claim():
    store=profile.PlanStore(None)
    with pytest.raises(AssertionError):store.rpc('psp_claim_scoped_job',{})
    payload={'psp_coverage_checks':[{'id':'coverage'}]}
    assert store.commit_result_chunks({'id':'job'},payload)
    assert store.plans==[{'payload':{**payload,'psp_document_versions':[]},'finish':True}]
    payload['psp_coverage_checks'][0]['id']='mutated'
    assert store.plans[0]['payload']['psp_coverage_checks'][0]['id']=='coverage'
