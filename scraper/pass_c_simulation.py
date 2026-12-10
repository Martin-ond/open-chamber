"""Run existing result-only handlers against an isolated memory transaction sink.

No network, credentials, queue claims, production RPC, or workflow dispatch.
Source-dependent handlers are listed separately: missing response bodies cannot
be simulated honestly. This is not a replacement for PostgreSQL integrity CI.
"""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import time
from urllib.parse import parse_qs

from bootstrap_io import CachedStore
from foundation_worker import Blocked
from heavy_reads import seed
from result_completion import ResultWorker
from result_work import manifest, RESULT_DOCUMENT, RESULT_CASE


class NoExternalSource(RuntimeError):pass


def key(row):
    return row.get('id') or tuple(sorted((k,v) for k,v in row.items() if k.endswith('_id') or k=='relationship'))


class MemoryAPI:
    def __init__(self,snapshot):
        self.base=snapshot;self.overlay={};self.reads=[];self.writes=[]

    def rows(self,table):
        values={key(r):r for r in self.base.get(table,[])}
        values.update(self.overlay.get(table,{}))
        return list(values.values())

    def read(self,query):
        table,_,raw=query.partition('?');params=parse_qs(raw);rows=self.rows(table)
        for field,values in params.items():
            if field in ('select','order'):continue
            value=values[0]
            if value.startswith('eq.'):rows=[r for r in rows if str(r.get(field))==value[3:]]
            elif value.startswith('in.('):
                ids={v.strip('"') for v in value[4:-1].split(',')};rows=[r for r in rows if str(r.get(field)) in ids]
            else:raise ValueError('Unsupported offline read filter: '+field)
        fields=params.get('select',['*'])[0]
        if fields!='*':rows=[{k:r.get(k) for k in fields.split(',')} for r in rows]
        size=len(json.dumps(rows,ensure_ascii=False).encode())
        self.reads.append(dict(table=table,rows=len(rows),bytes=size,fields=fields))
        return deepcopy(rows)

    def rpc(self,name,args):
        if name not in ('psp_apply_processing_v2','psp_apply_processing_delta'):
            raise AssertionError('Offline simulation forbids remote operation: '+name)
        payload=args['p_payload'];size=len(json.dumps(args,allow_nan=False).encode())
        self.writes.append(dict(rpc=name,bytes=size,finish=args.get('p_finish'),
            tables={t:len(rows) for t,rows in payload.items()},
            max_delta_bytes=max((len(json.dumps(d).encode()) for d in payload.get('psp_amendment_metadata_deltas',[])),default=0)))
        # Validate the complete delta set before publishing any in-memory change.
        staged={}
        for d in payload.get('psp_amendment_metadata_deltas',[]):
            old=next(r for r in self.rows('psp_amendments') if r['id']==d['id']);new=deepcopy(old)
            meta=new['source_metadata'];history=meta.get('result_check_audit',{})
            for k,v in d['changes'].items():
                expected=d['expected'][k]
                if k in meta and meta[k]==v:continue
                if (k in meta)!=expected['present'] or (k in meta and meta[k]!=expected['value']):raise ValueError('Offline CAS conflict')
            if any(k in history and history[k]!=v for k,v in d['audit_append'].items()):raise ValueError('Offline audit conflict')
            meta.update(deepcopy(d['changes']))
            if d['audit_append']:meta['result_check_audit']={**history,**deepcopy(d['audit_append'])}
            staged[d['id']]=new
        for table,rows in payload.items():
            if table=='psp_amendment_metadata_deltas':continue
            prior={key(r):r for r in self.rows(table)}
            for row in rows:
                identity=key(row);old=prior.get(identity,{})
                new={**deepcopy(old),**deepcopy(row)}
                for field in ('metadata','source_metadata'):
                    if field in row:new[field]={**deepcopy(old.get(field,{})),**deepcopy(row[field])}
                self.overlay.setdefault(table,{})[identity]=new
        self.overlay.setdefault('psp_amendments',{}).update(staged)
        return True


def simulate_job(snapshot,current,now):
    api=MemoryAPI(snapshot);store=CachedStore(api)
    docs={d['id']:d for d in snapshot['psp_documents']}
    case_id=current.get('case_id') or docs[current['document_id']]['case_id']
    case_docs={d['id'] for d in docs.values() if d['case_id']==case_id}
    seed(store,{'psp_amendments':[a for a in snapshot['psp_amendments'] if a['case_id']==case_id],
        'psp_document_versions':[v for v in snapshot['psp_document_versions'] if v['document_id'] in case_docs]})
    def no_fetch(url):raise NoExternalSource(url)
    worker=ResultWorker(store,no_fetch,now=lambda:now,follow_events=True)
    current={**deepcopy(current),'lease_owner':'00000000-0000-0000-0000-000000000001'}
    started=time.monotonic();error=None
    try:worker.result_handlers[current['job_type']](current)
    except Exception as exc:error=dict(type=type(exc).__name__,message=str(exc)[:300])
    return dict(job_id=current['id'],case_id=case_id,job_type=current['job_type'],error=error,
        seconds=time.monotonic()-started,logical_reads=store.logical_reads,
        read_bytes=sum(r['bytes'] for r in api.reads),largest_read=max((r['bytes'] for r in api.reads),default=0),
        writes=api.writes,final_confirmed=bool(api.writes and api.writes[-1]['finish']),
        oversized_write_count=sum(w['bytes']>750_000 for w in api.writes))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--snapshot',type=Path,required=True);p.add_argument('--campaign',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--as-of',required=True);a=p.parse_args()
    snapshot=json.loads(a.snapshot.read_text(encoding='utf-8'));campaign=json.loads(a.campaign.read_text(encoding='utf-8'))
    plan=manifest(snapshot,campaign,a.as_of);results=[]
    work=[j for j in plan['jobs'] if j['state']!='completed' and j['job_type'] in (RESULT_DOCUMENT,RESULT_CASE)]
    for index,job in enumerate(work):
        results.append(simulate_job(snapshot,job,a.as_of))
        a.output.write_text(json.dumps(dict(production_writes=0,external_requests=0,results=results,
            planned=len(work),complete=len(results)==len(work)),ensure_ascii=False),encoding='utf-8')
        if index%25==0:print(json.dumps(dict(done=index+1,total=len(work),errors=sum(bool(r['error']) for r in results))),flush=True)
    print(json.dumps(dict(done=len(results),errors=sum(bool(r['error']) for r in results),
        oversized_jobs=sum(bool(r['oversized_write_count']) for r in results))),flush=True)
