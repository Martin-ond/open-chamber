"""Existing ST145 content state only. Default offline; no worker or payload replay."""
import argparse,json,os,time,uuid
from pathlib import Path
import requests
from content_pilot import snapshot
from foundation_pilot import digest
from foundation_content import discover_amendments
from coverage import backlog_report
from rpc_response import rpc_result,cleanup
import hashlib


def verify(plan,approval,fetch,rpc,read,checkpoint=lambda result:None):
    started=time.monotonic();errors=[]
    if digest(plan)!=approval or plan['case_id']!='psp:10:print:145' or plan['max_jobs']!=5:
        raise ValueError('Unapproved verification scope')
    history=next(url for url in plan['source_hashes'] if 'historie.sqw' in url)
    source=fetch(history)  # One history request, NO DOCX download or extraction.
    if hashlib.sha256(source.content).hexdigest()!=plan['source_hashes'][history]:
        raise ValueError('Source snapshot changed')
    owner=str(uuid.uuid4())
    if not rpc('acquire_sync_lease',{'p_owner':owner}):raise RuntimeError('Sync lease busy')
    try:
        before=snapshot(read)
        if any(before[t]['count']!=n for t,n in plan['expected_counts'].items()):
            raise ValueError('Existing state counts changed')
        cases=read('psp_cases?select=*&order=id')
        case=next(c for c in cases if c['id']==plan['case_id'])
        inventory=discover_amendments(source.text,case,'2026-09-24T00:00:00+00:00')
        if not inventory['complete'] or inventory['expected_ids']!=plan['expected_pn_ids']:
            raise ValueError('PN source identities changed')
        amendments=read('psp_amendments?select=*&order=id')
        if {a['id'] for a in amendments}!=set(plan['expected_pn_ids']) or any(a['source_metadata'].get('outcome_state')!='unverified' for a in amendments):
            raise ValueError('PN evidence mismatch')
        versions=read('psp_document_versions?select=*&order=id')
        for document in plan['documents']:
            original=next(d for d in inventory['documents'] if d['id']==document['document_id'])
            version=next(v for v in versions if v['id']==document['version_id'])
            if original['source_metadata']['source_url']!=document['url'] or version['content_sha256']!=document['sha256'] or version['extraction_state']!='read' or not version['extracted_text']:
                raise ValueError('Stored content evidence mismatch')
        jobs=read('psp_processing_jobs?select=*&order=id')
        if {j['id'] for j in jobs if j['state']=='completed'}!=set(plan['allowed_job_ids']) or sum(j['state']=='pending' for j in jobs)!=30:
            raise ValueError('Queue precondition failed')
        if time.monotonic()-started>150:raise TimeoutError('Verification budget exhausted')
        # Repeat the identical completed-job selection twice. NEVER invoke Worker,
        # apply_processing, apply_discovery, finish_job or any content handler.
        for _ in range(2):
            claimed=rpc('psp_claim_scoped_job',{'p_owner':owner,'p_ids':plan['allowed_job_ids'],
                'p_types':['discover_case','extract_document','interpret_document']})
            if claimed!=[]:raise ValueError('Unexpected claim; stop without processing')
        after=snapshot(read)
        if after!=before:raise ValueError('Existing state changed during verification')
        result={'status':'passed','operation':'verify_existing','before':before,'after':after,
            'all_rows_unchanged':True,'source_requests':1,'docx_requests':0,'processed':0,
            'claim_repetitions':2,'backlog':backlog_report(jobs),'cleanup_errors':errors,
            'runtime_seconds':time.monotonic()-started,'gate':'OFF'}
        checkpoint(result)  # Durable primary result BEFORE cleanup.
        return result
    finally:cleanup('release_sync_lease',lambda:rpc('release_sync_lease',{'p_owner':owner}),errors)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply');parser.add_argument('--approval-sha256')
    parser.add_argument('--report',default='.sync-state/content-verification.json')
    args=parser.parse_args(argv)
    if not args.apply:
        print(json.dumps({'network':False,'writes':False,'operation':'verify_existing'}));return
    if not args.approval_sha256 or os.getenv('PSP_FOUNDATION_ENABLED')=='true':
        raise ValueError('Explicit verification approval and gate OFF required')
    os.environ.update(MAX_SOURCE_REQUESTS='1',MAX_SYNC_SECONDS='180',SOURCE_CACHE_SECONDS='0')
    import runtime
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    headers=runtime.headers(os.environ['SUPABASE_SERVICE_ROLE_KEY'])
    deadline=time.monotonic()+180
    def rpc(name,payload):
        if name!='release_sync_lease' and time.monotonic()>deadline:raise TimeoutError('Verification budget exhausted')
        return rpc_result(requests.post(api+'/rest/v1/rpc/'+name,headers=headers,json=payload,timeout=10))
    def read(query):
        rows=[]
        for offset in range(0,100000,500):
            if time.monotonic()>deadline:raise TimeoutError('Verification budget exhausted')
            r=requests.get(api+'/rest/v1/'+query+f'&limit=500&offset={offset}',headers={**headers,'Prefer':'count=exact'},timeout=10)
            r.raise_for_status();page=r.json();total=int(r.headers['Content-Range'].split('/')[-1])
            if len(page)!=min(500,max(0,total-offset)):raise ValueError('Truncated verification audit')
            rows+=page
            if len(page)<500:return rows
        raise ValueError('Verification audit limit exceeded')
    path=Path(args.report)
    if path.exists():raise ValueError('Refusing to replace existing report')
    def checkpoint(result):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps({**result,'cleanup_status':'pending'},indent=2),encoding='utf8')
    result=verify(json.loads(Path(args.apply).read_text(encoding='utf8')),args.approval_sha256,runtime.source_get,rpc,read,checkpoint)
    result['cleanup_status']='failed' if result['cleanup_errors'] else 'passed'
    path.write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(result))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'status':'failed','error_type':type(exc).__name__}));raise SystemExit(1)
