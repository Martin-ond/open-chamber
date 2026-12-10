"""Existing result worker, full reconciliation and delta transactions; no network."""
from copy import deepcopy
import pytest
from bootstrap_io import CachedStore
from result_completion import ResultWorker
from test_transcript_read_context import ContextAPI
from test_result_evidence_boundary import committee_store, delta_rpc, source, open_source_plan, NOW
from test_foundation_worker import Memory


class ReconciliationAPI(ContextAPI):
    def __init__(self,tables):
        super().__init__()
        self.tables.update(deepcopy(tables))
        self.reads=[];self.writes=[]

    def read(self,query):
        from urllib.parse import parse_qs
        self.reads.append(query)
        table,_,raw=query.partition('?');params=parse_qs(raw)
        rows=self.tables.get(table,[])
        for field,values in params.items():
            if field=='select':continue
            value=values[0]
            ids=value[4:-1].replace('"','').split(',') if value.startswith('in.') else [value[3:]]
            rows=[r for r in rows if str(r.get(field)) in ids]
        if params.get('select')==['id']:rows=[{'id':r['id']} for r in rows]
        return self.account(rows)

    def rpc(self,name,args):
        if name=='psp_snapshot_fingerprints':return super().rpc(name,args)
        assert name in ('psp_apply_processing_delta','psp_apply_processing_v2')
        self.writes.append(deepcopy(args))
        memory=Memory()
        memory.tables={t:{r.get('id',str(i)):r for i,r in enumerate(rows)} for t,rows in self.tables.items()}
        delta_rpc(memory)
        memory.rpc(name,args)
        self.tables={t:list(rows.values()) for t,rows in memory.tables.items()}
        return True


def inputs():
    memory,task=committee_store();delta_rpc(memory)
    worker=ResultWorker(memory,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True)
    source(worker,task)
    plan=open_source_plan(memory,'psp:10:print:67')
    task=next(j for j in plan['runnable'] if j['job_type']=='reconcile_result_case')
    return {t:list(rows.values()) for t,rows in memory.tables.items()},dict(task,lease_owner='offline')


def execute(tables,task,preloaded=True):
    api=ReconciliationAPI(tables);store=CachedStore(api);store.heavy_reuse=True
    if not preloaded:store.prepare_transcript=lambda *a,**k:None
    worker=ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True)
    worker.reconcile_result_case(task)
    return api,store,worker


def test_complete_152_pn_reconciliation_equal_cas_plan_lazy_history_and_resume():
    tables,task=inputs()
    baseline,_,_=execute(tables,task,False)
    api,store,worker=execute(tables,task)
    assert api.writes==baseline.writes  # Exact expected values, evidence and audit appends.
    assert api.tables==baseline.tables
    assert len(api.reads)<len(baseline.reads)/2
    assert not api.full
    assert not any(q.startswith('psp_document_versions?') for q in api.reads)
    assert api.writes[-1]['p_finish'] is True
    rows=api.tables['psp_amendments']
    assert len(rows)==152
    assert sum(a['source_metadata']['result_checks']['committee']['state']=='VERIFIED RESULT' for a in rows)==122
    assert not any(a['source_metadata']['result_checks']['plenary']['state']=='VERIFIED RESULT' for a in rows)
    assert api.tables['psp_processing_jobs'][0]['state']=='pending'
    before=deepcopy(rows);api.writes=[]
    worker.reconcile_result_case(task)
    assert api.tables['psp_amendments']==before
    assert not any(w['p_payload'].get('psp_amendment_metadata_deltas') for w in api.writes)


def test_reconciliation_stale_delta_rejected_after_preload():
    tables,task=inputs();api=ReconciliationAPI(tables)
    store=CachedStore(api);store.heavy_reuse=True
    original=api.rpc
    def race(name,args):
        deltas=args.get('p_payload',{}).get('psp_amendment_metadata_deltas',[])
        if deltas:
            row=next(r for r in api.tables['psp_amendments'] if r['id']==deltas[0]['id'])
            row['source_metadata']['result_checks']['committee']['state']='concurrent change'
        return original(name,args)
    api.rpc=race
    worker=ResultWorker(store,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True)
    with pytest.raises(AssertionError):worker.reconcile_result_case(task)
    assert not store.entities and not store.cache


def test_reconciliation_conflict_remains_a_hard_stop():
    tables,task=inputs()
    outcome=next(a['source_metadata']['outcomes'][0] for a in tables['psp_amendments'] if a['source_metadata'].get('outcomes'))
    outcome['body_id']='PSP'
    with pytest.raises(ValueError,match='conflict'):execute(tables,task)
