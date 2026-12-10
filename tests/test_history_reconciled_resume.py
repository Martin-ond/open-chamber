"""One exact reconciled STOP transition, never a general false-RPC exemption."""
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock
import pytest
import foundation_history as h


def configuration():
    manifest=json.loads(Path(h.RESUME_MANIFEST).read_text(encoding='utf8'))
    addon=json.loads(Path(h.RECONCILIATION_ADDENDUM).read_text(encoding='utf8'))
    policy=dict(operation_id=manifest['operation_id'],manifest_path=h.RESUME_MANIFEST,
        manifest_sha256=h.digest(manifest),execution_addendum_path=h.RECONCILIATION_ADDENDUM,
        execution_addendum_sha256=h.digest(addon),resume_from=addon['resume_from'],execution_commit='new')
    return manifest,addon,policy


def test_exact_reconciliation_contract_never_changes_scope_or_false_receipt():
    manifest,addon,policy=configuration()
    effective=h.execution_contract(manifest,policy)
    assert effective['conditional_source_validation_jobs']==manifest['conditional_source_validation_jobs']
    assert effective['budget']['max_cycles']==91 and effective['budget']['ocr_pages']==0
    assert addon['resume_from']['run_id']==h.RECONCILED_PARENT
    assert addon['reconciliation_proofs']==h.RECONCILIATION_FILES
    assert sum((200,68,91*8))<=1000


def test_reconciliation_event_hash_uses_canonical_czech_utf8():
    # Independent public registry facts. A Windows-default CP1250 read of UTF8
    # silently changes the Czech text; such a witness must never pass preflight.
    from foundation_lifecycle import registry_events
    history=[]
    for identity,date,action,start,end,transition,resolution in [
        ('212014','2026-07-31','předložen','START','Přijímáno do PS','2116',None),
        ('212015','2026-08-03','rozeslán','Přijímáno do PS','Organizační výbor','2117',None),
        ('212062','2026-08-27','doporučen','Organizační výbor','1. čtení','2011','89')]:
        history.append(dict(id=identity,date=date+' 00:00',note=None,action=action,vote_id=None,to_state=end,
            agenda_id=None,from_state=start,meeting_no=None,resolution_no=resolution,transition_id=transition))
    proof=json.loads(Path('config/active-historical-st277-reconciliation-20261024.json').read_text(encoding='utf8'))
    group=next(g for g in proof['projections'] if g['table']=='psp_parliamentary_events')
    rows=registry_events({'period':10,'source_metadata':{'registry_history':history}},'ignored')
    rows=sorted(({k:r.get(k) for k in group['columns']} for r in rows),key=lambda r:r['id'])
    assert h.digest(rows)==group['rows_sha256']
    garbled=json.loads(json.dumps(rows,ensure_ascii=False).encode('utf8').decode('cp1250'))
    assert h.digest(garbled)!=group['rows_sha256']


@pytest.mark.parametrize('field,value',[('max_cycles',94),('preparation_ci_minutes',0),('ocr_pages',1),('resume_from',{}),('reconciliation_proofs',{})])
def test_reconciliation_supplement_cannot_widen_exception(monkeypatch,field,value):
    manifest,addon,policy=configuration();addon[field]=value
    policy['execution_addendum_sha256']=h.digest(addon)
    original=h.Path
    monkeypatch.setattr(h,'Path',lambda path:Mock(read_text=lambda **k:json.dumps(addon)) if str(path)==h.RECONCILIATION_ADDENDUM else original(path))
    with pytest.raises(ValueError):h.execution_contract(manifest,policy)


def test_published_closure_is_separate_and_original_acknowledgement_stays_false():
    for path,sha in h.RECONCILIATION_FILES.items():assert h.digest(json.loads(Path(path).read_text(encoding='utf8')))==sha
    closure=json.loads(Path('config/active-historical-st277-closure-20261024.json').read_text())
    assert closure['original_rpc_confirmed'] is False and closure['original_state']=='STOP'
    assert closure['prior_receipt_confirmed_completions_preserved']==114
    assert closure['additionally_reconciled_effects']==1 and closure['processing_repeat_forbidden']


@pytest.mark.parametrize('fault',[None,'changed','missing','duplicate','source','read_error'])
def test_live_read_proof_is_complete_and_fail_closed(monkeypatch,fault):
    _,_,_=configuration()
    rows=[{'id':'event','metadata':{'evidence':'verified'}}]
    witness=dict(source_content_sha256='source',projections=[dict(table='psp_parliamentary_events',key='id',ids=['event'],columns=['id','metadata'],rows_sha256=h.digest(rows))])
    files={'config/active-historical-st277-closure-20261024.json':{},'config/active-historical-st277-reconciliation-20261024.json':witness}
    monkeypatch.setattr(h,'RECONCILIATION_FILES',{p:h.digest(v) for p,v in files.items()})
    monkeypatch.setattr(h,'Path',lambda path:Mock(read_text=lambda **k:json.dumps(files[path])))
    def read(query):
        if fault=='read_error':raise TimeoutError('unknown DB read')
        if query.startswith('psp_source_references'):return [{'id':'source','source_metadata':{'content_sha256':'bad' if fault=='source' else 'source'}}]
        if fault=='changed':return [{'id':'event','metadata':{'evidence':'unverified'}}]
        if fault=='missing':return []
        if fault=='duplicate':return rows+rows
        return rows
    if fault:
        with pytest.raises((ValueError,TimeoutError)):h.verify_reconciled_effect(read)
    else:assert h.verify_reconciled_effect(read)==witness


@pytest.mark.parametrize('suffix',['','/','/rest/v1','/rest/v1/'])
def test_production_read_transport_normalizes_supabase_rest_base(monkeypatch,suffix):
    import runtime
    rows=[{'id':'event','metadata':{'evidence':'verified'}}]
    witness=dict(source_content_sha256='source',projections=[dict(table='psp_parliamentary_events',key='id',ids=['event'],columns=['id','metadata'],rows_sha256=h.digest(rows))])
    files={'config/active-historical-st277-closure-20261024.json':{},'config/active-historical-st277-reconciliation-20261024.json':witness}
    monkeypatch.setattr(h,'RECONCILIATION_FILES',{p:h.digest(v) for p,v in files.items()})
    monkeypatch.setattr(h,'Path',lambda path:Mock(read_text=lambda **k:json.dumps(files[path])))
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid'+suffix)
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test-only')
    calls=[]
    def get_all(api,key,query,*,deadline):
        assert api=='https://db.invalid' and key=='test-only'
        calls.append(query)
        return [{'id':'source','source_metadata':{'content_sha256':'source'}}] if query.startswith('psp_source_references') else rows
    monkeypatch.setattr(runtime,'get_all',get_all)
    assert h.verify_reconciled_effect()==witness and len(calls)==2


def cancelled_run():
    return dict(id=int(h.RECONCILED_PARENT),head_sha='86bc22ad1acab72b475d0e24be625f2fc021175d',status='completed',conclusion='cancelled',run_attempt=1)


def cancelled_job():
    return dict(id=120937621646,name='foundation',status='completed',conclusion='cancelled',labels=['ubuntu-latest'],started_at='2026-10-24T17:26:23Z',completed_at='2026-10-24T17:37:24Z')


def test_cancelled_cost_charges_twelve_without_weakening_standard_cost():
    run=cancelled_run();jobs=[cancelled_job()]
    assert h.reconciled_cancelled_cost(run,jobs)==12
    with pytest.raises(ValueError):h.cost(run,jobs)
    for key,value in [('id',123),('conclusion','failure'),('run_attempt',2)]:
        bad=deepcopy(run);bad[key]=value
        with pytest.raises(ValueError):h.reconciled_cancelled_cost(bad,jobs)
    for key,value in [('completed_at','2026-10-24T17:38:24Z'),('name','other'),('id',1)]:
        bad=cancelled_job();bad[key]=value
        with pytest.raises(ValueError):h.reconciled_cancelled_cost(run,[bad])


def test_unknown_false_receipt_still_stops_before_any_database_or_dispatch(monkeypatch):
    manifest,_,policy=configuration();reads=Mock()
    monkeypatch.setattr(h,'verify_reconciled_effect',reads)
    monkeypatch.setattr(h,'load_receipt',lambda *a:{'state':'STOP','rpc_confirmed':False,'lease_released':True})
    with pytest.raises(ValueError,match='Exact reconciled STOP'):h.reconciled_resume_budget(manifest,policy,'2026-10-24T22:00:00Z')
    reads.assert_not_called()


def test_independent_effect_is_recorded_separately_from_new_completions(monkeypatch):
    from test_foundation_history import history,store_for_history
    hist=history();hist.reconciled_effects=[h.RECONCILED_JOB];hist.retained={h.RECONCILED_JOB}
    monkeypatch.setenv('GITHUB_RUN_ID','successor')
    record=hist.receipt({'processing_writes':[]},True,store_for_history())
    assert record['independently_reconciled_effects']==[h.RECONCILED_JOB]
    assert record['completed_this_cycle']==[] and record['rpc_confirmed'] is True


def test_transport_proposal_keeps_original_st277_proof_and_only_exact_preflight_parent():
    manifest,_,policy=configuration()
    addon=json.loads(Path(h.TRANSPORT_ADDENDUM).read_text(encoding='utf8'))
    policy.update(execution_addendum_path=h.TRANSPORT_ADDENDUM,execution_addendum_sha256=h.digest(addon),resume_from=addon['resume_from'])
    effective=h.execution_contract(manifest,policy)
    assert effective['budget']['max_cycles']==90
    assert effective['conditional_source_validation_jobs']==manifest['conditional_source_validation_jobs']
    assert addon['preflight_failure']['original_reconciled_parent']==h.RECONCILED_PARENT
    assert addon['resume_from']['run_id']==h.TRANSPORT_PARENT
    assert addon['reconciliation_proofs']==h.RECONCILIATION_FILES
    assert 200+68+8+90*8==996


@pytest.mark.parametrize('fault',[None,'parent','receipt','phase','cost'])
def test_transport_failure_reservation_is_not_a_generic_failed_parent_override(monkeypatch,fault):
    run=dict(id=int(h.TRANSPORT_PARENT),head_sha='42a160dd8d6021b84fa2df39759d7339ada89474',head_branch='main',status='completed',conclusion='failure',run_attempt=1)
    job=dict(name='foundation',status='completed',conclusion='failure',labels=['ubuntu-latest'],started_at='2026-10-24T22:24:38Z',completed_at='2026-10-24T22:25:09Z')
    receipt={'state':'STOP','reason':'test-only exact read-before-claim failure'}
    monkeypatch.setattr(h,'TRANSPORT_RECEIPT',h.digest(receipt))
    def load(identity,*args):
        if args:return {'status':'failed','reason':'after_write' if fault=='phase' else 'historical_preflight_failed'}
        return {**receipt,'reason':'unknown RPC'} if fault=='receipt' else receipt
    monkeypatch.setattr(h,'load_receipt',load)
    monkeypatch.setattr(h,'archived_preflight_diagnostics',lambda identity:load(identity,'diagnostics'))
    if fault=='parent':run['id']=123
    if fault=='cost':job['completed_at']='2026-10-24T22:26:09Z'
    if fault:
        with pytest.raises(ValueError):h.read_only_preflight_failure_cost(run,[job])
    else:assert h.read_only_preflight_failure_cost(run,[job])==8
