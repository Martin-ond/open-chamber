"""Offline variant-A equivalence. Input is an existing local export; no network.

Uses production ResultWorker/CachedStore, an in-memory transport for the narrow
version metadata RPC, and BOTH refresh paths. This is not a production import or
a measurement of SQL/network/Actions performance. Never uploads the dataset.
"""
import argparse
from collections import Counter
from copy import deepcopy
import hashlib,json,sys,time
from pathlib import Path
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/p) for p in ('scraper','tests')]
from test_result_local_work import execute
from result_work import manifest,refresh_manifest


def digest(x):return hashlib.sha256(json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def main():
    p=argparse.ArgumentParser();p.add_argument('--export',type=Path,required=True)
    p.add_argument('--campaign',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();now='2026-10-09T23:16:58+00:00'
    started=time.perf_counter();data=json.loads(a.export.read_text(encoding='utf8'))['tables']
    campaign=json.loads(a.campaign.read_text(encoding='utf8'))
    plan=manifest(data,campaign,now);docs={d['id']:d for d in data['psp_documents']}
    samples=[]
    for number in ('67','173','189','77','297'):
        case='psp:10:print:'+number
        job=next(j for j in plan['runnable'] if j['job_type']=='reconstruct_result_document'
                 and docs[j['document_id']]['case_id']==case and j['payload']['role']=='NOT_REQUIRED_FOR_RESULT')
        owned={d['id'] for d in data['psp_documents'] if d['case_id']==case}
        scopes={s['id'] for s in data['psp_coverage_scopes'] if s.get('case_id')==case}
        events={r['event_id'] for r in data['psp_event_cases'] if r['case_id']==case}
        state={
            'psp_cases':[r for r in data['psp_cases'] if r['id']==case],
            'psp_documents':[r for r in data['psp_documents'] if r['id'] in owned],
            'psp_document_versions':[r for r in data['psp_document_versions'] if r['document_id'] in owned],
            'psp_amendments':[r for r in data['psp_amendments'] if r['case_id']==case],
            'psp_event_cases':[r for r in data['psp_event_cases'] if r['case_id']==case],
            'psp_parliamentary_events':[r for r in data['psp_parliamentary_events'] if r['id'] in events],
            'psp_event_documents':[r for r in data['psp_event_documents'] if r['document_id'] in owned],
            'psp_processing_jobs':[r for r in data['psp_processing_jobs'] if r.get('case_id')==case or r.get('document_id') in owned],
            'psp_coverage_scopes':[r for r in data['psp_coverage_scopes'] if r['id'] in scopes],
            'psp_coverage_checks':[r for r in data['psp_coverage_checks'] if r['scope_id'] in scopes]}
        if not any(j['id']==job['id'] for j in state['psp_processing_jobs']):state['psp_processing_jobs'].append(job)
        scoped={'documents':[d for d in campaign['documents'] if d['case_id']==case]}
        initial=manifest(state,scoped,now)
        outputs=[];metrics=[]
        for fast in (False,True):
            start=time.perf_counter();api,store,updated,io=execute(state,job,fast,heavy_reuse=True)
            seconds=time.perf_counter()-start
            updated_plan=manifest(updated,scoped,now)
            incremental=refresh_manifest(initial,updated,scoped,now,store._result_dirty)
            assert incremental==updated_plan
            outputs.append((api.writes,updated,updated_plan))
            metrics.append(dict(seconds=seconds,refresh=io,total_reads=len(api.reads),total_response_bytes=api.bytes,
                plan_hash=digest(api.writes),state_hash=digest(updated),fixpoint_hash=digest(updated_plan),
                new_dependencies=len(updated_plan['new_jobs']),refresh_mode=store.last_result_refresh))
        assert outputs[0]==outputs[1]
        entry=dict(case=case,before=metrics[0],after=metrics[1],exact_equal=True)
        samples.append(entry);print(json.dumps(entry),flush=True)
        a.output.write_text(json.dumps(dict(offline=True,production_writes=0,psp_requests=0,
            timing_excludes='network, SQL, Actions, full window audit',samples=samples,
            seconds=time.perf_counter()-started),indent=2),encoding='utf8')


if __name__=='__main__':main()
