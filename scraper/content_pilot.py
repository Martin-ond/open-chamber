"""Explicit content pilot. Default is no IO. Production apply requires separate approval."""
import argparse
from datetime import datetime,timezone
import hashlib,json,os,time,uuid
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
import requests
from foundation_content import discover_amendments,version
from foundation_events import history_events
from foundation_pilot import digest,bundle,LEGACY,FOUNDATION
from foundation_worker import Worker,Store,job
from coverage import backlog_report
from rpc_response import rpc_result,cleanup

ROOT=Path(__file__).resolve().parents[1]
MAX_SECONDS=180
DOCS={'1056':'https://www.psp.cz/sqw/text/orig2.sqw?idd=270058','1081':'https://www.psp.cz/sqw/text/orig2.sqw?idd=270231'}


def prepare(fetch,now=None):
    now=now or datetime.now(timezone.utc).isoformat()
    registry=json.loads((ROOT/'config/pilot-c-20260924.json').read_text(encoding='utf8'))
    case=next(c for c in registry['cases'] if c['print_no']=='145')
    url=case['source_metadata']['history_url'];response=fetch(url)
    sources={url:hashlib.sha256(response.content).hexdigest()}
    found=discover_amendments(response.text,case,now)
    if not found['complete']:raise ValueError('PN inventory incomplete')
    if len(found['amendments'])>30:raise ValueError('PN pilot scope exceeds review ceiling')
    events,outputs=history_events(response.text,case,now)
    initial=bundle(registry,now)
    ids=[j['id'] for j in initial['psp_processing_jobs'] if j.get('case_id')==case['id']]
    documents=[]
    for sd,url in DOCS.items():
        doc=next(d for d in found['documents'] if d['id']==f'psp:10:sd:{sd}:document')
        if doc['source_metadata']['source_url']!=url:raise ValueError('Selected PN URL changed')
        response=fetch(url)
        if not response.content.startswith(b'PK'):raise ValueError('Pilot requires text DOCX, no OCR')
        sources[url]=hashlib.sha256(response.content).hexdigest()
        v=version(doc['id'],response.content,'application/vnd.openxmlformats-officedocument.wordprocessingml.document',now)
        scope=case['id']+':amendments'
        ids += [job(scope,'document',doc['id'],'extract_document',doc['metadata_hash'],now)['id'],
                job(scope,'document',doc['id'],'interpret_document',v['id'],now)['id']]
        documents.append({'sd':sd,'document_id':doc['id'],'version_id':v['id'],'sha256':v['content_sha256'],'url':url})
    n=len(found['amendments']);e=len(events)+n
    counts={'psp_cases':3,'psp_documents':12+n,'psp_document_versions':2,'psp_amendments':n,
        'psp_parliamentary_events':e,'psp_event_cases':e,'psp_event_documents':len(outputs)+n,
        'psp_source_references':6,'psp_source_links':34+2*n+e,'psp_coverage_scopes':5,'psp_coverage_checks':9,'psp_processing_jobs':17+n}
    return {'format':1,'prepared_at':now,'case_id':case['id'],'source_hashes':sources,
        'expected_pn_ids':found['expected_ids'],'documents':documents,'allowed_job_ids':ids,
        'expected_counts':counts,'max_seconds':MAX_SECONDS,'max_jobs':5,'ocr':False,
        'migration':'20260924133120_psp_content_transaction.sql'}


def snapshot(read):
    return {t:{'count':len(rows),'sha256':digest(rows)} for t,order in {**LEGACY,**FOUNDATION}.items()
        for rows in [read(t+'?select=*&order='+order)]}


def check_idempotence(plan,store,read,baseline):
    def no_fetch(url):raise AssertionError('Completed pilot must not fetch sources')
    repeated=Worker(store,no_fetch,seconds=MAX_SECONDS,max_jobs=5).run(plan['allowed_job_ids'])
    if repeated['processed'] or repeated['source_requests'] or snapshot(read)!=baseline:
        raise ValueError('Content idempotence failed')
    return {'status':'passed','processed':0,'source_requests':0,'all_table_hashes_unchanged':True}


def execute(plan,approval,fetch,rpc,read):
    start=time.monotonic();now=datetime.now(timezone.utc);cleanup_errors=[]
    if approval!=digest(plan) or not 0<=(now-datetime.fromisoformat(plan['prepared_at'])).total_seconds()<=86400:
        raise ValueError('Invalid or expired content approval')
    cached={}
    def source(url):
        response=fetch(url)
        if time.monotonic()-start>MAX_SECONDS:raise TimeoutError('Preflight budget exhausted')
        cached[url]=response
        return response
    fresh=prepare(source)
    if {k:v for k,v in plan.items() if k!='prepared_at'}!={k:v for k,v in fresh.items() if k!='prepared_at'}:
        raise ValueError('Content pilot sources changed; new scope approval required')
    owner=str(uuid.uuid4())
    if not rpc('acquire_sync_lease',{'p_owner':owner}):raise RuntimeError('Sync lease busy')
    try:
        before=snapshot(read)
        expected_before={'psp_cases':3,'psp_documents':12,'psp_source_references':4,'psp_source_links':30,
            'psp_coverage_scopes':4,'psp_coverage_checks':6,'psp_processing_jobs':15}
        if any(before[t]['count']!=expected_before.get(t,0) for t in FOUNDATION):
            raise ValueError('Foundation pre-state changed')
        frozen=json.loads((ROOT/'config/pilot-c-20260924.json').read_text(encoding='utf8'))
        for table,key in [('psp_cases','cases'),('psp_documents','documents')]:
            if {r['id'] for r in read(table+'?select=id&order=id')}!={r['id'] for r in frozen[key]}:
                raise ValueError('Foundation pre-state identities changed')
        jobs=read('psp_processing_jobs?select=*&order=id')
        if any(j['state']!='pending' for j in jobs):raise ValueError('Unexpected prior processing')
        store=Store(rpc,read)
        # An unlisted URL has no fallback to network; no scope expansion or OCR.
        worker=Worker(store,lambda url:cached[url],seconds=max(0,MAX_SECONDS-(time.monotonic()-start)),max_jobs=5)
        result=worker.run(plan['allowed_job_ids'])
        after=snapshot(read)
        if any(before[t]!=after[t] for t in LEGACY):raise ValueError('Legacy integrity failed')
        if any(after[t]['count']!=n for t,n in plan['expected_counts'].items()):raise ValueError('Content acceptance counts failed')
        if {a['id'] for a in read('psp_amendments?select=id&order=id')}!=set(plan['expected_pn_ids']):
            raise ValueError('PN identity acceptance failed')
        versions=read('psp_document_versions?select=*&order=id')
        if {v['id'] for v in versions}!={d['version_id'] for d in plan['documents']} or any(v['extraction_state']!='read' for v in versions):
            raise ValueError('Content version acceptance failed')
        jobs=read('psp_processing_jobs?select=*&order=id')
        completed={j['id'] for j in jobs if j['state']=='completed'}
        if completed!=set(plan['allowed_job_ids']) or any(j['state'] not in ('completed','pending') for j in jobs):
            raise ValueError('Content job acceptance failed')
        checks=read('psp_coverage_checks?select=*&order=id')
        coverage={c['dimension']:c for c in checks if c['scope_id']==plan['case_id']+':amendments'}
        for dimension,expected in [('evidence',('verified',18,18)),('content',('partial',18,2)),('interpretation',('unverified',None,0))]:
            c=coverage.get(dimension,{})
            if (c.get('status'),c.get('expected_count'),c.get('actual_count'))!=expected:
                raise ValueError('Coverage acceptance failed')
        amendments=read('psp_amendments?select=*&order=id')
        if any(a['source_metadata'].get('outcome_state')!='unverified' for a in amendments):
            raise ValueError('Unexpected PN outcome')
        for v in versions:
            approved=next(d for d in plan['documents'] if d['version_id']==v['id'])
            if v['content_sha256']!=approved['sha256'] or len((v['extracted_text'] or '').strip())<40 or v['metadata'].get('interpretation_state')!='pending':
                raise ValueError('Content evidence acceptance failed')
        events=read('psp_parliamentary_events?select=*&order=id')
        counts={kind:sum(e['change_type']==kind for e in events) for kind in {e['change_type'] for e in events}}
        if counts!={'document_publication':18,'plenary_proceeding':4,'resolution':2,'guarantor_position':1,'vote':1} or any(not e['metadata'].get('evidence') for e in events):
            raise ValueError('Event acceptance failed')
        links=read('psp_source_links?select=*&order=id')
        sources={s['id'] for s in read('psp_source_references?select=id&order=id')}
        for field,identities in [('amendment_id',plan['expected_pn_ids']),('event_id',[e['id'] for e in events]),('version_id',[v['id'] for v in versions])]:
            if not set(identities)<={r.get(field) for r in links if r['source_id'] in sources}:
                raise ValueError('Provenance acceptance failed')
        # Same allowlist, completed input versions: no re-claim, fetch, extraction or writes.
        replay=check_idempotence(plan,store,read,after)
        return {'status':'passed','before':before,'after':after,'worker':result,'source_requests':len(cached),
            'pending_jobs':sum(j['state']=='pending' for j in jobs),'completed_jobs':len(completed),
            'interpretation':'unverified','runtime_seconds':time.monotonic()-start,'gate':'OFF',
            'idempotence':replay,'backlog':backlog_report(jobs),'event_counts':counts,'cleanup_errors':cleanup_errors}
    finally:cleanup('release_sync_lease',lambda:rpc('release_sync_lease',{'p_owner':owner}),cleanup_errors)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group();group.add_argument('--prepare');group.add_argument('--apply')
    parser.add_argument('--approval-sha256');args=parser.parse_args(argv)
    if not args.prepare and not args.apply:
        print(json.dumps({'network':False,'writes':False,'case':'ST 145','content_pn':list(DOCS),'max_jobs':5}));return
    if args.apply and (not args.approval_sha256 or os.getenv('PSP_FOUNDATION_ENABLED')=='true'):
        raise ValueError('Explicit content approval and gate OFF required')
    os.environ.update(MAX_SOURCE_REQUESTS='3',MAX_SYNC_SECONDS=str(MAX_SECONDS),SOURCE_CACHE_SECONDS='0')
    import runtime
    if args.prepare:
        plan=prepare(runtime.source_get)
        with Path(args.prepare).open('x',encoding='utf8') as f:json.dump(plan,f,ensure_ascii=False,indent=2)
        print(json.dumps({'approval_sha256':digest(plan),'expected_counts':plan['expected_counts']}));return
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');headers=runtime.headers(os.environ['SUPABASE_SERVICE_ROLE_KEY'])
    def rpc(name,payload):
        r=requests.post(api+'/rest/v1/rpc/'+name,headers=headers,json=payload,timeout=10);return rpc_result(r)
    def read(query):
        rows=[]
        for offset in range(0,100000,500):
            r=requests.get(api+'/rest/v1/'+query+f'&limit=500&offset={offset}',headers={**headers,'Prefer':'count=exact'},timeout=10)
            r.raise_for_status();page=r.json();total=int(r.headers['Content-Range'].split('/')[-1])
            if len(page)!=min(500,max(0,total-offset)):raise ValueError('Truncated content audit')
            rows+=page
            if len(page)<500:return rows
        raise ValueError('Content audit limit exceeded')
    print(json.dumps(execute(json.loads(Path(args.apply).read_text(encoding='utf8')),args.approval_sha256,runtime.source_get,rpc,read)))

if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'status':'failed','error_type':type(exc).__name__}));raise SystemExit(1)
