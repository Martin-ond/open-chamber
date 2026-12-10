"""Read existing receipt/registry evidence before ordinary review replacement.

This reader grants no closure authority and never restores a historical check.
Missing evidence is STOP, not evidence that a certificate became invalid.
The existing parliament lease and metadata-delta CAS remain mandatory writers.
"""
import base64
from copy import deepcopy
import hashlib
import json
import re
from datetime import datetime

from foundation_identity import stable_key


class CertificationStop(ValueError):
    foundation_prewrite_stop = True
    foundation_write_not_started = True


class UnsupportedCertifiedFormat(CertificationStop):
    """Known unreadable proof format: defer this job, never certify its data."""
    state = 'DEFERRED_UNSUPPORTED_FORMAT'
    case_id = 'psp:10:print:174'

    def __init__(self, amendment_id, venue):
        super().__init__(self.state + ': st174-legacy-certificate-v1')
        self.amendment_id, self.venue = amendment_id, venue


def certified(check):
    return (check or {}).get('content_certification', {}).get('state') == 'COMPLETE'


def require(condition, reason):
    if not condition:
        raise CertificationStop('CERTIFIED_PHASE_STOP: ' + reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


# Recognition ONLY, not an authorization/closure allowlist. Exact historic
# certificate + phase identities from manifest f9e1440893f095f6d637671d026a2999
# fdf00324de10f33b71012bc8d5150b26. Unknown/changed formats retain global STOP.
_ST174_LEGACY_CERTIFICATE_SHA256 = 'eeceea3b71ab56939a7a546f843b7c711511af7c016433217c725e0e2d501102'
_ST174_LEGACY_PHASES = {
    '2043': '6ed0af581610f5594361cb6054e142fa10d22ce91126cee9d91fdae00ee93349',
    '2044': 'c437d3a0cb88401d47901c996f8b2741d68e9629e7e347765603225c8c17b27d',
    '2045': '6d2999eab52b9283f9ee37379b4da46dd78c18f6f187ce7bb808f2d6b274415e',
    '2046': 'c16f75598842568f673d2d5fa71d8b817abd9d150e5178c173e2da245cd3fa21',
    '2047': '166726f76c8a961324b00cfcb0f50d916340c263f6c0bce18c4a254b29fe7186',
    '2048': '89ece331fde5441a559605aa813eed234373b6c13e7af739f8a7d7418c014124',
    '2051': 'd3d25ad4bd0eece7123f5f20f0caf463595cb80eee937e97ddb51ca5d111071e',
    '2055': '3f3e5e6edd004287533d5fb70b55a4387b50ac57be62897c5748d6aca946fd63',
    '2056': '60bfd47671f4c5863e253aa668569d3740b83a2cc23c9d3c4f58e233c74a0176',
    '2057': '79ecffac465651419f8dc75e0fdc17eb721b9a12a47cc8d18e1bc8a6e8c2fce7',
    '2058': '4bc81c1e89a4e775e54a8efa93d58e5f10594b17f0b6de8445c691f0402c9f2d',
    '2059': '549fc52228b66833d725d9463992997d6f8459667dfcb035b8e762848ebd0206',
    '2062': 'c011b74cac7116c2f1becde3d1f2e37baeea6496014c3b4bb31b13c535072fa5',
    '2063': 'e5397b5ffa3578a761ec32993f2bb8c198e7a45276aee1156b1dc55bd95abace',
    '2065': '034e20dcb906a94729ad45b8993a3d2598ea4ef995773fd1313aabee8f22b2e4',
    '2067': '19d09c2bff359dc013ad7658f85ac03a1048433ffcdd3acbe60d939119c1a6be',
    '2068': '762a8128a3f2ee04a4368e5d3df55fe81fde90040b01ea323298e9d2424b9929',
    '2069': '6caf8a3641fe7dfacaaaf2441253f753c7d9ba26ed2865a1fd2bca4d41d9d484',
    '2070': '3263e8dd351fbcb86792b6705741cfbf485d8a951918ed0efc1b68e11184c1bd',
    '2083': '497359985b0e47cfc9c506610d660218440d77b9f877d2ea07ffc711b1a5a97a',
    '2084': '3a1cc9e25d308b9112cd0384c17717a170b6190fffd28bbc491aac21de5e8ee1',
    '2085': '81c776101531a54a2d3739810ffbb162d36058b533bd8d4d140d47bfa6752680',
    '2092': '74680753b17a9e376af10925c58a9bd3a62d4d63495147a819d42a6423188a8f',
    '2094': '909ca0d3349e53fb3ab8833dc5341161c739a5460412e1a14ba31d277b2f2adf',
    '2097': '5f0f178496fb82332c91c58fb3b900fe45d51eee63afe076a1a81b9819701cfe',
}


def known_unsupported_st174(amendment, venue, check):
    identity = amendment.get('id', '')
    number = identity.removeprefix('psp:10:sd:')
    expected = _ST174_LEGACY_PHASES.get(number)
    return bool(expected and identity == 'psp:10:sd:' + number
                and amendment.get('case_id') == 'psp:10:print:174' and venue == 'committee'
                and check.get('source_review_complete') is True and check.get('source_inventory_complete') is True
                and check.get('input_fingerprint') == 'pn-phase-review-v4:' + expected
                and digest(check.get('content_certification')) == _ST174_LEGACY_CERTIFICATE_SHA256)


class ReceiptGuard:
    """One commit's authenticated Store reads, with deduplicated proof reads.

    Never accept PASS flags, a caller-supplied receipt, or a new allowlist. Read
    the persisted receipt and content-addressed packet through the existing
    server-side Store. Overlay only canonical source writes of this transaction;
    producer completion is always read from committed jobs.
    """
    def __init__(self, store, payload=None):
        self.store = store
        self.payload = payload or {}
        self.cache = {}

    def one(self, table, identity, *, overlay=True):
        key = table, identity
        if key not in self.cache:
            self.cache[key] = deepcopy(self.store.one(table, identity))
        row = self.cache[key]
        proposed = [r for r in self.payload.get(table, []) if r['id'] == identity] if overlay else []
        require(len(proposed) <= 1, 'DUPLICATE_SOURCE_OVERLAY')
        return {**row, **proposed[0]} if proposed else row

    def receipts(self):
        if 'receipts' not in self.cache:
            # A small append-only completion index, not PN metadata or audits.
            self.cache['receipts'] = self.store.read(
                'psp_coverage_checks?select=id,status,source_complete,checked_at,details'
                '&id=like.psp:check:phase-closure:*')
        return self.cache['receipts']

    def packet(self, receipt):
        details = receipt['details']; batch = details['batch']
        if ('packet', batch) in self.cache:
            return self.cache['packet', batch]
        registry = self.one('psp_coverage_scopes', 'psp:scope:phase-authorization:' + batch, overlay=False)
        require(registry.get('category') == 'pass_c_closure_authorization', 'REGISTRY_CATEGORY')
        transport = registry['definition']
        require(transport.get('encoding') == 'base64-utf8-canonical-json', 'REGISTRY_ENCODING')
        wire = base64.b64decode(transport['data_base64'], validate=True)
        # Bound decoding, not evidence eligibility. Existing full ST77 proofs
        # contain hundreds of citations; preserve all references and guards.
        require(len(wire) < 1_000_000, 'REGISTRY_SIZE')
        packet = json.loads(wire.decode('utf8'))
        if len(wire) >= 500_000:
            deltas=packet.get('deltas',[])
            require(bool(deltas) and all(d.get('case_id')=='psp:10:print:77' for d in deltas),'REGISTRY_SIZE')
        # Historical stable_key was insertion-order dependent. Canonical wire
        # decoding cannot reconstruct that original order. Do NOT call a
        # self-reported wire digest authorization: bind the certificate and all
        # guards independently to the persisted phase, below. No closure grant.
        require(packet.get('batch_id') == batch, 'PACKET_IDENTITY')
        require(packet.get('campaign_sha256') == details.get('campaign_sha256'), 'RECEIPT_CAMPAIGN')
        require(receipt['id'] == 'psp:check:phase-closure:' + batch + ':apply', 'RECEIPT_IDENTITY')
        self.cache['packet', batch] = packet
        return packet

    def resolve(self, amendment, venue, old, proposed):
        cert = old['content_certification']
        require(old.get('source_review_complete') is True and old.get('source_inventory_complete') is True,
                'INCONSISTENT_COMPLETE')
        if known_unsupported_st174(amendment, venue, old):
            # Recognition is NOT validation of old receipts/sources. Leave the
            # certified JSON untouched and send no phase write or audit append.
            raise UnsupportedCertifiedFormat(amendment['id'], venue)
        require(cert.get('amendment_id') == amendment['id'] and cert.get('case_id') == amendment['case_id']
                and cert.get('venue') == venue and cert.get('position_id') == amendment['id'] + '/' + venue,
                'CERTIFICATE_IDENTITY')
        require(cert.get('inventory_complete') is True and cert.get('roster_complete') is True
                and not cert.get('conflicts') and cert.get('individual_result')
                and cert.get('required_parts') and sorted(cert['required_parts']) == sorted(cert.get('resolved_parts', [])),
                'CERTIFICATE_INCOMPLETE')
        require(digest({k:v for k,v in cert.items() if k != 'state'}) == old.get('input_fingerprint'),
                'CERTIFICATE_HASH')
        matches = []
        for receipt in self.receipts():
            details = receipt.get('details', {})
            if (receipt.get('status') != 'verified' or receipt.get('source_complete') is not True
                    or amendment['id'] not in details.get('after', {})
                    or not receipt['id'].endswith(':apply')):
                continue
            batch = details.get('batch')
            packet = self.packet(receipt)
            for delta in packet['deltas']:
                if delta['id'] != amendment['id'] or delta['venue'] != venue:
                    continue
                patch = delta.get('phase_patch') or delta.get('changes', {}).get('result_checks', {}).get(venue, {})
                if (patch.get('content_certification') == cert
                        and patch.get('input_fingerprint') == old.get('input_fingerprint')):
                    require(not any(r['id'] == 'psp:check:phase-closure:' + str(batch) + ':compensate'
                                    for r in self.receipts()), 'COMPENSATED_RECEIPT')
                    require(bool(re.fullmatch('[a-f0-9]{32}', str(details['after'][amendment['id']]))), 'RECEIPT_POSTIMAGE')
                    audit = amendment.get('source_metadata', {}).get('result_check_audit', {}).get(delta.get('audit_key'), {})
                    require(audit.get('certificate_sha256') == old['input_fingerprint'] and audit.get('venue') == venue,
                            'CLOSURE_AUDIT_BINDING')
                    try:
                        same_time = datetime.fromisoformat(audit['changed_at'].replace('Z','+00:00')) == datetime.fromisoformat(receipt['checked_at'].replace('Z','+00:00'))
                    except (KeyError, TypeError, ValueError):
                        same_time = False
                    require(same_time, 'CLOSURE_RECEIPT_AUDIT_TIME')
                    matches.append((receipt, delta))
        require(len(matches) == 1, 'MISSING_OR_AMBIGUOUS_CERTIFICATE_RECEIPT')
        receipt, delta = matches[0]
        require(delta['case_id'] == amendment['case_id'], 'PACKET_CASE')
        require(delta.get('source_guards') and delta.get('producer_guards'), 'MISSING_REVISION_GUARDS')
        require(delta['source_guards'] == cert.get('references'), 'CERTIFICATE_SOURCE_BINDING')
        require(delta['producer_guards'] == cert.get('producer_guards'), 'CERTIFICATE_PRODUCER_BINDING')
        changes = []; revision_changes = []
        case = self.one('psp_cases', amendment['case_id'])
        if case.get('metadata_hash') != delta['expected_case_hash']:
            revision_changes.append(dict(entity_id=case['id'], before=delta['expected_case_hash'], after=case.get('metadata_hash')))
        for guard in delta['producer_guards']:
            job = self.one('psp_processing_jobs', guard['id'], overlay=False)
            require(job.get('state') == 'completed' and job.get('input_version') == guard['input_version'],
                    'PRODUCER_NOT_COMPLETED_AT_CERTIFIED_REVISION')
            entity = self.one('psp_documents', job['document_id']) if job.get('document_id') else case
            if not job.get('document_id'):
                require(guard['input_version'] == delta['expected_case_hash'], 'CERTIFICATE_CASE_BINDING')
            if entity.get('metadata_hash') != guard['input_version']:
                revision_changes.append(dict(entity_id=entity['id'], before=guard['input_version'], after=entity.get('metadata_hash')))
        for source in {s['version_id']:s for s in delta['source_guards']}.values():
            if source.get('storage_kind') == 'sealed_inventory':
                if source['version_id'].startswith('pass-c:local-official-html:'):
                    require(amendment['case_id']=='psp:10:print:77','INVENTORY_HASH')
                    require(source['version_id']=='pass-c:local-official-html:'+source['source_sha256'], 'INVENTORY_HASH')
                    archived=self.one('psp_coverage_scopes','psp:scope:phase-source:'+source['source_sha256']+':'+source['text_sha256'],overlay=False)
                    require(archived.get('category')=='pass_c_source_evidence','ARCHIVED_SOURCE_CATEGORY')
                    evidence=archived['definition']
                    require(hashlib.sha256(base64.b64decode(evidence['raw_base64'],validate=True)).hexdigest()==source['source_sha256']
                            and hashlib.sha256(evidence['text'].encode('utf8')).hexdigest()==source['text_sha256'],'ARCHIVED_SOURCE_HASH')
                else:
                    require(source['version_id'] == 'sealed-inventory:' + source['source_sha256'], 'INVENTORY_HASH')
                # Its exact historical bytes are sealed in the receipt packet;
                # changed case revision cannot silently reuse that inventory.
                continue
            pinned = self.one('psp_document_versions', source['version_id'], overlay=False)
            require(pinned.get('content_sha256') == source['source_sha256'], 'IMMUTABLE_VERSION_CHANGED')
            doc = self.one('psp_documents', pinned['document_id'])
            require(doc.get('case_id') == amendment['case_id'], 'SOURCE_CASE')
            if ('version_headers',doc['id']) not in self.cache:
                self.cache['version_headers',doc['id']] = self.store.content_versions([doc['id']])[doc['id']]
            versions = self.cache['version_headers',doc['id']]
            overlays = {v['id']:v for v in self.payload.get('psp_document_versions', []) if v['document_id'] == doc['id']}
            versions = {v['id']:v for v in versions}; versions.update(overlays)
            current = [v for v in versions.values() if v.get('extraction_state') == 'read'
                       and doc.get('metadata_hash') and doc['metadata_hash'] in
                       [v.get('metadata', {}).get('input_version'), *v.get('metadata', {}).get('input_versions', [])]]
            require(len(current) == 1, 'CANONICAL_CURRENT_VERSION_UNVERIFIED')
            version = self.one('psp_document_versions', current[0]['id'])
            require(bool(re.fullmatch('[a-f0-9]{64}', str(version.get('content_sha256')))), 'SOURCE_HASH_UNVERIFIED')
            require(isinstance(version.get('extracted_text'), str) and version['extracted_text'].strip(), 'SOURCE_TEXT_UNVERIFIED')
            text_hash = hashlib.sha256(version['extracted_text'].encode('utf8')).hexdigest()
            if version.get('content_sha256') != source['source_sha256'] or text_hash != source['text_sha256']:
                changes.append(dict(document_id=doc['id'], before_version=source['version_id'],
                                    after_version=version['id'], before_source_sha256=source['source_sha256'],
                                    after_source_sha256=version.get('content_sha256'),
                                    before_text_sha256=source['text_sha256'], after_text_sha256=text_hash))
        if not changes:
            require(not revision_changes, 'REVISION_CHANGE_REQUIRES_EVIDENCE_RECONCILIATION')
            return deepcopy(old)  # Exact identity, JSON, audit and CAS; no refresh.
        invalidation = dict(reason='certified_source_content_changed', receipt_id=receipt['id'],
                            certificate_fingerprint=old['input_fingerprint'], sources=changes,
                            revisions=revision_changes)
        result = deepcopy(proposed)
        result.pop('content_certification', None)
        result.update(state='REVIEW REQUIRED', source_inventory_complete=False, source_review_complete=False,
                      reason='explicit_certification_invalidation', certification_invalidation=invalidation)
        result['input_fingerprint'] = stable_key('receipt-aware-source-invalidation-v1', invalidation)
        return result


def validate_payload(store, payload):
    """Last local boundary, including callers bypassing reconcile/apply_review.

    Recompute invalidation from Store evidence; never trust a payload marker.
    Server RPC still enforces the lease, scoped row lock, expected JSON and audit
    append. No new RPC fields, CAS relaxation or additional write operation.
    """
    proposed = []
    for row in payload.get('psp_amendments', []):
        meta = row.get('source_metadata', {})
        if 'result_checks' in meta:
            proposed.append((row['id'], meta['result_checks'], meta.get('result_check_audit', {}), False))
    for delta in payload.get('psp_amendment_metadata_deltas', []):
        if 'result_checks' in delta['changes']:
            proposed.append((delta['id'], delta['changes']['result_checks'], delta['audit_append'], True))
    if not proposed:
        return
    guard = ReceiptGuard(store, payload)
    for identity, checks, audit, is_delta in proposed:
        rows = store.rows('psp_amendments', 'id', identity)
        require(len(rows) <= 1, 'AMBIGUOUS_AMENDMENT')
        if not rows:
            require(not any(certified(c) for c in checks.values()), 'ORDINARY_WRITER_CANNOT_CREATE_CERTIFICATE')
            continue  # New discovery row; the server enforces its case scope.
        original = rows[0]
        old_checks = original.get('source_metadata', {}).get('result_checks', {})
        require(not any(certified(c) and not certified(old_checks.get(v)) for v,c in checks.items()),
                'ORDINARY_WRITER_CANNOT_CREATE_CERTIFICATE')
        for venue, old in old_checks.items():
            if not certified(old) or checks.get(venue) == old:
                continue
            require(isinstance(checks.get(venue), dict), 'CERTIFIED_PHASE_REMOVAL')
            expected = guard.resolve(original, venue, old, checks[venue])
            require(expected == checks[venue], 'CERTIFIED_PHASE_REPLACEMENT')
            require(is_delta, 'CERTIFIED_PHASE_REQUIRES_METADATA_DELTA_CAS')
            require(any(v.get('venue') == venue and v.get('previous') == old
                        and v.get('replacement_fingerprint') == expected['input_fingerprint']
                        and v.get('reason') == 'explicit receipt-backed source invalidation'
                        for v in audit.values()), 'INVALIDATION_AUDIT_REQUIRED')
