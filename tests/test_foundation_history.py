"""The regular worker plus opt-in history guards; no network or production I/O."""
from copy import deepcopy
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
import foundation_history as h
from foundation_worker import Worker,Blocked
from foundation_identity import stable_key
from test_scoped_foundation_stop import ScopedMemory,BoundaryWorker

NOW='2026-10-22T06:20:00Z'

@pytest.fixture(autouse=True)
def fixture_root_identity(monkeypatch):
    m,_,_=configuration()
    monkeypatch.setattr(h,'ROOT_IDENTITY',h.digest(sorted((j['job_id'],j['job_type'],j['input_version']) for j in m['conditional_source_validation_jobs'])))

def configuration():
    root=dict(job_id='first',job_type='extract_document',case_id='case',document_id='first',input_version='input',payload={},entity_metadata_hash='input',source_binding=h.source_binding({}))
    manifest=dict(input_change_policy='hold_before_claim_never_rebind',purpose='active_historical_completion_without_pass_c',execution_mode='scheduled_spare_capacity_v1',authorization_not_before='2026-10-22T06:00:00Z',proposed_expiry_utc='2026-11-22T06:00:00Z',budget=dict(max_billed_actions_minutes=1000,max_cycles=118,workflow_timeout_minutes=6,reservation_minutes_per_cycle=8,ocr_pages=0,processing_seconds_per_cycle=180,preparation_ci_minutes_reserved_conservatively=50),conditional_source_validation_jobs=[root],allowed_descendants=dict(confirmed_parent_commit_only=True,job_types=['extract_document','interpret_document'],same_case_only=True))
    policy=dict(enabled=True,execution_commit='commit',manifest_sha256=h.digest(manifest),not_before=manifest['authorization_not_before'])
    return manifest,policy,root

def history():
    m,p,r=configuration()
    return h.History(m,p,{'first':r},[],50,None,'backup')

def store_for_history():
    store=ScopedMemory();original=store.one
    def one(table,identity):
        if table=='psp_documents':return dict(id=identity,case_id='case',metadata_hash='input')
        if table=='psp_cases':return dict(id='case',processing_scope='active',metadata_hash='hash')
        return original(table,identity)
    store.one=one
    store.eligible=lambda *a:[k for k,v in store.jobs.items() if v['state']=='pending']
    store.read=lambda q: []
    store.by_ids=lambda table,ids:[one(table,i) for i in sorted(ids)]
    store.job_states=lambda ids:[one('psp_processing_jobs',i) for i in sorted(ids)]
    store.rows=lambda *a:[]
    return store

def run_record(identity='1'):
    return dict(id=int(identity),status='completed',conclusion='success',run_attempt=1,head_sha='commit',head_branch='main',path='.github/workflows/foundation.yml',created_at='2026-10-22T06:20:00Z')

def job_record():
    return dict(name='foundation',status='completed',conclusion='success',labels=['ubuntu-latest'],started_at='2026-10-22T06:20:00Z',completed_at='2026-10-22T06:26:00Z')

def receipt():
    return dict(run_id='1',manifest_sha256=configuration()[1]['manifest_sha256'],parent_run_id=None,lineage=[],state='READY',approved_jobs={'first':configuration()[2]},deferred=[],rpc_confirmed=True,lease_released=True,confirmed_prior_minutes=50,reserved_this_cycle_minutes=8,remaining_after_reservation=942)

def test_manifest_exact_hash_commit_limits_expiry_and_stops():
    m,p,_=configuration();now=datetime.fromisoformat(NOW.replace('Z','+00:00'))
    h.validate(m,p,now,'commit')
    for key,value in [('execution_commit','other'),('manifest_sha256','wrong'),('not_before','2026-10-21T00:00:00Z')]:
        bad=dict(p,**{key:value})
        with pytest.raises(ValueError):h.validate(m,bad,now,'commit')
    for limit in (1001,0):
        bad=deepcopy(m);bad['budget']['max_billed_actions_minutes']=limit
        with pytest.raises(ValueError):h.validate(bad,dict(p,manifest_sha256=h.digest(bad)),now,'commit')
    for case in ('psp:10:print:189','psp:10:print:222'):
        bad=deepcopy(m);bad['conditional_source_validation_jobs'][0]['case_id']=case
        with pytest.raises(ValueError):h.validate(bad,dict(p,manifest_sha256=h.digest(bad)),now,'commit')
    bad=deepcopy(m);bad['budget']['ocr_pages']=1
    with pytest.raises(ValueError):h.validate(bad,dict(p,manifest_sha256=h.digest(bad)),now,'commit')

def new_configuration():
    import json
    m=json.loads(h.Path(h.CURRENT_MANIFEST).read_text(encoding='utf8'))
    a=json.loads(h.Path(h.CURRENT_ADDENDUM).read_text(encoding='utf8'))
    p=dict(enabled=True,execution_commit='commit',manifest_path=h.CURRENT_MANIFEST,
           manifest_sha256=h.digest(m),not_before=m['authorization_not_before'],
           execution_addendum_path=h.CURRENT_ADDENDUM,execution_addendum_sha256=h.digest(a),
           operation_id='active-historical-completion-20261023')
    return m,p

def test_new_operation_exact_scope_separate_budget_and_original_unchanged():
    m,p=new_configuration();before=deepcopy(m)
    h.validate(m,p,h.instant('2026-10-23T14:00:00Z'),'commit')
    effective=h.execution_contract(m,p)
    assert m==before and effective['budget']['max_billed_actions_minutes']==1000
    assert 40+120*8==1000 and m['old_operation_spent_minutes_separate']==124
    assert h.load_manifest(p)==m
    bad=deepcopy(m);bad['conditional_source_validation_jobs'].pop()
    with pytest.raises(ValueError):h.validate(bad,dict(p,manifest_sha256=h.digest(bad)),h.instant('2026-10-23T14:00:00Z'),'commit')
    with pytest.raises(ValueError):h.execution_contract(m,dict(p,execution_addendum_sha256='wrong'))
    with pytest.raises(ValueError):h.load_manifest(dict(p,manifest_path='../outside.json'))
    with pytest.raises(ValueError):h.execution_contract(m,dict(p,execution_addendum_path=str(h.ADDENDUM_PATH)))

def test_new_policy_does_not_change_regular_selection(monkeypatch):
    m,p=new_configuration();monkeypatch.delenv('HISTORY_OPERATION',raising=False)
    assert h.regular_policy_inert(p)
    assert not h.regular_policy_inert({'enabled':True}) # preserve old contract
    monkeypatch.setenv('HISTORY_OPERATION',p['operation_id'])
    assert not h.regular_policy_inert(p)

def test_preserved_hold_is_not_selected_or_admitted_as_descendant():
    hist=history();store=store_for_history();hist.manifest['preserved_held_job_ids']=['first']
    assert hist.select(store,{'extract_document'},NOW)==[]
    with pytest.raises(ValueError,match='held'):
        h.validate_descendants(hist.manifest,hist.approved)

@pytest.mark.parametrize('field,value',[('ocr_pages',1),('max_billed_actions_minutes',1001),('max_cycles',121)])
def test_new_operation_cannot_relax_safety_budget(field,value):
    m,p=new_configuration();m['budget'][field]=value
    with pytest.raises(ValueError):h.validate(m,dict(p,manifest_sha256=h.digest(m)),h.instant('2026-10-23T14:00:00Z'),'commit')

def test_reconcile_all_jobs_including_overhead_and_fail_closed():
    m,p,_=configuration();r=run_record();jobs={'1':[job_record()]};receipts={'1':receipt()}
    assert h.reconcile(m,p,[r],receipts,jobs)[2:4]==(56,'1')
    for key,value in [('state','STOP'),('rpc_confirmed',False),('lease_released',False),('lineage',['foreign']),('confirmed_prior_minutes',0)]:
        with pytest.raises(ValueError):h.reconcile(m,p,[r],{'1':dict(receipt(),**{key:value})},jobs)
    with pytest.raises(ValueError):h.reconcile(m,p,[r],{},jobs)
    with pytest.raises(ValueError):h.cost(dict(r,run_attempt=2),jobs['1'])
    with pytest.raises(ValueError):h.cost(r,[dict(job_record(),labels=['windows-latest'])])
    with pytest.raises(ValueError):h.cost(r,[dict(job_record(),completed_at=None)])

def test_next_reservation_cannot_exceed_cumulative_cap():
    m,p,_=configuration();m['budget'].update(max_billed_actions_minutes=60,max_cycles=1)
    # 50 preparation + 6 known + 8 next reservation exceeds 60.
    r=receipt();r['remaining_after_reservation']=2
    with pytest.raises(ValueError,match='budget'):h.reconcile(m,p,[run_record()],{'1':r},{'1':[job_record()]})

def test_exact_manifest_selection_never_claims_outside_and_preserves_original_audit():
    store=store_for_history();hist=history();before=deepcopy(store.jobs['outside'])
    worker=BoundaryWorker(store,Mock(),seconds=180,max_jobs=100,follow_events=True)
    hist.wrap(worker)
    result=worker.run(selector=lambda:hist.select(store,{'extract_document'},NOW),stop_on_technical=True)
    assert store.claims==['first'] and result['processed']==1
    assert store.jobs['outside']==before and hist.completed=={'first'}

def test_new_current_work_precedes_any_approved_historical_work(monkeypatch):
    store=store_for_history();hist=history()
    monkeypatch.setattr(h,'current_ids',lambda *a:{'next'})
    assert hist.select(store,{'extract_document'},NOW)==['next']
    assert store.claims==[]

def test_version_drift_is_held_before_any_claim_without_rebinding():
    store=store_for_history();hist=history();hist.approved['first']['entity_metadata_hash']='other'
    assert hist.select(store,{'extract_document'},NOW)==[]
    assert 'first' in hist.deferred and hist.input_holds['first']['observed_metadata_hash']=='input'
    assert hist.approved['first']['entity_metadata_hash']=='other'
    assert store.claims==[]

def test_urgent_monitoring_precedes_history_even_on_older_work_turn(monkeypatch):
    store=store_for_history();hist=history();store.current_priority_turn=3
    store.history_urgent_ids={'next'}
    monkeypatch.setattr(h,'current_ids',lambda *a:{'next'})
    assert hist.select(store,{'extract_document'},NOW)==['next']

def test_maintenance_allows_bounded_history_without_starvation(monkeypatch):
    store=store_for_history();hist=history();store.current_priority_turn=3
    store.history_urgent_ids=set()
    monkeypatch.setattr(h,'current_ids',lambda *a:{'next'})
    assert hist.select(store,{'extract_document'},NOW)==['first']
    store.current_priority_turn=4
    assert hist.select(store,{'extract_document'},NOW)==['next']

def test_unconfirmed_rpc_stops_worker_and_receipt(monkeypatch):
    store=store_for_history();hist=history()
    original=store.rpc
    store.rpc=lambda name,args:False if name=='psp_apply_processing' else original(name,args)
    worker=BoundaryWorker(store,Mock(),seconds=180,follow_events=True);hist.wrap(worker)
    result=worker.run(selector=lambda:hist.select(store,{'extract_document'},NOW),stop_on_technical=True)
    assert store.claims==['first'] and result['technical_errors']
    monkeypatch.setenv('GITHUB_RUN_ID','1')
    record=hist.receipt({'status':'failed','processing_writes':store.write_metrics},True,store)
    assert record['state']=='STOP' and record['rpc_confirmed'] is False

def test_ocr_callbacks_and_result_reconstruction_disabled_only_for_history():
    store=store_for_history();hist=history();ocr=Mock();worker=BoundaryWorker(store,Mock(),ocr=ocr,page_ocr=ocr,follow_events=True)
    seen=[]
    def handler(job):seen.append((worker.ocr,worker.page_ocr,worker.ocr_forbidden));store.commit(job,{})
    worker.extract_document=handler;hist.wrap(worker)
    worker.run(selector=lambda:hist.select(store,{'extract_document'},NOW),stop_on_technical=True)
    assert seen==[(None,None,True)] and worker.ocr is ocr and worker.page_ocr is ocr
    ocr.assert_not_called()

def test_descendants_require_actual_parent_case_and_deterministic_identity():
    m,_,root=configuration();root['job_type']='discover_document'
    child=dict(job_id=stable_key('psp:job','document','doc','extract_document','input'),document_id='doc',job_type='extract_document',case_id='case',input_version='input',parent_job_id='first',entity_metadata_hash='hash')
    h.validate_descendants(m,{'first':root,child['job_id']:child})
    for change in ({'case_id':'foreign'},{'parent_job_id':'unknown'},{'job_type':'reconstruct_result_document'}):
        bad=dict(child,**change)
        with pytest.raises(ValueError):h.validate_descendants(m,{'first':root,bad['job_id']:bad})

def test_zero_ocr_guard_precedes_any_reservation_or_callback(monkeypatch):
    from test_foundation_worker import setup_doc
    from pypdf import PdfWriter
    from io import BytesIO
    store=setup_doc()[0];writer=PdfWriter();writer.add_blank_page(width=100,height=100);out=BytesIO();writer.write(out)
    ocr=Mock(side_effect=AssertionError('Forbidden OCR'))
    worker=Worker(store,lambda _:SimpleNamespace(content=out.getvalue()),ocr=ocr,page_ocr=ocr)
    worker.ocr_forbidden=True
    with pytest.raises(Blocked,match='historical_ocr_forbidden'):
        worker.extract_document(dict(id='job',document_id='d',input_version='input',scope_id='scope',payload={}))
    ocr.assert_not_called();assert store.commits==[]

def test_workflow_uses_existing_slots_and_only_guarded_single_dispatch():
    from pathlib import Path
    text=Path('.github/workflows/foundation.yml').read_text()
    assert text.count('actions: write')==2 and 'workflow_run:' not in text
    assert 'At most one funded historical successor' in text
    assert 'python scraper/foundation_history.py' in text
    assert 'retention-days: 90' in text and 'PSP_HISTORICAL_COMPLETION_POLICY' in text
    assert Path('scraper/foundation_history.py').read_text().count('/dispatches')==2


def test_cumulative_last_receipt_requires_complete_run_lineage():
    m,p,_=configuration();runs=[dict(run_record(str(i)),created_at=f'2026-10-22T06:2{i}:00Z') for i in (1,2,3)]
    r=dict(receipt(),run_id='3',parent_run_id='2',lineage=['1','2'],confirmed_prior_minutes=62,remaining_after_reservation=930)
    assert h.reconcile(m,p,runs,{'3':r},{str(i):[job_record()] for i in (1,2,3)})[2]==68
    with pytest.raises(ValueError):h.reconcile(m,p,[runs[0],runs[2]],{'3':r},{str(i):[job_record()] for i in (1,3)})


def test_completed_operation_is_not_automatically_resumed():
    m,p,_=configuration()
    for state in ('COMPLETE','PARTIAL','STOP'):
        with pytest.raises(ValueError):h.reconcile(m,p,[run_record()],{'1':dict(receipt(),state=state)},{'1':[job_record()]})
    store=store_for_history();hist=history();hist.state='STOP'
    assert hist.select(store,{'extract_document'},NOW)==[]


def test_history_commit_preserves_results_audit_and_does_not_schedule_result_work(monkeypatch):
    from test_foundation_worker import Memory
    import phase_review
    store=Memory();store.tables['psp_amendments']={'pn':dict(id='pn',case_id='case',source_metadata=dict(outcomes=[{'state':'approved'}],result_check_audit={'prior':['retained']}))}
    prior=deepcopy(store.tables['psp_amendments']['pn'])
    monkeypatch.setattr(phase_review,'reconcile',Mock(side_effect=AssertionError('No historical result reconciliation')))
    worker=Worker(store,Mock(),follow_events=True);worker.history_content_only=True
    worker.commit(dict(id='first',job_type='discover_case',lease_owner='owner'),dict(psp_amendments=[deepcopy(prior)],psp_processing_jobs=[dict(job_type='discover_debate',id='forbidden')]))
    assert store.tables['psp_amendments']['pn']==prior
    assert not store.tables.get('psp_processing_jobs')


@pytest.mark.parametrize('confirmed',[True,False])
def test_child_identity_is_admitted_only_after_confirmed_parent_write(confirmed):
    store=store_for_history();hist=history();worker=BoundaryWorker(store,Mock(),follow_events=True)
    child_id=stable_key('psp:job','document','first','interpret_document','version')
    def extract(current):
        store.commit(current,dict(psp_document_versions=[dict(id='version',document_id='first',extraction_state='read',content_sha256='hash')],psp_processing_jobs=[dict(id=child_id,document_id='first',job_type='interpret_document',input_version='version',payload={'version_id':'version'})]))
    worker.extract_document=extract
    if not confirmed:
        original=store.rpc;store.rpc=lambda n,a:False if n=='psp_apply_processing' else original(n,a)
    hist.wrap(worker)
    worker.run(selector=lambda:['first'],stop_on_technical=True)
    assert (child_id in hist.approved)==confirmed


def test_valid_unchanged_text_is_retained_without_claim(monkeypatch):
    store=store_for_history();hist=history()
    store.rows=lambda table,*a:[dict(extraction_state='read',metadata={'input_version':'input'})] if table=='psp_document_versions' else []
    assert hist.select(store,{'extract_document'},NOW)==[]
    assert hist.retained=={'first'} and store.claims==[]


@pytest.mark.parametrize('reason,retry_next_cycle',[
    ('processing_budget_exhausted',True),('source_budget_exhausted',True),('SourceUnavailable',True),('HTTP_404',False)])
def test_transient_deferral_preserves_native_retry_but_missing_source_is_not_repeated(monkeypatch,reason,retry_next_cycle):
    hist=history();store=store_for_history();store.jobs['first']['state']='retry'
    monkeypatch.setenv('GITHUB_RUN_ID','1')
    result=dict(status='partial',diagnostics={'runtime':{'processing':{'failed_sources':[dict(job_id='first',reason=reason)]}}})
    record=hist.receipt(result,True,store)
    assert ('first' not in record['deferred'])==retry_next_cycle
    assert record['state']==('WAITING' if retry_next_cycle else 'PARTIAL')


def test_new_attachment_and_changed_old_document_remain_current_without_promoting_bulk_inventory():
    def read(q):
        if q=='psp_documents?select=id,published_on':return [dict(id='old',published_on='2026-05-01')]
        if q.startswith('psp_parliamentary_events?'):
            return [dict(id='byte-change',first_detected_at='2026-10-22T06:02:00Z',metadata={'evidence':{'content_sha256':'newhash'}}),
                    dict(id='new-file',first_detected_at='2026-10-22T06:02:00Z',metadata={'evidence':{'files':[{'url':'new'}]}}),
                    dict(id='bulk-publication',first_detected_at='2026-10-22T06:02:00Z',metadata={'evidence':{'reference':'old'}})]
        if q.startswith('psp_event_documents?'):
            return [dict(event_id=e,document_id=d) for e,d in [('byte-change','old'),('new-file','attachment'),('bulk-publication','bulk')]]
        return []
    store=SimpleNamespace(read=read,history_epoch='2026-10-22T06:00:00Z')
    rows=[dict(id=k,document_id=k,payload={},job_type='interpret_document') for k in ('old','attachment','bulk')]
    assert h.current_ids(store,rows,NOW)=={'old','attachment'}


def test_unverified_root_input_requires_explicit_hold_and_is_never_claimed(monkeypatch):
    m,p,_=configuration();m['conditional_source_validation_jobs'][0]['entity_metadata_hash']='different-revision'
    now=datetime.fromisoformat(NOW.replace('Z','+00:00'))
    with pytest.raises(ValueError,match='must remain HOLD'):h.validate(m,dict(p,manifest_sha256=h.digest(m)),now,'commit')
    m['held_root_job_ids']=['first']
    h.validate(m,dict(p,manifest_sha256=h.digest(m)),now,'commit')
    hist=h.History(m,p,{'first':m['conditional_source_validation_jobs'][0]},[],50,None,'backup')
    store=store_for_history();before=deepcopy(store.jobs['first'])
    monkeypatch.setattr(h,'current_ids',lambda *a:{'first'})
    assert hist.select(store,{'extract_document'},NOW)==[]
    assert store.jobs['first']==before and store.claims==[]


def test_same_case_and_hash_do_not_authorize_a_different_document():
    hist=history();store=store_for_history()
    with pytest.raises(ValueError,match='identity/version drift'):
        hist.check(store,dict(store.jobs['first'],document_id='outside'))
    assert store.claims==[]


def test_active_policy_cannot_escape_scope_through_the_legacy_scoped_entry(monkeypatch):
    import run_foundation
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true');monkeypatch.setenv('PSP_PROCESSING_ENABLED','true')
    monkeypatch.setenv('PSP_HISTORICAL_COMPLETION_POLICY','{"enabled":true}')
    monkeypatch.delenv('SUPABASE_URL',raising=False)
    with pytest.raises(ValueError,match='cannot be mixed'):
        run_foundation.main(['--apply','--bootstrap-drain','--content-phase','content','--content-job-ids','["outside"]'])

def immediate_configuration(monkeypatch):
    import json
    m,p,r=configuration();a=json.loads(h.ADDENDUM_PATH.read_text())
    a['manifest_sha256']=h.digest(m)
    monkeypatch.setattr(h,'MANIFEST_SHA',h.digest(m))
    monkeypatch.setattr(h,'ADDENDUM_PATH',SimpleNamespace(read_text=lambda **k:json.dumps(a)))
    p.update(execution_addendum_sha256=h.digest(a),operation_id='completion-test')
    return m,p,r

def test_execution_supplement_preserves_original_manifest_and_funds_all_cycles(monkeypatch):
    m,p,_=immediate_configuration(monkeypatch);before=deepcopy(m)
    effective=h.execution_contract(m,p)
    assert m==before
    assert effective['budget']['max_billed_actions_minutes']==992
    assert effective['budget']['max_cycles']==110
    assert 112+110*8==992
    with pytest.raises(ValueError):h.execution_contract(m,dict(p,execution_addendum_sha256='wrong'))


def test_replacement_supplement_is_explicit_hash_pinned_and_keeps_original_scope():
    import json
    from pathlib import Path
    source=json.loads(Path('config/final-active-historical-completion-20261021.json').read_text())
    path='config/final-active-historical-execution-replacement-20261022.json'
    addon=json.loads(Path(path).read_text())
    policy=dict(execution_addendum_path=path,execution_addendum_sha256=h.digest(addon),operation_id='final-active-historical-20261022')
    effective=h.execution_contract(source,policy)
    assert effective['conditional_source_validation_jobs']==source['conditional_source_validation_jobs']
    assert effective['budget']['max_cycles']==108
    assert effective['budget']['preparation_ci_minutes_reserved_conservatively']==128
    assert 128+108*8==992 and addon['activation_authorized'] is False
    assert addon['replaces_failed_activation_run']=='39777215530'
    with pytest.raises(ValueError):h.execution_contract(source,dict(policy,execution_addendum_sha256='wrong'))
    with pytest.raises(ValueError,match='path'):h.execution_contract(source,dict(policy,execution_addendum_path='outside.json'))
    with pytest.raises(ValueError):h.execution_contract(source,{k:v for k,v in policy.items() if k!='execution_addendum_path'})

def chain_run(policy,identity,parent,**changes):
    return dict(run_record(identity),display_title=h.history_title(policy,parent),**changes)

def test_unique_parent_chain_rejects_duplicate_successor_incomplete_parent_and_head_drift(monkeypatch):
    _,p,_=immediate_configuration(monkeypatch)
    root=chain_run(p,'1','root');child=chain_run(p,'2','1')
    assert h.immediate_runs(p,[root,child],child,'1')==[root,child]
    for records in ([root,child,chain_run(p,'3','1')], [dict(root,status='in_progress'),child], [root,dict(child,head_sha='other')]):
        with pytest.raises(ValueError):h.immediate_runs(p,records,child,'1')
    with pytest.raises(ValueError):h.immediate_runs(p,[root,child],child,'root')

@pytest.mark.parametrize('changes',[{'state':'STOP'},{'state':'WAITING'},{'completed_this_cycle':[]},{'rpc_confirmed':False},{'lease_released':False},{'operation_id':'other'}])
def test_missing_progress_or_safety_proof_never_allows_successor(monkeypatch,changes):
    m,p,r=immediate_configuration(monkeypatch)
    record=dict(receipt(),state='READY',completed_this_cycle=['first'],execution_addendum_sha256=p['execution_addendum_sha256'],operation_id=p['operation_id'])
    h.productive_receipt(record,m,p)
    with pytest.raises(ValueError):h.productive_receipt(dict(record,**changes),m,p)

def test_dispatch_budget_counts_complete_prior_cost_and_current_and_next_reservations(monkeypatch):
    m,p,_=immediate_configuration(monkeypatch);m=h.execution_contract(m,p)
    current=dict(run_record('2'),status='in_progress');now=h.instant('2026-10-22T06:24:00Z')
    jobs={'1':[job_record()],'2':[dict(job_record(),status='in_progress',conclusion='')]}
    assert h.successor_budget(m,p,current,[run_record()],{},jobs,now)==118
    bad=deepcopy(m);bad['budget']['max_billed_actions_minutes']=133
    with pytest.raises(ValueError):h.successor_budget(bad,p,current,[run_record()],{},jobs,now)
    jobs['1'][0]['completed_at']=None
    with pytest.raises(ValueError):h.successor_budget(m,p,current,[run_record()],{},jobs,now)

def test_monitoring_windows_and_queued_work_have_priority():
    assert h.monitoring_window(h.instant('2026-10-22T06:13:00Z'))
    assert h.monitoring_window(h.instant('2026-10-22T17:10:00Z'))
    assert not h.monitoring_window(h.instant('2026-10-22T10:00:00Z'))
    with pytest.raises(ValueError):h.check_monitoring([dict(id=9,path='.github/workflows/sync.yml',status='queued')],1,h.instant('2026-10-22T10:00:00Z'))

def test_dispatch_unknown_response_is_never_retried(monkeypatch):
    calls=[]
    def fail(*a,**k):calls.append(a);raise TimeoutError('uncertain response')
    monkeypatch.setattr(h.subprocess,'run',fail)
    with pytest.raises(TimeoutError):h.dispatch_once({'operation_id':'completion-test'},'1')
    assert len(calls)==1

def test_durable_dispatch_ack_prevents_retry_before_child_is_visible(monkeypatch):
    parent=run_record();later=dict(run_record('2'),created_at='2026-10-22T06:21:00Z')
    monkeypatch.setattr(h,'load_receipt',lambda identity,*a:{'state':'DISPATCH_ACKNOWLEDGED','parent':'1'} if identity=='2' else {'state':'YIELD','parent':'1'})
    assert h.already_dispatched(parent,[parent,later])
    monkeypatch.setattr(h,'load_receipt',lambda *a: (_ for _ in ()).throw(ValueError('missing dispatch witness')))
    with pytest.raises(ValueError):h.already_dispatched(parent,[parent])

def test_no_policy_never_dispatches_or_contacts_production(monkeypatch):
    monkeypatch.setattr(h,'gh',lambda *a:pytest.fail('No API with inactive policy'))
    assert h.continue_once('{}')=={'state':'INACTIVE'}

def test_dispatch_lease_conflict_and_unconfirmed_release_stop(monkeypatch):
    monkeypatch.setattr(h,'_deadline',None)
    monkeypatch.setattr(h,'running_jobs',lambda:False)
    monkeypatch.setattr(h,'guard_rpc',lambda *a:False)
    with pytest.raises(ValueError,match='Conflicting sync lease'):h.check_dispatch_leases()
    monkeypatch.setattr(h,'guard_rpc',lambda name,payload:None if name=='release_sync_lease' else True)
    with pytest.raises(ValueError,match='Unconfirmed lease release'):h.check_dispatch_leases()

def test_uncertain_lease_acquisition_still_attempts_owner_scoped_cleanup(monkeypatch):
    monkeypatch.setattr(h,'_deadline',None);calls=[]
    def rpc(name,payload):
        calls.append((name,payload))
        if name=='acquire_sync_lease':raise TimeoutError('uncertain acquisition')
        return True
    monkeypatch.setattr(h,'guard_rpc',rpc)
    with pytest.raises(TimeoutError):h.check_dispatch_leases()
    assert [x[0] for x in calls]==['acquire_sync_lease','release_sync_lease']
    assert calls[0][1]==calls[1][1]

def test_source_manifest_canonical_hash_remains_unchanged():
    import json
    from pathlib import Path
    m=json.loads(Path('config/final-active-historical-completion-20261021.json').read_text())
    assert h.digest(m)=='9aa50742407817d87a008760f32215d16cdc5bc72dd876538dbae30478a47918'

def dispatch_environment(monkeypatch,tmp_path):
    import json
    from pathlib import Path
    m=json.loads(Path('config/final-active-historical-completion-20261021.json').read_text())
    monkeypatch.setattr(h,'ROOT_IDENTITY',m['root_identity_sha256'])
    p=dict(enabled=True,execution_commit='commit',manifest_sha256=h.digest(m),not_before=m['authorization_not_before'],
           execution_addendum_sha256=h.digest(json.loads(h.ADDENDUM_PATH.read_text())),operation_id='completion-test')
    root=chain_run(p,'1','root');root.update(status='in_progress',created_at='2026-10-22T10:00:00Z')
    active=dict(job_record(),status='in_progress',conclusion='',started_at='2026-10-22T10:00:00Z',completed_at=None)
    record=dict(receipt(),state='READY',run_id='1',manifest_sha256=p['manifest_sha256'],approved_jobs={r['job_id']:r for r in m['conditional_source_validation_jobs']},
                execution_addendum_sha256=p['execution_addendum_sha256'],operation_id=p['operation_id'],completed_this_cycle=[m['conditional_source_validation_jobs'][0]['job_id']],confirmed_prior_minutes=112)
    (tmp_path/'foundation-history.json').write_text(json.dumps(record))
    for key,value in dict(GITHUB_SHA='commit',GITHUB_RUN_ID='1',HISTORY_OPERATION=p['operation_id'],HISTORY_PARENT='root',SYNC_STATE_DIR=str(tmp_path)).items():monkeypatch.setenv(key,value)
    class Clock(datetime):
        @classmethod
        def now(cls,*a):return h.instant('2026-10-22T10:02:00Z')
    monkeypatch.setattr(h,'datetime',Clock)
    monkeypatch.setattr(h,'gh',lambda q:root if q=='actions/runs/1' else {'workflow_runs':[dict(head_sha='commit',head_branch='main')]})
    def pages(q,key):
        if q.startswith('actions/workflows/foundation.yml/runs'):return [root]
        if '/jobs?' in q:return [active]
        return []
    monkeypatch.setattr(h,'pages',pages)
    monkeypatch.setattr(h,'verified_backup',Mock(return_value='backup'))
    monkeypatch.setattr(h,'check_dispatch_leases',Mock())
    dispatch=Mock();monkeypatch.setattr(h,'dispatch_once',dispatch)
    return p,record,dispatch

def test_guard_dispatches_exactly_one_child_only_after_all_proofs(monkeypatch,tmp_path):
    import json
    p,_,dispatch=dispatch_environment(monkeypatch,tmp_path)
    result=h.continue_once(json.dumps(p))
    assert result['state']=='DISPATCH_ACKNOWLEDGED'
    assert result['current_reserved_minutes']==8 and result['next_reserved_minutes']==8
    dispatch.assert_called_once_with(p,1)
    h.verified_backup.assert_called_once();h.check_dispatch_leases.assert_called_once()

@pytest.mark.parametrize('parent_state',['queued','failed','cancelled','unconfirmed'])
def test_regular_monitoring_never_enters_historical_continuation(monkeypatch,tmp_path,parent_state):
    import json
    p,_,dispatch=dispatch_environment(monkeypatch,tmp_path)
    monkeypatch.delenv('HISTORY_OPERATION')
    monkeypatch.setattr(h,'gh',Mock(side_effect=AssertionError(parent_state)))
    monkeypatch.setattr(h,'load_manifest',Mock(side_effect=AssertionError('No historical reads')))
    assert h.continue_once(json.dumps(p))=={'state':'INACTIVE'}
    assert h.continue_once('invalid historical policy')=={'state':'INACTIVE'}
    h.gh.assert_not_called();h.load_manifest.assert_not_called()
    dispatch.assert_not_called();h.check_dispatch_leases.assert_not_called();h.verified_backup.assert_not_called()


@pytest.mark.parametrize('fault',['operation','parent','run_title'])
def test_explicit_historical_continuation_requires_exact_identity(monkeypatch,tmp_path,fault):
    import json
    p,_,dispatch=dispatch_environment(monkeypatch,tmp_path)
    if fault=='operation':monkeypatch.setenv('HISTORY_OPERATION','another-operation')
    if fault=='parent':monkeypatch.delenv('HISTORY_PARENT')
    if fault=='run_title':
        monkeypatch.setattr(h,'gh',lambda q:dict(display_title='PSP foundation') if q=='actions/runs/1'
                            else {'workflow_runs':[dict(head_sha='commit',head_branch='main')]})
    with pytest.raises(ValueError,match='identity mismatch'):h.continue_once(json.dumps(p))
    dispatch.assert_not_called();h.check_dispatch_leases.assert_not_called()


def test_workflow_continuation_is_explicitly_historical_only():
    from pathlib import Path
    text=Path('.github/workflows/foundation.yml').read_text()
    step=text.split('- name: At most one funded historical successor',1)[1].split('- name:',1)[0]
    assert "env.HISTORY_OPERATION != ''" in step

@pytest.mark.parametrize('fault',['missing_receipt','no_progress','rpc','backup','lease','monitoring','unknown_cost','budget'])
def test_guard_never_dispatches_on_failed_or_unproductive_preflight(monkeypatch,tmp_path,fault):
    import json
    p,record,dispatch=dispatch_environment(monkeypatch,tmp_path)
    path=tmp_path/'foundation-history.json'
    if fault=='missing_receipt':path.unlink()
    if fault=='no_progress':record['completed_this_cycle']=[];path.write_text(json.dumps(record))
    if fault=='rpc':record['rpc_confirmed']=False;path.write_text(json.dumps(record))
    if fault=='backup':h.verified_backup.side_effect=ValueError('no backup')
    if fault=='lease':h.check_dispatch_leases.side_effect=ValueError('lease conflict')
    if fault=='monitoring':monkeypatch.setattr(h,'check_monitoring',Mock(side_effect=ValueError('queued sync')))
    if fault in {'unknown_cost','budget'}:monkeypatch.setattr(h,'successor_budget',Mock(side_effect=ValueError(fault)))
    try:result=h.continue_once(json.dumps(p));assert result['state'] in {'FINISHED','YIELD'}
    except (ValueError,FileNotFoundError):pass
    dispatch.assert_not_called()

def activation_environment(monkeypatch):
    import json
    from pathlib import Path
    source=json.loads(Path('config/final-active-historical-completion-20261021.json').read_text())
    monkeypatch.setattr(h,'ROOT_IDENTITY',source['root_identity_sha256'])
    policy=dict(enabled=True,execution_commit='commit',manifest_sha256=h.digest(source),
        execution_addendum_sha256=h.digest(json.loads(h.ADDENDUM_PATH.read_text())),
        not_before=source['authorization_not_before'],operation_id='final-active-historical-20261022')
    arm=dict(enabled=True,not_before=h.ACTIVATION_START,expires_at=h.ACTIVATION_END,max_attempts=1,
        activation_reserved_minutes=8,policy=policy,new_ci_run_ids=['new-ci'],preparation_minutes=96)
    monkeypatch.setenv('GITHUB_SHA','commit');monkeypatch.setenv('GITHUB_RUN_ID','1')
    class Clock(datetime):
        @classmethod
        def now(cls,*a):return h.instant(h.ACTIVATION_START)
    monkeypatch.setattr(h,'datetime',Clock)
    run=dict(run_record(),event='schedule')
    def gh(q):
        if q=='actions/runs/1':return run
        if q=='git/ref/heads/main':return {'object':{'sha':'commit'}}
        return {'workflow_runs':[{'head_sha':'commit'}]}
    monkeypatch.setattr(h,'gh',gh)
    monkeypatch.setattr(h,'preparation_cost',Mock(return_value=96))
    monkeypatch.setattr(h,'verified_backup',Mock(return_value='backup'))
    monkeypatch.setattr(h,'check_monitoring',Mock())
    monkeypatch.setattr(h,'monitoring_runs',lambda:[])
    monkeypatch.setattr(h,'pages',lambda *a:[])
    monkeypatch.setattr(h,'activation_data_preflight',Mock(return_value={'eligible':322,'held':18,'identities':340,'lease_released':True}))
    posts=[]
    def post(path,body):
        posts.append((path,body))
        return {'sha':'tag'} if path=='git/tags' else {'object':{'sha':'tag'}} if path=='git/refs' else {'workflow_run_id':2}
    monkeypatch.setattr(h,'gh_post',post)
    return arm,posts,run

def test_one_time_activation_reserves_before_preflight_and_dispatches_one_root(monkeypatch):
    arm,posts,_=activation_environment(monkeypatch)
    h.activation_data_preflight.side_effect=lambda *a:({'eligible':322,'held':18,'identities':340,'lease_released':True}
        if [x[0] for x in posts]==['git/tags','git/refs'] else pytest.fail('Attempt not reserved'))
    result=h.activate_once(arm)
    assert result['state']=='ACTIVE' and result['root_run_id']=='2'
    assert [x[0] for x in posts]==['git/tags','git/refs','actions/workflows/foundation.yml/dispatches']
    assert posts[-1][1]['inputs']=={'history_operation':'final-active-historical-20261022','history_parent':'root'}

@pytest.mark.parametrize('when',['2026-10-22T05:59:59Z','2027-10-22T06:35:00Z','2026-10-23T00:00:00Z'])
def test_activation_never_runs_early_or_in_another_year(monkeypatch,when):
    arm,posts,_=activation_environment(monkeypatch)
    class Clock(datetime):
        @classmethod
        def now(cls,*a):return h.instant(when)
    monkeypatch.setattr(h,'datetime',Clock)
    assert h.activate_once(arm)['state']=='OUTSIDE_ACTIVATION_DATE'
    assert posts==[];h.verified_backup.assert_not_called()

@pytest.mark.parametrize('fault',['backup','input','budget','monitoring','duplicate_ref','uncertain_dispatch','rerun'])
def test_activation_failure_is_terminal_and_never_dispatches_a_second_root(monkeypatch,fault):
    arm,posts,run=activation_environment(monkeypatch)
    if fault=='backup':h.verified_backup.side_effect=ValueError('backup STOP')
    if fault=='input':h.activation_data_preflight.side_effect=ValueError('revision STOP')
    if fault=='budget':h.preparation_cost.side_effect=ValueError('budget STOP')
    if fault=='monitoring':h.check_monitoring.side_effect=ValueError('monitoring STOP')
    if fault=='rerun':run['run_attempt']=2
    original=h.gh_post
    def post(path,body):
        if path=='git/refs' and fault=='duplicate_ref':raise ValueError('422 already exists')
        if path.endswith('/dispatches') and fault=='uncertain_dispatch':posts.append((path,body));raise TimeoutError('uncertain')
        return original(path,body)
    monkeypatch.setattr(h,'gh_post',post)
    with pytest.raises((ValueError,TimeoutError)):h.activate_once(arm)
    assert len([x for x in posts if x[0].endswith('/dispatches')])==(1 if fault=='uncertain_dispatch' else 0)

def test_activation_data_checks_versions_provenance_and_releases_lease_without_mutations(monkeypatch):
    import runtime
    m,p,s=configuration();monkeypatch.setattr(h,'_deadline',None)
    monkeypatch.setenv('SUPABASE_URL','https://example.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    job=dict(id='first',job_type='extract_document',case_id='case',document_id='first',input_version='input',payload={},state='pending',available_at=NOW,enqueued_at=NOW,lease_until=None)
    tables={'psp_processing_jobs':[job],
        'psp_cases':[dict(id='case',print_no=1,processing_scope='active',metadata_hash='hash',source_metadata={})],
        'psp_documents':[dict(id='first',case_id='case',metadata_hash='input',source_metadata={})],
        'psp_source_links':[dict(id='lc',source_id='ref',case_id='case',document_id=None),dict(id='ld',source_id='ref',case_id=None,document_id='first')],
        'psp_source_references':[dict(id='ref',canonical_url='https://www.psp.cz/source')]}
    before=deepcopy(tables);calls=[]
    monkeypatch.setattr(h,'guard_rpc',lambda name,payload:(calls.append(name) or
        (None if name=='release_sync_lease' else name=='acquire_sync_lease')))
    monkeypatch.setattr(h,'running_jobs',lambda:False)
    monkeypatch.setattr(runtime,'get_all',lambda api,key,q:[] if 'state=eq.running' in q else tables[q.partition('?')[0]])
    assert h.activation_data_preflight(m,p,h.instant(NOW))['eligible']==1
    assert calls==['acquire_sync_lease','release_sync_lease','sync_lease_owned'] and tables==before
    tables['psp_source_links']=[]
    with pytest.raises(ValueError,match='provenance'):h.activation_data_preflight(m,p,h.instant(NOW))
    assert calls[-2:]==['release_sync_lease','sync_lease_owned']


def test_void_release_requires_independent_owner_absence():
    calls=[]
    def rpc(name,payload):
        calls.append((name,payload))
        return None if name=='release_sync_lease' else False
    h.release_lease_confirmed(rpc,'old-owner')
    assert calls==[('release_sync_lease',{'p_owner':'old-owner'}),
                   ('sync_lease_owned',{'p_owner':'old-owner'})]


@pytest.mark.parametrize('proof',[True,None,[],{},0,'false'])
def test_release_unknown_or_still_owned_is_stop(proof):
    with pytest.raises(ValueError,match='ownership proof'):
        h.release_lease_confirmed(lambda name,payload:None if name=='release_sync_lease' else proof,'owner')


def test_release_timeout_never_retries_or_claims_readback_success():
    calls=[]
    def rpc(name,payload):
        calls.append(name)
        raise TimeoutError('uncertain RPC')
    with pytest.raises(TimeoutError):h.release_lease_confirmed(rpc,'owner')
    assert calls==['release_sync_lease']


def test_primary_preflight_error_survives_cleanup_failure_with_both_causes():
    def rpc(name,payload):raise TimeoutError('cleanup timeout')
    with pytest.raises(ValueError,match='input revision changed') as caught:
        try:raise ValueError('input revision changed')
        finally:h.release_lease_confirmed(rpc,'owner')
    assert isinstance(caught.value.__cause__,TimeoutError)
    assert 'cleanup timeout' in caught.value.__notes__[0]


def test_release_proof_migration_is_owner_scoped_read_only_and_service_only():
    from pathlib import Path
    sql=Path('supabase/migrations/20261022160000_sync_lease_release_proof.sql').read_text()
    assert 'returns boolean' in sql and 'owner=p_owner' in sql
    assert 'revoke all' in sql and 'to service_role' in sql
    assert not any(word in sql.lower().split() for word in ('delete','insert','update'))

def test_activation_requires_successful_receipt_not_just_a_lock_ref(monkeypatch):
    import json
    arm,_,_=activation_environment(monkeypatch)
    monkeypatch.setattr(h,'optional_gh',lambda *a:{'object':{'type':'tag','sha':'tag'}})
    def gh(q):
        if q=='git/tags/tag':return {'message':json.dumps({'arm_sha256':h.digest(arm),'run_id':'1'}),'object':{'sha':'commit'}}
        return dict(run_record(),status='completed',conclusion='failure')
    monkeypatch.setattr(h,'gh',gh)
    assert h.resolved_activation(arm) is None

def test_only_exact_root_gets_policy_after_activation_receipt_and_cost_pass(monkeypatch):
    import json
    arm,_,_=activation_environment(monkeypatch)
    monkeypatch.setattr(h,'optional_gh',lambda *a:{'object':{'type':'tag','sha':'tag'}})
    def gh(q):
        if q=='git/tags/tag':return {'message':json.dumps({'arm_sha256':h.digest(arm),'run_id':'1'}),'object':{'sha':'commit'}}
        return dict(run_record(),event='schedule')
    monkeypatch.setattr(h,'gh',gh)
    monkeypatch.setattr(h,'pages',lambda *a:[dict(job_record(),name='activate_history')])
    record=dict(state='ACTIVE',arm_sha256=h.digest(arm),policy=arm['policy'],lease_released=True,preparation_minutes=96,root_run_id='2')
    monkeypatch.setattr(h,'load_receipt',lambda *a:record)
    monkeypatch.setenv('HISTORY_PARENT','root');monkeypatch.setenv('GITHUB_RUN_ID','2')
    assert h.resolved_activation(arm)==arm['policy']
    monkeypatch.setenv('GITHUB_RUN_ID','3')
    with pytest.raises(ValueError,match='duplicate root'):h.resolved_activation(arm)
    monkeypatch.setenv('GITHUB_RUN_ID','2');record['state']='STOP'
    with pytest.raises(ValueError,match='activation receipt'):h.resolved_activation(arm)

def test_activation_schedule_is_real_and_isolated_from_normal_processing():
    from pathlib import Path
    text=Path('.github/workflows/foundation.yml').read_text()
    assert "cron: '35 6 22 10 *'" in text and "github.event_name != 'schedule'" in text
    assert 'python scraper/foundation_history.py activate-once' in text
    assert 'python scraper/foundation_history.py resolve-activation' in text
    assert 'contents: write' in text.split('  activate_history:',1)[1]

def test_expired_activation_does_not_break_regular_monitoring(monkeypatch):
    arm,_,_=activation_environment(monkeypatch)
    class Clock(datetime):
        @classmethod
        def now(cls,*a):return h.instant('2026-11-22T06:00:00Z')
    monkeypatch.setattr(h,'datetime',Clock)
    monkeypatch.setattr(h,'optional_gh',lambda *a:pytest.fail('No expired activation lookup'))
    assert h.resolved_activation(arm) is None


def test_full_guarded_continuation_after_controlled_late_cycle(monkeypatch,tmp_path):
    p,_,dispatch=dispatch_environment(monkeypatch,tmp_path)
    class Clock(datetime):
        @classmethod
        def now(cls,*a):return h.instant('2026-10-22T10:04:35Z')
    monkeypatch.setattr(h,'datetime',Clock)
    result=h.continue_once(__import__('json').dumps(p))
    assert result['state']=='DISPATCH_ACKNOWLEDGED'
    dispatch.assert_called_once_with(p,1)
    # The original guard is still binding; it was not suppressed or raised.
    class LateClock(datetime):
        @classmethod
        def now(cls,*a):return h.instant('2026-10-22T10:05:06Z')
    monkeypatch.setattr(h,'datetime',LateClock)
    dispatch.reset_mock()
    with pytest.raises(ValueError,match='No safe dispatch time reserve'):
        h.continue_once(__import__('json').dumps(p))
    dispatch.assert_not_called()
