"""Actual ST67 certificates/receipts/cache; no production IO or restoration."""
from copy import deepcopy
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from foundation_worker import Worker
from metadata_delta import compact_amendments
from phase_certification_guard import ReceiptGuard, CertificationStop, validate_payload
from phase_review import apply_review, reconcile
from result_completion import finalize_checks
from test_foundation_worker import Memory

FIXTURE = Path(__file__).parent / 'fixtures' / 'receipt-aware-st67.json.gz'
NOW = '2026-11-08T08:00:00Z'


class ProofStore(Memory):
    def call(self, name, args):
        if name == 'psp_apply_processing_v2':
            return super().call('psp_apply_processing', args)
        return super().call(name, args)

    def query(self, q):
        if q.startswith('psp_coverage_checks?select=id,status,source_complete,checked_at,details&id=like.'):
            return deepcopy(list(self.tables.get('psp_coverage_checks', {}).values()))
        return super().query(q)


@pytest.fixture
def proof():
    data = json.loads(gzip.decompress(FIXTURE.read_bytes()))
    store = ProofStore(); store.processing_rpc = 'psp_apply_processing_v2'
    store.tables = deepcopy(data['tables'])
    return store


def generic():
    return dict(state='PENDING PROCESSING', source_review_complete=False,
                source_inventory_complete=False, input_fingerprint='generic-incomplete')


@pytest.mark.parametrize('sd', [1215, 1225, 1236, 1237, 1306, 1308, 1362])
def test_seven_real_certificates_survive_common_review_exactly(proof, sd):
    row = proof.one('psp_amendments', f'psp:10:sd:{sd}'); before = deepcopy(row)
    after = apply_review(row, 'committee', generic(), NOW, certification_guard=ReceiptGuard(proof))
    assert after == before == row
    assert compact_amendments({'psp_amendments': [after]}, {row['id']: before}) == {'psp_amendments': []}
    docs = proof.tables['psp_documents']; jobs = list(proof.tables['psp_processing_jobs'].values())
    assert reconcile([row], docs, {}, {}, [], jobs, [], NOW,
                     certification_guard=ReceiptGuard(proof)) == []
    assert finalize_checks([row], docs, {}, jobs, NOW, certification_guard=ReceiptGuard(proof)) == [before]


def test_regular_foundation_interpretation_cannot_refresh_away_the_seven(proof):
    before = deepcopy(proof.tables['psp_amendments'])
    worker = Worker(proof, lambda _: pytest.fail('No source GET'), now=lambda: NOW, follow_events=True)
    task = dict(id='interpret', job_type='interpret_document', case_id='psp:10:print:67', lease_owner='owner')
    worker.commit(task, {})
    assert proof.tables['psp_amendments'] == before
    assert all(not c['p_payload'].get('psp_amendment_metadata_deltas') for c in proof.commits)
    assert all(not c['p_payload'].get('psp_amendments') for c in proof.commits)


def changed_source(store):
    doc = store.tables['psp_documents']['psp:10:print:67:document:13']
    doc['metadata_hash'] = 'new-source-revision'
    prior = next(v for v in store.tables['psp_document_versions'].values() if v['document_id'] == doc['id'])
    new = deepcopy(prior); new.update(id='new-version', content_sha256='a' * 64,
                                    extracted_text=prior['extracted_text'] + '\nNew official result revision.')
    new['metadata'] = dict(input_version=doc['metadata_hash'])
    store.tables['psp_document_versions'][new['id']] = new
    return doc


def test_real_content_change_records_explicit_invalidation_and_exact_original_audit(proof):
    row = proof.one('psp_amendments', 'psp:10:sd:1215'); changed_source(proof)
    after = apply_review(row, 'committee', generic(), NOW, certification_guard=ReceiptGuard(proof))
    check = after['source_metadata']['result_checks']['committee']
    assert not check['source_review_complete'] and not check['source_inventory_complete']
    assert check['state'] == 'REVIEW REQUIRED'
    evidence = check['certification_invalidation']
    assert evidence['reason'] == 'certified_source_content_changed'
    assert evidence['sources'][0]['after_version'] == 'new-version'
    audit = [v for k,v in after['source_metadata']['result_check_audit'].items()
             if k not in row['source_metadata']['result_check_audit']]
    assert len(audit) == 1 and audit[0]['previous'] == row['source_metadata']['result_checks']['committee']
    assert audit[0]['reason'] == 'explicit receipt-backed source invalidation'
    outside = lambda r: {k:v for k,v in r['source_metadata'].items() if k not in ('result_checks','result_check_audit')}
    assert outside(row) == outside(after)
    assert 'outcomes' not in after['source_metadata']  # Preserve missing vs []/null.
    payload = compact_amendments({'psp_amendments': [after]}, {row['id']: row})
    validate_payload(proof, payload)
    assert apply_review(after, 'committee', check, 'later') == after
    generic_complete = {**generic(), 'source_review_complete': True, 'source_inventory_complete': True}
    retry = apply_review(after, 'committee', generic_complete, 'later')
    assert not retry['source_metadata']['result_checks']['committee']['source_review_complete']


@pytest.mark.parametrize('fault', ['missing_receipt', 'compensated', 'tampered_packet', 'pending_producer',
                                   'revision_only', 'unread_version', 'missing_text', 'immutable_hash'])
def test_missing_or_conflicting_proof_is_stop_without_mutation(proof, fault):
    row = proof.one('psp_amendments', 'psp:10:sd:1215')
    if fault == 'missing_receipt': proof.tables['psp_coverage_checks'] = {}
    elif fault == 'compensated':
        r = next(r for r in proof.tables['psp_coverage_checks'].values() if row['id'] in r['details']['after'])
        proof.tables['psp_coverage_checks']['inverse'] = dict(id=r['id'].replace(':apply', ':compensate'))
    elif fault == 'tampered_packet':
        r = next(r for r in proof.tables['psp_coverage_checks'].values() if row['id'] in r['details']['after'])
        proof.tables['psp_coverage_scopes']['psp:scope:phase-authorization:' + r['details']['batch']]['definition']['data_base64'] = 'e30='
    elif fault == 'pending_producer': next(iter(proof.tables['psp_processing_jobs'].values()))['state'] = 'pending'
    elif fault == 'revision_only': proof.tables['psp_cases']['psp:10:print:67']['metadata_hash'] = 'other'
    else:
        v = next(iter(proof.tables['psp_document_versions'].values()))
        if fault == 'unread_version': v['extraction_state'] = 'unread'
        elif fault == 'missing_text': v.pop('extracted_text')
        else: v['content_sha256'] = 'wrong'
    before = deepcopy(proof.tables)
    with pytest.raises((CertificationStop, KeyError)):
        apply_review(row, 'committee', generic(), NOW, certification_guard=ReceiptGuard(proof))
    assert proof.tables == before and not proof.commits


def test_no_external_pass_or_guardless_writer_can_override_certification(proof):
    row = proof.one('psp_amendments', 'psp:10:sd:1215')
    with pytest.raises(CertificationStop, match='RECEIPT_READER_REQUIRED'):
        apply_review(row, 'committee', {**generic(), 'preflight_pass': True}, NOW)
    after = deepcopy(row); after['source_metadata']['result_checks']['committee'] = generic()
    for payload in ({'psp_amendments': [after]}, compact_amendments({'psp_amendments': [after]}, {row['id']: row})):
        with pytest.raises(CertificationStop, match='CERTIFIED_PHASE_REPLACEMENT'):
            validate_payload(proof, payload)
    assert not proof.commits


def test_planning_preserves_certified_phase_without_claiming_new_verification(proof):
    row = proof.one('psp_amendments', 'psp:10:sd:1215')
    assert apply_review(row, 'committee', generic(), NOW, planning_only=True) == row


def test_full_row_invalidation_must_use_existing_delta_cas(proof):
    row = proof.one('psp_amendments', 'psp:10:sd:1215'); changed_source(proof)
    after = apply_review(row, 'committee', generic(), NOW, certification_guard=ReceiptGuard(proof))
    with pytest.raises(CertificationStop, match='REQUIRES_METADATA_DELTA_CAS'):
        validate_payload(proof, {'psp_amendments': [after]})


def test_phase_removal_and_certificate_creation_are_not_ordinary_writes(proof):
    row = proof.one('psp_amendments', 'psp:10:sd:1215')
    after = deepcopy(row); after['source_metadata']['result_checks'] = {}
    with pytest.raises(CertificationStop, match='CERTIFIED_PHASE_REMOVAL'):
        validate_payload(proof, {'psp_amendments': [after]})
    proof.tables['psp_amendments'][row['id']]['source_metadata']['result_checks'] = {}
    with pytest.raises(CertificationStop, match='CANNOT_CREATE_CERTIFICATE'):
        validate_payload(proof, {'psp_amendments': [row]})
    proof.tables['psp_amendments'] = {}
    with pytest.raises(CertificationStop, match='CANNOT_CREATE_CERTIFICATE'):
        validate_payload(proof, {'psp_amendments': [row]})


def test_store_boundary_rechecks_receipt_after_earlier_projection(proof):
    row = proof.one('psp_amendments', 'psp:10:sd:1215'); changed_source(proof)
    after = apply_review(row, 'committee', generic(), NOW, certification_guard=ReceiptGuard(proof))
    payload = compact_amendments({'psp_amendments': [after]}, {row['id']: row})
    proof.tables['psp_coverage_checks'] = {}
    with pytest.raises(CertificationStop, match='MISSING_OR_AMBIGUOUS'):
        proof.commit(dict(id='job', lease_owner='owner'), payload)
    assert not proof.commits


def test_receipt_bound_certificate_cannot_be_forged(proof):
    row = proof.one('psp_amendments', 'psp:10:sd:1215')
    row['source_metadata']['result_checks']['committee']['content_certification']['individual_result'][0]['result'] = 'accepted'
    with pytest.raises(CertificationStop, match='CERTIFICATE_HASH'):
        apply_review(row, 'committee', generic(), NOW, certification_guard=ReceiptGuard(proof))


def test_proof_stop_is_diagnostic_prewrite_stop_not_ambiguous_commit():
    calls=[]
    class RefusingWorker(Worker):
        def interpret_document(self, current):
            calls.append(current['id'])
            raise CertificationStop('CERTIFIED_PHASE_STOP: MISSING_OR_AMBIGUOUS_CERTIFICATE_RECEIPT')
    store=Memory();store.tables['psp_processing_jobs']={str(i):dict(id=str(i),job_type='interpret_document',state='pending') for i in range(2)}
    result=RefusingWorker(store,lambda _:None,max_jobs=2).run()
    assert calls==['0'] and not store.commits
    assert result['failed_sources'][0]['reason']=='CERTIFIED_PHASE_STOP: MISSING_OR_AMBIGUOUS_CERTIFICATE_RECEIPT'
