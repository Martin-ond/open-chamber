from copy import deepcopy
from datetime import datetime, timezone
import pytest
from bulk_passes import candidates, worker_for, exception_inventory
import bulk_passes

NOW=datetime(2026,9,28,tzinfo=timezone.utc)


@pytest.fixture
def data(monkeypatch):
    rows=[dict(id='d',case_id='c',blocked=False,extracted=False,
               classification='REQUIRED_FOR_ACTIVE_CASE',document_kind='print_document')]
    monkeypatch.setattr(bulk_passes,'inventory',lambda *_:deepcopy(rows))
    jobs=[dict(id=t,job_type=t,document_id='d',case_id='c',state='pending',
               available_at='2026-09-01T00:00:00+00:00')
          for t in ('extract_document','interpret_document','discover_debate')]
    s={'psp_processing_jobs':jobs,'psp_amendments':[{'case_id':'c','source_metadata':{'result_checks':{'plenary':{'pending_jobs':['discover_debate']}}}}]}
    return s,rows


def test_phases_are_disjoint_and_content_does_not_wait_for_results(data):
    s,rows=data
    assert [j['id'] for j in candidates(s,{},'A',set(),NOW)]==['extract_document']
    assert candidates(s,{},'B',set(),NOW)==[]
    rows[0]['extracted']=True
    assert candidates(s,{},'A',set(),NOW)==[]
    assert [j['id'] for j in candidates(s,{},'B',set(),NOW)]==['interpret_document']
    assert candidates(s,{},'D',set(),NOW)==[]


def test_backoff_blockers_and_attempts_not_bypassed(data):
    s,rows=data
    assert candidates(s,{},'A',{'extract_document'},NOW)==[]
    s['psp_processing_jobs'][0]['available_at']='2026-10-01T00:00:00+00:00'
    assert candidates(s,{},'A',set(),NOW)==[]
    rows[0]['blocked']=True
    assert candidates(s,{},'A',set(),NOW)==[]


def test_pass_a_uses_original_worker_without_result_reconciliation():
    w=worker_for('A',object(),lambda _:None)
    assert not w.follow_events
    assert w.max_jobs==1 and w.seconds==150
    assert worker_for('B',object(),lambda _:None).follow_events



def test_pass_b_skips_completed_content_even_with_stale_pending_job(data):
    s,rows=data
    rows[0].update(extracted=True,interpreted=True)
    assert candidates(s,{},'B',set(),NOW)==[]


def test_pass_b_prioritizes_pn_over_result_sources(data):
    s,rows=data
    rows[0].update(extracted=True,classification='REQUIRED_FOR_RESULT_RECONSTRUCTION')
    rows.append({**rows[0],'id':'pn','document_kind':'written_amendment'})
    s['psp_processing_jobs'].append({**s['psp_processing_jobs'][1],'id':'pn-job','document_id':'pn'})
    assert [j['id'] for j in candidates(s,{},'B',set(),NOW)]==['pn-job','interpret_document']


def test_pass_b_cannot_fetch_even_if_handler_accidentally_requests_source():
    calls=[]
    w=worker_for('B',object(),lambda url:calls.append(url))
    with pytest.raises(RuntimeError,match='cannot fetch'):
        w.get('https://www.psp.cz/sqw/text/orig2.sqw?idd=1')
    assert not calls and w.requests==0


def test_pass_b_audit_allows_metadata_but_preserves_sources_and_exceptions():
    from bulk_passes import verify_pass_b
    before={t:[] for t in ('psp_cases','psp_documents','psp_parliamentary_events','psp_event_cases',
        'psp_event_documents','psp_source_references','psp_source_links','psp_processing_jobs')}
    before['psp_document_versions']=[{'id':'v','extracted_text':'original','metadata':{}}]
    before['psp_processing_jobs']=[{'id':'blocked','job_type':'extract_document','state':'blocked'}]
    after=deepcopy(before)
    after['psp_document_versions'][0]['metadata']={'summary':{'state':'unverified'}}
    assert all(verify_pass_b(before,after).values())
    after['psp_processing_jobs'][0]['state']='pending'
    with pytest.raises(ValueError,match='acquisition/result'):verify_pass_b(before,after)
    after=deepcopy(before);after['psp_document_versions'][0]['extracted_text']='changed'
    with pytest.raises(ValueError,match='content changed'):verify_pass_b(before,after)


def test_pass_b_positions_interpretation_defers_result_reconstruction(monkeypatch):
    from test_foundation_worker import setup_doc
    import foundation_worker as module
    store,task=setup_doc()
    store.tables['psp_documents']['d'].update(document_kind='print_document',category='positions')
    store.tables['psp_document_versions']={'v':dict(id='v',document_id='d',extraction_state='read',
        extracted_text='Official committee document B1 SD 1731. Recommendation to accept.',
        metadata={'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'})}
    task['payload']={'version_id':'v'}
    def forbidden(*args,**kwargs):raise AssertionError('PASS C was invoked')
    monkeypatch.setattr(module,'procedure_map',forbidden)
    monkeypatch.setattr(module,'committee_recommendations',forbidden)
    w=worker_for('B',store,forbidden)
    w.interpret_document(task)
    payload=store.commits[-1]['p_payload']
    assert set(payload)=={'psp_document_versions'}
    meta=payload['psp_document_versions'][0]['metadata']
    assert meta['interpreter_version'] and meta['relevance']
    assert meta['result_reconstruction_deferred'] is True


def test_exception_pass_is_non_destructive(data):
    s,_=data;s['psp_processing_jobs'][0]['state']='retry'
    original=deepcopy(s)
    assert len(exception_inventory(s,{'documents':[{'id':'d','case_id':'c'}]}))==1
    assert s==original


@pytest.mark.parametrize('corruption',['audit','outcome','identity'])
def test_pass_b_rejects_amendment_audit_or_provenance_corruption(corruption):
    from bulk_passes import verify_pass_b
    before={t:[] for t in ('psp_cases','psp_documents','psp_parliamentary_events','psp_event_cases',
        'psp_event_documents','psp_source_references','psp_source_links','psp_processing_jobs','psp_document_versions')}
    before['psp_amendments']=[dict(id='a',case_id='c',source_metadata={
        'result_check_audit':{'old':{'source':'official'}},'outcomes':[{'state':'verified'}]})]
    after=deepcopy(before);a=after['psp_amendments'][0]
    if corruption=='audit':a['source_metadata']['result_check_audit']={}
    if corruption=='outcome':a['source_metadata']['outcomes']=[]
    if corruption=='identity':a['case_id']='other'
    with pytest.raises(ValueError,match='PASS B'):verify_pass_b(before,after)


def test_actual_extractor_defers_interpretation_and_reuses_saved_content():
    from test_foundation_worker import setup_doc
    from io import BytesIO
    from docx import Document
    from types import SimpleNamespace
    store,task=setup_doc();buf=BytesIO();doc=Document()
    doc.add_paragraph('Official source content sufficient for extraction without any procedural interpretation.')
    doc.save(buf);calls=[]
    worker=worker_for('A',store,lambda url:(calls.append(url) or SimpleNamespace(content=buf.getvalue())))
    worker.extract_document(task);worker.extract_document(task)
    assert len(calls)==1
    assert len(store.tables['psp_document_versions'])==1
    assert len(store.tables['psp_source_links'])==2
    assert all(j['job_type']=='interpret_document' for j in store.tables['psp_processing_jobs'].values())
    assert not any('psp_amendments' in c['p_payload'] for c in store.commits)


@pytest.mark.parametrize('technical',[False,True])
def test_multiple_source_failures_continue_but_db_failure_stops(monkeypatch,tmp_path,technical):
    import run_bulk_pass as runner
    import runtime
    from types import SimpleNamespace
    calls=[];done=set();leases=[]
    jobs=[dict(id=str(i),document_id=str(i)) for i in range(4)]
    state={'psp_processing_jobs':[], 'psp_amendments':[], 'psp_document_versions':[]}
    monkeypatch.setattr(runtime,'STATS',{'requests':0})
    monkeypatch.setattr(runner,'snapshot',lambda api:deepcopy(state))
    monkeypatch.setattr(runner,'inventory',lambda *_:[])
    monkeypatch.setattr(runner,'candidates',lambda view,c,p,a,n:[j for j in jobs if j['id'] not in a])
    monkeypatch.setattr(runner,'exception_inventory',lambda *_:[])
    monkeypatch.setattr(runner,'verify_integrity',lambda *_:{'passed':True})
    monkeypatch.setattr(runner,'CachedStore',lambda api:SimpleNamespace(read=lambda _:[],checkpoint=None))
    def worker(*args,**kwargs):
        def run(**kw):
            calls.extend(kw['job_ids'])
            return {'technical_errors':[{'error_type':'HTTPError'}] if technical else [],
                    'failed_sources':[{'reason':'Timeout'}]}
        return SimpleNamespace(run=run)
    monkeypatch.setattr(runner,'worker_for',worker)
    api=SimpleNamespace(rpc=lambda name,args:(leases.append(name) or True))
    if technical:
        with pytest.raises(RuntimeError,match='DB/parser/integrity'):
            runner.run(api,{'documents':[]},'A',None,None,tmp_path/'report.json')
        assert calls==['0']
    else:
        runner.run(api,{'documents':[]},'A',None,None,tmp_path/'report.json')
        assert calls==['0','1','2','3']
    assert leases[-1]=='release_sync_lease'


def test_checkpoint_failure_stops_before_claim_and_releases_lease(monkeypatch,tmp_path):
    import run_bulk_pass as runner
    import runtime
    from types import SimpleNamespace
    leases=[]
    monkeypatch.setattr(runtime,'STATS',{'requests':0})
    monkeypatch.setattr(runner,'snapshot',lambda _: {'psp_processing_jobs':[]})
    monkeypatch.setattr(runner,'inventory',lambda *_:[])
    monkeypatch.setattr(runner,'CachedStore',lambda _:SimpleNamespace(checkpoint=None))
    monkeypatch.setattr(runner,'candidates',lambda *_:[{'id':'j','document_id':'d'}])
    monkeypatch.setattr(runner,'save',lambda *_:(_ for _ in ()).throw(OSError('disk failed')))
    api=SimpleNamespace(rpc=lambda name,args:(leases.append(name) or True))
    with pytest.raises(OSError):runner.run(api,{'documents':[]},'A',None,None,tmp_path/'report.json')
    assert leases==['acquire_sync_lease','release_sync_lease']


@pytest.mark.parametrize('seconds,allowed',[(65,True),(120,True),(121,False)])
def test_profiled_preflight_budget_preserves_release_and_stops_before_work(monkeypatch,tmp_path,seconds,allowed):
    import run_bulk_pass as r
    import runtime
    from types import SimpleNamespace
    now=[0.0];leases=[];claims=[]
    monkeypatch.setattr(runtime,'STATS',{'requests':0})
    def snap(api):
        now[0]+=seconds
        return {'psp_processing_jobs':[]}
    monkeypatch.setattr(r,'snapshot',snap)
    monkeypatch.setattr(r,'inventory',lambda *_:[])
    monkeypatch.setattr(r,'candidates',lambda *_:[])
    monkeypatch.setattr(r,'exception_inventory',lambda *_:[])
    monkeypatch.setattr(r,'verify_integrity',lambda *_:{'pass':True})
    monkeypatch.setattr(r,'CachedStore',lambda _:SimpleNamespace(checkpoint=None))
    monkeypatch.setattr(r,'worker_for',lambda *a,**k:claims.append(True))
    api=SimpleNamespace(rpc=lambda name,args:leases.append(name) or True)
    if allowed:
        report=r.run(api,{'documents':[]},'A',None,None,tmp_path/'r.json',clock=lambda:now[0])
        assert report['windows'][0]['preflight_seconds']==seconds
    else:
        with pytest.raises(RuntimeError,match='lease reserve'):
            r.run(api,{'documents':[]},'A',None,None,tmp_path/'r.json',clock=lambda:now[0])
    assert not claims and leases[-1]=='release_sync_lease'
    assert r.ADMISSION_SECONDS+r.JOB_SECONDS+r.AUDIT_SECONDS+r.AUDIT_CPU_RESERVE<=r.LEASE_SECONDS-r.RELEASE_RESERVE


def test_snapshot_profile_preserves_every_row_and_reports_only_metrics():
    import run_bulk_pass as r
    from types import SimpleNamespace
    api=SimpleNamespace(read=lambda q:[{'private':'content'}])
    metrics=[];rows=r.measured_snapshot(api,metrics)
    assert len(rows)==len(metrics)==27
    assert all(v==[{'private':'content'}] for v in rows.values())
    assert 'private' not in str(metrics) and 'content' not in str(metrics)


@pytest.mark.parametrize('phase',['A','B'])
@pytest.mark.parametrize('count',[1,2])
def test_final_eligible_job_stops_without_an_extra_window(monkeypatch,tmp_path,phase,count):
    import run_bulk_pass as r
    import runtime
    from types import SimpleNamespace
    now=[0.0];leases=[];snapshots=[];processed=[];audits=[];checkpoints=[]
    kind={'A':'extract_document','B':'interpret_document','C':'discover_debate'}[phase]
    jobs=[dict(id=str(i),job_type=kind,document_id='d',case_id='c',state='pending',
               available_at='2026-09-01T00:00:00+00:00') for i in range(count)]
    # Neither another phase nor a future retry is eligible for this pass.
    jobs += [dict(jobs[0],id='future',state='retry',available_at='9999-01-01T00:00:00+00:00'),
             dict(jobs[0],id='other-phase',job_type='interpret_document' if phase!='B' else 'extract_document')]
    state={'psp_processing_jobs':jobs,'psp_document_versions':[],
           'psp_amendments':[dict(case_id='c',source_metadata={'result_checks':{'plenary':{'pending_jobs':[j['id'] for j in jobs]}}})]}
    rows=[dict(id='d',case_id='c',blocked=False,extracted=phase!='A',interpreted=False,
               document_kind='print_document',classification='REQUIRED_FOR_ACTIVE_CASE')]
    monkeypatch.setattr(runtime,'STATS',{'requests':0})
    monkeypatch.setattr(bulk_passes,'inventory',lambda *_:deepcopy(rows))
    monkeypatch.setattr(r,'inventory',lambda *_:deepcopy(rows))
    def snapshot(api):
        snapshots.append(True)
        if len(snapshots)>2*count:raise AssertionError('Unnecessary full snapshot')
        return deepcopy(state)
    monkeypatch.setattr(r,'snapshot',snapshot)
    monkeypatch.setattr(r,'verify_integrity',lambda *_:(audits.append('integrity') or {'pass':True}))
    monkeypatch.setattr(r,'verify_pass_b',lambda *_:{'pass_b':True})
    monkeypatch.setattr(r,'exception_inventory',lambda *_:[])
    monkeypatch.setattr(r,'CachedStore',lambda _:SimpleNamespace(
        read=lambda query:deepcopy(state[query.partition('?')[0]]),checkpoint=None))
    original_save=r.save
    def save(path,report):
        checkpoints.append(deepcopy(report.get('checkpoint')));original_save(path,report)
    monkeypatch.setattr(r,'save',save)
    def worker(*args,**kwargs):
        def run(job_ids,**kwargs):
            assert job_ids[0] not in processed
            processed.extend(job_ids)
            next(j for j in jobs if j['id']==job_ids[0])['state']='completed'
            now[0]+=r.ADMISSION_SECONDS  # One job/window, without bypassing the final audit.
            return {'technical_errors':[],'failed_sources':[]}
        return SimpleNamespace(run=run)
    monkeypatch.setattr(r,'worker_for',worker)
    api=SimpleNamespace(rpc=lambda name,args:(leases.append(name) or True))
    report=r.run(api,{'documents':[{'id':'d','case_id':'c'}]},phase,None,None,tmp_path/'report.json',clock=lambda:now[0])
    assert processed==[str(i) for i in range(count)]
    assert len(snapshots)==2*count and len(audits)==count
    assert leases==['acquire_sync_lease','release_sync_lease']*count
    assert [w['eligible_work_remaining'] for w in report['windows']]==[True]*(count-1)+[False]
    assert sum(c and c.get('state')=='audited' for c in checkpoints)==count
    assert report['checkpoint']['state']=='lease_released'
    assert report['stop_reason']=='no_eligible_runnable_work' and report['status']=='passed'


def test_bulk_pagination_reduces_calls_without_changing_exact_count_safety():
    from bootstrap_io import MeasuredAPI
    from test_bootstrap_execution import Session
    from run_bulk_pass import SNAPSHOT_PAGE_SIZES
    rows=[{'id':str(i)} for i in range(1000)]
    s=Session([(rows,'0-999/1001'),([{'id':'1000'}],'1000-1000/1001')])
    result=MeasuredAPI('https://example.invalid','unused',s,page_sizes=SNAPSHOT_PAGE_SIZES).read('psp_source_links?select=*')
    assert len(result)==1001 and len(s.calls)==2
    assert dict(s.calls[0]['params'])['limit']==1000
    assert SNAPSHOT_PAGE_SIZES['psp_amendments']==50
    assert 'psp_document_versions' not in SNAPSHOT_PAGE_SIZES


def test_large_pn_snapshot_keeps_every_audit_row_in_bounded_pages():
    from bootstrap_io import MeasuredAPI
    from test_bootstrap_execution import Session
    from run_bulk_pass import SNAPSHOT_PAGE_SIZES
    rows=[dict(id=str(i),source_metadata={'result_check_audit':{'old':{'evidence':str(i)}}}) for i in range(530)]
    pages=[(rows[i:i+50],f'{i}-{min(i+49,529)}/530') for i in range(0,530,50)]
    s=Session(pages)
    result=MeasuredAPI('https://example.invalid','unused',s,page_sizes=SNAPSHOT_PAGE_SIZES).read('psp_amendments?select=*&order=id')
    assert result==rows and len(s.calls)==11
    assert all(dict(c['params'])['limit']==50 for c in s.calls)
    assert [dict(c['params'])['offset'] for c in s.calls]==list(range(0,530,50))


def test_pass_c_window_keeps_one_case_and_ninety_second_deadline_margin():
    import run_bulk_pass as r
    docs=[{'id':'d1','case_id':'c1'},{'id':'d2','case_id':'c2'}]
    jobs=[{'id':'a','case_id':'c1'},{'id':'b','document_id':'d1'},
          {'id':'c','case_id':'c2'},{'id':'d','document_id':'d2'}]
    assert r.result_window_jobs(jobs,docs,None)==jobs
    assert [j['id'] for j in r.result_window_jobs(jobs,docs,'c1')]==['a','b']
    assert [j['id'] for j in r.result_window_jobs(jobs,docs,'c2')]==['c','d']
    deadlines=r.result_deadlines(0,{})
    assert deadlines['preparation']+180+30==570
    assert deadlines['release']+90==660
    assert 660-r.PASS_C_FINAL_SECONDS>=90
    assert r.LEASE_SECONDS==720
