"""Narrow cost/refresh proofs. Never replaces the result handler or final audit."""
from copy import deepcopy
from datetime import datetime
import json
from result_work import RESULT_DOCUMENT, document_task, position_role


def metadata_only_document(current, view):
    """Re-derive role/revision from current canonical inputs, not a queued label."""
    if current.get('job_type') != RESULT_DOCUMENT or not current.get('payload', {}).get('result_only'):
        return False
    required = ('psp_documents', 'psp_document_versions', 'psp_event_documents', 'psp_parliamentary_events')
    if not view or any(t not in view for t in required): return False
    docs = [d for d in view['psp_documents'] if d['id'] == current.get('document_id')]
    if len(docs) != 1: return False
    doc = docs[0]
    if current.get('case_id') not in (None, doc['case_id']): return False
    versions = [v for v in view['psp_document_versions'] if v['document_id'] == doc['id']]
    readable = [v for v in versions if v.get('extraction_state') == 'read']
    if len(readable) != 1: return False
    version = readable[0]
    if version['id'] != current['payload'].get('version_id') or not version.get('content_sha256'): return False
    # No admission-time hydration. Unknown/large own-row costs retain the heavy
    # envelope even when the queued job claims to be a cheap document control.
    if 'extracted_text' not in version or not isinstance(version['extracted_text'],str): return False
    if len(version['extracted_text'].encode('utf8'))>1_000_000: return False
    if len(json.dumps(version.get('metadata',{}),ensure_ascii=False).encode('utf8'))>256_000: return False
    if (doc.get('category') in ('positions','proposals') and doc.get('document_kind')!='written_amendment'
            and doc.get('psp_type')!='Stanovisko vlády'): return False
    ids = {r['event_id'] for r in view['psp_event_documents']
           if r['document_id'] == doc['id'] and r['relationship'] == 'output'}
    outputs = [e for e in view['psp_parliamentary_events'] if e['id'] in ids]
    if {e['id'] for e in outputs} != ids: return False
    role, reason = position_role(doc, outputs, versions)
    if role != 'NOT_REQUIRED_FOR_RESULT': return False
    expected = document_task(current['scope_id'], doc, version, role, reason, outputs,
                             {doc['id']: doc}, versions, current.get('enqueued_at', ''))
    return expected['id'] == current['id'] and expected['input_version'] == current.get('input_version')


def independent_document(current, view, predecessors):
    """Prove a local marker commutes with preceding *other-source* work.

    Only intrinsic PN-input/government-opinion roles qualify. Absence of a
    currently known output event is NOT proof of independence. The unchanged
    handler reads this document/version/output membership and writes only its
    result_processing marker; it cannot close a phase or inventory. Discovery
    may later revise those inputs: the unchanged manifest revision/fixpoint
    must then generate the corresponding work, never reuse this proof.
    """
    from processing_input import semantic_payload
    if 'psp_processing_jobs' not in view: return None
    if not metadata_only_document(current, view): return None
    doc=next(d for d in view['psp_documents'] if d['id']==current['document_id'])
    if doc.get('document_kind')!='written_amendment' and doc.get('psp_type')!='Stanovisko vlády':
        return None
    payload=semantic_payload(current.get('payload'))
    # No unrecognised prerequisite/parameter is silently discarded.
    if set(payload)-{'version_id','result_only','role','reason','source_context'}: return None
    if any(current.get(k) for k in ('depends_on','dependencies','pending_jobs')): return None
    version=next(v for v in view['psp_document_versions'] if v['id']==payload['version_id'])
    source=version.get('metadata',{}).get('source_url')
    if not source: return None
    roles=position_role(doc,[],[version])
    if (payload.get('role'),payload.get('reason'))!=roles: return None
    # Existing pending/running/backoff work on this very document is a genuine
    # input hazard even if it is not in today's runnable prefix.
    for other in view.get('psp_processing_jobs',[]):
        if other['id']==current['id'] or other.get('state')=='completed': continue
        if (other.get('document_id')==doc['id'] or
                other.get('payload',{}).get('version_id')==version['id']): return None
    for other in predecessors:
        if other.get('job_type') not in ('discover_case','discover_debate','discover_document',
                                        'extract_document','reconstruct_result_document'): return None
        if other.get('document_id')==doc['id']: return None
        if other.get('payload',{}).get('version_id')==version['id']: return None
        if source in (other.get('payload',{}).get('url'),other.get('payload',{}).get('source_url')): return None
    return dict(rule='intrinsic_document_marker_independence_v1',
        case_id=doc['case_id'],document_id=doc['id'],version_id=version['id'],
        content_sha256=version['content_sha256'],input_version=current['input_version'],
        source_url=source,role=roles[0],reason=roles[1],
        deferred_predecessors=[j['id'] for j in predecessors],
        write_set='own_version_result_processing_metadata_only',
        phase_inventory_closure=False,requires_fixpoint_recheck=True)


def version_write_candidate(store, args):
    """Keep only a small local witness for a confirmed own-version metadata write.

    Other/multiple writes require normal graph refresh. No guessed merge is
    promoted to canonical state: refresh reads the actual version and job back.
    """
    payload = args.get('p_payload', {})
    if not args.get('p_finish', True) or set(payload) != {'psp_document_versions'}: return None
    rows = payload['psp_document_versions']
    if len(rows) != 1: return None
    row = rows[0]
    old = store.entities.get(('psp_document_versions', row['id']))
    if old is None: return None
    allowed = {'result_processing', 'result_reconstruction_deferred'}
    if any(k != 'metadata' and (k not in old or old[k] != v) for k, v in row.items()): return None
    meta = row.get('metadata', {})
    prior = old.get('metadata', {})
    if any(k not in allowed and (k not in prior or prior[k] != v) for k, v in meta.items()): return None
    return dict(before=deepcopy(old), expected_metadata={**deepcopy(prior), **deepcopy(meta)})


def confirmed_version_only(witness, new):
    old = witness['before']
    if new.get('metadata', {}) != witness['expected_metadata']: return False
    if {k:v for k,v in old.items() if k not in ('metadata','last_verified_at')} != {
            k:v for k,v in new.items() if k not in ('metadata','last_verified_at')}: return False
    a, b = old.get('last_verified_at'), new.get('last_verified_at')
    if a == b: return True
    if not a or not b: return False
    return datetime.fromisoformat(b.replace('Z','+00:00')) >= datetime.fromisoformat(a.replace('Z','+00:00'))
