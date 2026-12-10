import json
from copy import deepcopy
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
import pytest
import result_completion as result
import run_bulk_pass as runner
from test_bounded_result_producers import fixture

NOW='2026-11-02T18:00:00+00:00'


def approval(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return datetime.fromisoformat(NOW)
    monkeypatch.setattr(runner,'datetime',Clock)
    return runner.load_approval(Path(runner.PRODUCER_EXECUTION),runner.PRODUCER_EXECUTION_SHA,'C',targeted=True)


def state():
    stage=result.producer_stage();selected=result.ready_producers(stage)
    return dict(psp_cases=[dict(id=identity,metadata_hash=stage['case_metadata_hashes'][identity])
                         for identity in sorted({p['case_id'] for p in selected})],
        psp_amendments=list({t['amendment_id']:dict(id=t['amendment_id'],case_id=t['case_id'],source_metadata={}) for t in stage['targets']}.values()),
        psp_processing_jobs=[dict(id=p['job_id'],job_type=result.RESULT_DOCUMENT,input_version=p['input_version'],
        document_id=p['document_id'],case_id=p['case_id'],state='pending',available_at=NOW,
        payload=dict(version_id=p['version_id'],role=p['role'])) for p in selected],
        psp_document_versions=[dict(id=p['version_id'],document_id=p['document_id'],content_sha256=p['content_sha256'],
            extraction_state='read') for p in selected])


def test_workflow_approval_binds_exact_original_scope_and_limits(monkeypatch):
    c=approval(monkeypatch)
    assert c['source_jobs']==11 and c['new_jobs']==c['phase_finalizers']==c['source_requests']==0
    assert c['max_attempts_per_producer']==1 and not c['continuation_allowed']
    assert c['budget']['total_ceiling']==1476+6+6+16+36==1540
    assert {d['case_id'] for d in c['documents']}==set(c['case_ids'])
    assert len(c['case_ids'])==6


def test_reseal_changes_only_two_case_revisions_and_preserves_original_files(monkeypatch):
    import hashlib
    digest=lambda value:hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    old=json.loads(Path('config/pn-result-producers-20261102.json').read_text(encoding='utf8'))
    assert digest(old)=='5c464aa0369a7c19f501d61d4b15802d8fa36d3cde79c9920419ba0a7ca081c2'
    new=result.producer_stage();restored=deepcopy(new)
    assert {k for k,v in old['case_metadata_hashes'].items() if new['case_metadata_hashes'][k]!=v}=={'psp:10:print:52','psp:10:print:58'}
    restored['case_metadata_hashes']=old['case_metadata_hashes']
    assert restored==old
    previous=Path('config/pn-result-producer-execution-20261102.json')
    execution=json.loads(previous.read_text(encoding='utf8'))
    assert digest(execution)=='76d7cbae4fbbd4ff40ed15543af31b4962f9df010761222c8fe10ad5e77f0b46'
    sealed=json.loads(Path(runner.PRODUCER_EXECUTION).read_text(encoding='utf8'))
    assert sealed=={**execution,'producer_manifest':result.PRODUCER_STAGE,'producer_sha256':result.PRODUCER_SHA}
    approval(monkeypatch)
    with pytest.raises(ValueError,match='Invalid bounded producer authorization'):
        runner.load_approval(previous,digest(execution),'C',targeted=True)


@pytest.mark.parametrize('phase,targeted,sha',[('A',True,runner.PRODUCER_EXECUTION_SHA),('C',False,runner.PRODUCER_EXECUTION_SHA),('C',True,'0'*64)])
def test_wrong_execution_rejected_before_io(monkeypatch,phase,targeted,sha):
    approval(monkeypatch)
    with pytest.raises(ValueError):runner.load_approval(Path(runner.PRODUCER_EXECUTION),sha,phase,targeted=targeted)


def test_expired_bounded_approval_rejected(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return datetime(2026,11,9,18,tzinfo=timezone.utc)
    monkeypatch.setattr(runner,'datetime',Clock)
    with pytest.raises(ValueError,match='expired'):
        runner.load_approval(Path(runner.PRODUCER_EXECUTION),runner.PRODUCER_EXECUTION_SHA,'C',targeted=True)


def test_exact_eleven_no_foreign_job_or_automatic_second_attempt():
    s=state();s['psp_processing_jobs'].append(dict(id='foreign',state='pending',job_type='discover_debate'))
    before=deepcopy(s);plan=result.producer_plan(s,NOW)
    assert len(plan['runnable'])==11 and all(j['id']!='foreign' for j in plan['runnable'])
    assert result.producer_plan(s,NOW,{j['id'] for j in plan['runnable']})['runnable']==[]
    assert s==before


@pytest.mark.parametrize('case_id',sorted({p['case_id'] for p in result.ready_producers(result.producer_stage())}))
def test_changed_case_anywhere_in_batch_stops_before_first_candidate(case_id):
    s=state()
    next(c for c in s['psp_cases'] if c['id']==case_id)['metadata_hash']='unapproved-revision'
    before=deepcopy(s)
    with pytest.raises(ValueError,match='case revisions changed before claim: '+case_id):
        result.producer_plan(s,NOW)
    assert s==before and all(j['state']=='pending' for j in s['psp_processing_jobs'])


def test_missing_case_revision_stops_without_consuming_an_attempt():
    s=state();s['psp_cases'].pop()
    before=deepcopy(s)
    with pytest.raises(ValueError,match='case revisions changed before claim'):
        result.producer_plan(s,NOW)
    assert s==before


@pytest.mark.parametrize('fault',['hash','missing_version','ocr','hold','revision','foreign_type'])
def test_invalid_source_or_hold_stops_selection(monkeypatch,fault):
    s=state();v=s['psp_document_versions'][0];j=s['psp_processing_jobs'][0]
    if fault=='hash':v['content_sha256']='changed'
    if fault=='missing_version':s['psp_document_versions'].pop(0)
    if fault=='ocr':v['extraction_state']='ocr_required'
    if fault=='hold':monkeypatch.setattr('foundation_worker.HELD_INTERPRETATION_VERSIONS',{v['id']})
    if fault=='revision':j['input_version']='changed'
    if fault=='foreign_type':j['job_type']='extract_document'
    with pytest.raises(ValueError):result.producer_plan(s,NOW)


def test_blocked_and_future_retry_are_not_released():
    s=state();s['psp_processing_jobs'][0]['state']='blocked'
    s['psp_processing_jobs'][1]['available_at']='2026-11-03T00:00:00+00:00'
    plan=result.producer_plan(s,NOW)
    assert len(plan['runnable'])==9 and len(plan['deferred'])==2


def test_network_is_forbidden_and_worker_context_restored(monkeypatch):
    data,stage,task,store,worker=fixture(monkeypatch)
    original=worker.get
    monkeypatch.setattr(worker,'result_document_payload',lambda *args:worker.get('https://www.psp.cz/'))
    with pytest.raises(ValueError,match='cannot acquire'):worker.reconstruct_bounded_producer(task)
    assert not store.commits and worker.get == original and worker._producer_context is None


def test_foreign_claim_is_rejected_without_source_or_result_write(monkeypatch):
    data,stage,task,store,worker=fixture(monkeypatch)
    task['id']='foreign'
    with pytest.raises(ValueError,match='outside exact'):worker.reconstruct_bounded_producer(task)
    assert not store.commits


@pytest.mark.parametrize('fault',['new_job','changed_historical'])
def test_queue_audit_preserves_every_unselected_job(fault):
    before=state();before['psp_processing_jobs'].append(dict(id='historical-completed',state='completed'))
    after=deepcopy(before)
    if fault=='new_job':after['psp_processing_jobs'].append(dict(id='descendant',state='pending'))
    else:after['psp_processing_jobs'][-1]['state']='pending'
    with pytest.raises(ValueError):result.verify_producer_jobs(before,after)


def test_workflow_has_pre_io_gate_restore_dependencies_and_no_converter_install():
    import yaml
    text=Path('.github/workflows/historical-content.yml').read_text(encoding='utf8')
    assert text.index('--validate-only')<text.index('Restore exact cloud artifact')
    assert 'test -z "$PARENT$RECEIPT$RECOVERY"' in text
    assert "inputs.targeted_manifest == ''" in text.split('notify-continuation:')[1]
    assert text.count("if: inputs.targeted_manifest != '"+runner.PRODUCER_EXECUTION+"'")==1
    steps=yaml.safe_load(text)['jobs']['maintenance']['steps']
    npm=next(s for s in steps if s.get('run')=='npm ci --ignore-scripts')
    # Both bounded and ordinary runs need PGlite for the real artifact restore.
    assert 'if' not in npm
    restore=next(s for s in steps if s.get('name')=='Restore exact cloud artifact')
    assert steps.index(npm)<steps.index(restore)
    assert 'if' not in restore and 'bootstrap-backup-preflight.py' in restore['run']


def test_one_off_operational_timeouts_do_not_extend_regular_or_lease_bounds():
    import yaml
    load=lambda name:yaml.safe_load(Path('.github/workflows/'+name+'.yml').read_text(encoding='utf8'))
    maintenance=load('historical-content')['jobs']['maintenance']
    assert maintenance['timeout-minutes']=="${{ inputs.targeted_manifest == '"+runner.PRODUCER_EXECUTION+"' && 60 || 35 }}"
    ci=load('test')['jobs']['test'];assert ci['timeout-minutes']==20
    smoke=next(s for s in ci['steps'] if s.get('name')=='Ubuntu document converters and OCR smoke')
    assert smoke['env']['DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS']=='300'
    assert "timeout 300s bash -ec" in smoke['run']
    assert load('backup')['jobs']['backup']['timeout-minutes']=="${{ github.event_name == 'workflow_dispatch' && inputs.operation == 'backup' && inputs.pn_maintenance_reserve && 30 || 15 }}"
    assert runner.LEASE_SECONDS==720 and runner.PASS_C_FINAL_SECONDS==570
    assert runner.PASS_C_SAFETY_SECONDS==90 and runner.PASS_C_RELEASE_SECONDS==30


@pytest.mark.parametrize('transient_failure',[False,True])
def test_existing_maintenance_runs_eleven_once_audits_and_releases(monkeypatch,tmp_path,transient_failure):
    import runtime,light_snapshot,result_maintenance,processing_evidence_audit,foundation_content
    campaign=approval(monkeypatch);s=state();clock=[0.];processed=[];leases=[]
    selected=result.ready_producers(result.producer_stage())
    s.update(psp_documents=[dict(id=p['document_id'],case_id=p['case_id']) for p in selected],
             psp_event_cases=[])
    s['psp_processing_jobs'].append(dict(id='foreign',case_id='outside',state='pending',job_type='discover_case',available_at=NOW))
    monkeypatch.setattr(runtime,'STATS',{'requests':0})
    class Snap(dict):pass
    def capture(*args,previous=None,**kwargs):
        clock[0]+=20
        snap=Snap(deepcopy(s));snap.metrics=[];return snap
    monkeypatch.setattr(light_snapshot,'capture',capture)
    monkeypatch.setattr(light_snapshot,'processing_view',lambda snap,api:snap)
    monkeypatch.setattr(light_snapshot,'verify',lambda *args,**kwargs:dict(integrity=True))
    monkeypatch.setattr(foundation_content,'content_complete',lambda *args:True)
    monkeypatch.setattr(runner,'CachedStore',lambda api:SimpleNamespace(write_metrics=[],checkpoint=None))
    monkeypatch.setattr(processing_evidence_audit,'EvidenceAudit',lambda *args:SimpleNamespace(
        receipts={},reused_receipts=[],admit=lambda j,*args:None))
    monkeypatch.setattr(result_maintenance,'prepare',lambda *args,**kwargs:pytest.fail('General fixpoint forbidden'))
    monkeypatch.setattr(result_maintenance,'refresh',lambda *args:deepcopy(s))
    monkeypatch.setattr(runner,'result_candidate',lambda jobs,*args:(jobs[0],'light',[]))
    def factory(phase,store,source,**kwargs):
        assert kwargs['page_ocr'] is None
        with pytest.raises(RuntimeError,match='cannot fetch'):source('https://www.psp.cz/')
        worker=SimpleNamespace(reconstruct_bounded_producer=lambda j:None)
        def run(job_ids,stop_on_technical):
            assert worker.max_jobs==1 and set(worker.result_handlers)=={result.RESULT_DOCUMENT}
            identity=job_ids[0];assert identity!='foreign' and identity not in processed
            processed.append(identity);clock[0]+=5
            row=next(j for j in s['psp_processing_jobs'] if j['id']==identity)
            # A retry immediately due must still never be re-admitted in this run.
            row['state']='retry' if transient_failure and len(processed)==1 else 'completed'
            return dict(technical_errors=[],failed_sources=[],processed=1)
        worker.run=run;return worker
    monkeypatch.setattr(runner,'worker_for',factory)
    def rpc(name,args):leases.append(name);return True
    api=SimpleNamespace(rpc=rpc)
    report=runner.run(api,campaign,'C',lambda *args:pytest.fail('Network'),None,tmp_path/'r.json',clock=lambda:clock[0])
    assert len(processed)==len(set(processed))==11
    assert leases==['acquire_sync_lease','release_sync_lease']
    assert len(report['windows'])==1 and report['windows'][0]['audit_completed']
    assert report['result_completion']['producer_batch_complete'] is (not transient_failure)
    assert report['result_completion']['complete'] is False and report['historical_pass_c_complete'] is False
    assert report['stop_reason']==('bounded_producers_deferred_no_repeat' if transient_failure else 'bounded_producers_finished')
