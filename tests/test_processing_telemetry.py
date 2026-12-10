import pytest
from processing_telemetry import Telemetry, performance, CATEGORIES


def test_exclusive_nested_clock_failure_and_no_double_count():
    now=[0.];t=Telemetry(lambda:now[0]);mark=t.mark()
    with t.span('result_reconstruction'):
        now[0]+=2
        with pytest.raises(ValueError):
            with t.span('db_reads'):
                now[0]+=3
                raise ValueError('unchanged failure')
        now[0]+=4
    now[0]+=1
    r=t.since(mark)
    assert r['seconds_by_category']['result_reconstruction']==6
    assert r['seconds_by_category']['db_reads']==3
    assert r['seconds_by_category']['other_orchestration_overhead']==1
    assert sum(r['seconds_by_category'].values())==r['elapsed_seconds']==10
    assert r['inclusive_seconds']['result_reconstruction']==9
    assert not t.stack


def window(number,case,completed,created,before,after):
    return dict(number=number,case_id=case,audit_completed=True,lease_released=True,integrity={'safe':True},
        result_before={'runnable':before},result_after={'runnable':after},
        telemetry=dict(elapsed_seconds=100,seconds_by_category={c:100 if c=='db_reads' else 0 for c in CATEGORIES},
                       jobs_completed=completed,jobs_created_by_fixpoint=created))


def test_aggregate_rates_p95_case_time_and_failed_window_exclusion():
    a=window(1,'a',2,1,10,9);b=window(2,'a',1,0,9,8);c=window(1,'b',3,2,8,7)
    failed=window(3,'c',100,100,7,0);failed['audit_completed']=False
    reports=[{'windows':[a,b,failed],'jobs':[
        {'window':1,'telemetry':{'elapsed_seconds':10}},
        {'window':2,'telemetry':{'elapsed_seconds':20}},
        {'window':3,'telemetry':{'elapsed_seconds':999}}]},
        {'windows':[c],'jobs':[{'window':1,'telemetry':{'elapsed_seconds':30}}]}]
    result=performance(reports)
    assert result['production_sample_ready']
    assert result['successful_windows']==3
    assert result['jobs_completed_per_hour']==72
    assert result['jobs_created_by_fixpoint_per_hour']==36
    assert result['net_runnable_backlog_reduction_per_hour']==36
    assert result['job_duration']=={'count':3,'average_seconds':20,'p95_seconds':30}
    assert result['case_duration']['average_seconds']==150
    assert result['seconds_by_category']['db_reads']==300


def test_no_retroactive_metrics_for_uninstrumented_reports():
    result=performance([{'windows':[{'integrity':{'safe':True}}]}])
    assert not result['production_sample_ready']
    assert result['jobs_completed_per_hour'] is None


def test_failed_lease_release_is_not_a_successful_measurement_window():
    w=window(1,'c',10,0,10,0);w['lease_released']=False
    assert performance([{'windows':[w]}])['successful_windows']==0


def test_rest_classification_includes_failed_and_targeted_calls():
    from bootstrap_io import MeasuredAPI
    from types import SimpleNamespace
    now=[0.];t=Telemetry(lambda:now[0]);mark=t.mark()
    def request(*args,**kwargs):
        now[0]+=2
        return SimpleNamespace(content=b'{}',raw=None,raise_for_status=lambda:None)
    api=MeasuredAPI('https://example.invalid','unused',session=SimpleNamespace(request=request));api.telemetry=t
    api.request('POST','rpc/psp_snapshot_fingerprints',json={'p_full':False})
    api.request('POST','rpc/psp_snapshot_fingerprints',json={'p_full':True})
    api.request('GET','psp_amendments',params=[('select','*'),('id','eq.pn')])
    api.request('POST','rpc/psp_apply_processing_delta',json={})
    r=t.since(mark)
    assert r['seconds_by_category']['db_reads']==2
    assert r['seconds_by_category']['targeted_heavy_reads']==4
    assert r['seconds_by_category']['db_writes']==2
    assert r['targeted_heavy_read_calls']==2


def test_completed_not_attempts_and_new_job_identity_not_replay():
    from bootstrap_io import CachedStore
    from types import SimpleNamespace
    t=Telemetry();mark=t.mark();t.known_jobs.add('old')
    api=SimpleNamespace(telemetry=t,rpc=lambda *_:True)
    store=CachedStore(api)
    args={'p_job':'j','p_finish':False,'p_payload':{'psp_processing_jobs':[{'id':'old'},{'id':'new'}]}}
    store.call('psp_apply_processing_v2',args)
    assert t.since(mark)['jobs_completed']==0
    args['p_finish']=True
    store.call('psp_apply_processing_v2',args)
    store.call('psp_apply_processing_v2',args)
    assert t.since(mark)['jobs_completed']==1
    assert t.since(mark)['jobs_created_by_fixpoint']==1


def test_failed_rpc_does_not_count_completion():
    from bootstrap_io import CachedStore
    from types import SimpleNamespace
    t=Telemetry();mark=t.mark()
    def fail(*_):raise RuntimeError('original RPC failure')
    store=CachedStore(SimpleNamespace(telemetry=t,rpc=fail))
    with pytest.raises(RuntimeError,match='original RPC failure'):
        store.call('psp_apply_processing_v2',{'p_job':'j','p_finish':True,'p_payload':{}})
    assert t.since(mark)['jobs_completed']==0
