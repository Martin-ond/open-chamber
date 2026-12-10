from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
import importlib.util
from pathlib import Path

import pytest
from docx import Document

spec=importlib.util.spec_from_file_location('bootstrap_benchmark',Path(__file__).parents[1]/'scripts/benchmark_bootstrap.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_snapshot_rpc_never_claims_or_runs_remote_operations():
    store=module.SnapshotStore({})
    for rpc in ('psp_claim_jobs','psp_claim_scoped_job','psp_fail_processing','acquire_sync_lease'):
        with pytest.raises(AssertionError):store.rpc(rpc,{})


def test_benchmark_uses_real_worker_but_preserves_input_and_only_memory_commits():
    doc={'id':'d','case_id':'c','title':'PN','category':'proposals','document_kind':'written_amendment',
         'source_metadata':{'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'}}
    tables={'psp_documents':[doc],'psp_cases':[{'id':'c'}]}
    before=deepcopy(tables)
    file=Document();file.add_paragraph('Pozměňovací návrh mění pravidla povinného zveřejňování dokumentů a účinnost zákona.')
    data=BytesIO();file.save(data)
    result=module.measure(tables,['d'],lambda _:SimpleNamespace(content=data.getvalue()))
    assert tables==before
    assert result['production_writes']==0
    row=result['results'][0]
    assert row['error'] is None and 'interpretation_error' not in row
    assert row['extraction_local_rpc_calls']==row['interpretation_local_rpc_calls']==1
    assert row['text_characters']>40
    assert row['extraction_estimated_http_reads']>=row['extraction_query_count']


def test_source_failure_is_not_counted_as_extracted():
    doc={'id':'d','case_id':'c','title':'PN','category':'proposals','document_kind':'written_amendment',
         'source_metadata':{'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'}}
    def fail(_):raise TimeoutError('benchmark source timeout')
    row=module.measure({'psp_documents':[doc]},['d'],fail)['results'][0]
    assert row['error'] and row['extraction_local_rpc_calls']==0
    assert 'text_characters' not in row and 'interpretation_seconds' not in row
