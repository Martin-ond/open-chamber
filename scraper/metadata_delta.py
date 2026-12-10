"""Lossless wire deltas; never prune historical evidence or audit records."""
from copy import deepcopy
from datetime import datetime
import json


def contains_evidence(new, old):
    """Exact monotone enrichment, not fuzzy equivalence or a changed decision."""
    if isinstance(old,dict):
        return isinstance(new,dict) and all(k in new and contains_evidence(new[k],v) for k,v in old.items())
    if isinstance(old,list):return isinstance(new,list) and all(v in new for v in old)
    return new==old


def review_chunks(payload, max_rows=8, max_bytes=750_000):
    """Only independent PASS B result-check deltas may precede document commit.

    Never split outcomes, source evidence, child jobs or coupled canonical writes.
    The document/version marker belongs exclusively to the final transaction.
    """
    if set(payload)-{'psp_amendment_metadata_deltas','psp_document_versions','psp_amendments'} or payload.get('psp_amendments'):
        raise ValueError('Unsafe split interpretation payload')
    deltas=payload.get('psp_amendment_metadata_deltas',[])
    if len({d['id'] for d in deltas})!=len(deltas):
        raise ValueError('Duplicate amendment delta identity')
    chunks=[];group=[];size=0
    for delta in sorted(deltas,key=lambda d:d['id']):
        if set(delta['changes'])-{'result_checks'}:
            raise ValueError('Only independent result checks can be split')
        if not delta['changes'] and not delta['audit_append']:continue
        length=len(json.dumps(delta,allow_nan=False).encode())
        if group and (len(group)>=max_rows or size+length>max_bytes):
            chunks.append(group);group=[];size=0
        # A single PN is indivisible; its RPC retains normal server limits.
        group.append(delta);size+=length
    if group:chunks.append(group)
    return chunks


def same_base_value(key, prior, updated):
    if prior == updated:
        return True
    # PostgreSQL normalizes timestamptz to UTC; PSP preserves the Czech offset.
    # Equivalent instants must not force a full-row write carrying lazy audit.
    # No normalization of missing/naive values or any other identity field.
    if key == 'submitted_at' and isinstance(prior, str) and isinstance(updated, str):
        try:
            before = datetime.fromisoformat(prior.replace('Z', '+00:00'))
            after = datetime.fromisoformat(updated.replace('Z', '+00:00'))
            return before.tzinfo is not None and after.tzinfo is not None and before == after
        except ValueError:
            pass
    return False


def amendment_delta(prior, updated):
    old = prior.get('source_metadata', {})
    new = updated.get('source_metadata', old)
    if not old.keys() <= new.keys():
        raise ValueError('Amendment metadata removal refused')
    history, proposed = old.get('result_check_audit', {}), new.get('result_check_audit', {})
    from transcript_read_context import audit_append
    append = audit_append(history, proposed)
    if any(not same_base_value(k, prior.get(k), v) for k, v in updated.items() if k != 'source_metadata'):
        return None
    changes = {k: deepcopy(v) for k, v in new.items()
               if k != 'result_check_audit' and (k not in old or old[k] != v)}
    return dict(id=updated['id'], changes=changes, audit_append=append,
                expected={k: {'present': k in old, 'value': deepcopy(old.get(k))} for k in changes})


def compact_amendments(payload, originals):
    result = dict(payload)
    full, deltas = [], []
    for row in result.get('psp_amendments', []):
        delta = amendment_delta(originals[row['id']], row) if row['id'] in originals else None
        if delta is None:
            # v2 merges source_metadata at top level for existing amendments.
            # A changed source/base field must not resend identical historical
            # audit, relevance and result objects. New rows remain complete.
            if row['id'] in originals and 'source_metadata' in row:
                old=originals[row['id']].get('source_metadata',{})
                row={**row,'source_metadata':{k:deepcopy(v) for k,v in row['source_metadata'].items()
                                             if k not in old or old[k]!=v}}
            full.append(row)
        elif delta['changes'] or delta['audit_append']:
            deltas.append(delta)
    if 'psp_amendments' in result:
        result['psp_amendments'] = full
    if deltas:
        result['psp_amendment_metadata_deltas'] = deltas
    return result


def result_write_plan(payload, max_rows=8, max_bytes=750_000):
    """Evidence first, atomic PN projections second, completion markers last.

    Canonical source facts do not depend on their denormalized PN projection.
    Cross-PN procedural rules are evidence, not mutable cross-PN transactions.
    Reject new/full amendments: their creation belongs to atomic discovery.
    """
    if payload.get('psp_amendments'):
        raise ValueError('Result chunks cannot create/replace amendments')
    allowed={'result_checks','outcomes','outcome_state'}
    deltas=payload.get('psp_amendment_metadata_deltas',[])
    if len({d['id'] for d in deltas})!=len(deltas):raise ValueError('Duplicate amendment delta identity')
    chunks=[]; group=[]; size=0
    for delta in sorted(deltas,key=lambda d:d['id']):
        if set(delta['changes'])-allowed:raise ValueError('Non-result metadata in result write')
        length=len(json.dumps(delta,allow_nan=False).encode())
        if group and (len(group)>=max_rows or size+length>max_bytes):
            chunks.append(group);group=[];size=0
        group.append(delta);size+=length
    if group:chunks.append(group)
    prefix={k:v for k,v in payload.items() if k not in
            ('psp_amendments','psp_amendment_metadata_deltas','psp_document_versions','psp_coverage_checks') and v}
    final={k:v for k,v in payload.items() if k in ('psp_document_versions','psp_coverage_checks')}
    final['psp_document_versions']=[{k:v[k] for k in ('id','document_id','content_sha256','media_type','metadata')}
                                    for v in payload.get('psp_document_versions',[])]
    return prefix,chunks,final
