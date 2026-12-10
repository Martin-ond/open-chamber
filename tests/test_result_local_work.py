from copy import deepcopy
import json
from urllib.parse import parse_qs
import pytest
from bootstrap_io import CachedStore
from result_completion import ResultWorker
from result_local_work import metadata_only_document, confirmed_version_only
from result_maintenance import refresh
from result_work import manifest, refresh_manifest
from run_bulk_pass import result_complexity, result_admission
from test_result_completion import snapshot, campaign, NOW
from test_foundation_worker import Memory


class LocalAPI:
    """Offline transport. No network, no production credentials."""
    def __init__(self, state):
        self.memory=Memory()
        self.memory.tables={t:{r.get('id',str(i)):deepcopy(r) for i,r in enumerate(rows)} for t,rows in state.items()}
        self.reads=[];self.bytes=0;self.writes=[]
    def read(self, query):
        table,_,q=query.partition('?');params=parse_qs(q)
        def match(row,key,value):
            if value.startswith('in.('):return str(row.get(key)) in [x.strip('"') for x in value[4:-1].split(',')]
            assert value.startswith('eq.')
            return str(row.get(key))==value[3:]
        fields=params.get('select',['*'])[0]
        result=[deepcopy(row if fields=='*' else {k:row[k] for k in fields.split(',') if k in row})
            for row in self.memory.tables.get(table,{}).values()
            if all(match(row,k,v[0]) for k,v in params.items() if k not in ('select','order'))]
        self.reads.append(query)
        self.bytes+=len(json.dumps(result,ensure_ascii=False).encode())
        return result
    def rpc(self,name,args):
        assert name=='psp_apply_processing_v2'
        self.writes.append(deepcopy(args))
        for table,rows in args['p_payload'].items():
            assert table=='psp_document_versions'
            for row in rows:
                target=self.memory.tables[table][row['id']]
                target.update({k:deepcopy(v) for k,v in row.items() if k!='metadata'})
                target.setdefault('metadata',{}).update(deepcopy(row.get('metadata',{})))
        if args.get('p_finish',True):self.memory.tables['psp_processing_jobs'][args['p_job']]['state']='completed'
        return True
    def snapshot(self):return {t:deepcopy(list(rows.values())) for t,rows in self.memory.tables.items()}


def local_case():
    s=snapshot()
    for d in s['psp_documents']:d['document_kind']='written_amendment'
    p=manifest(s,campaign(s),NOW)
    s['psp_processing_jobs']=deepcopy(p['new_jobs'])
    return s


def execute(s,job,optimized,heavy_reuse=False):
    api=LocalAPI(s);store=CachedStore(api)
    store.result_refresh_enabled=True
    store.heavy_reuse=heavy_reuse
    task={**deepcopy(job),'lease_owner':'offline-owner'}
    ResultWorker(store,lambda _:pytest.fail('network forbidden'),now=lambda:NOW).reconstruct_result_document(task)
    if not optimized:store.result_refresh_writes.clear()
    mark=len(api.reads);byte_mark=api.bytes
    updated=refresh(store,s,job)
    return api,store,updated,dict(reads=len(api.reads)-mark,bytes=api.bytes-byte_mark)


def test_metadata_handler_in_heavy_case_is_proven_not_inferred_from_payload():
    s=local_case();j=s['psp_processing_jobs'][0]
    s['psp_amendments']*=80
    assert result_complexity(j,s)=='document_metadata'
    assert result_admission(159,{},j['job_type'],'document_metadata')['allowed']
    bad=deepcopy(s);bad['psp_documents'][0]['document_kind']='print_document'
    assert not metadata_only_document(j,bad)
    stale={**j,'input_version':'stale'}
    assert not metadata_only_document(stale,s)
    duplicate=deepcopy(s);duplicate['psp_document_versions'].append(deepcopy(duplicate['psp_document_versions'][0]))
    assert not metadata_only_document(j,duplicate)
    assert not result_admission(159,{},'discover_debate','heavy')['allowed']
    large=deepcopy(s);large['psp_document_versions'][0]['extracted_text']='x'*1_000_001
    assert not metadata_only_document(j,large)
    missing=deepcopy(s);missing['psp_document_versions'][0].pop('extracted_text')
    assert not metadata_only_document(j,missing)


def test_exact_plans_refresh_and_fixpoint_dependencies_match():
    s=local_case();initial=deepcopy(s)
    for job in list(s['psp_processing_jobs']):
        before_plan=manifest(s,campaign(s),NOW)
        a,_,full,old_metrics=execute(s,job,False)
        b,store,fast,new_metrics=execute(s,job,True)
        assert a.writes==b.writes
        assert full==fast==b.snapshot()
        assert store.last_result_refresh=='confirmed_document_metadata'
        assert new_metrics['reads'] < old_metrics['reads']
        expected=manifest(full,campaign(s),NOW)
        assert refresh_manifest(before_plan,fast,campaign(s),NOW,store._result_dirty)==expected
        assert manifest(fast,campaign(s),NOW)==expected
        s=fast
    # Deferred closure is still materialized; clearing document jobs is not completion.
    plan=manifest(s,campaign(s),NOW)
    assert any(j['job_type']=='reconcile_result_case' for j in plan['new_jobs'])
    assert not plan['complete']
    assert s['psp_amendments']==initial['psp_amendments']
    # Replaying the exact handler does not duplicate entities/evidence or change results.
    _,_,replayed,_=execute(s,job,True)
    assert replayed==s
    # Run the identical remaining production finalizer to terminal closure on
    # both paths. No summaries/relevance or external acquisition are repeated.
    from test_result_completion import memory
    def close(state):
        store=memory(state);base=store.rpc;ran=[]
        def rpc(name,args):
            result=base(name,args)
            if name=='psp_apply_processing' and args['p_finish']:
                store.tables['psp_processing_jobs'][args['p_job']]['state']='completed'
            return result
        store.rpc=rpc
        worker=ResultWorker(store,lambda _:pytest.fail('external work forbidden'),now=lambda:NOW,follow_events=True)
        for _ in range(5):
            view={t:list(rows.values()) for t,rows in store.tables.items()}
            plan=manifest(view,campaign(state),NOW)
            for j in plan['new_jobs']:store.tables['psp_processing_jobs'][j['id']]=deepcopy(j)
            if not plan['runnable']:
                assert plan['complete'];return view,plan,ran
            task=plan['runnable'][0];assert task['id'] not in ran
            ran.append(task['id']);task={**task,'lease_owner':'offline'}
            worker.result_handlers[task['job_type']](task)
        pytest.fail('Unclosed fixpoint')
    assert close(full)==close(fast)


@pytest.mark.parametrize('field,value', [('content_sha256','changed'),('document_id','other'),
                                        ('extraction_state','failed')])
def test_unexpected_version_change_cannot_use_short_refresh(field,value):
    s=local_case();j=s['psp_processing_jobs'][0]
    api=LocalAPI(s);store=CachedStore(api)
    store.result_refresh_enabled=True
    ResultWorker(store,lambda _:None,now=lambda:NOW).reconstruct_result_document({**j,'lease_owner':'x'})
    witness=store.result_refresh_writes[j['id']][0]
    row=deepcopy(api.memory.tables['psp_document_versions'][j['payload']['version_id']])
    row[field]=value
    assert not confirmed_version_only(witness,row)


def test_unknown_write_or_source_change_uses_full_graph_refresh():
    s=local_case();j=s['psp_processing_jobs'][0]
    api=LocalAPI(s);store=CachedStore(api)
    store.result_refresh_enabled=True
    ResultWorker(store,lambda _:None,now=lambda:NOW).reconstruct_result_document({**j,'lease_owner':'x'})
    store.result_refresh_writes[j['id']].append(None)  # Additional source/dependency transaction.
    refresh(store,s,j)
    assert store.last_result_refresh=='full_case_graph'
    assert any(q.startswith('psp_amendments?') for q in api.reads)


def test_no_confirmed_write_never_takes_short_refresh():
    s=local_case();store=CachedStore(LocalAPI(s));refresh(store,s,s['psp_processing_jobs'][0])
    assert store.last_result_refresh=='full_case_graph'


def test_metadata_refresh_preserves_shared_event_invalidation():
    s=local_case();j=s['psp_processing_jobs'][0]
    s['psp_event_cases'].append({'case_id':'related','event_id':s['psp_event_cases'][0]['event_id']})
    _,store,_,_=execute(s,j,True)
    assert 'related' in store._result_dirty


def test_multiple_light_jobs_in_large_case_finish_one_audited_window(monkeypatch,tmp_path):
    import run_bulk_pass as runner
    from test_audit_reserve import test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume
    s=local_case();s['psp_amendments']*=80;j=s['psp_processing_jobs'][0]
    complexity=result_complexity(j,s)
    assert complexity=='document_metadata'
    monkeypatch.setattr(runner,'result_complexity',lambda *_:complexity)
    test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume(
        monkeypatch,tmp_path,[2]*8,1,False,initial_snapshot=90,preparation_seconds=3,
        job_type='reconstruct_result_document')
