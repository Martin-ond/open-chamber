"""The one approved setup-only cancellation cannot hide processing or RPCs."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
import foundation_history as h


def setup_evidence():
    run=dict(id=int(h.SETUP_PARENT),head_sha=h.SETUP_HEAD,head_branch='main',run_attempt=1,
        status='completed',conclusion='cancelled',path='.github/workflows/foundation.yml',
        display_title='PSP foundation history [active-historical-completion-20261023] after '+h.ADMISSION_PARENT)
    job=dict(name='foundation',status='completed',conclusion='cancelled',labels=['ubuntu-latest'],
        started_at='2026-10-26T19:11:14Z',completed_at='2026-10-26T19:17:45Z',steps=[
            dict(name='Local document converters',conclusion='cancelled'),
            dict(name='Bounded PSP foundation pipeline',conclusion='skipped'),
            dict(name='At most one funded historical successor',conclusion='skipped')])
    return run,[job]


def test_exact_setup_cost_preserves_full_reservation_without_loading_receipt(monkeypatch):
    monkeypatch.setattr(h,'pages',lambda *args:[])
    monkeypatch.setattr(h,'load_receipt',lambda *args:pytest.fail('No setup processing receipt exists'))
    assert h.setup_failure_cost(*setup_evidence())==8


@pytest.mark.parametrize('fault',['id','attempt','sha','pipeline','successor','converter','receipt','billing'])
def test_other_failures_and_possible_writes_cannot_use_setup_exception(monkeypatch,fault):
    run,jobs=setup_evidence()
    monkeypatch.setattr(h,'pages',lambda *args:[{'name':h.ARTIFACT}] if fault=='receipt' else [])
    if fault=='id':run['id']=123
    if fault=='attempt':run['run_attempt']=2
    if fault=='sha':run['head_sha']='different'
    if fault=='pipeline':jobs[0]['steps'][1]['conclusion']='success'
    if fault=='successor':jobs[0]['steps'][2]['conclusion']='success'
    if fault=='converter':jobs[0]['steps'][0]['conclusion']='failure'
    if fault=='billing':jobs[0]['completed_at']='2026-10-26T19:20:00Z'
    with pytest.raises(ValueError):h.setup_failure_cost(run,jobs)


def test_exact_setup_supplement_keeps_scope_witness_and_budget():
    addon=json.loads(Path(h.SETUP_ADDENDUM).read_text(encoding='utf8'))
    assert addon==h.setup_addendum()
    assert addon['resume_from']['run_id']==h.SETUP_PARENT
    assert 'receipt_sha256' not in addon['resume_from']
    assert addon['setup_failure']['productive_witness_sha256']==h.ADMISSION_PRODUCTIVE_RECEIPT
    assert addon['resume_from']['prior_history'][:-1]==h.admission_addendum()['resume_from']['prior_history']
    policy=dict(operation_id='active-historical-completion-20261023',manifest_path=h.RESUME_MANIFEST,
        execution_addendum_path=h.SETUP_ADDENDUM,execution_addendum_sha256=h.digest(addon),
        manifest_sha256=addon['manifest_sha256'],resume_from=deepcopy(addon['resume_from']))
    m=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    effective=h.execution_contract(m,policy)
    assert effective['budget']['max_cycles']==65
    assert effective['budget']['ocr_pages']==0
