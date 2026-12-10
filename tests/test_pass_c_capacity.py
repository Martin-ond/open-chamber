import pytest
from measure_pass_c_capacity import CaptureAPI,measurement
from backup_application import serialized


@pytest.mark.parametrize('path',['rpc/psp_apply_processing_delta','rpc/psp_claim_scoped_job','psp_amendments'])
def test_capture_forbids_all_data_and_processing_mutations(path):
    api=CaptureAPI('https://invalid','secret')
    with pytest.raises(ValueError,match='forbids'):api.request('POST',path,json={})


def test_capture_size_is_exact_serialization_not_verified_backup():
    data,report=measurement({'psp_amendments':[{'id':'a','metadata':{'audit':'český text'}}]},'2026-10-02T00:00:00Z')
    assert report['raw_bytes']==len(data)
    assert report['table_bytes']['psp_amendments']==len(serialized([{'id':'a','metadata':{'audit':'český text'}}]))
    assert report['verified_backup'] is False and report['consistency_reads']==1
