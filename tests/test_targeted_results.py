"""Narrow dispatch configuration; the production result worker is unchanged."""
import json
from copy import deepcopy
from pathlib import Path
from datetime import datetime, timedelta
import pytest
from bootstrap_execution import digest
import run_bulk_pass as runner


def approval():
    return json.loads(Path(runner.TARGETED_MANIFEST).read_text(encoding='utf8'))


@pytest.fixture(autouse=True)
def historical_approval_clock(monkeypatch):
    # Test the immutable historical fixture while its authorization was valid.
    # Never extend its production expiry or let expiry mask other rejection tests.
    instant = datetime.fromisoformat(approval()['expires_at']) - timedelta(seconds=1)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
    monkeypatch.setattr(runner, 'datetime', Clock)


@pytest.mark.parametrize('seconds_after_expiry', [0, 1])
def test_historical_approval_still_rejects_expired_scope(monkeypatch, seconds_after_expiry):
    c = approval()
    instant = datetime.fromisoformat(c['expires_at']) + timedelta(seconds=seconds_after_expiry)
    monkeypatch.setattr(runner, 'datetime', type('ExpiredClock', (), {
        'now': staticmethod(lambda tz: instant), 'fromisoformat': datetime.fromisoformat}))
    with pytest.raises(ValueError, match='Approved scope expired'):
        runner.load_approval(Path(runner.TARGETED_MANIFEST), digest(c), 'C', targeted=True)


def baseline(c):
    return {'psp_documents':deepcopy(c['documents']),
            'psp_amendments':deepcopy(c['amendments']),
            'psp_document_versions':[{**v,'metadata':{'source_url':v['source_url']}} for v in c['versions']]}


def test_committed_scope_preserves_all_158_pn_and_sources():
    c=approval()
    assert len(c['documents'])==180 and len(c['versions'])==180
    assert len(c['amendments'])==158
    assert sum(a['case_id']=='psp:10:print:67' for a in c['amendments'])==152
    assert {a['sd_no'] for a in c['amendments'] if a['case_id']=='psp:10:print:83'}=={'1010','1040','1167','1169','1436','1437'}
    assert runner.load_approval(Path(runner.TARGETED_MANIFEST),digest(c),'C',targeted=True)==c
    runner.verify_targeted_baseline(baseline(c),c)


@pytest.mark.parametrize('fault',['hash','phase','mode','cases','duplicate','foreign_document','foreign_pn','version','continuation','parser'])
def test_wrong_approval_is_denied(tmp_path,monkeypatch,fault):
    c=approval();phase='C';sha=None
    if fault=='hash':sha='0'*64
    if fault=='phase':phase='B'
    if fault=='mode':c['mode']='approved_campaign'
    if fault=='cases':c['case_ids'].append('psp:10:print:46')
    if fault=='duplicate':c['documents'].append(c['documents'][0])
    if fault=='foreign_document':c['documents'][0]['case_id']='psp:10:print:46'
    if fault=='foreign_pn':c['amendments'][0]['case_id']='psp:10:print:46'
    if fault=='version':c['versions'][0]['document_id']='outside'
    if fault=='continuation':c['continuation_allowed']=True
    if fault=='parser':c['interpreter_version']='old'
    path=tmp_path/'approved.json';path.write_text(json.dumps(c),encoding='utf8')
    monkeypatch.setattr(runner,'TARGETED_MANIFEST',str(path))
    with pytest.raises(ValueError):runner.load_approval(path,sha or digest(c),phase,targeted=True)


def test_targeted_never_falls_back_to_historical_manifest():
    c=approval()
    with pytest.raises(ValueError):runner.load_approval(Path(runner.TARGETED_MANIFEST),digest(c),'C')
    historical=Path('config/bootstrap-approved-20260928.json')
    old=json.loads(historical.read_text())
    with pytest.raises(ValueError):runner.load_approval(historical,digest(old),'C',targeted=True)


@pytest.mark.parametrize('fault',['document_hash','missing_pn','pn_case','source_hash','source_url','new_version','new_document'])
def test_current_baseline_changes_stop_before_work(fault):
    c=approval();s=baseline(c)
    if fault=='document_hash':s['psp_documents'][0]['metadata_hash']='changed'
    if fault=='missing_pn':s['psp_amendments'].pop()
    if fault=='pn_case':s['psp_amendments'][0]['case_id']='other'
    if fault=='source_hash':s['psp_document_versions'][0]['content_sha256']='changed'
    if fault=='source_url':s['psp_document_versions'][0]['metadata']['source_url']='https://www.psp.cz/other'
    if fault=='new_version':s['psp_document_versions'].append(dict(s['psp_document_versions'][0],id='new'))
    if fault=='new_document':s['psp_documents'].append(dict(s['psp_documents'][0],id='new'))
    with pytest.raises(ValueError):runner.verify_targeted_baseline(s,c)


def test_foreign_dependency_denied_before_queue_write(monkeypatch):
    from types import SimpleNamespace
    import result_maintenance
    c=approval();s=baseline(c)
    outsider=dict(id='foreign',case_id='psp:10:print:46')
    monkeypatch.setattr(result_maintenance,'manifest',lambda *args:dict(jobs=[outsider],new_jobs=[outsider]))
    store=SimpleNamespace(rpc=lambda *args:pytest.fail('out-of-scope queue write'))
    with pytest.raises(ValueError,match='outside targeted scope'):
        result_maintenance.prepare(store,s,c,'2026-10-11T16:00:00Z')


def test_workflow_targeted_has_no_historical_receipt_or_successor():
    text=Path('.github/workflows/historical-content.yml').read_text()
    assert 'test -z "$PARENT$RECEIPT$RECOVERY"' in text
    assert text.index('--validate-only')<text.index('- name: Restore exact cloud artifact')
    assert "inputs.targeted_manifest == ''" in text.split('  notify-continuation:')[1]
    assert '--campaign "$MANIFEST"' in text and 'args+=(--targeted)' in text


def test_report_cannot_claim_historical_completion():
    import runpy
    render=runpy.run_path('scripts/bulk-summary.py')['render']
    text=render(dict(execution_scope='targeted_result_validation',result_completion={'complete':True}),{})
    assert 'Historical PASS C completion is NOT established' in text
