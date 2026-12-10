"""One explicitly approved ST 76/2 retry. No selector, downloads or bootstrap."""
import json,os,time,uuid,hashlib
from copy import deepcopy
from datetime import datetime,timezone
from pathlib import Path
from bootstrap_io import MeasuredAPI,CachedStore
from foundation_worker import Worker
from run_bootstrap import snapshot,fingerprints,save
from rpc_response import cleanup

JOB='psp:job:b7e52354e014720b006ef0aa034fc8da608d1f94dbdee2070aa346a5039dec73'
DOC='psp:10:print:76:document:2'
CASE='psp:10:print:76'
VERSION='psp:document-version:7d04fb1e96da4deb40a580a81fa6980618d7003f5c77b3e4ff9f481d9be42d47'


def verify(before,after):
    # Exact whole-table equivalence outside the approved metadata and job fields.
    for table,rows in before.items():
        old={json.dumps({k:r[k] for k in ('id','event_id','case_id','document_id','relationship') if k in r and (k=='id' or 'id' not in r)},sort_keys=True):r for r in rows}
        new={json.dumps({k:r[k] for k in ('id','event_id','case_id','document_id','relationship') if k in r and (k=='id' or 'id' not in r)},sort_keys=True):r for r in after[table]}
        # Tables without canonical id (legacy rules) use full canonical rows.
        if len(old)!=len(rows):
            if sorted(map(lambda r:json.dumps(r,sort_keys=True),rows))!=sorted(map(lambda r:json.dumps(r,sort_keys=True),after[table])):raise ValueError('Unrelated table changed: '+table)
            continue
        if old.keys()!=new.keys():raise ValueError('Entity inventory changed: '+table)
        for key,prior in old.items():
            current=deepcopy(new[key]);baseline=deepcopy(prior)
            if table=='psp_amendments' and prior['case_id']==CASE:
                for k,v in prior['source_metadata'].get('result_check_audit',{}).items():
                    if current['source_metadata'].get('result_check_audit',{}).get(k)!=v:raise ValueError('Audit history changed')
                # Preserve every metadata field except the two reconciled check fields.
                for field in ('result_checks','result_check_audit'):
                    baseline['source_metadata'].pop(field,None);current['source_metadata'].pop(field,None)
            elif table=='psp_document_versions' and prior['id']==VERSION:
                # Version identity/hash/text and all non-interpretation provenance remain identical.
                for field in ('relevance','interpreter_version','interpretation_state','interpretation_reason','procedure_mapping_version','committee_recommendations'):
                    baseline['metadata'].pop(field,None);current['metadata'].pop(field,None)
            elif table=='psp_processing_jobs' and prior['id']==JOB:
                for field in ('state','attempts','lease_owner','lease_until','completed_at','last_error_code'):
                    baseline.pop(field,None);current.pop(field,None)
            if baseline!=current:raise ValueError('Unexpected row change: '+table+' '+str(prior.get('id')))


def main():
    report={'status':'failed'};errors=[];out=Path('.sync-state/write-path-result.json')
    if os.getenv('PSP_FOUNDATION_ENABLED')!='true' or os.getenv('PSP_PROCESSING_ENABLED')!='true':raise ValueError('Gates are off')
    backup=Path('.backups/bootstrap-restore');checked=json.loads((backup/'verification.json').read_text())
    if checked['restore']!='passed' or len(checked['restored_rows'])!=27:raise ValueError('Backup restore failed')
    if (datetime.now(timezone.utc)-datetime.fromisoformat(checked['verified_at'].replace('Z','+00:00'))).total_seconds()>3600:raise ValueError('Restore expired')
    for file,sha in checked['sha256'].items():
        if hashlib.sha256((backup/file).read_bytes()).hexdigest()!=sha:raise ValueError('Backup changed')
    api=MeasuredAPI(os.environ['SUPABASE_URL'].rstrip('/').removesuffix('/rest/v1'),os.environ['SUPABASE_SERVICE_ROLE_KEY']);owner=str(uuid.uuid4())
    if not api.rpc('acquire_sync_lease',{'p_owner':owner}):raise ValueError('Conflicting writer')
    claimed=False
    try:
        before=snapshot(api);report['before']=fingerprints(before)
        if any(j['state']=='running' for j in before['psp_processing_jobs']):raise ValueError('Active job')
        job=next(j for j in before['psp_processing_jobs'] if j['id']==JOB)
        if job['state']!='retry' or job['document_id']!=DOC or job['payload']['version_id']!=VERSION:raise ValueError('Retry scope drift')
        jobs=api.rpc('psp_claim_scoped_job',{'p_owner':owner,'p_ids':[JOB],'p_types':['interpret_document']})
        if len(jobs)!=1 or jobs[0]['id']!=JOB:raise ValueError('Exact retry is not runnable')
        claimed=True
        store=CachedStore(api);original=store.commit;record=[];post_snapshot=None;verification_io=0.
        def commit(current,payload,finish=True):
            nonlocal post_snapshot,verification_io
            if not finish:raise ValueError('Unexpected partial commit')
            for key in payload:
                if key not in ('psp_document_versions','psp_amendments','psp_amendment_metadata_deltas'):raise ValueError('Unexpected write table')
            if payload.get('psp_amendments'):raise ValueError('Full amendment write refused')
            raw={'p_job':current['id'],'p_owner':owner,'p_payload':payload,'p_finish':False}
            report['rpc_payload_bytes']=len(json.dumps(raw,allow_nan=False).encode())
            full=deepcopy(payload);full['psp_amendments']=[]
            priors={a['id']:a for a in before['psp_amendments']}
            for delta in full.pop('psp_amendment_metadata_deltas',[]):
                a=deepcopy(priors[delta['id']]);a['source_metadata'].update(delta['changes'])
                a['source_metadata'].setdefault('result_check_audit',{}).update(delta['audit_append'])
                full['psp_amendments'].append(a)
            report['equivalent_full_rpc_payload_bytes']=len(json.dumps({**raw,'p_payload':full},allow_nan=False).encode())
            t=time.monotonic();original(current,payload,finish=False);record.append(time.monotonic()-t)
            t=time.monotonic()
            middle={table:api.read(table+'?select=*&order=id') for table in ('psp_amendments','psp_document_versions')}
            verification_io+=time.monotonic()-t
            t=time.monotonic();original(current,payload,finish=True);record.append(time.monotonic()-t)
            t=time.monotonic();after=snapshot(api);verification_io+=time.monotonic()-t
            post_snapshot=after
            for table in middle:
                if table!='psp_processing_jobs' and middle[table]!=after[table]:raise ValueError('Idempotent replay changed data: '+table)
            report['idempotence']=True
            return True
        store.commit=commit
        worker=Worker(store,lambda _:(_ for _ in ()).throw(ValueError('Network source access forbidden')),follow_events=True)
        t=time.monotonic();worker.interpret_document(jobs[0]);report['interpretation_seconds']=time.monotonic()-t-verification_io
        report['verification_read_seconds']=verification_io
        after=post_snapshot;verify(before,after)
        final=next(j for j in after['psp_processing_jobs'] if j['id']==JOB)
        if final['state']!='completed' or any(j['state']=='running' for j in after['psp_processing_jobs']):raise ValueError('Job not completed')
        report.update(status='passed',rpc_seconds=record,after=fingerprints(after),audit_preserved=True,provenance_preserved=True,legacy_unchanged=True,job_state=final['state'],psp_requests=0)
    except Exception as exc:
        report.update(error_type=type(exc).__name__)
        if claimed:
            cleanup('persist_processing_failure',lambda:api.rpc('psp_fail_processing',{'p_id':JOB,'p_owner':owner,'p_state':'retry','p_error_code':type(exc).__name__}),errors=errors)
        raise
    finally:
        save(out,report)
        cleanup('release_sync_lease',lambda:api.rpc('release_sync_lease',{'p_owner':owner}),errors=errors)
        report['cleanup_errors']=errors;save(out,report)
    if errors:raise ValueError('Cleanup failed')
    print(json.dumps(report))


if __name__=='__main__':main()
