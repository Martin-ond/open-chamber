"""Explicit approved finite bootstrap, never an implicit scheduled execution."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

from bootstrap_io import MeasuredAPI,CachedStore
from bootstrap_execution import execute,validate_manifest,digest
from foundation_pilot import LEGACY,FOUNDATION
from rpc_response import cleanup


def save(path,result):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8');temporary.replace(path)


def snapshot(api):
    return {t:api.read(t+'?select=*&order='+order) for t,order in {**LEGACY,**FOUNDATION}.items()}


def fingerprints(snapshot):
    return {t:dict(count=len(rows),sha256=digest(sorted(rows,key=lambda r:json.dumps(r,sort_keys=True)))) for t,rows in snapshot.items()}


def verify_integrity(before,after,manifest,allow_new_case_documents=False,event_receipts=None):
    cases={d['case_id'] for d in manifest['documents']}
    authorized_events=None
    revalidated=set()
    if event_receipts is not None:
        from processing_evidence_audit import verified_new_events,verified_revalidations
        authorized_events=verified_new_events(before,after,cases,event_receipts)
        revalidated=verified_revalidations(before,after,cases,event_receipts)
    docs={d['id'] for d in before['psp_documents'] if d['case_id'] in cases}
    if allow_new_case_documents:
        docs.update(d['id'] for d in after['psp_documents'] if d['case_id'] in cases)
    events={r['event_id'] for r in before['psp_event_cases'] if r['case_id'] in cases}
    for table in LEGACY:
        if digest(before[table])!=digest(after[table]):raise ValueError('Legacy content changed: '+table)
    for table in FOUNDATION:
        key=lambda r: r.get('id') or json.dumps({k:v for k,v in r.items() if k.endswith('_id') or k=='relationship'},sort_keys=True)
        prior={key(r):r for r in before[table]};current={key(r):r for r in after[table]}
        if not set(prior)<=set(current):raise ValueError('Source or queue row removed: '+table)
        for identity,row in prior.items():
            for field in ('first_detected_at','enqueued_at'):
                if field in row and current[identity].get(field)!=row[field]:raise ValueError('Stable timestamp changed')
        if table in ('psp_cases','psp_documents','psp_amendments','psp_document_versions','psp_processing_jobs','psp_parliamentary_events'):
            def scoped(r):
                return r.get('case_id') in cases or r.get('document_id') in docs or (table=='psp_cases' and r['id'] in cases) or (table=='psp_parliamentary_events' and r['id'] in events)
            old={k:v for k,v in prior.items() if not scoped(v)}
            new={k:v for k,v in current.items() if not scoped(v)}
            # New events may have been created by the approved case's debate.
            if table=='psp_parliamentary_events':
                added=authorized_events if authorized_events is not None else {r['event_id'] for r in after['psp_event_cases'] if r['case_id'] in cases}
                new={k:v for k,v in new.items() if k not in added}
                old={k:v for k,v in old.items() if k not in revalidated}
                new={k:v for k,v in new.items() if k not in revalidated}
            if old!=new:raise ValueError('Unrelated foundation rows changed: '+table)
    for version in after['psp_document_versions']:
        if version['document_id'] not in {d['id'] for d in manifest['documents']}:continue
        if version['extraction_state']=='read' and not any(l.get('version_id')==version['id'] for l in after['psp_source_links']):
            raise ValueError('Extracted version lacks provenance')
    if any(j['state']=='running' for j in after['psp_processing_jobs']):raise ValueError('Processing lease remains active')
    return dict(legacy_unchanged=True,no_deletion=True,stable_timestamps=True,unrelated_foundation_unchanged=True,version_provenance=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',type=Path)
    parser.add_argument('--campaign',type=Path)
    parser.add_argument('--approval-sha256')
    parser.add_argument('--backup',type=Path)
    parser.add_argument('--report',type=Path,default=Path('.sync-state/bootstrap-result.json'))
    args=parser.parse_args()
    if not args.apply and not args.campaign:
        print(json.dumps({'writes':False,'requires':'explicit scoped manifest, backup restore, both writer gates'}));return 0
    if args.apply and args.campaign:raise ValueError('Select only one explicit execution mode')
    approved=json.loads((args.campaign or args.apply).read_text(encoding='utf8'))
    if digest(approved)!=args.approval_sha256:raise ValueError('Bootstrap manifest digest mismatch')
    manifest=None if args.campaign else approved
    if manifest:
        validate_manifest(manifest)
        if manifest['mode']!='pilot':raise ValueError('Full bootstrap requires approved campaign')
    if os.getenv('PSP_FOUNDATION_ENABLED')!='true' or os.getenv('PSP_PROCESSING_ENABLED')!='true':raise ValueError('Writer gates not enabled')
    required_ref='refs/heads/main' if args.campaign else 'refs/heads/processing/bootstrap-benchmark-20260928'
    if os.getenv('GITHUB_REF')!=required_ref:raise ValueError('Wrong branch for approved mode')
    verification=json.loads((args.backup/'verification.json').read_text(encoding='utf8'))
    if verification['restore']!='passed' or len(verification['restored_rows'])!=27:raise ValueError('Restore precondition failed')
    if (datetime.now(timezone.utc)-datetime.fromisoformat(verification['verified_at'].replace('Z','+00:00'))).total_seconds()>3600:raise ValueError('Restore verification expired')
    for file,expected in verification['sha256'].items():
        if hashlib.sha256((args.backup/file).read_bytes()).hexdigest()!=expected:raise ValueError('Backup integrity mismatch')
    import runtime
    from foundation_extract import page_ocr,ocr_available
    api=MeasuredAPI(os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1',''),os.environ['SUPABASE_SERVICE_ROLE_KEY'])
    owner=str(uuid.uuid4());errors=[];result={'status':'failed','approval_sha256':digest(approved)}
    if not api.rpc('acquire_sync_lease',{'p_owner':owner}):raise ValueError('Conflicting operational lease')
    acquired=time.monotonic()
    try:
        before=snapshot(api)
        if any(j['state']=='running' for j in before['psp_processing_jobs']):raise ValueError('Conflicting job lease')
        result['before_fingerprints']=fingerprints(before)
        if args.campaign:
            from bootstrap_campaign import choose,global_metrics
            manifest,summary=choose(before,approved)
            result.update(campaign_before=summary,global_before=global_metrics(before))
            if not manifest['documents']:
                result.update(status='passed',stop_reason='scope_complete' if not summary['incomplete'] else 'no_runnable_campaign_work',runtime_seconds=0,psp_metrics={},integrity={'no_writes':True})
                return 0
        result['manifest']=manifest
        if time.monotonic()-acquired>60:raise ValueError('Insufficient lease reserve after audit')
        # Baseline calls are reported separately from processing calls.
        result['preflight_db_calls']=api.calls;api.calls=0;api.seconds=0;api.bytes=0
        store=CachedStore(api)
        store.checkpoint=lambda job:save(args.report.with_name('bootstrap-checkpoint.json'),job)
        os.environ.update(MAX_SOURCE_REQUESTS='120',MAX_SYNC_SECONDS='600',MAX_OCR_PAGES='6',SOURCE_REQUEST_INTERVAL='1')
        runtime._started=time.monotonic()
        result.update(execute(store,runtime.source_get,manifest,page_ocr=page_ocr if ocr_available() else None,
            checkpoint=lambda update:save(args.report,{**result,**update})))
        result['psp_metrics']={k:runtime.STATS[k] for k in ('requests','cache_hits','request_errors')}
        after=snapshot(api)
        result['after_fingerprints']=fingerprints(after)
        result['integrity']=verify_integrity(before,after,manifest)
        if args.campaign:
            result['campaign_after']=choose(after,approved)[1]
            result['global_after']=global_metrics(after)
        result['status']='failed' if any(b['processing']['technical_errors'] for b in result['batches']) or result['stop_reason']=='systematic_retry' else 'partial' if result['after']['queue'].get('retry',0) else 'passed'
    except Exception as exc:
        result['error_type']=type(exc).__name__;result['error']=str(exc)[:200]
        raise
    finally:
        cleanup('save_result',lambda:save(args.report,result),errors=errors)
        cleanup('release_sync_lease',lambda:api.rpc('release_sync_lease',{'p_owner':owner}),errors=errors)
        result['cleanup_errors']=errors
        cleanup('save_final_result',lambda:save(args.report,result),errors=errors)
    print(json.dumps({k:result[k] for k in ('status','runtime_seconds','stop_reason','psp_metrics','integrity','cleanup_errors')}))
    return 1 if result['status']=='failed' or errors else 0


if __name__=='__main__':raise SystemExit(main())
