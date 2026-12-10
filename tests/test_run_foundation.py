import json
from unittest.mock import Mock
import pytest
import run_foundation as runner


def test_default_plan_is_offline_psp_only(capsys):
    assert runner.main([])==0
    plan=json.loads(capsys.readouterr().out)
    assert plan['writes'] is False and plan['network'] is False
    assert plan['institution']=='PSP'


def test_completion_scope_only_selects_standard_worker_without_registry_scan(monkeypatch):
    monkeypatch.setattr(runner,'synchronize',lambda *a,**k:pytest.fail('No registry scan'))
    monkeypatch.setattr(runner,'schedule',lambda *a,**k:pytest.fail('No watchdog backfill'))
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[]})
    worker=Mock();worker.return_value.run.return_value={'technical_errors':[]}
    runner.execute(Mock(),Mock(),Mock(),bootstrap_drain=True,completion_case='psp:10:print:14',worker_factory=worker)
    worker.return_value.run.assert_called_once_with(case_id='psp:10:print:14')
    assert worker.call_args.kwargs['max_jobs']==100


@pytest.mark.parametrize('kwargs',[{}, {'bootstrap_pn':True,'bootstrap_drain':True},
                                  {'interpretation_case':'psp:10:print:14','bootstrap_drain':True}])
def test_completion_scope_rejects_mixed_modes(kwargs):
    with pytest.raises(ValueError,match='completion scope'):
        runner.execute(Mock(),Mock(),Mock(),completion_case='psp:10:print:14',**kwargs)


@pytest.mark.parametrize('enabled,processing',[('false','true'),('true','false'),('false','false')])
def test_both_activation_gates_are_required_before_credentials_or_network(monkeypatch,enabled,processing):
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED',enabled)
    monkeypatch.setenv('PSP_PROCESSING_ENABLED',processing)
    with pytest.raises(RuntimeError,match='gates'):
        runner.main(['--apply'])


def test_discovery_consumes_processing_budget_without_losing_queue(monkeypatch):
    monkeypatch.setattr(runner,'synchronize',lambda *a,**k:{'publication_error':None})
    monkeypatch.setattr(runner,'schedule',lambda *a,**k:{'enqueued':2})
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[]})
    worker=Mock();clock=iter([0,181,182])
    result=runner.execute(Mock(),Mock(),Mock(),seconds=180,clock=lambda:next(clock),worker_factory=worker)
    assert worker.call_args.kwargs['seconds']==0
    assert worker.call_args.kwargs['max_jobs']==100
    assert result['status']=='completed'  # This is execution status, never a coverage/health claim.


def test_only_regular_runner_promotes_observed_missing_pn(monkeypatch):
    monkeypatch.setattr(runner,'synchronize',lambda *a,**k:{'publication_error':None,'pn_discovery_cases':['psp:10:print:300']})
    monkeypatch.setattr(runner,'schedule',lambda *a,**k:{})
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[]})
    worker=Mock();worker.return_value.run.return_value={'technical_errors':[]}
    from types import SimpleNamespace
    processing=SimpleNamespace()
    runner.execute(Mock(),processing,Mock(),worker_factory=worker)
    assert processing.priority_discovery_cases=={'psp:10:print:300'}
    assert processing.current_work_priority is True
    isolated=SimpleNamespace()
    runner.execute(Mock(),isolated,Mock(),worker_factory=worker,bootstrap_drain=True)
    assert not hasattr(isolated,'priority_discovery_cases')
    assert not hasattr(isolated,'current_work_priority')


def test_failure_in_discovery_never_launches_processing(monkeypatch):
    def failed(*args,**kwargs):raise ValueError('incomplete registry')
    monkeypatch.setattr(runner,'synchronize',failed)
    worker=Mock()
    with pytest.raises(ValueError):runner.execute(Mock(),Mock(),Mock(),worker_factory=worker)
    worker.assert_not_called()


@pytest.mark.parametrize('source',['registry','publications'])
def test_real_discovery_source_outage_still_runs_independent_queue(monkeypatch,source):
    import requests
    import sync_foundation
    from test_foundation_sync import Store,registry
    if source=='publications':monkeypatch.setattr(sync_foundation,'discover_registry',lambda _:registry())
    store=Store();worker=Mock();worker.return_value.run.return_value={'processed':1,'technical_errors':[]}
    monkeypatch.setattr(runner,'schedule',lambda *a,**k:{'enqueued':0})
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[],'runtime':k['metrics']})
    def fetch(_):raise requests.Timeout('synthetic PSP timeout')
    result=runner.execute(store,Mock(),fetch,worker_factory=worker)
    worker.return_value.run.assert_called_once()
    assert result['status']=='partial' and runner.exit_code(result)==0
    assert result['diagnostics']['runtime']['discovery']['source_failures'][0]['error_type']=='Timeout'
    assert 'Timeout' in runner.write_summary(result)


@pytest.mark.parametrize('status,cleanup,expected',[
    ('completed',[],0),('partial',[],0),('skipped',[],0),('failed',[],1),
    ('partial',[{'error_type':'RuntimeError'}],1),('completed',[{'error_type':'RuntimeError'}],1)])
def test_execution_exit_is_independent_of_coverage(status,cleanup,expected):
    assert runner.exit_code({'status':status,'cleanup_errors':cleanup})==expected


def test_partial_summary_warns_and_counts_each_coverage_dimension(monkeypatch,tmp_path,capsys):
    path=tmp_path/'summary.md';monkeypatch.setenv('GITHUB_STEP_SUMMARY',str(path))
    result={'status':'partial','cleanup_errors':[],'diagnostics':{
        'backlog':{'counts':{'completed':182,'pending':1023,'retry':75,'blocked':2}},
        'evidence':{'scopes':[{'status':'verified'},{'status':'unverified'}]},
        'content':{'scopes':[{'status':'unverified'}]},'interpretation':{'scopes':[{'status':'unverified'}]}}}
    runner.write_summary(result)
    assert '::warning' in capsys.readouterr().out
    text=path.read_text(encoding='utf8')
    for row in ('| completed | 182 |','| pending | 1023 |','| retry | 75 |','| blocked | 2 |','| evidence | 1 |'):
        assert row in text
    assert 'not mean complete coverage' in text


@pytest.mark.parametrize('technical,expected',[(False,'partial'),(True,'failed')])
def test_caught_worker_technical_error_still_fails_execution(monkeypatch,technical,expected):
    monkeypatch.setattr(runner,'synchronize',lambda *a,**k:{'publication_error':None})
    monkeypatch.setattr(runner,'schedule',lambda *a,**k:{})
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[{'reason':'ValueError'}]})
    worker=Mock();worker.return_value.run.return_value={'technical_errors':[{'error_type':'KeyError'}] if technical else []}
    result=runner.execute(Mock(),Mock(),Mock(),worker_factory=worker)
    assert result['status']==expected
    assert runner.exit_code(result)==int(technical)


def test_main_partial_is_success_but_cleanup_failure_is_failure(monkeypatch):
    import run_sync
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true');monkeypatch.setenv('PSP_PROCESSING_ENABLED','true')
    monkeypatch.setenv('SUPABASE_URL','https://example.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test-only')
    monkeypatch.setattr(runner,'execute',lambda *a,**k:{'status':'partial','diagnostics':{}})
    monkeypatch.setattr(run_sync,'rpc',lambda *a:True if a[2]=='acquire_sync_lease' else None)
    assert runner.main(['--apply'])==0
    def fail_release(*a):
        if a[2]=='release_sync_lease':raise RuntimeError('synthetic cleanup failure')
        return True
    monkeypatch.setattr(run_sync,'rpc',fail_release)
    assert runner.main(['--apply'])==1


def test_primary_error_survives_cleanup_failure(monkeypatch):
    import run_sync
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true');monkeypatch.setenv('PSP_PROCESSING_ENABLED','true')
    monkeypatch.setenv('SUPABASE_URL','https://example.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test-only')
    def primary(*a,**k):raise ValueError('primary integrity error')
    def rpc(*a):
        if a[2]=='release_sync_lease':raise RuntimeError('cleanup')
        return True
    monkeypatch.setattr(runner,'execute',primary);monkeypatch.setattr(run_sync,'rpc',rpc)
    with pytest.raises(ValueError,match='primary integrity error'):runner.main(['--apply'])


def test_bootstrap_drain_uses_same_worker_without_registry_or_watchdog(monkeypatch):
    discovery=Mock();watchdog=Mock();worker=Mock()
    worker.return_value.run.return_value={'processed':4,'technical_errors':[]}
    monkeypatch.setattr(runner,'synchronize',discovery)
    monkeypatch.setattr(runner,'schedule',watchdog)
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[],'runtime':k['metrics']})
    result=runner.execute(Mock(),Mock(),Mock(),bootstrap_drain=True,clock=lambda:0,worker_factory=worker)
    discovery.assert_not_called();watchdog.assert_not_called()
    assert worker.call_args.kwargs['seconds']==180
    assert worker.call_args.kwargs['max_jobs']==100
    assert worker.call_args.kwargs['follow_events'] is True
    worker.return_value.run.assert_called_once_with()
    assert result['diagnostics']['runtime']['discovery']['skipped']=='bootstrap_drain'


def test_bootstrap_plan_and_gate_remain_offline(monkeypatch,capsys):
    runner.main(['--bootstrap-drain'])
    assert json.loads(capsys.readouterr().out)['stages']==['processing','observability']
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','false')
    with pytest.raises(RuntimeError,match='gates'):runner.main(['--apply','--bootstrap-drain'])


def test_bootstrap_workflow_is_opt_in_without_extra_scheduler():
    from pathlib import Path
    text=Path('.github/workflows/foundation.yml').read_text(encoding='utf8')
    assert 'bootstrap_drain:' in text and 'default: false' in text
    assert "cron: '35 6 22 10 *'" in text
    assert "github.event_name != 'schedule'" in text.split('  bootstrap_pilot:',1)[1]
    assert "MAX_SOURCE_REQUESTS: '80'" in text
    assert "MAX_SYNC_SECONDS: '240'" in text
    assert '--seconds 180 --max-jobs 100' in text
    assert "timeout-minutes: ${{ inputs.history_operation != '' && 6 || 12 }}" in text
    assert 'export MAX_SYNC_SECONDS=360' in text
    assert '--seconds 300 --max-jobs 100' in text
    assert '[ -n "$HISTORY_OPERATION" ] || [ "${#args[@]}" -gt 0 ]' in text


def test_regular_300_seconds_still_deducts_discovery_before_worker(monkeypatch):
    monkeypatch.delenv('HISTORY_OPERATION',raising=False)
    monkeypatch.setattr(runner,'synchronize',lambda *args,**kwargs:{'publication_error':None})
    monkeypatch.setattr(runner,'schedule',lambda *args,**kwargs:{'enqueued':0})
    monkeypatch.setattr(runner,'record',lambda *args,**kwargs:{'failed_jobs':[]})
    worker=Mock();clock=iter([0,46,170])
    result=runner.execute(Mock(),Mock(),Mock(),seconds=300,clock=lambda:next(clock),worker_factory=worker)
    assert worker.call_args.kwargs['seconds']==254
    assert worker.call_args.kwargs['max_jobs']==100
    assert result['diagnostics']['failed_jobs']==[]


@pytest.mark.parametrize('mode',['history_object','history_operation','bootstrap','too_long'])
def test_regular_headroom_does_not_extend_historical_or_scoped_budget(monkeypatch,mode):
    monkeypatch.delenv('HISTORY_OPERATION',raising=False)
    options={'seconds':300}
    if mode=='history_object':options['history']=Mock()
    if mode=='history_operation':monkeypatch.setenv('HISTORY_OPERATION','existing-approved-operation')
    if mode=='bootstrap':options['bootstrap_drain']=True
    if mode=='too_long':options['seconds']=301
    worker=Mock()
    with pytest.raises(ValueError,match='processing budget'):
        runner.execute(Mock(),Mock(),Mock(),worker_factory=worker,**options)
    worker.assert_not_called()
