"""Explicit manual re-approval, with exact current-source replay, not writer receipts."""
from copy import deepcopy
from datetime import datetime
import hashlib
from campaign_freshness import changes, fingerprint
from psp_registry import registry_files, parse_registry
from provenance_enrichment import validate


def assert_fresh(campaign, current_rows):
    """Execution-time check; a new unproved drift never inherits old approval."""
    current={r['id']:r for r in current_rows}
    if len(current)!=len(current_rows):raise ValueError('Duplicate canonical identity')
    for expected in campaign['documents']:
        row=current.get(expected['id'])
        if not row or any(row.get(k)!=expected.get(k) for k in ('id','case_id','document_kind','metadata_hash')):
            raise ValueError('Freshness proof/re-approval required: '+expected['id'])


def assess(expected, before, after, *, registry_zip, provenance, approved_cases):
    if before['metadata_hash']!=expected['metadata_hash']:
        raise ValueError('Missing approved baseline')
    if any(after.get(k)!=expected.get(k) for k in ('id','case_id','document_kind')):
        raise ValueError('Scope reassignment')
    registry=parse_registry(registry_files(registry_zip))
    official=next((d for d in registry['documents'] if d['id']==after['id']),None)
    if not official or official['metadata_hash']!=after['metadata_hash'] or official['source_metadata']['registry_row']!=after['source_metadata']['registry_row']:
        raise ValueError('Current registry does not reproduce canonical state')
    neutral=deepcopy(after)
    registry_paths={'/source_metadata/registry_row/2','/source_metadata/registry_row/13','/source_metadata/registry_row/17'}
    for path,kind,old,new in changes(before,after):
        if path.startswith('/source_metadata/registry_row/') and path not in registry_paths:
            raise ValueError('Non-process registry field changed')
    neutral['source_metadata']['registry_row']=deepcopy(before['source_metadata']['registry_row'])
    neutral['metadata_hash']=before['metadata_hash']
    verdict=validate(before,neutral,approved_cases=approved_cases,**provenance)
    if verdict['state']!='SAFE':raise ValueError(verdict['reason'])
    return dict(id=after['id'],previous_hash=expected['metadata_hash'],new_hash=after['metadata_hash'],
        before_row_hash=fingerprint(before),after_row_hash=fingerprint(after),diff=changes(before,after),
        classification='MONOTONIC_PROVENANCE_ENRICHMENT' if verdict['proofs'] else 'REGISTRY_PROCESS_REVALIDATION',
        proof=verdict,registry_source='https://www.psp.cz/eknih/cdrom/opendata/tisky.zip',
        registry_sha256=hashlib.sha256(registry_zip).hexdigest())


def proposal(campaign, assessments, *, authorization, timestamp):
    if not authorization or not datetime.fromisoformat(timestamp.replace('Z','+00:00')).tzinfo:
        raise ValueError('Explicit authorization and timestamp required')
    rows={r['id']:r for r in assessments}
    if len(rows)!=len(assessments):raise ValueError('Duplicate approval row')
    allowed={d['id']:d for d in campaign['documents']}
    if not rows.keys()<=allowed.keys():raise ValueError('Out-of-scope approval')
    for identity,row in rows.items():
        if row['previous_hash']!=allowed[identity]['metadata_hash']:raise ValueError('Stale approval baseline')
    return dict(kind='explicit_manual_current_state_reapproval',original_campaign_sha256=fingerprint(campaign),
        scope_sha256=fingerprint([{k:v for k,v in d.items() if k!='metadata_hash'} for d in campaign['documents']]),
        timestamp=timestamp,authorization=authorization,reason='registry/process-state freshness re-approval',rows=assessments)
