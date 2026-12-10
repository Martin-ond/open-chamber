from copy import deepcopy
from types import SimpleNamespace
import pytest
import run_bulk_pass as runner


def test_unknown_cost_is_conservative_and_expensive_telemetry_only_raises_reserve():
    assert runner.result_admission(120,{},'discover_debate')['allowed']
    assert not runner.result_admission(121,{},'discover_debate')['allowed']
    report={'jobs':[{'job_type':'discover_debate','telemetry':{'elapsed_seconds':220},'refresh_seconds':80}],
            'windows':[{'audit_completed':True,'after_audit_seconds':200}]}
    decision=runner.result_admission(1,report,'discover_debate')
    assert decision['costs']=={'job':275,'refresh':100,'audit':250,'release':30}
    assert not decision['allowed']
    assert runner.result_admission_cost({'jobs':[{'telemetry':{'elapsed_seconds':float('nan')}}]})['job']==180
    assert runner.LEASE_SECONDS==720 and runner.PASS_C_FINAL_SECONDS==570


@pytest.mark.parametrize('durations,expected_windows', [([150,150],2),([10,10,10],1)])
@pytest.mark.parametrize('audit_failure',[False,True])
def test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume(monkeypatch,tmp_path,durations,expected_windows,audit_failure,initial_snapshot=20,preparation_seconds=10,job_type='discover_debate',expect_no_jobs=False,lazy_after_write=False,queue_seconds=None):
    import runtime,light_snapshot,result_maintenance,result_work,processing_evidence_audit
    now=[0.];processed=[];audits=[];releases=[];admitted=[]
    jobs=[dict(id=str(i),job_type=job_type,case_id='c',state='pending') for i in range(len(durations))]
    state={'psp_processing_jobs':jobs,'psp_documents':[],'psp_amendments':[],'psp_event_cases':[]}
    monkeypatch.setattr(runtime,'STATS',{'requests':0})
    def capture(*args,previous=None,**kwargs):
        now[0]+=initial_snapshot if previous is None else 100
        class Snap(dict):pass
        s=Snap(deepcopy(state));s.metrics=[];return s
    monkeypatch.setattr(light_snapshot,'capture',capture)
    monkeypatch.setattr(light_snapshot,'processing_view',lambda s,a:s)
    def verify(*args,**kwargs):
        audits.append(len(processed));now[0]+=5
        if audit_failure:raise ValueError('Provenance conflict')
        return {'provenance':True,'integrity':True}
    monkeypatch.setattr(light_snapshot,'verify',verify)
    def plan(*args):
        pending=[j for j in jobs if j['state']=='pending']
        return {'runnable':pending,'complete':not pending,'exceptions':[]}
    persisted=[]
    def prepare(store,view,*args,**kwargs):
        now[0]+=preparation_seconds
        if queue_seconds is not None and not persisted:
            proposal={**plan(),'new_jobs':[{'id':f'new-{i}'} for i in range(21)]}
            if not kwargs['can_persist'](proposal):
                return view,{**proposal,'admission_deferred':True}
            now[0]+=queue_seconds
            persisted.extend(proposal['new_jobs'])
        return view,plan()
    monkeypatch.setattr(result_maintenance,'prepare',prepare)
    monkeypatch.setattr(result_maintenance,'summary',lambda p:dict(runnable=len(p['runnable']),complete=p['complete'],phase_exceptions=[]))
    def refresh(store,view,j):
        now[0]+=5
        if lazy_after_write:
            from test_transcript_read_context import context
            api,_,row,history=context()
            # Confirmed PN append retained by the existing lease-local view.
            history['confirmed']={'state':'REVIEW REQUIRED'}
            state['psp_amendments']=[row]
            state['_lazy_api']=api
        return deepcopy(state)
    monkeypatch.setattr(result_maintenance,'refresh',refresh)
    monkeypatch.setattr(result_work,'manifest',plan)
    monkeypatch.setattr(runner,'inventory',lambda *_:[])
    monkeypatch.setattr(runner,'exception_inventory',lambda *_:[])
    monkeypatch.setattr(runner,'candidates',lambda view,c,p,a,n:[j for j in jobs if j['state']=='pending' and j['id'] not in a])
    monkeypatch.setattr(runner,'CachedStore',lambda api:SimpleNamespace(checkpoint=None,write_metrics=[]))
    monkeypatch.setattr(processing_evidence_audit,'EvidenceAudit',lambda *a:SimpleNamespace(
        receipts={},reused_receipts=[],admit=lambda j,*args:admitted.append(j['id'])))
    def worker(*args,**kwargs):
        def run(job_ids,**kwargs):
            ident=job_ids[0];assert ident not in processed
            now[0]+=durations[int(ident)];processed.append(ident);jobs[int(ident)]['state']='completed'
            return {'technical_errors':[],'failed_sources':[],'processed':1}
        return SimpleNamespace(run=run)
    monkeypatch.setattr(runner,'worker_for',worker)
    def rpc(name,args):
        if name=='release_sync_lease':releases.append(now[0]);now[0]+=3
        return True
    api=SimpleNamespace(rpc=rpc)
    if audit_failure:
        with pytest.raises(ValueError,match='Provenance conflict'):
            runner.run(api,{'documents':[]},'C',None,None,tmp_path/'r.json',clock=lambda:now[0])
        assert len(audits)==len(releases)==1
        return
    report=runner.run(api,{'documents':[]},'C',None,None,tmp_path/'r.json',clock=lambda:now[0])
    if queue_seconds is not None:
        assert len(persisted)==21
    if expect_no_jobs:
        assert processed==admitted==[]
        assert len(report['windows'])==len(audits)==len(releases)==1
        assert report['stop_reason']=='admission_reserve_no_job_fits'
        assert report['windows'][0]['audit_completed'] and report['windows'][0]['lease_released']
        assert report['windows'][0]['safety_reserve_seconds']>=90
        assert report['status']=='passed_with_exceptions'
        return
    assert processed==[str(i) for i in range(len(jobs))]
    assert admitted==processed
    assert len(report['windows'])==expected_windows==len(audits)==len(releases)
    assert all(w['audit_completed'] and w['lease_released'] and w['safety_reserve_seconds']>=90 for w in report['windows'])
    if expected_windows==2:
        assert report['windows'][0]['jobs']==1
        assert report['windows'][0]['admission_stop']=='next_job_would_consume_audit_reserve'
        assert report['windows'][0]['eligible_work_remaining']
    assert report['result_completion']['complete']
    if lazy_after_write:
        history=state['psp_amendments'][0]['source_metadata']['result_check_audit']
        assert history.base.values is None and not state['_lazy_api'].full
        assert history.appended=={'confirmed':{'state':'REVIEW REQUIRED'}}


@pytest.mark.parametrize('audit_failure',[False,True])
def test_confirmed_pn_refresh_then_admission_preserves_final_audit(monkeypatch,tmp_path,audit_failure):
    test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume(
        monkeypatch,tmp_path,[10,10],1,audit_failure,lazy_after_write=True)


def test_lazy_history_cost_is_unknown_without_reads_or_mutation():
    from test_transcript_read_context import context
    api,_,row,history=context()
    view={'psp_documents':[],'psp_amendments':[row],'psp_event_cases':[]}
    calls=api.calls
    assert runner.result_complexity({'case_id':'c'},view)=='unknown'
    assert api.calls==calls and history.base.values is None and not api.full
    assert runner.result_admission(120,{},'reconcile_result_case','unknown')['allowed']
    assert not runner.result_admission(121,{},'reconcile_result_case','unknown')['allowed']
    assert runner.result_admission_cost({},'reconcile_result_case','unknown')==dict(job=180,refresh=60,audit=180,release=30)
    assert runner.LEASE_SECONDS==720 and runner.PASS_C_FINAL_SECONDS==570
    # Unrelated lazy PN must not penalize a fully known case.
    assert runner.result_complexity({'case_id':'other'},view)=='light'


def test_completed_receipt_contract_not_replaced_by_admission():
    # Admission consumes only timing envelopes, not processing input or receipts.
    report={'retry_receipts':{'e':{'rpc_confirmed':True,'processing_input_sha256':'exact','row_sha256':'exact'}}}
    original=deepcopy(report)
    runner.result_admission(200,report,'discover_debate')
    assert report==original


def test_first_local_job_after_159_seconds_finishes_audit_and_release(monkeypatch,tmp_path):
    test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume(
        monkeypatch,tmp_path,[10],1,False,initial_snapshot=100,preparation_seconds=59,
        job_type='reconcile_result_case')


def test_no_fitting_case_audits_once_and_stops_without_empty_window_loop(monkeypatch,tmp_path):
    test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume(
        monkeypatch,tmp_path,[150],1,False,initial_snapshot=100,preparation_seconds=59,
        expect_no_jobs=True)


def test_complexity_and_measured_cost_are_not_optimistic_averages():
    light=runner.result_admission(159,{},'reconcile_result_case','light')
    normal=runner.result_admission(159,{},'reconcile_result_case','normal')
    assert light['allowed'] and normal['allowed']
    assert light['costs']==dict(job=90,refresh=60,audit=180,release=30)
    assert not runner.result_admission(159,{},'reconcile_result_case','heavy')['allowed']
    assert not runner.result_admission(159,{},'discover_debate','light')['allowed']
    report={'jobs':[{'job_type':'reconcile_result_case','complexity':'light','telemetry':{'elapsed_seconds':x}}
                    for x in (1,2,3,190)]}
    assert runner.result_admission_cost(report,'reconcile_result_case','light')['job']==237.5
    assert not runner.result_admission(159,report,'reconcile_result_case','light')['allowed']
    assert runner.result_complexity({'case_id':'c'},{})=='unknown'
    for n,want in ((2,'light'),(42,'normal'),(152,'heavy')):
        view={'psp_documents':[],'psp_amendments':[{'case_id':'c','source_metadata':{}}]*n,'psp_event_cases':[]}
        assert runner.result_complexity({'case_id':'c'},view)==want


def test_candidate_skips_only_independent_case_heads_and_preserves_order():
    view={'psp_documents':[],'psp_amendments':[{'case_id':'heavy','source_metadata':{}}]*152,'psp_event_cases':[]}
    jobs=[dict(id='a',case_id='heavy',job_type='discover_debate'),
          dict(id='b',case_id='heavy',job_type='reconstruct_result_document'),
          dict(id='c',case_id='light',job_type='reconcile_result_case')]
    job,complexity,decisions=runner.result_candidate(jobs,view,{},159)
    assert job['id']=='c' and complexity=='light'
    assert [d['job_id'] for d in decisions]==['a','c']
    assert runner.result_candidate(jobs,view,{},500)[0] is None
    # Existing one-case window filtering never admits another case mid-window.
    only=runner.result_window_jobs(jobs,[], 'heavy')
    assert runner.result_candidate(only,view,{},159)[0] is None


@pytest.mark.parametrize('snapshot_seconds',[90.6,120,159,190])
def test_slow_safe_snapshot_uses_shared_budget(monkeypatch,tmp_path,snapshot_seconds):
    test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume(
        monkeypatch,tmp_path,[10],1,False,initial_snapshot=snapshot_seconds,
        preparation_seconds=10,job_type='reconcile_result_case')


def test_slow_snapshot_leaves_only_audit_without_repeating_jobs(monkeypatch,tmp_path):
    test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume(
        monkeypatch,tmp_path,[10],1,False,initial_snapshot=300,
        preparation_seconds=10,job_type='reconcile_result_case',expect_no_jobs=True)


def test_transport_delay_fits_derived_deadlines_and_preserves_lease(monkeypatch):
    import bootstrap_io
    now=[90.6];calls=[]
    monkeypatch.setattr(bootstrap_io.time,'monotonic',lambda:now[0])
    def request(*args,**kwargs):
        assert kwargs['timeout']==30
        now[0]+=30;calls.append(now[0])
        return SimpleNamespace(content=b'[]',raise_for_status=lambda:None)
    api=bootstrap_io.MeasuredAPI('https://example.invalid','test',session=SimpleNamespace(request=request))
    deadlines=runner.result_deadlines(0,{})
    api.read_deadline=deadlines['preparation']
    api.request('GET','psp_amendments')
    assert now[0]==120.6
    now[0]=deadlines['preparation']-29
    with pytest.raises(RuntimeError,match='lease reserve'):
        api.request('GET','psp_amendments')
    api.read_deadline=deadlines['audit_reads']
    now[0]=api.read_deadline-30
    api.request('GET','psp_amendments')
    now[0]+=runner.AUDIT_CPU_RESERVE
    api.request('POST','rpc/release_sync_lease')
    assert now[0]==deadlines['release']==570
    assert 660-now[0]>=90 and 720-now[0]>=150


def test_queue_preparation_does_not_write_without_admission(monkeypatch):
    import result_maintenance
    plan={'new_jobs':[{'id':'new'}]}
    monkeypatch.setattr(result_maintenance,'manifest',lambda *args:plan)
    def forbidden(*args):raise AssertionError('Queue mutation without admission')
    store=SimpleNamespace(rpc=forbidden)
    before={}
    after,proposal=result_maintenance.prepare(store,before,{},'2026-10-09',can_persist=lambda p:False)
    assert after is before and proposal['admission_deferred']
    assert plan=={'new_jobs':[{'id':'new'}]}


@pytest.mark.parametrize('queue_seconds,stopped',[(2,False),(60,True)])
def test_actual_queue_write_time_controls_processing_admission(monkeypatch,tmp_path,queue_seconds,stopped):
    # Run 38151963844: 67.44s snapshot + 6.96s preparation. Previously
    # the speculative 60s enqueue + 450s worker/closure rejected all work.
    test_heavy_second_job_defers_light_jobs_continue_full_audit_and_resume(
        monkeypatch,tmp_path,[150],1,False,initial_snapshot=67.44,
        preparation_seconds=6.96,queue_seconds=queue_seconds,expect_no_jobs=stopped)


def test_prepared_jobs_are_confirmed_once_and_plan_reused(monkeypatch):
    import result_maintenance
    rows=[{'id':str(i),'case_id':'c','depends_on':['source'],'state':'pending',
           'available_at':'2026-10-10'} for i in range(21)]
    proposal={'jobs':rows,'new_jobs':rows,'runnable':rows}
    planned=[];written=[]
    monkeypatch.setattr(result_maintenance,'manifest',lambda *a:(planned.append(True) or deepcopy(proposal)))
    monkeypatch.setattr(result_maintenance,'refresh_manifest',lambda previous,*a:previous)
    def rpc(name,args):
        batch=args['p_payload']['psp_processing_jobs'];written.extend(deepcopy(batch))
        return len(batch)
    store=SimpleNamespace(rpc=rpc)
    before={'psp_processing_jobs':[],'psp_documents':[]}
    after,plan=result_maintenance.prepare(store,before,{},'2026-10-11',can_persist=lambda p:True)
    again,plan=result_maintenance.prepare(store,after,{},'2026-10-11',can_persist=lambda p:True)
    assert written==rows and len(planned)==1 and not plan['new_jobs']
    assert again['psp_processing_jobs']==rows


def test_summary_does_not_present_empty_safe_stop_as_completion():
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location('bulk_summary',Path(__file__).parents[1]/'scripts/bulk-summary.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    text=module.render({'phase':'C','result_completion':{'complete':False,'runnable':44},
                        'stop_reason':'admission_reserve_no_job_fits','performance':{'jobs_completed':0}}, {})
    assert 'Result scope: NOT COMPLETE' in text and 'No completed processing work' in text
    assert 'admission_reserve_no_job_fits' in text
