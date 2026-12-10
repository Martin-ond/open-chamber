"""Only the two exact pre-write STOPs may use pinned original ZIP evidence."""
from copy import deepcopy
import json
from unittest.mock import Mock
import pytest
import foundation_history as h


@pytest.mark.parametrize('identity',[h.TRANSPORT_PARENT,h.ADMISSION_PARENT])
def test_original_archive_is_verified_without_ephemeral_download(monkeypatch,identity):
    download=Mock(side_effect=AssertionError('No expired artifact dependency'))
    monkeypatch.setattr(h,'load_receipt',download)
    assert h.archived_preflight_diagnostics(identity)=={'status':'failed','reason':'historical_preflight_failed'}
    download.assert_not_called()


def test_archive_not_a_generic_missing_evidence_override():
    with pytest.raises(ValueError,match='Unapproved archived preflight'):
        h.archived_preflight_diagnostics('other')


@pytest.mark.parametrize('fault',['missing','digest','zip','member'])
def test_archive_tampering_and_missing_file_stop(monkeypatch,fault):
    bundle=json.loads(h.Path(h.ARCHIVED_PREFLIGHT).read_text(encoding='utf8'))
    if fault=='missing':
        monkeypatch.setattr(h,'Path',lambda _:Mock(read_text=Mock(side_effect=FileNotFoundError())))
        with pytest.raises(FileNotFoundError):h.archived_preflight_diagnostics(h.ADMISSION_PARENT)
        return
    entry=bundle['records'][h.ADMISSION_PARENT]
    if fault=='digest':entry['artifact_id']=0
    if fault=='zip':entry['archive_base64']='eA=='
    if fault=='member':
        import base64,hashlib,io,zipfile
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w') as archive:archive.writestr('unexpected.json','{}')
        entry['archive_base64']=base64.b64encode(out.getvalue()).decode()
        entry['archive_sha256']=hashlib.sha256(out.getvalue()).hexdigest()
    if fault!='digest':monkeypatch.setattr(h,'ARCHIVED_PREFLIGHT_SHA',h.digest(bundle))
    monkeypatch.setattr(h,'Path',lambda _:Mock(read_text=lambda **kw:json.dumps(bundle)))
    with pytest.raises(ValueError):h.archived_preflight_diagnostics(h.ADMISSION_PARENT)


@pytest.mark.parametrize('fault',[None,'parent','sha','attempt','rpc','cost'])
def test_exact_admission_stop_keeps_eight_minutes_and_rejects_unknown_write(monkeypatch,fault):
    run=dict(id=int(h.ADMISSION_PARENT),run_attempt=1,head_sha='95a796525e82e179a7c14ac48168c08148e49852',head_branch='main',status='completed',conclusion='failure')
    job=dict(name='foundation',status='completed',conclusion='failure',labels=['ubuntu-latest'],started_at='2026-10-25T21:10:26Z',completed_at='2026-10-25T21:11:34Z')
    record={'state':'STOP','reason':'ValueError: Historical preflight time reserve'}
    if fault=='parent':run['id']=123
    if fault=='sha':run['head_sha']='other'
    if fault=='attempt':run['run_attempt']=2
    if fault=='rpc':record['rpc_confirmed']=False
    if fault=='cost':job['completed_at']='2026-10-25T21:13:34Z'
    monkeypatch.setattr(h,'load_receipt',lambda *args:record)
    if fault:
        with pytest.raises(ValueError):h.admission_failure_cost(run,[job])
    else:assert h.admission_failure_cost(run,[job])==8


def test_exact_execution_proposal_preserves_scope_budget_and_single_successor():
    manifest=json.loads(h.Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    addon=json.loads(h.Path(h.ADMISSION_ADDENDUM).read_text(encoding='utf8'))
    assert addon==h.admission_addendum()
    assert h.digest(manifest)=='d0d8b54ca360bf18a00e72c0b3104adfd0db033b5eac6a88bdef8b67890d8b4c'
    policy=dict(manifest_path=h.RESUME_MANIFEST,manifest_sha256=h.digest(manifest),operation_id='active-historical-completion-20261023',execution_addendum_path=h.ADMISSION_ADDENDUM,execution_addendum_sha256=h.digest(addon),resume_from=addon['resume_from'])
    effective=h.execution_contract(manifest,policy)
    assert effective['budget']['max_cycles']==68 and 323+132+68*8==999
    assert addon['admission_failure']['standard_confirmations_preserved']==170
    assert addon['resume_from']['run_id']==h.ADMISSION_PARENT
    assert addon['resume_from']['root_run_id']=='39982566454'
    assert len(addon['resume_from']['prior_history'])==24
    assert addon['max_successors_per_parent']==1 and addon['ocr_pages']==0
    wrong=deepcopy(policy);wrong['resume_from']['run_id']='unknown'
    with pytest.raises(ValueError):h.execution_contract(manifest,wrong)
