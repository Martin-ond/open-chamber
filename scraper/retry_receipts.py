"""Resume confirmed event outputs from the existing maintenance artifact.

The artifact is only a claim: current rows, source bytes and the newly computed
parser output must all verify before an RPC can be omitted. PN updates continue
using existing compact_amendments/CAS, which omits confirmed unchanged values.
"""
from copy import deepcopy
from bootstrap_execution import digest
from processing_input import stamp, verify, semantic_payload


def collect(report):
    result=deepcopy(report.get('retry_receipts',{}))
    for window in report.get('windows',[]):
        for identity,proof in window.get('event_write_receipts',{}).items():
            # Only original creation receipts. Revalidation/continuation uses
            # its own strict before/after chain and is not flattened here.
            if proof.get('rpc_confirmed') and not proof.get('updates') and not proof.get('kind'):
                result[identity]=deepcopy(proof)
    return result


def omit_confirmed(audit,args):
    job=audit.job
    receipts=getattr(audit,'retry_receipts',{})
    if not job or not receipts:return args
    payload=deepcopy(args['p_payload']);kept=[];skipped=[]
    for event in payload.get('psp_parliamentary_events',[]):
        proof=receipts.get(event['id'])
        if not proof or proof.get('job_id')!=job['id']:
            kept.append(event);continue
        if args['p_job']!=job['id']:raise ValueError('Retry receipt wrong RPC job')
        current=audit.rows.get(event['id'])
        if (not proof.get('rpc_confirmed') or proof.get('after_row')!=current
            or proof.get('row_sha256')!=digest(current)):
            raise ValueError('Retry receipt output changed or unconfirmed')
        if not proof.get('processing_input'):
            # Legacy upgrade is admitted only by the artifact loader after
            # exact parser/result-code comparison to its producing main commit.
            if not getattr(audit,'legacy_retry_code_verified',False):
                raise ValueError('Legacy retry receipt lacks verified code identity')
            if (job['job_type']!='discover_debate' or job.get('document_id')
                or proof.get('case_id')!=audit.case_id
                or proof.get('job_type')!=job['job_type']
                or proof.get('input_version')!=job.get('input_version')
                or semantic_payload(proof.get('job_payload'))!=semantic_payload(job.get('payload'))):
                raise ValueError('Legacy retry processing input changed')
            stamp(proof,job)
        verify(proof,job,audit.case_id)
        from processing_input import source_inputs
        if proof.get('processing_sources') is not None and source_inputs(payload.get('psp_source_references',[]))!=proof['processing_sources']:
            raise ValueError('Retry processing source inventory/hash changed')
        if not proof.get('sources'):raise ValueError('Retry receipt missing source hashes')
        for source in proof['sources']:
            ref=audit.before_refs.get(source['source_id'],{})
            if (audit.fetched.get(source['canonical_url'])!=source['source_sha256']
                or ref.get('canonical_url')!=source['canonical_url']
                or ref.get('parser_version')!=source['parser_version']
                or ref.get('source_metadata',{}).get('content_sha256')!=source['source_sha256']
                or not any(all(r.get(k)==v for k,v in source['link'].items()) for r in audit.before_links)):
                raise ValueError('Retry receipt source/hash/parser chain changed')
        # RPC preserves first_detected_at. An identical fetched source does not
        # need another last_verified_at write; no other difference is ignored.
        from processing_evidence_audit import assert_revalidation
        proposed={**deepcopy(current),**{k:deepcopy(v) for k,v in event.items() if v is not None}}
        proposed['first_detected_at']=current['first_detected_at']
        proposed['metadata']={**current.get('metadata',{}),**event.get('metadata',{})}
        assert_revalidation(current,proposed,event)
        attached=sorted(r['case_id'] for r in payload.get('psp_event_cases',[]) if r['event_id']==event['id'])
        if attached!=proof.get('case_links'):raise ValueError('Retry event case links changed')
        skipped.append(event['id'])
    if 'psp_parliamentary_events' in payload:payload['psp_parliamentary_events']=kept
    if skipped:
        audit.reused_receipts.extend(dict(event_id=i,job_id=job['id'],
            input_sha256=receipts[i]['processing_input_sha256'],row_sha256=receipts[i]['row_sha256']) for i in skipped)
    return {**args,'p_payload':payload}
