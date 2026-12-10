"""Offline population preflight. Never claims jobs, fetches PSP, or writes DB.

Input is an explicitly captured working projection; audit history and immutable
texts need not cross the network again. SQL runtime cannot be certified offline.
Every unavailable measurement remains explicit rather than implying a PASS.
"""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.parse import urldefrag

from foundation_identity import canonical_source_url
from result_work import manifest, RESULT_TYPES, RESULT_DOCUMENT, RESULT_CASE
from result_maintenance import summary


def byte_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode())


def provenance_risks(snapshot, cases):
    docs={d['id']:d for d in snapshot['psp_documents'] if d['case_id'] in cases}
    refs={r['id']:r for r in snapshot['psp_source_references']}
    versions=snapshot['psp_document_versions'];links=snapshot['psp_source_links']
    result=[]
    for version in versions:
        if version['document_id'] not in docs or version['extraction_state']!='read':continue
        target=[l for l in links if l.get('version_id')==version['id']]
        row=dict(version_id=version['id'],document_id=version['document_id'],case_id=docs[version['document_id']]['case_id'])
        url=version.get('metadata',{}).get('source_url')
        canonical=canonical_source_url(url) if url else None
        if target:
            valid=[l for l in target if l['source_id'] in refs and canonical and refs[l['source_id']]['canonical_url']==canonical]
            conflicts=[]
            for link in target:
                evidence=link.get('evidence',{})
                if evidence.get('version_id',version['id'])!=version['id']:
                    conflicts.append('evidence_version_identity_mismatch')
                for field in ('content_sha256','content_hash','sha256'):
                    if evidence.get(field) and evidence[field]!=version['content_sha256']:
                        conflicts.append('evidence_content_hash_mismatch')
            row.update(state='HARD_BLOCKER' if conflicts else 'SAFE' if valid else 'REVIEW_REQUIRED',
                reason=';'.join(sorted(set(conflicts))) if conflicts else 'version_link_present' if valid else 'version_source_identity_mismatch')
        else:
            candidates=[]
            for link in links:
                if link.get('document_id')!=version['document_id']:continue
                evidence=link.get('evidence',{});ref=refs.get(link['source_id'],{})
                hashes={evidence.get(k) for k in ('content_sha256','sha256','content_hash')}-{None}
                if (evidence.get('version_id')==version['id'] and hashes=={version['content_sha256']}
                    and canonical and ref.get('canonical_url')==canonical
                    and len([v for v in versions if v['document_id']==version['document_id']])==1):candidates.append(link['id'])
            row.update(state='AUTO_REPAIRABLE_WITH_EXACT_EVIDENCE' if len(candidates)==1 else 'HARD_BLOCKER',
                reason='missing_version_link',evidence_links=candidates)
        result.append(row)
    return result


def source_inventory(snapshot, jobs):
    docs={d['id']:d for d in snapshot['psp_documents']};cases={c['id']:c for c in snapshot['psp_cases']}
    stored={canonical_source_url(v.get('metadata',{}).get('source_url')):v['id']
            for v in snapshot['psp_document_versions'] if v['extraction_state']=='read' and v.get('metadata',{}).get('source_url')}
    rows=[]
    for job in jobs:
        if job['job_type'] in (RESULT_CASE,RESULT_DOCUMENT):continue
        doc=docs.get(job.get('document_id'),{});case=cases.get(job.get('case_id') or doc.get('case_id'),{})
        url=job.get('payload',{}).get('url')
        if not url:
            meta=case.get('source_metadata',{}) if job['job_type']=='discover_case' else doc.get('source_metadata',{})
            url=meta.get('history_url') or meta.get('document_url') or meta.get('source_url')
        canonical=canonical_source_url(url) if url else None
        rows.append(dict(job_id=job['id'],job_type=job['job_type'],url=url,
            request_url=urldefrag(canonical)[0] if canonical else None,
            last_error=job.get('last_error_code'),state=job['state'],available_at=job.get('available_at'),
            stored_version=stored.get(canonical),
            path='retry_backoff_with_exception_inventory' if url else 'MISSING_SOURCE_IDENTITY'))
    groups=Counter(r['request_url'] for r in rows if r['request_url'])
    return dict(jobs=rows,unique_request_urls=len(groups),duplicate_url_jobs=sum(n-1 for n in groups.values()),
                failures=dict(Counter(r['last_error'] for r in rows if r['last_error'])),
                cached_body_claim='NOT_ASSUMED: source reference/hash is not a stored response body')


def audit(snapshot,campaign,now,capacity=()):
    plan=manifest(snapshot,campaign,now)
    cases=set(plan['cases']);tasks=[j for j in plan['jobs'] if j['state']!='completed']
    heavy={r['case_id']:r for r in capacity}
    reads=[]
    for case_id in sorted(cases):
        rows=[a for a in snapshot['psp_amendments'] if a['case_id']==case_id]
        stats=heavy.get(case_id,{})
        total=stats.get('metadata_bytes',sum(byte_size(a.get('source_metadata',{})) for a in rows))
        maximum=stats.get('max_metadata_bytes',max((byte_size(a) for a in rows),default=0))
        category=('D' if maximum>750_000 else 'C' if total>750_000 and maximum>100_000 else 'B' if total>750_000 else 'A')
        reads.append(dict(case_id=case_id,pn_count=len(rows),metadata_bytes=total,audit_bytes=stats.get('audit_bytes'),
            max_metadata_bytes=maximum,category=category,
            strategy='identity_projection_lease_reuse_targeted_full_row',snapshot_max_rows=2,
            sql_8s_guarantee='NOT_MEASURED'))
    provenance=provenance_risks(snapshot,cases)
    linked={r['event_id'] for r in snapshot['psp_event_cases']}
    unlinked=[e for e in snapshot['psp_parliamentary_events'] if e['id'] not in linked]
    source=source_inventory(snapshot,tasks)
    docs={d['id']:d for d in snapshot['psp_documents']}
    checks=[]
    for j in tasks:
        owner=j.get('case_id') or docs.get(j.get('document_id'),{}).get('case_id')
        issues=[]
        if j['job_type'] not in RESULT_TYPES:issues.append('NO_CONSUMER')
        if owner not in cases:issues.append('OUT_OF_SCOPE')
        if j['job_type']==RESULT_DOCUMENT and not any(v['id']==j.get('payload',{}).get('version_id') for v in snapshot['psp_document_versions']):issues.append('MISSING_VERSION')
        checks.append(dict(job_id=j['id'],case_id=owner,job_type=j['job_type'],issues=issues,
            execution='OFFLINE_STORED_CONTENT' if j['job_type'] in (RESULT_DOCUMENT,RESULT_CASE) else 'SOURCE_DEPENDENT',
            terminal_path='manifest_reconcile_or_explicit_review_blocked_future',
            write_plan='REQUIRES_HANDLER_SIMULATION' if j['job_type'] in (RESULT_DOCUMENT,RESULT_CASE) else 'UNKNOWN_UNTIL_SOURCE_PARSED'))
    remaining_cases={r['case_id'] for r in checks}
    dependencies=[dict(amendment_id=p['amendment_id'],venue=p['venue'],missing=p['missing_producers']) for p in plan['phases'] if p['missing_producers']]
    return dict(as_of=now,production_writes=0,psp_requests=0,manifest=summary(plan),
        remaining_jobs=len(tasks),remaining_cases=len({r['case_id'] for r in checks}),
        read_risk_counts=dict(Counter(r['category'] for r in reads)),read_cases=reads,
        remaining_read_risk_counts=dict(Counter(r['category'] for r in reads if r['case_id'] in remaining_cases)),
        provenance_counts=dict(Counter(r['state'] for r in provenance)),provenance=provenance,
        unlinked_events=[dict(id=e['id'],type=e['change_type'],revalidation='REQUIRES_EXACT_RECEIPTS_AT_EXECUTION') for e in unlinked],
        source_inventory=source,job_preflight=checks,missing_producers=dependencies,
        positions=dict(Counter(r['role'] for r in plan['positions'])),
        write_paths=dict(result_delta='per-PN chunks; indivisible PN may exceed target',
            evidence_prefix='atomic monolith; must measure',final_marker='atomic monolith; must measure',
            discovery_acquisition='atomic monolith; source-dependent',supersession='direct atomic v2'),
        go=False,limitations=['Offline analysis does not certify live SQL latency or unseen PSP response/parser outputs',
            'Working projection excludes historical audit; no historical-audit preservation claim from this input'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--snapshot',type=Path,required=True);p.add_argument('--campaign',type=Path,required=True)
    p.add_argument('--capacity',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--as-of',default=datetime.now(timezone.utc).isoformat());a=p.parse_args()
    read=lambda f:json.loads(f.read_text(encoding='utf-8'))
    report=audit(read(a.snapshot),read(a.campaign),a.as_of,read(a.capacity))
    a.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:report[k] for k in ('remaining_jobs','remaining_cases','read_risk_counts','provenance_counts','positions','go')}))
