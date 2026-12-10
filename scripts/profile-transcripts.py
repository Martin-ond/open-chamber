"""Read-only production preparation replay. No claims, result writes or completion.

Each requested job has its own existing exclusive lease. API allowlist rejects
all writes except lease acquire/release. Only metrics and plan hashes are saved.
"""
import argparse
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from bootstrap_io import MeasuredAPI, CachedStore
from bootstrap_execution import digest
from bulk_passes import worker_for
from light_snapshot import capture
from run_bulk_pass import SNAPSHOT_PAGE_SIZES
from metadata_delta import result_write_plan


class ReadOnlyAPI(MeasuredAPI):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.operations=[]

    def request(self,method,path,**kwargs):
        if method!='GET' and path not in ('rpc/acquire_sync_lease','rpc/release_sync_lease','rpc/psp_snapshot_fingerprints'):
            raise AssertionError('Production mutation forbidden in preparation benchmark')
        # Replay the pre-fix identity page limit for the baseline only. This is
        # a benchmark fixture, not a production switch or a different parser.
        params=dict(kwargs.get('params',[]))
        if getattr(self,'legacy_identity_paging',False) and method=='GET' and params.get('select')=='id':
            kwargs['params']=[(k,self.page_sizes.get(path,500) if k=='limit' else v) for k,v in kwargs['params']]
        start=time.perf_counter();response=None
        try:
            response=super().request(method,path,**kwargs)
            return response
        finally:
            params=dict(kwargs.get('params',[]))
            self.operations.append(dict(table=path,projection=params.get('select'),
                filter_fields=sorted(k for k in params if k not in ('select','order','offset','limit')),
                query_fingerprint=digest(dict(method=method,path=path,params=params,json=kwargs.get('json'))),
                seconds=time.perf_counter()-start,bytes=len(response.content) if response is not None else 0,
                rows=len(response.json()) if response is not None and method=='GET' else None))


class PlanStore(CachedStore):
    def __init__(self,api):
        super().__init__(api);self.plans=[]

    def call(self,*args,**kwargs):
        raise AssertionError('Claims and mutation RPCs forbidden in replay')

    def commit(self,current,payload,finish=True):
        self.plans.append(dict(payload=deepcopy(payload),finish=finish))
        return True

    def commit_result_chunks(self,current,payload,before_write=lambda:None):
        prefix,chunks,final=result_write_plan(payload)
        if prefix:self.commit(current,prefix,False)
        for chunk in chunks:self.commit(current,{'psp_amendment_metadata_deltas':chunk},False)
        self.commit(current,final,True)
        return True


def grouped(operations):
    groups={}
    for op in operations:
        key=(op['table'],op['projection'],tuple(op['filter_fields']))
        row=groups.setdefault(key,dict(table=key[0],projection=key[1],filters=list(key[2]),requests=0,seconds=0,bytes=0))
        row['requests']+=1;row['seconds']+=op['seconds'];row['bytes']+=op['bytes']
    return sorted(groups.values(),key=lambda r:-r['seconds'])


def replay(api,job,snapshot,now,fetch,optimized=False):
    start=time.perf_counter();cpu_start=time.process_time();mark=len(api.operations)
    api.legacy_identity_paging=not optimized
    store=PlanStore(api);store.heavy_reuse=True
    if not optimized:
        store.prepare_transcript=lambda case_id:None
    network_seconds=0.;source_calls=[]
    def measured_fetch(url):
        nonlocal network_seconds
        started=time.perf_counter();source_calls.append(url)
        try:return fetch(url)
        finally:network_seconds+=time.perf_counter()-started
    worker=worker_for('C',store,measured_fetch);worker.now=lambda:now
    # Direct handler: no claim/fail RPC. Profiling does not change the configured
    # 150s worker limit. None prevents budget abort before a complete plan exists.
    worker.started=None
    times=defaultdict(float)
    @contextmanager
    def measured(module,name):
        original=getattr(module,name)
        def wrapped(*args,**kwargs):
            started=time.perf_counter()
            try:return original(*args,**kwargs)
            finally:times[module.__name__+'.'+name]+=time.perf_counter()-started
        setattr(module,name,wrapped)
        try:yield
        finally:setattr(module,name,original)
    from contextlib import ExitStack
    import foundation_worker,phase_review,procedural_mapping,result_completion,conditional_reconstruction,amendment_interpretation
    with ExitStack() as stack:
        for module,name in [(foundation_worker,'transcript_votes'),(phase_review,'reconcile'),
            (procedural_mapping,'transcript_definition_map'),(result_completion,'finalize_checks'),
            (conditional_reconstruction,'reconstruct_available'),(amendment_interpretation,'merge_procedures')]:
            stack.enter_context(measured(module,name))
        worker.discover_debate(deepcopy(job))
    elapsed=time.perf_counter()-start;ops=api.operations[mark:]
    encoded=json.dumps(store.plans,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    histories=[r.get('source_metadata',{}).get('result_check_audit',{}) for (t,i),r in store.entities.items() if t=='psp_amendments']
    metrics=dict(preparation_seconds=elapsed,cpu_seconds=time.process_time()-cpu_start,
        network_seconds=network_seconds,source_calls=len(source_calls),requests=len(ops),bytes=sum(x['bytes'] for x in ops),
        db_seconds=sum(x['seconds'] for x in ops),operations=grouped(ops),
        repeated_exact_requests=sum(n-1 for n in __import__('collections').Counter(x['query_fingerprint'] for x in ops).values()),
        component_inclusive_seconds=dict(times),logical_reads=store.logical_reads,cache_hits=store.hits,
        full_audit_json_bytes=sum(len(json.dumps(h,ensure_ascii=False).encode()) for h in histories if isinstance(h,dict)),
        lazy_audit_histories=sum(not isinstance(h,dict) for h in histories),
        plan_sha256=hashlib.sha256(encoded).hexdigest(),plan_bytes=len(encoded),chunks=len(store.plans),
        amendment_ids=sorted({d['id'] for p in store.plans for d in p['payload'].get('psp_amendment_metadata_deltas',[])}))
    return metrics,store.plans


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--jobs',required=True);parser.add_argument('--compare',action='store_true')
    args=parser.parse_args();identities=json.loads(args.jobs)
    if not isinstance(identities,list) or not 1<=len(identities)<=3:raise ValueError('One to three explicit jobs required')
    from heavy_reads import PASS_C_PAGE_SIZES
    api=ReadOnlyAPI(os.environ['SUPABASE_URL'].rstrip('/').removesuffix('/rest/v1'),os.environ['SUPABASE_SERVICE_ROLE_KEY'],page_sizes={**SNAPSHOT_PAGE_SIZES,**PASS_C_PAGE_SIZES})
    path=Path('.sync-state/transcript-profile.json');path.parent.mkdir(exist_ok=True)
    report=dict(production_processing=False,results=[])
    def save():path.write_text(json.dumps(report,indent=2),encoding='utf-8')
    import requests
    public_cache={}
    def fetch(url):
        if url not in public_cache:
            time.sleep(1)
            r=requests.get(url,timeout=30);r.raise_for_status();public_cache[url]=r
        return public_cache[url]
    try:
        for identity in identities:
            owner=str(uuid.uuid4());acquired=False;started=time.monotonic()
            try:
                acquired=api.rpc('acquire_sync_lease',{'p_owner':owner})
                if not acquired:raise RuntimeError('Existing lease busy')
                api.read_deadline=started+570
                snapshot=capture(api)
                job=next(j for j in snapshot['psp_processing_jobs'] if j['id']==identity)
                if job['job_type']!='discover_debate':raise ValueError('Transcript jobs only')
                now=datetime.now(timezone.utc).isoformat()
                entry=dict(job_id=identity,case_id=job['case_id']);report['results'].append(entry);save()
                entry['before'],baseline=replay(api,job,snapshot,now,fetch)
                save()
                if args.compare:
                    entry['after'],optimized=replay(api,job,snapshot,now,fetch,True)
                    entry['after']['seconds_including_baseline_network']=entry['after']['preparation_seconds']+max(0,entry['before']['network_seconds']-entry['after']['network_seconds'])
                    entry['exact_plan_equal']=baseline==optimized
                    if not entry['exact_plan_equal']:raise AssertionError('Result/provenance plan changed')
                after=capture(api,snapshot)
                if dict(snapshot)!=dict(after) or snapshot.receipts!=after.receipts:raise AssertionError('Canonical evidence changed during read-only benchmark')
                entry['integrity']='PASS';entry['lease_seconds']=time.monotonic()-started;save()
            finally:
                api.read_deadline=None
                if acquired:api.rpc('release_sync_lease',{'p_owner':owner})
        report['status']='PASS';report['unique_psp_requests']=len(public_cache)
    except Exception as exc:
        report.update(status='FAIL',error_type=type(exc).__name__,error=str(exc));raise
    finally:save()


if __name__=='__main__':main()
