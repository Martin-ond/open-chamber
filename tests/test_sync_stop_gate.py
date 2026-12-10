from copy import deepcopy
from unittest.mock import Mock
import pytest
import sync_stop_gate as gate


def receipt(identity,feed='COMPLETE',**diagnostics):
    return {'run_id':str(identity),'status':'partial','message':'normal','finished_at':'2026-11-29T01:00:00Z',
        'diagnostics':diagnostics,'stages':[{'stage':'sync_changes','status':'success'if feed=='COMPLETE'else'partial',
                                          'feed':{'status':feed}},
            {'stage':'sync_plenary','status':'failed','error_type':'SourceUnavailable'}]}


def test_safe_partial_and_one_deferred_feed_are_not_stop():
    gate.assess([{'id':2},{'id':3}],[receipt(2,'PARTIAL'),receipt(3)])
    assert gate.local_verdict({'status':'partial','stats':{'stages':receipt(2)['stages']}})==0


def test_integration_document_partial_does_not_mask_feed_or_uncertain_write():
    row=receipt(2)
    row['stages'].append({'stage':'pn_documents','status':'partial','pending_documents':['pending']})
    gate.assess([{'id':2}],[row])
    assert gate.local_verdict({'status':'partial','stats':{'stages':row['stages']}})==0
    for reason in ('uncertain_write','integrity_violation','cas_conflict'):
        unsafe=deepcopy(row);unsafe['diagnostics'][reason]=True
        with pytest.raises(gate.SyncStopped):gate.assess([{'id':2}],[unsafe])


@pytest.mark.parametrize('diagnostic',['uncertain_write','integrity_violation','hold_violation','cas_conflict','unrecoverable'])
def test_unsafe_receipt_latches_even_if_a_later_run_is_healthy(diagnostic):
    with pytest.raises(gate.SyncStopped):gate.assess([{'id':2},{'id':3}],[receipt(2,**{diagnostic:True}),receipt(3)])


def test_cleanup_failure_cannot_attest_safe_budget_stop():
    errors=[{'operation':'verify_sync_lease_release','error_type':'RuntimeError'}]
    assert gate.local_verdict({'status':'partial','error_type':'DailyBudgetStop','cleanup_errors':errors})==1
    with pytest.raises(gate.SyncStopped):
        gate.assess([{'id':2}],[receipt(2,cleanup_errors=errors)])


def test_two_consecutive_feed_failures_are_sticky_but_separated_failures_are_not():
    gate.assess([{'id':2},{'id':3},{'id':4}],[receipt(2,'PARTIAL'),receipt(3),receipt(4,'PARTIAL')])
    with pytest.raises(gate.SyncStopped,match='STOP'):
        gate.assess([{'id':2},{'id':3},{'id':4}],[receipt(2,'PARTIAL'),receipt(3,'PARTIAL'),receipt(4)])


def test_document_runs_do_not_mask_consecutive_collection_feed_failures():
    rows=[dict(receipt(2,'PARTIAL'),message='collect'),
          dict(receipt(3),message='pn-content',stages=[]),
          dict(receipt(4,'PARTIAL'),message='collect')]
    with pytest.raises(gate.SyncStopped,match='STOP') as failure:
        gate.assess([{'id':i} for i in (2,3,4)],rows)
    assert failure.value.gate_reason=='two_consecutive_critical_feed_failures'
    rows[2]=dict(receipt(4),message='collect')
    gate.assess([{'id':i} for i in (2,3,4)],rows)


def fixture(monkeypatch,verdict='success',rows=None):
    monkeypatch.setenv('PSP_SYNC_RESUME_AFTER','1');monkeypatch.setenv('GITHUB_RUN_ID','4')
    monkeypatch.setenv('PN_RECOVERY_INPUTS','{"scheduler_slot":"automatic"}')
    runs=[{'id':i,'path':gate.PATH,'head_branch':'main','status':'completed','created_at':'2026-11-29T00:00:00Z'}for i in (3,2,1)]
    def gh(path):
        if path=='actions/runs/1':return runs[-1]
        if '/jobs?'in path:return {'jobs':[{'steps':[{'name':'Bounded pipeline','started_at':'2026-11-29T00:00:00Z'},
            {'name':'Persistent safety verdict','conclusion':verdict}]}]}
        return {'workflow_runs':runs}
    return gh,lambda q:rows if rows is not None else[receipt(2),receipt(3)]


def test_unknown_final_report_ack_stops_even_when_db_insert_actually_committed(monkeypatch):
    gh,read=fixture(monkeypatch,verdict='failure')
    assert gate.local_verdict({'status':'partial','uncertain_write':True})==1
    with pytest.raises(gate.SyncStopped):gate.check('db','key',gh=gh,read=read)


def test_missing_receipt_or_state_load_failure_fail_closed(monkeypatch):
    gh,read=fixture(monkeypatch,rows=[receipt(3)])
    with pytest.raises(gate.SyncStopped):gate.check('db','key',gh=gh,read=read)
    def unavailable(*a):raise OSError('not disclosed')
    with pytest.raises(gate.SyncStopped)as err:gate.check('db','key',gh=unavailable,read=read)
    assert err.value.gate_reason=='persistent_gate_state_unavailable'


def test_only_explicit_boundary_moves_past_a_stopped_run(monkeypatch):
    gh,read=fixture(monkeypatch)
    bad=[receipt(2,uncertain_write=True),receipt(3)]
    with pytest.raises(gate.SyncStopped):gate.check('db','key',gh=gh,read=lambda q:bad)
    monkeypatch.setenv('PSP_SYNC_RESUME_AFTER','2')
    def approved(path):
        if path=='actions/runs/2':return {'id':2,'path':gate.PATH,'head_branch':'main','status':'completed','created_at':'2026-11-29T00:00:00Z'}
        return gh(path)
    gate.check('db','key',gh=approved,read=lambda q:bad)


def test_automatic_gate_runs_before_schema_rpc_or_lease(monkeypatch,tmp_path):
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path))
    rpc=Mock(side_effect=AssertionError('No production RPC'))
    monkeypatch.setattr(run_sync,'rpc',rpc)
    monkeypatch.setattr(gate,'check',Mock(side_effect=gate.SyncStopped('latched')))
    with pytest.raises(gate.SyncStopped):run_sync._main(['--apply'])
    rpc.assert_not_called()
    monkeypatch.setenv('GITHUB_RUN_ID','42')
    assert run_sync.sync_run_payload({'status':'partial'})['stats']['diagnostics']['github_run_id']=='42'


def attested_history(monkeypatch,rows=None,**changes):
    gh,read=fixture(monkeypatch,rows=[] if rows is None else rows)
    def history(path):
        value=deepcopy(gh(path))
        if '/jobs?'in path:
            value['jobs'][0]['steps'].append({'name':'Confirmed pre-processing skip','conclusion':'success'})
        return changes.get(path,value)
    return history,read


def test_durable_preprocessing_skip_without_receipt_is_safe_and_repeatable(monkeypatch):
    gh,read=attested_history(monkeypatch)
    for _ in range(2):gate.check('db','key',gh=gh,read=read)


def test_skip_status_or_success_exit_alone_cannot_forge_attestation(monkeypatch):
    gh,read=fixture(monkeypatch,rows=[])
    with pytest.raises(gate.SyncStopped):gate.check('db','key',gh=gh,read=read)
    assert gate.local_verdict({'status':'skipped','reason':'lease_busy'})==0
    # A local success is not the separate durable workflow attestation.
    with pytest.raises(gate.SyncStopped):gate.check('db','key',gh=gh,read=read)


@pytest.mark.parametrize('case',['receipt','failed_verdict','duplicate','active','interrupted','prior_stop','two_feeds'])
def test_incomplete_or_contradictory_skip_never_overrides_stop(monkeypatch,case):
    gh,read=attested_history(monkeypatch,rows=[receipt(2)] if case=='receipt'else [])
    def bad(path):
        value=deepcopy(gh(path))
        if '/jobs?'in path:
            steps=value['jobs'][0]['steps']
            if case=='failed_verdict':steps[1]['conclusion']='failure'
            if case=='duplicate':steps.append(deepcopy(steps[-1]))
            if case=='interrupted':steps[-1]['conclusion']='cancelled'
            if case in ('prior_stop','two_feeds'):steps.pop()
        if case=='active'and 'workflow_runs'in value:value['workflow_runs'][0]['status']='in_progress'
        return value
    if case=='prior_stop':read=lambda q:[receipt(2,uncertain_write=True),receipt(3)]
    if case=='two_feeds':read=lambda q:[receipt(2,'PARTIAL'),receipt(3,'PARTIAL')]
    with pytest.raises(gate.SyncStopped):gate.check('db','key',gh=bad,read=read)


@pytest.mark.parametrize('lease',[False,None])
def test_lease_attestation_requires_explicit_denial_before_processing(monkeypatch,tmp_path,lease):
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path));monkeypatch.setenv('GITHUB_OUTPUT',str(tmp_path/'output'))
    monkeypatch.setattr(gate,'check',lambda *a:None)
    calls=[]
    def rpc(api,key,name,args):
        calls.append(name)
        if name=='monitor_schema_version':return 1
        if name=='acquire_sync_lease':return lease
        raise AssertionError('No processing or further writes allowed')
    monkeypatch.setattr(run_sync,'rpc',rpc)
    if lease is False:
        assert run_sync._main(['--apply'])==0
        assert (tmp_path/'output').read_text()=='preprocessing_skip=lease_busy\n'
    else:
        with pytest.raises(RuntimeError):run_sync._main(['--apply'])
        assert not (tmp_path/'output').exists()
    assert calls==['monitor_schema_version','acquire_sync_lease']


def test_expired_pilot_attests_before_any_gate_or_rpc(monkeypatch,tmp_path):
    import run_sync
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path));monkeypatch.setenv('GITHUB_OUTPUT',str(tmp_path/'output'))
    monkeypatch.setattr(run_sync,'pilot_window_open',lambda:False)
    monkeypatch.setattr(run_sync,'rpc',Mock(side_effect=AssertionError('No RPC')))
    monkeypatch.setattr(gate,'check',Mock(side_effect=AssertionError('No processing admission')))
    assert run_sync.main(['--apply'])==0
    assert (tmp_path/'output').read_text()=='preprocessing_skip=pilot_window_closed\n'


def test_prague_slots_obey_exact_pilot_expiry_without_blocking_a_manual_control(monkeypatch):
    from datetime import datetime, timedelta, timezone
    import run_sync
    until=datetime(2026,12,10,23,15,32,tzinfo=timezone.utc)
    monkeypatch.setenv('PSP_SYNC_UNTIL',until.isoformat())
    monkeypatch.setenv('GITHUB_EVENT_NAME','workflow_dispatch')
    monkeypatch.setenv('PN_RECOVERY_INPUTS','{"scheduler_slot":"sync-20261211T0715-Europe_Prague"}')
    assert run_sync.pilot_window_open(until-timedelta(seconds=1))
    assert not run_sync.pilot_window_open(until)
    monkeypatch.setenv('PN_RECOVERY_INPUTS','{"scheduler_slot":"","with_pn_content":true}')
    assert run_sync.pilot_window_open(until+timedelta(days=1))


@pytest.mark.parametrize('failure',['gate','lease_ack','summary'])
def test_failures_before_skip_confirmation_cannot_emit_evidence(monkeypatch,tmp_path,failure):
    import run_sync
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path));monkeypatch.setenv('GITHUB_OUTPUT',str(tmp_path/'output'))
    def reject(*a):raise gate.SyncStopped('unconfirmed')
    monkeypatch.setattr(gate,'check',reject if failure=='gate'else lambda *a:None)
    def rpc(api,key,name,args):
        if name=='monitor_schema_version':return 1
        if failure=='lease_ack':raise OSError('Unknown acknowledgement')
        return False
    monkeypatch.setattr(run_sync,'rpc',rpc)
    save=run_sync.save_summary
    def summary(record):
        if record.get('reason')=='lease_busy':raise OSError('Failed final summary')
        return save(record)
    if failure=='summary':monkeypatch.setattr(run_sync,'save_summary',summary)
    with pytest.raises((gate.SyncStopped,OSError)):run_sync._main(['--apply'])
    assert not (tmp_path/'output').exists()
