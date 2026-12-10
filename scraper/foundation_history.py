"""Opt-in manifest/receipt guards inside the existing Foundation workflow.

Continuation is the next existing scheduled Foundation invocation. No PASS C,
new scheduler, queue state, OCR, or standalone processing implementation.
"""
import foundation_history_retry as retry_resume
from copy import deepcopy
from contextvars import ContextVar,copy_context
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import base64, hashlib, io, json, math, os, subprocess, zipfile, time
from pathlib import Path

from foundation_worker import HELD_INTERPRETATION_VERSIONS, STOPPED_DISCOVERY_CASES
from foundation_identity import stable_key
from runtime import SelectionReadBudgetExhausted

TYPES=frozenset({'discover_case','discover_document','extract_document','interpret_document'})
REPO='example-org/open-chamber'
ARTIFACT='foundation-history-receipt'
RESERVE=8  # unchanged 6 minute job, plus two minutes conservative cleanup margin
ROOT_IDENTITY='427ef5213f78255f96c0c2589ccf18809554f7fb65567cae632c77cfac8c9574'
MANIFEST_SHA='9aa50742407817d87a008760f32215d16cdc5bc72dd876538dbae30478a47918'
ADDENDUM_PATH=Path('config/final-active-historical-execution-20261022.json')
CURRENT_MANIFEST='config/active-historical-completion-20261023.json'
CURRENT_ADDENDUM='config/active-historical-execution-20261023.json'
RESUME_MANIFEST='config/active-historical-completion-20261024.json'
RESUME_ADDENDUM='config/active-historical-execution-20261024.json'
REPAIR_ADDENDUM='config/active-historical-execution-repair-20261024.json'
READ_BUDGET_ADDENDUM='config/active-historical-execution-read-budget-20261024.json'
CYCLE_WORK_SECONDS=200  # from the billed job start, including setup/preflight
CYCLE_RECEIPT_SECONDS=230  # leaves 55s continuation +15s before300s dispatch guard
CYCLE_WRITE_RESERVE=90  # observed confirmed atomic RPC72.26s; never interrupt a write
CYCLE_TIME_ADDENDUM='config/active-historical-execution-cycle-time-20261024.json'
RECONCILIATION_ADDENDUM='config/active-historical-execution-reconciliation-20261024.json'
TRANSPORT_ADDENDUM='config/active-historical-execution-preflight-transport-20261025.json'
CONTINUATION_ADDENDUM='config/active-historical-execution-continuation-proof-20261025.json'
ADMISSION_ADDENDUM='config/active-historical-execution-admission-20261025.json'
SETUP_ADDENDUM='config/active-historical-execution-converters-20261026.json'
CACHE_ADDENDUM='config/active-historical-execution-evidence-cache-20261027.json'
CI_RESUME_ADDENDUM='config/active-historical-execution-ci-utf8-resume-20261028.json'
CI_RESUME_SHA='913df1f1a0a0cdef30b3c6c2b292ae4719500a9f2585bff0dab0e244be163cbd'
CI_RESUME_PARENT='40774019942'
RETRY_ADDENDUM=retry_resume.ADDENDUM
PAYMENT_ADDENDUM='config/active-historical-execution-payment-resume-20261101.json'
PAYMENT_SHA='0fc4b0a231d8d042d04532b7e320b4ed6ea872464c8b68c9d9ba3f818cc0195d'
EVIDENCE_ADDENDUM='config/active-historical-execution-same-cycle-evidence-20261028.json'
EVIDENCE_SHA='2b82da2c5bb9d5ca3a507d7996b9ac7048979349b7da81d034366d14bf58ed12'
EVIDENCE_PARENT='40751748181'
WAITING_ADDENDUM='config/active-historical-execution-waiting-20261028.json'
WAITING_SHA='c9039fe74911ee79e5f4646287a5f35e7e35f371197c722dff55f8c62d0ce312'
WAITING_PARENT='40728571958'
WAITING_RECEIPT='812e00eb8e601337ad25b015e212b1650c4b22dc50d54eb06116c2c53c241265'
WAITING_PROOF='bdbfa4a6174bd00177818b0e70b6b1ba15340a6641d246d75dddcb9f17d57ad2'
WAITING_POLICY='f9a0b76b689264755265d888b65863f84c7253c50f90128a3780fcc6686f3f27'
FINAL_ADDENDUM='config/active-historical-execution-final-budget-20261028.json'
FINAL_SHA='3135a6d87430f4d6ca2394dd0df6efb1028dcab638727b0e914c9722af3b3b0f'
FINAL_PARENT='40606274690'
FINAL_HEAD='498c1a20ab5c5442d56523deaaff8b75d2f0a5c0'
FINAL_RECEIPT='39b7d82a1563e4e980e71bb43a5d51fad098fb1b465dde7155afb0da39ceece6'
FINAL_PROOF='51c39603fa3ebde982e51db1e200c428111a88f26a8f0ea12769e40f0ea03cbc'
FINAL_POLICY='0d227d7bc888c2877d2ad3bfc58f0a482194c9a4a2fe0f9c00954c6e01d05d72'
EXT_ADDENDUM='config/active-historical-execution-budget-extension-20261027.json'
EXT_SHA='6dd1183a2db061761e1cb349515dd7fa31f4e48e642e507aae10c05cbb4ddccd'
EXT_PARENT='40575115358'
EXT_HEAD='b8cbbcec5600050329a36bfa1c20a135f38247ab'
EXT_RECEIPT='5d4d72e1fa789a7c5773c3fcfc7787d3c45a24b48d8241ec7916aa92bb3f3aaf'
EXT_STOP='738c5c43b77ee8b1c85cadc870ad691a336a8b603fd1d2f77bc0c5b3b7fb8741'
EXT_PROOF='b46005c9ead2d9b712c35021864520fe9c26826275f1d8498bee9869ffbdbaa4'
EXT_POLICY='6a4405bf3de7953cf509d0071e276bc83d8ed3db8579ab0b181c40a69e2a3788'
CACHE_PARENT='40422421168'
CACHE_WITNESS='40422167468'
CACHE_HEAD='2a7f5d4b46684e6483acd986d3cffc2029ccf072'
CACHE_JOBS='436680a72bc6a55661f3ed2f16a054f474090c53e93fd600d197e28118d55412'
CACHE_RECEIPT='412e04b6824807de64a224fa5936681b406af2e365b1631c642bb72b7e722dd2'
CACHE_STOP='335c48fa25df1d30318590ce5ef42b5cd46eaeced81c37440fc39bb3409722b3'
CACHE_PROOF='f1fffabc06a0bbc1e3c30958d094bfb2b3ea77f81eb125b18cf88e32d09cefde'
CACHE_POLICY='67a2153caeb743a6cd7deb37acbef594695889ad713c09bc0bee249a8605def5'
CACHE_HISTORY=('40405383085', '40405699367', '40406012156', '40406321501', '40406641477', '40406945388', '40407272905', '40407577069', '40407893743', '40408204960', '40408535787', '40408832105', '40409130991', '40409429167', '40409726736', '40410025746', '40410326548', '40410627449', '40410928380', '40411250393', '40411547487', '40411841170', '40412144384', '40412454330', '40412738392', '40413032967', '40413328766', '40413619889', '40413922474', '40414216619', '40414501149', '40414784805', '40415076432', '40415366811', '40415644850', '40415920445', '40416201091', '40416466227', '40416736036', '40417008490', '40417292542', '40417570745', '40417849248', '40418137253', '40418409871', '40418699469', '40418962607', '40419242907', '40419513984', '40419785069', '40420047274', '40420317341', '40420574419', '40420839937', '40421111968', '40421373518', '40421630807', '40421901361', '40422167468')
_admission_jobs=ContextVar('historical_admission_jobs',default=None)
_billing_jobs=ContextVar('historical_billing_jobs',default=None)
BILLING_ADDENDUM='config/active-historical-execution-billing-cache-20261102.json'
BILLING_SHA='b2794d1e818b308e4e1925059ee04bda5fb5530a19290bfa9006370f869c68cf'
BILLING_CONTEXT_ADDENDUM='config/active-historical-execution-billing-context-20261102.json'
BILLING_CONTEXT_SHA='2fc155f56726d3af25905331eba1eab77162b7d414243fc60f370d26f45150db'
BILLING_ADDENDA=frozenset({BILLING_ADDENDUM,BILLING_CONTEXT_ADDENDUM})

SETUP_PARENT='40384455280'
SETUP_HEAD='028df36216e0ac5ae5e91898fd90251177b41ae1'
ADMISSION_PARENT='40234221731'
ADMISSION_PRODUCTIVE='40234038868'
ADMISSION_RECEIPT='335c48fa25df1d30318590ce5ef42b5cd46eaeced81c37440fc39bb3409722b3'
ADMISSION_PRODUCTIVE_RECEIPT='c2512515baa122c19abe00988dd177367a69a626682a0dd9738afa2455044830'
ARCHIVED_PREFLIGHT='config/active-historical-preflight-evidence-20261025.json'
ARCHIVED_PREFLIGHT_SHA='6cecfad46b429e25a976debc48688f3d40feea1989b11d02eccdbf9a7482228d'
REPAIR_ADDENDA=frozenset({BILLING_CONTEXT_ADDENDUM,BILLING_ADDENDUM,RETRY_ADDENDUM,REPAIR_ADDENDUM,READ_BUDGET_ADDENDUM,CYCLE_TIME_ADDENDUM,RECONCILIATION_ADDENDUM,TRANSPORT_ADDENDUM,CONTINUATION_ADDENDUM,ADMISSION_ADDENDUM,SETUP_ADDENDUM,CACHE_ADDENDUM,EXT_ADDENDUM,FINAL_ADDENDUM,WAITING_ADDENDUM,EVIDENCE_ADDENDUM,CI_RESUME_ADDENDUM,PAYMENT_ADDENDUM})
CONTINUATION_PARENT='40143107288'
CONTINUATION_RECEIPT='ad016ada229ea9291a933e7d6360176ec9fe2df35c6a4d91c0f7d18a034b2743'
TRANSPORT_PARENT='40138430568'
TRANSPORT_RECEIPT='8639ba0df03b7aa834400395425c7b0b6b21b2c9a9a2cbbc780a7ba8d029cf28'
RECONCILED_PARENT='40116113973'
RECONCILED_JOB='psp:job:2c555cc9a5a93e3a8008742f795c03c0b3e14c00acb23353028f5febd4354f24'
RECONCILED_RECEIPT='6d76f982bb5072be6e105ef598d2dd8b6fb44df241119fb6c82fe56dcc5c2e9e'
RECONCILIATION_FILES={
 'config/active-historical-st277-closure-20261024.json':'48e125f24c43e965a7b8c75d78ecae6510496b9bca28569e43dae325c7f0575e',
 'config/active-historical-st277-reconciliation-20261024.json':'fc8e9b4d5bd2f7dcb8cf3ed5c66108c4a3af880e490a517146644e59ca7006ba'}
ACTIVATION_REF='open-chamber-final-history-activation-20261022'
ACTIVATION_START='2026-10-22T06:35:00Z'
ACTIVATION_END='2026-10-23T00:00:00Z'
PREPARATION_BASELINE=('39667893324','39668539219','39668669463','39669087771','39669935995',
 '39670289498','39670971142','39672124203','39673831816','39674159046','39675444387',
 '39675636901','39676593862','39677206000','39681947500','39682158781','39682536868',
 '39682640431','39683376835','39691358160','39691711547','39691841787','39692108924','39692672235')
_deadline=None

class HistoryTerminal(ValueError):
    def __init__(self,state,approved=None,input_holds=None):
        self.terminal_state=state
        self.approved=approved or {}
        self.input_holds=input_holds or {}
        super().__init__('Historical operation is terminal: '+state)

class InputRevisionChanged(ValueError):
    """A proven obsolete input can be held before claim; never rebound."""

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def current_operation(policy):
    return policy.get('manifest_path') in {CURRENT_MANIFEST,RESUME_MANIFEST}

def load_manifest(policy):
    path=policy.get('manifest_path','config/final-active-historical-completion-20261021.json')
    if path not in {'config/final-active-historical-completion-20261021.json',CURRENT_MANIFEST,RESUME_MANIFEST}:
        raise ValueError('Unapproved historical manifest path')
    return json.loads(Path(path).read_text(encoding='utf8'))

def regular_policy_inert(policy):
    # The new operation never changes the ordinary selector or its exclusions.
    return current_operation(policy) and not os.getenv('HISTORY_OPERATION')


def reconciliation_addendum():
    """The single user-approved ST277 transition, never a generic STOP override."""
    base=json.loads(Path(CYCLE_TIME_ADDENDUM).read_text(encoding='utf8'))
    if digest(base)!='11d0edf527e153b85122063d7de0ef212ef379032e224ef46c4ad55875fa424e':
        raise ValueError('Original cycle-time supplement changed')
    base.update(max_cycles=91,preparation_ci_minutes=200,incoming_reservation_floor=219,
        activation='one_reconciled_ST277_successor_of_40116113973_not_a_new_root',
        reconciliation_proofs=RECONCILIATION_FILES)
    proof=base['resume_from']
    proof.update(run_id=RECONCILED_PARENT,receipt_sha256=RECONCILED_RECEIPT,
        execution_commit='86bc22ad1acab72b475d0e24be625f2fc021175d',
        approved_jobs_sha256='d0ca7f6a7fcfb9a466fc84e45417cd47bf2a4a6d908d3efd767e2d62f4249339')
    proof['prior_history'].append(dict(id=RECONCILED_PARENT,head_sha=proof['execution_commit'],conclusion='cancelled'))
    return base


def transport_addendum():
    base=json.loads(Path(RECONCILIATION_ADDENDUM).read_text(encoding='utf8'))
    if digest(base)!='eb8c052338864728258b600529c671edfb0590ac5802c1f34249cb9dee8fdfa6':
        raise ValueError('Approved ST277 execution supplement changed')
    base.update(max_cycles=90,incoming_reservation_floor=250,
        activation='one_explicitly_approved_successor_of_40138430568_after_read_only_preflight_failure',
        status='PROPOSED_NOT_PRODUCTION_AUTHORIZED',
        preflight_failure=dict(run_id=TRANSPORT_PARENT,receipt_sha256=TRANSPORT_RECEIPT,
            original_reconciled_parent=RECONCILED_PARENT,reservation_minutes=8,
            diagnostics_sha256='7ef87f241c1b365f4d80fbe6b3c43b5c98fc105a5b3b0c0d0299ef9834eb61fc'))
    proof=base['resume_from']
    proof.update(run_id=TRANSPORT_PARENT,receipt_sha256=TRANSPORT_RECEIPT,
        execution_commit='42a160dd8d6021b84fa2df39759d7339ada89474')
    proof['prior_history'].append(dict(id=TRANSPORT_PARENT,head_sha=proof['execution_commit'],conclusion='failure'))
    return base


def archived_preflight_diagnostics(run_id):
    # Exact original ZIPs, not a generic fallback for missing/uncertain evidence.
    if run_id not in {TRANSPORT_PARENT,ADMISSION_PARENT}:raise ValueError('Unapproved archived preflight')
    bundle=json.loads(Path(ARCHIVED_PREFLIGHT).read_text(encoding='utf8'))
    if digest(bundle)!=ARCHIVED_PREFLIGHT_SHA:raise ValueError('Archived preflight evidence changed')
    entry=bundle['records'][run_id]
    data=base64.b64decode(entry['archive_base64'],validate=True)
    if entry['run_id']!=run_id or hashlib.sha256(data).hexdigest()!=entry['archive_sha256']:
        raise ValueError('Archived preflight ZIP changed')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if archive.namelist()!=['foundation-run.json']:raise ValueError('Archived preflight members changed')
        diagnostics=json.loads(archive.read('foundation-run.json'))
    if (digest(diagnostics)!=entry['diagnostics_sha256']
        or diagnostics!={'status':'failed','reason':'historical_preflight_failed'}):
        raise ValueError('Archived failure was not before processing')
    return diagnostics


def read_only_preflight_failure_cost(run,jobs):
    if (str(run['id'])!=TRANSPORT_PARENT or run['head_sha']!='42a160dd8d6021b84fa2df39759d7339ada89474'
        or run['head_branch']!='main' or digest(load_receipt(TRANSPORT_PARENT))!=TRANSPORT_RECEIPT):
        raise ValueError('Unapproved transport preflight predecessor')
    diagnostics=archived_preflight_diagnostics(TRANSPORT_PARENT)
    if diagnostics!={'status':'failed','reason':'historical_preflight_failed'}:
        raise ValueError('Transport failure was not before processing')
    if cost(run,jobs,confirmed_failure=True)!=1:
        raise ValueError('Unknown transport preflight cost')
    # Preserve the full8minute reservation despite the verified31second job.
    return RESERVE


def admission_failure_cost(run,jobs):
    if (str(run['id'])!=ADMISSION_PARENT or run.get('run_attempt')!=1
        or run['head_sha']!='95a796525e82e179a7c14ac48168c08148e49852'
        or run['head_branch']!='main' or run.get('status')!='completed' or run.get('conclusion')!='failure'):
        raise ValueError('Unapproved admission STOP predecessor')
    record=load_receipt(ADMISSION_PARENT)
    if (digest(record)!=ADMISSION_RECEIPT
        or record!={'state':'STOP','reason':'ValueError: Historical preflight time reserve'}):
        raise ValueError('Admission STOP receipt changed')
    archived_preflight_diagnostics(ADMISSION_PARENT)
    if cost(run,jobs,confirmed_failure=True)!=2:raise ValueError('Admission STOP cost changed')
    return RESERVE  # retain all8, even though actual runner ceiling is2


def continuation_addendum():
    base=transport_addendum()
    base.update(max_cycles=76,preparation_ci_minutes=280,incoming_reservation_floor=345,
        activation='one_explicitly_approved_successor_of_40143107288_after_continuation_preflight_reserve_stop')
    proof=base['resume_from']
    proof.update(run_id=CONTINUATION_PARENT,receipt_sha256=CONTINUATION_RECEIPT,
        execution_commit='2140361d07bd609e52943e772a9dea040e924b37')
    proof['prior_history'].extend(dict(id=i,head_sha=proof['execution_commit'],conclusion='failure' if i==CONTINUATION_PARENT else 'success')
        for i in ('40141829183','40142005156','40142178040','40142362446','40142548516','40142732058','40142928189',CONTINUATION_PARENT))
    proof['confirmed_failure_receipts'][CONTINUATION_PARENT]=CONTINUATION_RECEIPT
    proof['confirmed_continuation_failure_receipts'][CONTINUATION_PARENT]='335c48fa25df1d30318590ce5ef42b5cd46eaeced81c37440fc39bb3409722b3'
    base['continuation_failure']=dict(run_id=CONTINUATION_PARENT,receipt_sha256=CONTINUATION_RECEIPT,
        approved_jobs_sha256='38f87b017f39ba9fbbc2ed42c514a874ef9be8b9ce33c6704a94c5eeb26b8be4',
        standard_confirmations_preserved=156,separately_reconciled=1)
    return base


def admission_addendum():
    base=continuation_addendum()
    # Prior422 plus new5Foundation/8backup =435; no local Actions cost.
    # Reserve28preparation total (8already used), leaving20 for CI/preflight.
    # 323preparation +132carriedFoundation +68*8 =999, never a new budget.
    base.update(max_cycles=68,preparation_ci_minutes=323,incoming_reservation_floor=435,
        activation='one_explicitly_approved_successor_of_40234221731_after_admission_time_reserve_stop')
    proof=base['resume_from']
    proof.update(run_id=ADMISSION_PARENT,receipt_sha256=ADMISSION_RECEIPT,
                 execution_commit='95a796525e82e179a7c14ac48168c08148e49852')
    proof['prior_history'].extend(dict(id=i,head_sha=proof['execution_commit'],conclusion=state)
        for i,state in [('40233674919','success'),('40233859176','success'),
                        (ADMISSION_PRODUCTIVE,'success'),(ADMISSION_PARENT,'failure')])
    base['admission_failure']=dict(run_id=ADMISSION_PARENT,receipt_sha256=ADMISSION_RECEIPT,
        productive_run_id=ADMISSION_PRODUCTIVE,productive_receipt_sha256=ADMISSION_PRODUCTIVE_RECEIPT,
        approved_jobs_sha256='6dae5823a76a031936cd4580f32037a9ff851967552f09eb31fae346ab283f59',
        archived_preflight_path=ARCHIVED_PREFLIGHT,archived_preflight_sha256=ARCHIVED_PREFLIGHT_SHA,
        standard_confirmations_preserved=170,separately_reconciled=1,
        current_reservation_floor=435,new_preparation_reservation_max=28,
        new_costs=dict(foundation_run_id='40279229034',foundation_minutes=5,backup_run_id='40294774191',backup_minutes=8))
    return base


def setup_addendum():
    """Only the approved cancelled converter setup, never a missing RPC receipt."""
    base=admission_addendum()
    base.update(max_cycles=65,preparation_ci_minutes=333,incoming_reservation_floor=457,
        activation='one_approved_successor_of_40384455280_after_cancelled_converter_setup',
        converter_setup_commit='0fc027d20b8e4d7a6d5b287caa7579bdb23a2b38')
    proof=base['resume_from']
    proof.update(run_id=SETUP_PARENT,execution_commit=SETUP_HEAD)
    # This parent has NO processing receipt. Preserve the prior receipt hash
    # only in its original admission evidence, never attribute it to this run.
    proof.pop('receipt_sha256')
    proof['prior_history'].append(dict(id=SETUP_PARENT,head_sha=SETUP_HEAD,conclusion='cancelled'))
    base['setup_failure']=dict(run_id=SETUP_PARENT,attempt=1,head_sha=SETUP_HEAD,
        parent_run_id=ADMISSION_PARENT,processing_receipt_exists=False,reservation_minutes=RESERVE,
        productive_witness_run_id=ADMISSION_PRODUCTIVE,productive_witness_sha256=ADMISSION_PRODUCTIVE_RECEIPT)
    return base


def cache_addendum():
    base=setup_addendum()
    base.update(max_cycles=35,preparation_ci_minutes=361,incoming_reservation_floor=671,
        activation='one_approved_successor_of_40422421168_after_read_only_preflight_stop',
        completed_evidence_reuse='exact_parent_receipt_fresh_run_witness_v1')
    proof=base['resume_from'];proof.update(run_id=CACHE_PARENT,execution_commit=CACHE_HEAD,
        receipt_sha256=CACHE_STOP,approved_jobs_sha256=CACHE_JOBS)
    proof['prior_history'].extend(dict(id=i,head_sha=CACHE_HEAD,conclusion='success') for i in CACHE_HISTORY)
    proof['prior_history'].append(dict(id=CACHE_PARENT,head_sha=CACHE_HEAD,conclusion='failure'))
    base['evidence_checkpoint']=dict(run_id=CACHE_WITNESS,receipt_sha256=CACHE_RECEIPT,
        proof_sha256=CACHE_PROOF,policy_sha256=CACHE_POLICY,approved_jobs_sha256=CACHE_JOBS,
        retained_valid_count=930,approved_count=1594,conditional_remaining=664,
        no_reuse_of_backup_leases_or_database_state=True)
    base['admission_cache_failure']=dict(run_id=CACHE_PARENT,receipt_sha256=CACHE_STOP,
        reason='ValueError: Historical preflight time reserve',reservation_minutes=8,
        preserve_original_receipt=True,new_preparation_reservation_max=28)
    return base


def cache_resume_budget(manifest,policy,first_created):
    # Exact single STOP transition, not a general failed-parent exemption.
    proof=policy['resume_from']
    stop=load_receipt(CACHE_PARENT)
    if digest(stop)!=CACHE_STOP or stop!={'state':'STOP','reason':'ValueError: Historical preflight time reserve'}:
        raise ValueError('Exact read-only admission STOP changed')
    record=admission_receipt(CACHE_WITNESS)
    if digest(record)!=CACHE_RECEIPT or digest(record.get('approved_jobs'))!=proof['approved_jobs_sha256'] or record.get('rpc_confirmed') is not True or record.get('lease_released') is not True:
        raise ValueError('Exact productive cache checkpoint changed')
    validate_descendants(manifest,record['approved_jobs'])
    # Keep the existing, exact old STOP/audit reconciliations and costs. Only
    # completed job records already bound by admission_job_witness are reused.
    legacy=dict(policy,execution_commit=CACHE_HEAD,execution_addendum_path=SETUP_ADDENDUM,
        execution_addendum_sha256=digest(setup_addendum()),resume_from=setup_addendum()['resume_from'])
    legacy_manifest=execution_contract(load_manifest(legacy),legacy)
    epoch=record['continuation_preflight_proof']['verified_runs'][CACHE_HISTORY[0]]['created_at']
    result=reconciled_resume_budget(legacy_manifest,legacy,epoch)
    all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+proof['operation_started_at'],'workflow_runs')
    previous=[r for r in all_runs if epoch<=r['created_at']<first_created]
    history=sorted((r for r in previous if r.get('display_title','').startswith('PSP foundation history ['+policy['operation_id']+'] after ')),key=lambda r:(r['created_at'],r['id']))
    if [{'id':str(r['id']),'head_sha':r['head_sha'],'conclusion':r['conclusion']} for r in history]!=proof['prior_history'][-len(CACHE_HISTORY)-1:]:
        raise ValueError('Cache repair historical lineage changed')
    rows=completed_job_reads(previous);minutes=0;new_regular_minutes=0
    checkpoint_created=next(r['created_at'] for r in all_runs if str(r['id'])==CACHE_WITNESS)
    for run in previous:
        if run['head_sha'] not in {CACHE_HEAD,policy['execution_commit']} or run['head_branch']!='main':raise ValueError('Unaccountable cached epoch')
        identity=str(run['id']);jobs=rows[identity]
        if identity==CACHE_PARENT:
            if run['run_attempt']!=1 or run['display_title']!=history_title(policy,CACHE_WITNESS):raise ValueError('Wrong admission STOP predecessor')
            cost(run,jobs,confirmed_failure=True)
            steps=[s for j in jobs for s in j.get('steps',[])]
            if (not any(s['name']=='Bounded PSP foundation pipeline' and s['conclusion']=='failure' for s in steps)
                or not any(s['name']=='At most one funded historical successor' and s['conclusion']=='skipped' for s in steps)):
                raise ValueError('Possible processing/dispatch on admission STOP')
            minutes+=RESERVE  # never reclaim the failed cycle reservation
        else:
            charge=cost(run,jobs);minutes+=charge
            if run['created_at']>checkpoint_created:new_regular_minutes+=charge
    # Every old cost is recomputed from checked rows; no cached balance is trusted.
    b=result['budget'];b['preparation_ci_minutes_reserved_conservatively']=max(
        b['preparation_ci_minutes_reserved_conservatively']+minutes+28,
        max(671,667+new_regular_minutes)+28)
    b['max_cycles']=min(35,(1000-b['preparation_ci_minutes_reserved_conservatively'])//RESERVE)
    if b['max_cycles']<1:raise ValueError('No funded cache repair cycle')
    result['_repair_witness']=record
    result['_verified_resume_runs'].extend(previous)
    return result


def payment_addendum():
    addon=json.loads(Path(PAYMENT_ADDENDUM).read_text(encoding='utf8'))
    if digest(addon)!=PAYMENT_SHA:raise ValueError('Exact payment resume supplement changed')
    return addon


def billing_addendum(policy=None):
    renewed=(policy or {}).get('execution_addendum_path')==BILLING_CONTEXT_ADDENDUM
    path,expected=(BILLING_CONTEXT_ADDENDUM,BILLING_CONTEXT_SHA) if renewed else (BILLING_ADDENDUM,BILLING_SHA)
    addon=json.loads(Path(path).read_text(encoding='utf8'))
    if digest(addon)!=expected:raise ValueError('Exact billing supplement changed')
    return addon


def billing_funding(manifest,inherited,policy=None):
    a=billing_addendum(policy)
    if inherited<a['incoming_floor']:raise ValueError('Billing reservation floor lost')
    result=deepcopy(manifest);reserved=inherited+a['preparation_reserve']
    cycles=min(a['max_additional_cycles'],(a['planning_limit']-reserved)//RESERVE)
    if cycles<1:raise ValueError('No funded billing-cache successor')
    result['budget'].update(max_billed_actions_minutes=a['planning_limit'],max_cycles=cycles,
        preparation_ci_minutes_reserved_conservatively=reserved)
    return result


def billing_contract(manifest,policy):
    a=billing_addendum(policy)
    if (any(policy.get(k)!=a[k] for k in ('operation_id','manifest_path','manifest_sha256','resume_from','authorization_expires_utc'))
        or digest(manifest)!=a['manifest_sha256'] or policy.get('execution_addendum_sha256')!=digest(a)):
        raise ValueError('Unapproved billing execution identity')
    return billing_funding(manifest,a['incoming_floor'],policy)


def billing_checkpoint(record,parent,policy):
    if policy.get('execution_addendum_path') not in BILLING_ADDENDA:return False
    a=billing_addendum(policy)
    return (billing_witness(parent)==a['cumulative_run'] and digest(record)==a['cumulative_receipt_sha256']
        and record.get('continuation_preflight_sha256')==a['cumulative_proof_sha256']
        and record.get('continuation_preflight_proof',{}).get('policy_sha256')==digest(a['prior_policy'])
        and record.get('state')=='READY' and record.get('rpc_confirmed') is True and record.get('lease_released') is True)


def verify_checkpoint_artifacts():
    # Availability is mutable; only bodies/restore results are reused. Exact
    # artifact IDs/digests prevent a replacement from inheriting the old seal.
    for anchor in billing_addendum()['anchor_artifacts']:verify_checkpoint_artifact(anchor)


def artifact_inventory(identity):
    cache=(_admission_jobs.get() or {}).get('artifact_inventory')
    if cache is None:return pages('actions/runs/'+identity+'/artifacts','artifacts')
    if identity not in cache:cache[identity]=pages('actions/runs/'+identity+'/artifacts','artifacts')
    return deepcopy(cache[identity])


def verify_checkpoint_artifact(anchor):
    expected=anchor['artifact'];rows=artifact_inventory(anchor['run_id'])
    found=[row for row in rows if row.get('name')==expected['name']]
    if (len(found)!=1 or found[0].get('expired') is not False
        or {key:found[0].get(key) for key in expected}!=expected):
        raise ValueError('Required checkpoint artifact missing/changed/expired')


def billing_budget(manifest,policy,first_created,*,all_runs=None):
    """An exact approved cumulative checkpoint; recompute every NEW cost.

    The sealed floor includes the stopped cycle's full8-minute reservation.
    It is an approved supplement value, not a cached mutable account balance.
    """
    a=billing_addendum(policy);cache=_admission_jobs.get()
    if cache is None or _billing_jobs.get() is None:raise ValueError('Missing billing admission evidence')
    ci=cache.get('preparation_ci')
    if ci is None:raise ValueError('Missing sealed CI evidence')
    reads=['ci']+list(range(len(a['anchor_artifacts'])))
    bounded_evidence_reads(reads,lambda key:preparation_ci_inventory(ci) if key=='ci' else verify_checkpoint_artifact(a['anchor_artifacts'][key]))
    if all_runs is None:
        all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+a['resume_from']['operation_started_at'],'workflow_runs')
    known={str(r['id']):r for r in all_runs}
    for witness in (a['stop_run'],a['cumulative_run']):
        if billing_witness(known.get(str(witness['id']),{}))!=witness:raise ValueError('Billing checkpoint run changed/missing')
    record=None
    if cache.get('execution_checkpoint') is None:
        stop=(load_receipt(str(a['stop_run']['id']),'foundation-history-continuation','foundation-history-continuation.json')
              if a.get('productive_continuation_stop') else load_receipt(str(a['stop_run']['id'])))
        if stop!=a['stop_receipt'] or digest(stop)!=a['stop_receipt_sha256']:raise ValueError('Preflight STOP evidence changed')
        record=admission_receipt(str(a['cumulative_run']['id']))
        if not billing_checkpoint(record,known[str(a['cumulative_run']['id'])],policy):raise ValueError('Cumulative checkpoint changed')
        validate_descendants(manifest,record['approved_jobs'])
        for spec in manifest['conditional_source_validation_jobs']:
            if record['approved_jobs'].get(spec['job_id'])!=spec:raise ValueError('Billing checkpoint root drift')
        runs=list({str(a[k]['id']):known[str(a[k]['id'])] for k in ('cumulative_run','stop_run')}.values())
        rows=completed_job_reads(runs)
        for run in runs:billing_cost(run,rows[str(run['id'])])
        stopped=known[str(a['stop_run']['id'])]
        steps={s['name']:s.get('conclusion') for j in rows[str(stopped['id'])] for s in j.get('steps',[])}
        if a.get('productive_continuation_stop'):
            # Exact failed continuation, with a separately confirmed productive
            # receipt. Retain its FULL reserve; never retry its writes.
            cost(stopped,rows[str(stopped['id'])],confirmed_failure=True)
            if (a['stop_run']!=a['cumulative_run']
                or stop!={'state':'STOP','reason':'ValueError: Missing current billing reconciliation'}
                or any(steps.get(name)!='success' for name in ('Bounded PSP foundation pipeline','Preserve bounded historical receipt','Preserve continuation decision'))
                or steps.get('At most one funded historical successor')!='failure'):
                raise ValueError('Unapproved productive continuation STOP')
            sealed=record['confirmed_prior_minutes']+RESERVE
        else:
            cumulative_cost=cost(runs[0],rows[str(runs[0]['id'])])
            cost(stopped,rows[str(stopped['id'])],confirmed_failure=True)
            if steps.get('At most one funded historical successor')!='skipped' or steps.get('Preserve bounded historical receipt')!='success':
                raise ValueError('Stopped cycle may have dispatched')
            sealed=record['confirmed_prior_minutes']+cumulative_cost+RESERVE
        if sealed!=a['incoming_floor']:raise ValueError('Billing sealed reservation mismatch')
        for field in ('approved_jobs','retained_valid','deferred','input_holds','source_retry_attempted'):
            key={'retained_valid':'retained','source_retry_attempted':'source_attempted'}.get(field,field)
            if digest(record[field])!=a['execution_checkpoint'][key+'_sha256']:
                raise ValueError('Cumulative checkpoint field drift')
        cache['execution_checkpoint']=deepcopy(a['execution_checkpoint'])
    elif cache['execution_checkpoint']!=a['execution_checkpoint']:
        raise ValueError('Compiled execution checkpoint changed')
    fresh=pages('actions/runs?created=%3E'+a['billing_seed']['inventory_from'],'workflow_runs')
    current=cache.get('current_run') or gh('actions/runs/'+os.environ['GITHUB_RUN_ID'])
    prefix='PSP foundation history ['+policy['operation_id']+'] after '
    extra=[r for r in fresh if r['created_at']<current['created_at'] and not r.get('display_title','').startswith(prefix)]
    jobs=billing_job_reads(extra,complete_inventory=True)
    new=[r for r in extra if str(r['id']) not in a['billing_seed']['verified_runs']]
    inherited=a['incoming_floor']+sum(billing_cost(r,jobs[str(r['id'])]) for r in new)
    result=billing_funding(load_manifest(policy),inherited,policy)
    if record is not None:
        result['_repair_witness']=record
        result['_reconciled_effects']=record.get('independently_reconciled_effects',[])
    previous=[r for r in all_runs if r['created_at']<first_created]
    if any(r.get('status')!='completed' for r in previous):raise ValueError('Unfinished pre-resume Foundation evidence')
    result['_verified_resume_runs']=previous
    return result


def payment_funding(manifest,inherited):
    addon=payment_addendum()
    if inherited<addon['verified_reservation']:raise ValueError('Payment resume reservation floor lost')
    result=deepcopy(manifest);b=result['budget'];reserved=inherited+addon['preparation_reserve']
    cycles=min(addon['max_additional_cycles'],(addon['planning_limit']-reserved)//RESERVE)
    if cycles<1:raise ValueError('No funded payment resume successor')
    b.update(max_billed_actions_minutes=addon['planning_limit'],
        preparation_ci_minutes_reserved_conservatively=reserved,max_cycles=cycles)
    return result


def payment_contract(manifest,policy):
    addon=payment_addendum()
    if (policy.get('operation_id')!=addon['operation_id']
        or policy.get('manifest_path')!=addon['manifest_path']
        or digest(manifest)!=addon['manifest_sha256']
        or policy.get('manifest_sha256')!=addon['manifest_sha256']
        or policy.get('execution_addendum_sha256')!=PAYMENT_SHA
        or policy.get('resume_from')!=addon['resume_from']
        or policy.get('authorization_expires_utc')!=addon['authorization_expires_utc']):
        raise ValueError('Unapproved payment resume identity')
    return payment_funding(manifest,addon['verified_reservation'])


def payment_budget(manifest,policy,first_created,*,all_runs=None):
    addon=payment_addendum();parent=gh('actions/runs/'+addon['resume_from']['run_id'])
    if run_witness(parent)!=addon['stop_run']:raise ValueError('Payment STOP run changed')
    receipt=load_receipt(str(parent['id']))
    if receipt!=addon['stop_receipt'] or digest(receipt)!=addon['stop_receipt_sha256']:
        raise ValueError('Payment STOP receipt changed')
    rows=completed_job_reads([parent]);cost(parent,rows[str(parent['id'])],confirmed_failure=True)
    steps={s['name']:s.get('conclusion') for j in rows[str(parent['id'])] for s in j.get('steps',[])}
    if (steps.get('At most one funded historical successor')!='skipped'
        or steps.get('Preserve bounded historical receipt')!='success'):
        raise ValueError('Payment STOP might have dispatched a successor')
    if all_runs is None:
        all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+addon['resume_from']['operation_started_at'],'workflow_runs')
    base=ci_resume_budget(manifest,addon['prior_policy'],parent['created_at'],all_runs=all_runs)
    floor=max(addon['incoming_floor'],base['budget']['preparation_ci_minutes_reserved_conservatively']+RESERVE)
    current=gh('actions/runs/'+os.environ['GITHUB_RUN_ID'])
    fresh=pages('actions/runs?created=%3E'+parent['updated_at'],'workflow_runs')
    prefix='PSP foundation history ['+policy['operation_id']+'] after '
    extra=[r for r in fresh if r['created_at']<current['created_at'] and not r.get('display_title','').startswith(prefix)]
    # Billing includes CI/backup runs, while the continuation proof is bound
    # only to Foundation's run inventory. Do not mix these job caches.
    jobs=billing_job_reads(extra,complete_inventory=True)
    for run in extra:
        if run['run_attempt']!=1:raise ValueError('Repeated post-STOP billing run')
        for job in jobs[str(run['id'])]:
            if job.get('conclusion')=='skipped':continue
            if (job.get('status')!='completed' or 'ubuntu-latest' not in job.get('labels',[])
                or not job.get('started_at') or not job.get('completed_at')):
                raise ValueError('Unconfirmed post-STOP billing')
            seconds=(instant(job['completed_at'])-instant(job['started_at'])).total_seconds()
            if seconds<0:raise ValueError('Invalid post-STOP billing duration')
            floor+=max(1,math.ceil(seconds/60))
    result=payment_funding(manifest,max(floor,addon['verified_reservation']))
    for key in ('_repair_witness','_reconciled_effects'):
        if key in base:result[key]=base[key]
    previous=[r for r in all_runs if r['created_at']<first_created]
    if any(r.get('status')!='completed' for r in previous):
        raise ValueError('Unfinished pre-resume Foundation evidence')
    result['_verified_resume_runs']=previous
    return result


def ci_resume_addendum():
    addon=json.loads(Path(CI_RESUME_ADDENDUM).read_text(encoding='utf8'))
    if digest(addon)!=CI_RESUME_SHA:raise ValueError('Exact CI resume supplement changed')
    return addon


def ci_resume_ci_cache():
    cache=evidence_ci_cache();addon=ci_resume_addendum()
    for key in ('verified_runs','jobs'):
        extra=addon['preparation_ci'][key]
        if set(extra)&set(cache[key]):raise ValueError('Overlapping CI resume evidence')
        cache[key].update(deepcopy(extra))
    cache['workflow_id']=addon['ci_workflow_id']
    return cache


def ci_resume_funding(manifest,inherited,preparation):
    if inherited<1056 or preparation<44:raise ValueError('CI resume reservation floor lost')
    result=deepcopy(manifest);b=result['budget']
    b.update(max_billed_actions_minutes=1584,
        preparation_ci_minutes_reserved_conservatively=inherited+preparation,
        max_cycles=min(66,(1584-inherited-preparation)//RESERVE))
    if b['max_cycles']<1:raise ValueError('No funded CI resume successor')
    return result


def ci_resume_contract(manifest,policy):
    addon=ci_resume_addendum()
    if (policy.get('operation_id')!=addon['operation_id']
        or policy.get('manifest_path')!=addon['manifest_path']
        or digest(manifest)!=addon['manifest_sha256']
        or policy.get('manifest_sha256')!=addon['manifest_sha256']
        or policy.get('execution_addendum_sha256')!=CI_RESUME_SHA
        or policy.get('resume_from')!=addon['resume_from']):
        raise ValueError('Unapproved CI resume identity')
    return ci_resume_funding(manifest,1056,44)


def ci_resume_budget(manifest,policy,first_created,*,all_runs=None):
    addon=ci_resume_addendum();prior=addon['prior_policy']
    if all_runs is None:
        all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+addon['resume_from']['operation_started_at'],'workflow_runs')
    previous=[r for r in all_runs if r['created_at']<first_created]
    history=sorted((r for r in previous if r.get('display_title','').startswith(
        'PSP foundation history ['+policy['operation_id']+'] after ')),key=lambda r:(r['created_at'],r['id']))
    if [dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in history]!=[
        {k:r[k] for k in ('id','head_sha','conclusion')} for r in addon['resume_from']['prior_history']]:
        raise ValueError('CI resume historical lineage changed')
    parent=next(r for r in history if str(r['id'])==CI_RESUME_PARENT)
    failed=sealed_preprocessing_cost(parent,addon['failure'],
        'ValueError: Completed CI evidence missing or changed')
    base=evidence_resume_budget(manifest,prior,parent['created_at'],all_runs=all_runs)
    recent=[r for r in previous if r['created_at']>=parent['created_at'] and str(r['id'])!=CI_RESUME_PARENT]
    rows=completed_job_reads(recent)
    inherited=base['budget']['preparation_ci_minutes_reserved_conservatively']+failed
    for run in recent:
        if (run.get('head_branch')!='main' or run.get('path')!='.github/workflows/foundation.yml'
            or run.get('head_sha') not in {prior['execution_commit'],addon['integration_head'],policy['execution_commit']}):
            raise ValueError('Unaccountable CI resume epoch')
        inherited+=cost(run,rows[str(run['id'])])
    integration={**policy,'execution_commit':addon['integration_head']}
    preparation=max(44,extension_preparation(integration,parent)+extension_preparation(policy,parent))
    result=ci_resume_funding(manifest,inherited,preparation)
    result['_repair_witness']=base['_repair_witness'];result['_verified_resume_runs']=previous
    result['_reconciled_effects']=base.get('_reconciled_effects',[])
    return result


def evidence_addendum():
    addon=json.loads(Path(EVIDENCE_ADDENDUM).read_text(encoding='utf8'))
    if digest(addon)!=EVIDENCE_SHA:raise ValueError('Exact same-cycle supplement changed')
    return addon


def evidence_ci_cache():
    # The hash-bound supplement was captured on Windows with locale decoding.
    # Undo that exact, reversible UTF-8 -> cp1252 error ONLY for the two sealed
    # legacy titles. The supplement itself and every other witness field stay
    # immutable; fresh metadata must still equal the recovered witness exactly.
    cache=deepcopy(evidence_addendum()['preparation_ci'])
    for identity in ('40748589274','40749381325'):
        witness=cache['verified_runs'][identity]
        witness['display_title']=witness['display_title'].encode('cp1252',errors='strict').decode('utf8',errors='strict')
    return cache


def evidence_funding(manifest,inherited,preparation):
    if inherited<1014 or preparation<34:raise ValueError('Same-cycle reservation floor lost')
    result=deepcopy(manifest);b=result['budget']
    b.update(max_billed_actions_minutes=1590,
        preparation_ci_minutes_reserved_conservatively=inherited+preparation,
        max_cycles=min(72,(1590-inherited-preparation)//RESERVE))
    if b['max_cycles']<1:raise ValueError('No funded same-cycle successor')
    return result


def evidence_contract(manifest,policy):
    addon=evidence_addendum()
    if (policy.get('operation_id')!=addon['operation_id']
        or policy.get('manifest_path')!=addon['manifest_path']
        or policy.get('execution_addendum_path')!=EVIDENCE_ADDENDUM
        or digest(manifest)!=addon['manifest_sha256']
        or policy.get('manifest_sha256')!=addon['manifest_sha256']
        or policy.get('execution_addendum_sha256')!=EVIDENCE_SHA
        or policy.get('resume_from')!=addon['resume_from']):
        raise ValueError('Unapproved same-cycle identity')
    return evidence_funding(manifest,1014,34)


def evidence_failure_cost(run):
    # Only this hash-bound pre-processing STOP is resumable. The original ZIPs
    # are sealed in the supplement; fresh run metadata must still match exactly.
    return sealed_preprocessing_cost(run,evidence_addendum()['failure'],
        'ValueError: Historical preflight time reserve before actions/runs/40665185483/artifacts')


def sealed_preprocessing_cost(run,failure,reason):
    if run_witness(run)!=failure['run']:raise ValueError('Preprocessing STOP run changed')
    records={}
    if set(failure['archives'])!={'foundation-history.json','foundation-run.json'}:
        raise ValueError('Incomplete preprocessing STOP archives')
    for name,archive in failure['archives'].items():
        raw=base64.b64decode(archive['archive_base64'],validate=True)
        if hashlib.sha256(raw).hexdigest()!=archive['archive_sha256']:
            raise ValueError('Preprocessing archive changed')
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            if bundle.namelist()!=[name]:raise ValueError('Unexpected preprocessing archive member')
            records[name]=json.loads(bundle.read(name))
    receipt=records['foundation-history.json'];diagnostics=records['foundation-run.json']
    if (digest(receipt)!=failure['receipt_sha256']
        or digest(diagnostics)!=failure['diagnostics_sha256']
        or receipt!={'state':'STOP','reason':reason}
        or diagnostics!={'status':'failed','reason':'historical_preflight_failed'}):
        raise ValueError('Not the approved preprocessing STOP')
    jobs=failure['jobs'];cost(run,jobs,confirmed_failure=True)
    steps={s['name']:s.get('conclusion') for j in jobs for s in j.get('steps',[])}
    expected={'Local document converters':'success','Bounded PSP foundation pipeline':'failure',
        'Temporary bootstrap diagnostics':'success','Preserve bounded historical receipt':'success',
        'At most one funded historical successor':'skipped','Preserve continuation decision':'skipped'}
    if any(steps.get(k)!=v for k,v in expected.items()):raise ValueError('Possible processing/dispatch on STOP')
    cache=_admission_jobs.get()
    if cache is not None:
        cache['jobs'][str(run['id'])]=deepcopy(jobs)
        cache['verified_runs'][str(run['id'])]=run_witness(run)
    return RESERVE  # never reclaim the failed cycle's full reservation


def evidence_resume_budget(manifest,policy,first_created,*,all_runs=None):
    addon=evidence_addendum();prior=addon['prior_policy']
    if all_runs is None:
        all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+addon['resume_from']['operation_started_at'],'workflow_runs')
    previous=[r for r in all_runs if r['created_at']<first_created]
    history=sorted((r for r in previous if r.get('display_title','').startswith(
        'PSP foundation history ['+policy['operation_id']+'] after ')),key=lambda r:(r['created_at'],r['id']))
    if [dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in history]!=[
        {k:r[k] for k in ('id','head_sha','conclusion')} for r in addon['resume_from']['prior_history']]:
        raise ValueError('Same-cycle historical lineage changed')
    parent=next(r for r in history if str(r['id'])==EVIDENCE_PARENT)
    failed=evidence_failure_cost(parent)
    base=waiting_resume_budget(manifest,prior,parent['created_at'],all_runs=all_runs)
    recent=[r for r in previous if r['created_at']>=parent['created_at'] and str(r['id'])!=EVIDENCE_PARENT]
    rows=completed_job_reads(recent)
    inherited=base['budget']['preparation_ci_minutes_reserved_conservatively']+failed
    for run in recent:
        if run.get('head_branch')!='main' or run.get('head_sha') not in {prior['execution_commit'],policy['execution_commit']}:
            raise ValueError('Unaccountable same-cycle epoch')
        inherited+=cost(run,rows[str(run['id'])])
    result=evidence_funding(manifest,inherited,max(34,extension_preparation(policy,parent)))
    result['_repair_witness']=base['_repair_witness']
    result['_verified_resume_runs']=previous
    result['_reconciled_effects']=base.get('_reconciled_effects',[])
    return result


def waiting_addendum():
    addon=json.loads(Path(WAITING_ADDENDUM).read_text(encoding='utf8'))
    if digest(addon)!=WAITING_SHA:raise ValueError('Exact WAITING supplement changed')
    return addon


def waiting_contract(manifest,policy):
    addon=waiting_addendum()
    if (policy.get('operation_id')!=addon['operation_id']
        or policy.get('manifest_path')!=addon['manifest_path']
        or digest(manifest)!=addon['manifest_sha256']
        or policy.get('manifest_sha256')!=addon['manifest_sha256']
        or policy.get('execution_addendum_sha256')!=WAITING_SHA
        or policy.get('resume_from')!=addon['resume_from']):
        raise ValueError('Unapproved WAITING identity')
    return waiting_funding(manifest,966,34)


def waiting_funding(manifest,inherited,preparation):
    if inherited<966 or preparation<34:raise ValueError('WAITING reservation floor lost')
    result=deepcopy(manifest);b=result['budget']
    b.update(max_billed_actions_minutes=1600,
        preparation_ci_minutes_reserved_conservatively=inherited+preparation,
        max_cycles=min(73,(1600-inherited-preparation)//RESERVE))
    if b['max_cycles']<1:raise ValueError('No funded WAITING successor')
    return result


def waiting_checkpoint(record,parent,policy):
    proof=record.get('continuation_preflight_proof',{})
    return (policy.get('execution_addendum_path')==WAITING_ADDENDUM
        and str(parent.get('id'))==WAITING_PARENT
        and parent.get('head_sha')=='dcaf97db9629a81837702e1dbcf3097bf3ccae69'
        and parent.get('head_branch')=='main' and parent.get('run_attempt')==1
        and parent.get('status')=='completed' and parent.get('conclusion')=='success'
        and parent.get('path')=='.github/workflows/foundation.yml'
        and parent.get('display_title')==history_title(policy,'40728175549')
        and record.get('state')=='WAITING' and not record.get('completed_this_cycle')
        and record.get('rpc_confirmed') is True and record.get('lease_released') is True
        and digest(record)==WAITING_RECEIPT and digest(proof)==WAITING_PROOF
        and proof.get('policy_sha256')==WAITING_POLICY)


def waiting_resume_budget(manifest,policy,first_created,*,all_runs=None):
    addon=waiting_addendum();prior=addon['prior_policy']
    record=admission_receipt(WAITING_PARENT)
    stop=load_receipt(WAITING_PARENT,'foundation-history-continuation','foundation-history-continuation.json')
    if digest(stop)!=addon['parent_continuation_sha256'] or stop!={'state':'FINISHED','parent':WAITING_PARENT,'reason':'terminal_or_no_progress'}:
        raise ValueError('Unapproved WAITING continuation')
    if all_runs is None:
        all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+policy['resume_from']['operation_started_at'],'workflow_runs')
    previous=[r for r in all_runs if r['created_at']<first_created]
    history=sorted((r for r in previous if r.get('display_title','').startswith(
        'PSP foundation history ['+policy['operation_id']+'] after ')),key=lambda r:(r['created_at'],r['id']))
    expected=addon['resume_from']['prior_history']
    if [dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in history]!=[{k:r[k] for k in ('id','head_sha','conclusion')} for r in expected]:
        raise ValueError('WAITING historical lineage changed')
    parent=next(r for r in history if str(r['id'])==WAITING_PARENT)
    if not waiting_checkpoint(record,parent,policy):raise ValueError('Exact WAITING predecessor missing')
    validate_descendants(manifest,record['approved_jobs'])
    admission_job_witness(record,parent,policy,all_runs)
    epoch=history[-11:]
    if [str(r['id']) for r in epoch]!=record['lineage']+[WAITING_PARENT]:raise ValueError('WAITING lost preceding cycles')
    # Revalidate the earlier signed epoch through the existing contract. Only
    # exact completed evidence can be reused; fresh guards remain unchanged.
    base=final_resume_budget(manifest,prior,epoch[0]['created_at'],all_runs=all_runs)
    recent=sorted((r for r in previous if r['created_at']>=epoch[0]['created_at']),key=lambda r:(r['created_at'],r['id']))
    jobs=completed_job_reads(recent);inherited=base['budget']['preparation_ci_minutes_reserved_conservatively']
    for run in recent:
        if run.get('head_branch')!='main' or run.get('head_sha') not in {prior['execution_commit'],policy['execution_commit']}:
            raise ValueError('Unaccountable WAITING epoch')
        identity=str(run['id'])
        if identity==WAITING_PARENT:
            if inherited!=record['confirmed_prior_minutes']:raise ValueError('WAITING cost witness mismatch')
            steps={s['name']:s for j in jobs[identity] for s in j.get('steps',[])}
            if any(steps.get(name,{}).get('conclusion')!='success' for name in ['Bounded PSP foundation pipeline','At most one funded historical successor']):
                raise ValueError('Unconfirmed WAITING processing or continuation')
            cost(run,jobs[identity]);inherited+=RESERVE
        else:inherited+=cost(run,jobs[identity])
    result=waiting_funding(manifest,inherited,max(34,extension_preparation(policy,parent)))
    result['_repair_witness']=record;result['_verified_resume_runs']=previous
    result['_reconciled_effects']=record.get('independently_reconciled_effects',[])
    return result


def final_addendum():
    addon=json.loads(Path(FINAL_ADDENDUM).read_text(encoding='utf8'))
    if digest(addon)!=FINAL_SHA:raise ValueError('Exact final budget supplement changed')
    return addon


def final_contract(manifest,policy):
    addon=final_addendum()
    if (policy.get('operation_id')!='active-historical-completion-20261023'
        or policy.get('manifest_path')!=RESUME_MANIFEST
        or policy.get('execution_addendum_path')!=FINAL_ADDENDUM
        or digest(manifest)!=addon['manifest_sha256']
        or policy.get('manifest_sha256')!=addon['manifest_sha256']
        or policy.get('execution_addendum_sha256')!=FINAL_SHA
        or policy.get('resume_from')!=addon['resume_from']):
        raise ValueError('Unapproved final budget identity')
    return final_funding(manifest,890,34)


def final_funding(manifest,inherited,preparation):
    if inherited<890 or preparation<34:raise ValueError('Final budget reservation floor lost')
    result=deepcopy(manifest);b=result['budget']
    b.update(max_billed_actions_minutes=1600,
        preparation_ci_minutes_reserved_conservatively=inherited+preparation,
        max_cycles=min(84,(1600-inherited-preparation)//RESERVE))
    if b['max_cycles']<1:raise ValueError('No funded final historical cycle')
    return result


def final_checkpoint(record,parent,policy):
    proof=record.get('continuation_preflight_proof',{})
    return (policy.get('execution_addendum_path')==FINAL_ADDENDUM
        and str(parent.get('id'))==FINAL_PARENT and parent.get('head_sha')==FINAL_HEAD
        and parent.get('head_branch')=='main' and parent.get('run_attempt')==1
        and parent.get('status')=='completed' and parent.get('path')=='.github/workflows/foundation.yml'
        and parent.get('display_title')==history_title(policy,'40606014931')
        and parent.get('conclusion')=='failure' and digest(record)==FINAL_RECEIPT
        and digest(proof)==FINAL_PROOF and proof.get('policy_sha256')==FINAL_POLICY)


def final_resume_budget(manifest,policy,first_created,*,all_runs=None):
    addon=final_addendum();record=load_receipt(FINAL_PARENT)
    stop=load_receipt(FINAL_PARENT,'foundation-history-continuation','foundation-history-continuation.json')
    if (digest(record)!=FINAL_RECEIPT or digest(stop)!=EXT_STOP
        or stop!={'state':'STOP','reason':'ValueError: No funded successor reservation'}
        or record.get('state')!='READY' or record.get('rpc_confirmed') is not True
        or record.get('lease_released') is not True):
        raise ValueError('Exact final predecessor missing')
    validate_descendants(manifest,record['approved_jobs']);verify_reconciled_effect()
    if all_runs is None:
        all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+addon['resume_from']['operation_started_at'],'workflow_runs')
    previous=[r for r in all_runs if r['created_at']<first_created]
    history=sorted((r for r in previous if r.get('display_title','').startswith(
        'PSP foundation history ['+policy['operation_id']+'] after ')),key=lambda r:(r['created_at'],r['id']))
    expected=addon['resume_from']['prior_history']
    if ([dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in history]
        !=[{k:r[k] for k in ('id','head_sha','conclusion')} for r in expected]):
        raise ValueError('Final historical lineage changed')
    parent=next(r for r in history if str(r['id'])==FINAL_PARENT)
    admission_job_witness(record,parent,policy,all_runs)
    epoch=history[-19:]
    if [str(r['id']) for r in epoch]!=record['lineage']+[FINAL_PARENT]:
        raise ValueError('Final budget lost prior cycles')
    recent=sorted((r for r in previous if r['created_at']>=epoch[0]['created_at']),key=lambda r:(r['created_at'],r['id']))
    jobs=completed_job_reads(recent);inherited=828
    for run in recent:
        if run.get('head_branch')!='main' or run.get('head_sha') not in {FINAL_HEAD,policy['execution_commit']}:
            raise ValueError('Unaccountable final budget epoch')
        identity=str(run['id'])
        if identity==FINAL_PARENT:
            cost(run,jobs[identity],confirmed_failure=True)
            steps={s['name']:s for j in jobs[identity] for s in j.get('steps',[])}
            if (steps.get('Bounded PSP foundation pipeline',{}).get('conclusion')!='success'
                or steps.get('At most one funded historical successor',{}).get('conclusion')!='failure'
                or inherited!=record['confirmed_prior_minutes']):
                raise ValueError('Unapproved final predecessor failure or cost')
            inherited+=RESERVE
        else:inherited+=cost(run,jobs[identity])
    # All earlier preparation/failed reservations stay carried. Never reclaim
    # the last failed cycle's eight minutes or allocate beyond the fixed 84.
    result=final_funding(manifest,inherited,max(34,extension_preparation(policy,parent)))
    result['_repair_witness']=record;result['_verified_resume_runs']=previous
    result['_reconciled_effects']=record.get('independently_reconciled_effects',[])
    return result


def extension_addendum():
    addon=json.loads(Path(EXT_ADDENDUM).read_text(encoding='utf8'))
    if digest(addon)!=EXT_SHA:raise ValueError('Exact budget extension changed')
    return addon


def extension_contract(manifest,policy):
    addon=extension_addendum()
    if (policy.get('operation_id')!='active-historical-completion-20261023'
        or policy.get('manifest_path')!=RESUME_MANIFEST
        or policy.get('execution_addendum_path')!=EXT_ADDENDUM
        or digest(manifest)!=addon['manifest_sha256']
        or policy.get('manifest_sha256')!=addon['manifest_sha256']
        or policy.get('execution_addendum_sha256')!=EXT_SHA
        or policy.get('resume_from')!=addon['resume_from']):
        raise ValueError('Unapproved budget extension identity')
    result=deepcopy(manifest)
    result['budget'].update(max_billed_actions_minutes=980,max_cycles=19,
        preparation_ci_minutes_reserved_conservatively=828)
    return result


def extension_checkpoint(record,parent,policy):
    proof=record.get('continuation_preflight_proof',{})
    return (policy.get('execution_addendum_path')==EXT_ADDENDUM
        and str(parent.get('id'))==EXT_PARENT and parent.get('head_sha')==EXT_HEAD
        and parent.get('head_branch')=='main' and parent.get('run_attempt')==1
        and parent.get('status')=='completed' and parent.get('path')=='.github/workflows/foundation.yml'
        and parent.get('display_title')==history_title(policy,'40574730508')
        and parent.get('conclusion')=='failure' and digest(record)==EXT_RECEIPT
        and digest(proof)==EXT_PROOF and proof.get('policy_sha256')==EXT_POLICY)


def preparation_ci_inventory(cache):
    if 'snapshot' not in cache:
        snapshot=pages('actions/workflows/test.yml/runs?created=%3E%3D'+cache['operation_started_at'],'workflow_runs')
        if cache.get('workflow_id') is not None and any(r.get('workflow_id')!=cache['workflow_id'] for r in snapshot):
            raise ValueError('Completed CI workflow identity changed')
        fresh={str(r['id']):run_witness(r) for r in snapshot}
        if any(fresh.get(identity)!=witness for identity,witness in cache['verified_runs'].items()):
            raise ValueError('Completed CI evidence missing or changed')
        cache['snapshot']=snapshot
    return cache['snapshot']


def extension_preparation(policy,parent):
    # Account all CI attempts for the newly pinned SHA; no unknown runner/cost.
    cache=(_admission_jobs.get() or {}).get('preparation_ci')
    if cache is None:
        runs=pages('actions/workflows/test.yml/runs?head_sha='+policy['execution_commit'],'workflow_runs')
    else:
        runs=[r for r in preparation_ci_inventory(cache) if r.get('head_sha')==policy['execution_commit']]
    if not runs:raise ValueError('Budget extension CI evidence missing')
    minutes=0
    for run in runs:
        if run.get('head_sha')!=policy['execution_commit'] or run.get('status')!='completed':
            raise ValueError('Unconfirmed extension CI accounting')
        identity=str(run['id'])
        if cache is not None and identity in cache['jobs']:
            if cache['verified_runs'].get(identity)!=run_witness(run):raise ValueError('Completed CI evidence changed')
            rows=cache['jobs'][identity]
        else:
            rows=pages('actions/runs/'+identity+'/jobs?filter=all','jobs')
            if cache is not None:
                cache['jobs'][identity]=deepcopy(rows);cache['verified_runs'][identity]=run_witness(run)
        if not rows or not any(j.get('conclusion')!='skipped' for j in rows):raise ValueError('Missing extension CI cost')
        for job in rows:
            if job.get('status')!='completed':raise ValueError('Unknown extension CI cost')
            if job.get('conclusion')=='skipped':continue
            if (job.get('name')!='test' or 'ubuntu-latest' not in job.get('labels',[])
                or job.get('conclusion') not in {'success','failure','cancelled'}):
                raise ValueError('Unapproved extension preparation job')
            seconds=(instant(job['completed_at'])-instant(job['started_at'])).total_seconds()
            if seconds<0:raise ValueError('Invalid extension CI duration')
            minutes+=math.ceil(seconds/60)
    backup=gh('actions/runs/'+str(policy['activation_backup_run_id']))
    extra_backup=0
    if instant(backup['created_at'])>instant(parent['created_at']):
        if backup.get('status')!='completed' or backup.get('conclusion')!='success':
            raise ValueError('Unconfirmed extension backup accounting')
        jobs=pages('actions/runs/'+str(backup['id'])+'/jobs?filter=all','jobs')
        billed=[j for j in jobs if j.get('conclusion')!='skipped']
        if not billed or any(j.get('status')!='completed' or j.get('name')!='backup'
            or j.get('conclusion')!='success' or 'ubuntu-latest' not in j.get('labels',[]) for j in billed):
            raise ValueError('Unknown extension backup cost')
        seconds=[(instant(j['completed_at'])-instant(j['started_at'])).total_seconds() for j in billed]
        if any(s<0 for s in seconds):raise ValueError('Invalid extension backup duration')
        actual=sum(math.ceil(s/60) for s in seconds)
        if not 0<actual<=16:raise ValueError('Extension backup exceeds reservation')
        extra_backup=16
    return max(18,minutes)+extra_backup


def extension_resume_budget(manifest,policy,first_created):
    addon=extension_addendum();record=load_receipt(EXT_PARENT)
    stop=load_receipt(EXT_PARENT,'foundation-history-continuation','foundation-history-continuation.json')
    if (digest(record)!=EXT_RECEIPT or digest(stop)!=EXT_STOP
        or stop!={'state':'STOP','reason':'ValueError: No funded successor reservation'}
        or record.get('state')!='READY' or record.get('rpc_confirmed') is not True
        or record.get('lease_released') is not True):
        raise ValueError('Exact confirmed cycle-limit predecessor missing')
    validate_descendants(manifest,record['approved_jobs'])
    verify_reconciled_effect()
    all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+addon['resume_from']['operation_started_at'],'workflow_runs')
    previous=[r for r in all_runs if r['created_at']<first_created]
    history=sorted((r for r in previous if r.get('display_title','').startswith(
        'PSP foundation history ['+policy['operation_id']+'] after ')),key=lambda r:(r['created_at'],r['id']))
    expected=addon['resume_from']['prior_history']
    if ([dict(id=str(r['id']),head_sha=r['head_sha'],conclusion=r['conclusion']) for r in history]
        !=[{k:r[k] for k in ('id','head_sha','conclusion')} for r in expected]):
        raise ValueError('Budget extension historical lineage changed')
    parent=next(r for r in history if str(r['id'])==EXT_PARENT)
    # Hash-bound proof plus fresh run metadata replaces no mutable DB checks.
    admission_job_witness(record,parent,policy,all_runs)
    epoch=history[-35:]
    if [str(r['id']) for r in epoch]!=record['lineage']+[EXT_PARENT]:
        raise ValueError('Budget extension lost prior cycles')
    since=epoch[0]['created_at']
    recent=sorted((r for r in previous if r['created_at']>=since),key=lambda r:(r['created_at'],r['id']))
    jobs=completed_job_reads(recent)
    inherited=700
    for run in recent:
        if run.get('head_branch')!='main' or run.get('head_sha') not in {EXT_HEAD,policy['execution_commit']}:
            raise ValueError('Unaccountable budget extension epoch')
        identity=str(run['id'])
        if identity==EXT_PARENT:
            cost(run,jobs[identity],confirmed_failure=True)
            steps={s['name']:s for j in jobs[identity] for s in j.get('steps',[])}
            if (steps.get('Bounded PSP foundation pipeline',{}).get('conclusion')!='success'
                or steps.get('At most one funded historical successor',{}).get('conclusion')!='failure'
                or inherited!=record['confirmed_prior_minutes']):
                raise ValueError('Unapproved budget extension failure or cost')
            inherited+=RESERVE  # retain all eight minutes of the failed run
        else:inherited+=cost(run,jobs[identity])
    if inherited<810:raise ValueError('Budget extension cannot reclaim prior reservation')
    result=extension_funding(manifest,inherited,extension_preparation(policy,parent))
    result['_repair_witness']=record
    result['_verified_resume_runs']=previous
    result['_reconciled_effects']=record.get('independently_reconciled_effects',[])
    return result


def extension_funding(manifest,inherited,preparation):
    if inherited<810 or preparation<18:raise ValueError('Budget extension reservation floor lost')
    result=deepcopy(manifest);budget=result['budget']
    budget['max_billed_actions_minutes']=980
    budget['preparation_ci_minutes_reserved_conservatively']=inherited+preparation
    budget['max_cycles']=min(19,(980-inherited-preparation)//RESERVE)
    if budget['max_cycles']<1:raise ValueError('No funded budget extension cycle')
    return result


def setup_failure_cost(run,jobs):
    if (str(run['id'])!=SETUP_PARENT or run.get('run_attempt')!=1 or run.get('head_sha')!=SETUP_HEAD
        or run.get('head_branch')!='main' or run.get('status')!='completed' or run.get('conclusion')!='cancelled'
        or run.get('path')!='.github/workflows/foundation.yml'
        or run.get('display_title')!='PSP foundation history [active-historical-completion-20261023] after '+ADMISSION_PARENT):
        raise ValueError('Unapproved cancelled setup predecessor')
    billed=[j for j in jobs if j.get('conclusion')!='skipped']
    if len(billed)!=1:raise ValueError('Unknown setup billing jobs')
    job=billed[0]
    if (job.get('name')!='foundation' or job.get('status')!='completed' or job.get('conclusion')!='cancelled'
        or 'ubuntu-latest' not in job.get('labels',[])):
        raise ValueError('Unverified setup runner')
    seconds=(instant(job['completed_at'])-instant(job['started_at'])).total_seconds()
    if not 0<seconds<=RESERVE*60:raise ValueError('Unknown setup reservation')
    steps={s['name']:s for s in job.get('steps',[])}
    for name in ['Bounded PSP foundation pipeline','At most one funded historical successor']:
        if steps.get(name,{}).get('conclusion')!='skipped':raise ValueError('Setup parent may have processed or dispatched')
    if steps.get('Local document converters',{}).get('conclusion')!='cancelled':
        raise ValueError('Setup cancellation not proven')
    artifacts=pages('actions/runs/'+SETUP_PARENT+'/artifacts','artifacts')
    if any(a.get('name') in {ARTIFACT,'foundation-history-continuation'} for a in artifacts):
        raise ValueError('Unexpected processing receipt on setup-only predecessor')
    return RESERVE


def verify_reconciled_effect(read=None):
    """Fresh read-only semantic proof; original false acknowledgement stays false."""
    files={path:json.loads(Path(path).read_text(encoding='utf8')) for path in RECONCILIATION_FILES}
    if any(digest(files[path])!=expected for path,expected in RECONCILIATION_FILES.items()):
        raise ValueError('ST277 reconciliation proof changed')
    witness=files['config/active-historical-st277-reconciliation-20261024.json']
    if read is None:
        import runtime
        api=os.environ['SUPABASE_URL'].rstrip('/').removesuffix('/rest/v1')
        read=lambda query:runtime.get_all(api,os.environ['SUPABASE_SERVICE_ROLE_KEY'],query,deadline=_deadline)
    from urllib.parse import quote
    for group in witness['projections']:
        ids=group['ids'];key=group['key'];columns=group['columns']
        selected=','.join('"'+i+'"' for i in ids)
        query=group['table']+'?select='+','.join(columns)+'&'+key+'=in.'+quote('('+selected+')',safe='')
        rows=read(query)
        rows=sorted(({k:r.get(k) for k in columns} for r in rows),key=lambda r:r[key])
        if [r[key] for r in rows]!=ids or digest(rows)!=group['rows_sha256']:
            raise ValueError('ST277 reconciled database effect changed: '+group['table'])
    # The history source's exact bytes are independently bound, not only its URL.
    source=read('psp_source_references?select=id,source_metadata&id=eq.psp:source:f4fd7d9f44bfe8437c91f01d97dde2446aa8a2458f5990ec525e0f115390e8c9')
    if len(source)!=1 or source[0].get('source_metadata',{}).get('content_sha256')!=witness['source_content_sha256']:
        raise ValueError('ST277 history source fingerprint changed')
    return witness


def reconciled_cancelled_cost(run,jobs):
    # The overrun is charged as12minutes, not the original8 or timing API zero.
    if (str(run['id'])!=RECONCILED_PARENT or run['head_sha']!='86bc22ad1acab72b475d0e24be625f2fc021175d'
        or run['status']!='completed' or run['conclusion']!='cancelled' or run['run_attempt']!=1):
        raise ValueError('Unapproved cancelled predecessor')
    billed=[j for j in jobs if j.get('conclusion')!='skipped']
    if (len(billed)!=1 or str(billed[0]['id'])!='120937621646' or billed[0]['name']!='foundation'
        or billed[0]['status']!='completed' or billed[0]['conclusion']!='cancelled'
        or 'ubuntu-latest' not in billed[0].get('labels',[])
        or billed[0]['started_at']!='2026-10-24T17:26:23Z' or billed[0]['completed_at']!='2026-10-24T17:37:24Z'):
        raise ValueError('Unverified cancelled predecessor accounting')
    return 12


def reconciled_resume_budget(manifest,policy,first_created):
    # Per-admission only: repeated checks still validate the exact same bytes.
    # Never cache active conditions or trust a balance from another GitHub job.
    receipt_cache={}
    def receipt(identity,artifact=ARTIFACT,filename='foundation-history.json'):
        key=(identity,artifact,filename)
        if key not in receipt_cache:receipt_cache[key]=load_receipt(identity,artifact,filename)
        return deepcopy(receipt_cache[key])
    proof=policy['resume_from'];record=receipt(RECONCILED_PARENT)
    if (digest(record)!=RECONCILED_RECEIPT or record.get('state')!='STOP'
        or record.get('rpc_confirmed') is not False or record.get('lease_released') is not True
        or record.get('operation_id')!=policy['operation_id'] or record.get('manifest_sha256')!=policy['manifest_sha256']
        or digest(record.get('approved_jobs'))!=proof['approved_jobs_sha256']):
        raise ValueError('Exact reconciled STOP receipt missing')
    roots={r['job_id']:r for r in manifest['conditional_source_validation_jobs']}
    if any(record['approved_jobs'].get(k)!=v for k,v in roots.items()):raise ValueError('Reconciled resume scope changed')
    validate_descendants(manifest,record['approved_jobs'])
    verify_reconciled_effect()
    runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+proof['operation_started_at'],'workflow_runs')
    previous=[r for r in runs if r['created_at']<first_created]
    history=sorted((r for r in previous if r.get('display_title','').startswith('PSP foundation history ['+policy['operation_id']+'] after ')),key=lambda r:(r['created_at'],r['id']))
    if [{'id':str(r['id']),'head_sha':r['head_sha'],'conclusion':r['conclusion']} for r in history]!=proof['prior_history']:
        raise ValueError('Reconciled predecessor lineage changed')
    requests=[(identity,ARTIFACT,'foundation-history.json') for identity in proof['confirmed_failure_receipts']]
    requests.extend((identity,'foundation-history-continuation','foundation-history-continuation.json')
                    for identity in proof['confirmed_continuation_failure_receipts'])
    bounded_evidence_reads(requests,lambda key:receipt(*key))
    for identity,expected in proof['confirmed_failure_receipts'].items():
        failed=receipt(identity)
        if digest(failed)!=expected or failed.get('rpc_confirmed') is not True or failed.get('lease_released') is not True:
            raise ValueError('Unconfirmed earlier historical failure')
    for identity,expected in proof['confirmed_continuation_failure_receipts'].items():
        continuation=receipt(identity,'foundation-history-continuation','foundation-history-continuation.json')
        if digest(continuation)!=expected:raise ValueError('Original continuation STOP changed')
    jobs_by_run=completed_job_reads(previous)
    minutes=0
    for run in previous:
        if run['head_branch']!='main' or run['head_sha'] not in {r['head_sha'] for r in proof['prior_history']}|{policy['execution_commit'],'03e5fdf9bf60642cb6137f69052f0dc504fc9787'}:
            raise ValueError('Unaccountable historical epoch')
        jobs=jobs_by_run[str(run['id'])]
        if str(run['id'])==SETUP_PARENT:
            if policy.get('execution_addendum_path')!=SETUP_ADDENDUM:raise ValueError('Unapproved setup STOP epoch')
            minutes+=setup_failure_cost(run,jobs);continue
        if str(run['id'])==ADMISSION_PARENT:
            if policy.get('execution_addendum_path') not in {ADMISSION_ADDENDUM,SETUP_ADDENDUM}:raise ValueError('Unapproved admission STOP epoch')
            minutes+=admission_failure_cost(run,jobs);continue
        if str(run['id'])==RECONCILED_PARENT:minutes+=reconciled_cancelled_cost(run,jobs);continue
        if str(run['id'])==TRANSPORT_PARENT:
            if policy.get('execution_addendum_path') not in {TRANSPORT_ADDENDUM,CONTINUATION_ADDENDUM,ADMISSION_ADDENDUM,SETUP_ADDENDUM}:raise ValueError('Unapproved preflight STOP epoch')
            minutes+=read_only_preflight_failure_cost(run,jobs);continue
        ordinary_failure=str(run['id'])=='40120230380'
        if ordinary_failure:
            decision=load_receipt('40120230380','foundation-history-continuation','foundation-history-continuation.json')
            steps=[s for j in jobs for s in j.get('steps',[])]
            if (run['head_sha']!='86bc22ad1acab72b475d0e24be625f2fc021175d' or decision!={'state':'STOP','reason':'ValueError: Unconfirmed historical parent'}
                or not any(s['name']=='Bounded PSP foundation pipeline' and s['conclusion']=='success' for s in steps)):
                raise ValueError('Unverified ordinary continuation failure')
        minutes+=cost(run,jobs,confirmed_failure=ordinary_failure or str(run['id']) in proof['confirmed_failure_receipts'])
    result=deepcopy(manifest);budget=result['budget']
    budget['carried_processing_minutes']=minutes
    budget['preparation_ci_minutes_reserved_conservatively']+=minutes
    if budget['preparation_ci_minutes_reserved_conservatively']<219:raise ValueError('Reconciled budget floor lost')
    budget['max_cycles']=min(budget['max_cycles'],max(0,(1000-budget['preparation_ci_minutes_reserved_conservatively'])//RESERVE))
    if budget['max_cycles']<1:raise ValueError('No funded reconciled successor')
    result['_repair_witness']=record
    if policy.get('execution_addendum_path')==CONTINUATION_ADDENDUM:
        record=receipt(CONTINUATION_PARENT)
        if (digest(record)!=CONTINUATION_RECEIPT or record.get('state')!='READY'
            or record.get('rpc_confirmed') is not True or record.get('lease_released') is not True
            or digest(record.get('approved_jobs'))!='38f87b017f39ba9fbbc2ed42c514a874ef9be8b9ce33c6704a94c5eeb26b8be4'):
            raise ValueError('Exact productive continuation predecessor missing')
        validate_descendants(manifest,record['approved_jobs'])
        result['_repair_witness']=record
    if policy.get('execution_addendum_path') in {ADMISSION_ADDENDUM,SETUP_ADDENDUM}:
        record=receipt(ADMISSION_PRODUCTIVE)
        if (digest(record)!=ADMISSION_PRODUCTIVE_RECEIPT or record.get('state')!='READY'
            or record.get('rpc_confirmed') is not True or record.get('lease_released') is not True
            or digest(record.get('approved_jobs'))!='6dae5823a76a031936cd4580f32037a9ff851967552f09eb31fae346ab283f59'):
            raise ValueError('Exact productive admission witness missing')
        validate_descendants(manifest,record['approved_jobs'])
        result['_repair_witness']=record
    result['_reconciled_effects']=[RECONCILED_JOB]
    result['_verified_resume_runs']=previous
    return result

def execution_contract(manifest,policy):
    """Separate approved execution supplement; the source manifest never changes."""
    if not policy.get('execution_addendum_sha256'):return manifest
    if policy.get('execution_addendum_path') in BILLING_ADDENDA:return billing_contract(manifest,policy)
    if policy.get('execution_addendum_path')==RETRY_ADDENDUM:return retry_resume.contract(manifest,policy)
    if policy.get('execution_addendum_path')==PAYMENT_ADDENDUM:return payment_contract(manifest,policy)
    if policy.get('execution_addendum_path')==CI_RESUME_ADDENDUM:return ci_resume_contract(manifest,policy)
    if policy.get('execution_addendum_path')==EVIDENCE_ADDENDUM:return evidence_contract(manifest,policy)
    if policy.get('execution_addendum_path')==WAITING_ADDENDUM:return waiting_contract(manifest,policy)
    if policy.get('execution_addendum_path')==FINAL_ADDENDUM:return final_contract(manifest,policy)
    if policy.get('execution_addendum_path')==EXT_ADDENDUM:return extension_contract(manifest,policy)
    path=ADDENDUM_PATH
    if policy.get('execution_addendum_path') is not None:
        expected=(policy['execution_addendum_path'] if policy.get('execution_addendum_path') in REPAIR_ADDENDA else RESUME_ADDENDUM) if policy.get('manifest_path')==RESUME_MANIFEST else CURRENT_ADDENDUM if current_operation(policy) else 'config/final-active-historical-execution-replacement-20261022.json'
        if policy['execution_addendum_path']!=expected:
            raise ValueError('Unapproved execution supplement path')
        path=Path(policy['execution_addendum_path'])
    addon=json.loads(path.read_text(encoding='utf8'))
    if policy.get('execution_addendum_path') in {RECONCILIATION_ADDENDUM,TRANSPORT_ADDENDUM,CONTINUATION_ADDENDUM,ADMISSION_ADDENDUM,SETUP_ADDENDUM,CACHE_ADDENDUM}:
        expected=cache_addendum() if policy['execution_addendum_path']==CACHE_ADDENDUM else setup_addendum() if policy['execution_addendum_path']==SETUP_ADDENDUM else admission_addendum() if policy['execution_addendum_path']==ADMISSION_ADDENDUM else continuation_addendum() if policy['execution_addendum_path']==CONTINUATION_ADDENDUM else transport_addendum() if policy['execution_addendum_path']==TRANSPORT_ADDENDUM else reconciliation_addendum()
        if (policy.get('manifest_path')!=RESUME_MANIFEST or policy.get('operation_id')!='active-historical-completion-20261023'
            or addon!=expected or policy.get('resume_from')!=addon['resume_from']):
            raise ValueError('Unapproved reconciled STOP transition')
    elif policy.get('manifest_path')==RESUME_MANIFEST:
        repair=policy.get('execution_addendum_path') in REPAIR_ADDENDA
        cycle_repair=policy.get('execution_addendum_path')==CYCLE_TIME_ADDENDUM
        read_repair=policy.get('execution_addendum_path') in {READ_BUDGET_ADDENDUM,CYCLE_TIME_ADDENDUM}
        if (policy.get('resume_from')!=addon.get('resume_from') or not policy.get('resume_from')
            or manifest.get('selection_mode')!='bounded_snapshot_v2'
            or policy.get('operation_id')!='active-historical-completion-20261023'
            or addon.get('lifetime_historical_cycles_max')!=120 or addon.get('max_cycles',999)>117
            or addon.get('preparation_ci_minutes')!=(146 if cycle_repair else 112 if read_repair else 78 if repair else 48)
            or addon.get('activation_backup')!={'required':True,'max_reserved_minutes':16,'operation':'backup'}):
            raise ValueError('Resume cannot reset operation, predecessor or budget')
        if repair:
            proof=addon['resume_from']
            history=[{'id':i,'head_sha':sha,'conclusion':state} for i,sha,state in (
                ('39982566454','9e92174087508fbd38fbea93c52610b4b9246c25','success'),
                ('39983239339','9e92174087508fbd38fbea93c52610b4b9246c25','success'),
                ('40072788434','5314640431106e88a7c303b43ca9330a1e0c8d64','success'),
                ('40073000392','5314640431106e88a7c303b43ca9330a1e0c8d64','failure'))]
            if read_repair:
                history.extend({'id':i,'head_sha':'3bde0e92a15c30854aebc75f0514e8e938eb0689','conclusion':state}
                    for i,state in [('40093202092','success'),('40093437120','failure')])
                failures={'40073000392':'e78a3bfd71e48bd054c152ced471a7b0f5e3793184b0b53e7ad45066663931f3',
                    '40093437120':'75b0d9cac1eec6875286e6a95b552b47084ec5456f6046fd41e413cd8319046b'}
                if cycle_repair:
                    history.extend({'id':i,'head_sha':'b8ab0c8a1fba1fba879de2b47c1061af6b773db4','conclusion':state}
                        for i,state in [('40100952383','success'),('40101272402','success'),('40101557087','success'),('40101821381','failure')])
                    failures['40101821381']='0831615379c5c9b8e00f0db63ce39467e6c83838ef126f2fe945a462ddf84f5f'
                    if (proof.get('confirmed_continuation_failure_receipts')!={'40101821381':'fde6fb1c76358333236508156c878c9d99bd6562a9f75da2f963728ce534157d'}
                        or addon.get('incoming_reservation_floor')!=165
                        or addon.get('cycle_time')!={'work_end_job_seconds':200,'receipt_end_job_seconds':230,'write_reserve_seconds':90,'dispatch_guard_job_seconds':300,'workflow_timeout_seconds':360}):
                        raise ValueError('Unapproved cycle time/continuation repair')
                if proof.get('confirmed_failure_receipts')!=failures:raise ValueError('Missing failed-cycle audit/accounting proof')
            if (proof.get('run_id')!=('40101821381' if cycle_repair else '40093437120' if read_repair else '40073000392') or proof.get('root_run_id')!='39982566454'
                or proof.get('receipt_sha256')!=('0831615379c5c9b8e00f0db63ce39467e6c83838ef126f2fe945a462ddf84f5f' if cycle_repair else '75b0d9cac1eec6875286e6a95b552b47084ec5456f6046fd41e413cd8319046b' if read_repair else 'e78a3bfd71e48bd054c152ced471a7b0f5e3793184b0b53e7ad45066663931f3')
                or proof.get('approved_jobs_sha256')!=('fec3f401fbf1bba5017145c6f12f080164ae2c6417acc7a8ddec6e9bb793892a' if cycle_repair else '5eb26797d7f39bc5823e74101bf5d16083461d802f9f0d2c80e0b073c8f9798b' if read_repair else '86094610dc436496657c8176e182229d0a3d991f73081d06e63a17534facbd4e')
                or proof.get('prior_history')!=history or addon.get('max_cycles',999)>(100 if cycle_repair else 107 if read_repair else 112)):
                raise ValueError('Unapproved STOP repair predecessor')
    cap=1000 if current_operation(policy) else 992
    expected_sha=policy['manifest_sha256'] if current_operation(policy) else MANIFEST_SHA
    if (digest(manifest)!=expected_sha or digest(addon)!=policy['execution_addendum_sha256']
        or addon['manifest_sha256']!=expected_sha or addon['mode']!='immediate_guarded_successor_v1'
        or addon['max_reserved_minutes']!=cap or addon['reservation_per_cycle']!=RESERVE
        or addon['workflow_timeout_minutes']!=6 or addon['max_successors_per_parent']!=1
        or addon['ocr_pages']!=0 or not 1<=addon['max_cycles']<=(123 if current_operation(policy) else 114)
        or addon['preparation_ci_minutes']+addon['max_cycles']*RESERVE>cap
        or not (0 if current_operation(policy) else 80)<=addon['preparation_ci_minutes']<=cap
        or not isinstance(policy.get('operation_id'),str)
        or not __import__('re').fullmatch(r'[a-z0-9-]{8,64}',policy['operation_id'])):
        raise ValueError('Invalid immediate execution supplement')
    result=deepcopy(manifest)
    result['budget'].update(max_billed_actions_minutes=cap,max_cycles=addon['max_cycles'],
        preparation_ci_minutes_reserved_conservatively=addon['preparation_ci_minutes'])
    return result

def history_title(policy,parent):
    return 'PSP foundation history ['+policy['operation_id']+'] after '+parent

def monitoring_window(now):
    # Existing03:15UTC backup,07:15/19:15 Prague sync (both DST offsets),
    #06:20/18:20UTC Foundation and Sunday05:45 watchdog. Reserve a full8m
    # BEFORE each slot; queued/running workflows are checked separately.
    minute=now.hour*60+now.minute
    slots={195,315,375,380,1035,1095,1100}
    if now.weekday()==6:slots.add(345)
    return any(0<=(slot-minute)%1440<=RESERVE for slot in slots)

def check_monitoring(runs,current_id,now,*,entry=False):
    if monitoring_window(now):raise ValueError('Yield to regular monitoring window')
    # Never rely solely on concurrency queue ordering (which is not FIFO).
    for r in runs:
        if str(r['id'])==str(current_id):continue
        if r['status']!='completed' and r.get('path') in {'.github/workflows/foundation.yml','.github/workflows/sync.yml','.github/workflows/backup.yml'}:
            raise ValueError('Conflicting queued/running monitoring workflow')

def monitoring_runs(*,parallel=False):
    states=('queued','pending','in_progress','waiting','requested')
    if parallel:
        rows=bounded_evidence_reads(states,lambda state:pages('actions/runs?status='+state,'workflow_runs'))
        return [row for state in states for row in rows[state]]
    return [r for state in states for r in pages('actions/runs?status='+state,'workflow_runs')]

def immediate_runs(policy,runs,current,parent):
    prefix='PSP foundation history ['+policy['operation_id']+'] after '
    # A separately signed repair epoch preserves its exact preceding runs; it
    # never treats them as executions of the newly pinned runtime.
    inherited={str(r['id']) for r in policy.get('resume_from',{}).get('prior_history',[])} if policy.get('execution_addendum_path') in REPAIR_ADDENDA else set()
    history=sorted([r for r in runs if str(r['id']) not in inherited and r.get('display_title','').startswith(prefix)],key=lambda r:(r['created_at'],r['id']))
    first_parent=str(policy['resume_from']['run_id']) if policy.get('resume_from') else 'root'
    if not history or history[0]['display_title']!=prefix+first_parent:raise ValueError('Missing unique operation root/resume')
    seen=set()
    for index,r in enumerate(history):
        predecessor=r['display_title'][len(prefix):]
        if predecessor in seen:raise ValueError('Duplicate historical successor')
        seen.add(predecessor)
        if (r['head_sha']!=policy['execution_commit'] or r['head_branch']!='main' or r['run_attempt']!=1
            or predecessor!=(first_parent if index==0 else str(history[index-1]['id']))):
            raise ValueError('Historical parent/head lineage drift')
    if current is not None:
        if history[-1]['id']!=current['id'] or current['display_title']!=history_title(policy,parent):raise ValueError('Stale/unbound successor')
        if parent!=first_parent:
            p=history[-2]
            if p['status']!='completed' or p['conclusion']!='success':raise ValueError('Parent not successfully completed')
    return history

def resume_budget(manifest,policy,first_created,*,all_runs=None):
    """Same operation, immutable predecessor; carry ALL previous Foundation cost.

    Exact resume proof is part of the separately approved supplement. A change
    of runtime/scope never resets prior failed/successful work or accounting.
    """
    proof=policy.get('resume_from')
    if not proof:return manifest
    if policy.get('execution_addendum_path') in BILLING_ADDENDA:return billing_budget(manifest,policy,first_created,all_runs=all_runs)
    if policy.get('execution_addendum_path')==RETRY_ADDENDUM:return retry_resume.budget(manifest,policy,first_created,all_runs=all_runs)
    if policy.get('execution_addendum_path')==PAYMENT_ADDENDUM:return payment_budget(manifest,policy,first_created,all_runs=all_runs)
    if policy.get('execution_addendum_path')==CI_RESUME_ADDENDUM:return ci_resume_budget(manifest,policy,first_created,all_runs=all_runs)
    if policy.get('execution_addendum_path')==EVIDENCE_ADDENDUM:return evidence_resume_budget(manifest,policy,first_created,all_runs=all_runs)
    if policy.get('execution_addendum_path')==WAITING_ADDENDUM:return waiting_resume_budget(manifest,policy,first_created,all_runs=all_runs)
    if policy.get('execution_addendum_path')==FINAL_ADDENDUM:return final_resume_budget(manifest,policy,first_created,all_runs=all_runs)
    if policy.get('execution_addendum_path')==EXT_ADDENDUM:return extension_resume_budget(manifest,policy,first_created)
    addon=json.loads(Path(policy['execution_addendum_path']).read_text(encoding='utf8'))
    if (proof!=addon.get('resume_from') or policy['operation_id']!='active-historical-completion-20261023'
        or manifest.get('selection_mode')!='bounded_snapshot_v2'):
        raise ValueError('Unapproved historical resume contract')
    if policy.get('execution_addendum_path') in {RECONCILIATION_ADDENDUM,TRANSPORT_ADDENDUM,CONTINUATION_ADDENDUM,ADMISSION_ADDENDUM,SETUP_ADDENDUM,CACHE_ADDENDUM}:
        expected=cache_addendum() if policy['execution_addendum_path']==CACHE_ADDENDUM else setup_addendum() if policy['execution_addendum_path']==SETUP_ADDENDUM else admission_addendum() if policy['execution_addendum_path']==ADMISSION_ADDENDUM else continuation_addendum() if policy['execution_addendum_path']==CONTINUATION_ADDENDUM else transport_addendum() if policy['execution_addendum_path']==TRANSPORT_ADDENDUM else reconciliation_addendum()
        if addon!=expected:raise ValueError('Reconciled supplement changed')
        return cache_resume_budget(manifest,policy,first_created) if policy['execution_addendum_path']==CACHE_ADDENDUM else reconciled_resume_budget(manifest,policy,first_created)
    receipt=load_receipt(str(proof['run_id']))
    repair=policy.get('execution_addendum_path') in REPAIR_ADDENDA
    continuation_repair=policy.get('execution_addendum_path')==CYCLE_TIME_ADDENDUM
    if (digest(receipt)!=proof['receipt_sha256'] or receipt.get('manifest_sha256')!=proof['manifest_sha256']
        or receipt.get('state')!=('READY' if continuation_repair else 'STOP' if repair else 'WAITING') or receipt.get('rpc_confirmed') is not True or receipt.get('lease_released') is not True):
        raise ValueError('Historical resume predecessor not proven')
    if repair:
        roots={r['job_id']:r for r in manifest['conditional_source_validation_jobs']}
        if (receipt.get('operation_id')!=policy['operation_id'] or proof['manifest_sha256']!=policy['manifest_sha256']
            or digest(receipt.get('approved_jobs'))!=proof.get('approved_jobs_sha256')
            or any(receipt['approved_jobs'].get(k)!=v for k,v in roots.items())):
            raise ValueError('Repair cannot change previously approved work')
        validate_descendants(manifest,receipt['approved_jobs'])
        if not (set(receipt.get('retained_valid',[]))|set(receipt.get('completed_this_cycle',[]))|set(receipt.get('deferred',[])))<=set(receipt['approved_jobs']):
            raise ValueError('Invalid repair carry witness')
    runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+proof['operation_started_at'],'workflow_runs')
    previous=[r for r in runs if r['created_at']<first_created]
    if not {str(proof['root_run_id']),str(proof['run_id'])}<={str(r['id']) for r in previous}:
        raise ValueError('Historical prior chain missing')
    old_history=sorted((r for r in previous if r.get('display_title','').startswith('PSP foundation history ['+policy['operation_id']+'] after ')),key=lambda r:(r['created_at'],r['id']))
    expected=proof.get('prior_history') if repair else None
    observed=[{'id':str(r['id']),'head_sha':r['head_sha'],'conclusion':r['conclusion']} for r in old_history]
    if (repair and observed!=expected or not repair and [str(r['id']) for r in old_history]!=[str(proof['root_run_id']),str(proof['run_id'])]):
        raise ValueError('Historical prior chain duplicated/extended')
    minutes=0
    failures=proof.get('confirmed_failure_receipts',{proof['run_id']:proof['receipt_sha256']}) if repair else {}
    for identity,expected_hash in failures.items():
        failed=receipt if identity==proof['run_id'] else load_receipt(identity)
        continuation_hash=proof.get('confirmed_continuation_failure_receipts',{}).get(identity)
        if continuation_hash:
            continuation=load_receipt(identity,'foundation-history-continuation','foundation-history-continuation.json')
            if (not continuation_repair or identity!='40101821381' or digest(continuation)!=continuation_hash
                    or continuation!={'state':'STOP','reason':'ValueError: No safe dispatch time reserve'}):
                raise ValueError('Unverified continuation STOP')
        if (digest(failed)!=expected_hash or failed.get('state')!=('READY' if continuation_hash else 'STOP')
            or failed.get('rpc_confirmed') is not True or failed.get('lease_released') is not True):
            raise ValueError('Unconfirmed previous failure cannot be resumed or charged')
    for r in previous:
        allowed_heads={proof['execution_commit'],policy['execution_commit']}|({r['head_sha'] for r in expected} if repair else set())
        if r['head_branch']!='main' or r['head_sha'] not in allowed_heads:
            raise ValueError('Unaccountable prior historical epoch')
        minutes+=cost(r,pages('actions/runs/'+str(r['id'])+'/jobs?filter=all','jobs'),confirmed_failure=str(r['id']) in failures)
    result=deepcopy(manifest)
    b=result['budget'];b['carried_processing_minutes']=minutes
    if repair:result['_repair_witness']=receipt
    b['preparation_ci_minutes_reserved_conservatively']+=minutes
    b['max_cycles']=min(b['max_cycles'],max(0,(b['max_billed_actions_minutes']-b['preparation_ci_minutes_reserved_conservatively'])//RESERVE))
    if b['max_cycles']<1:raise ValueError('No funded resumed historical cycle')
    return result

def source_binding(entity):
    meta=entity.get('source_metadata',{})
    keys=('history_url',) if 'print_no' in entity else ('document_url','source_url','formats','required_parts')
    return digest({k:meta.get(k) for k in keys})

def instant(value):
    if not isinstance(value,str):raise ValueError('Missing history timestamp')
    stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
    if stamp.tzinfo is None:raise ValueError('Naive history timestamp')
    return stamp

def gh(path):
    if _deadline is not None and time.monotonic()+20>_deadline:raise ValueError('Historical preflight time reserve before '+path.split('?')[0])
    return json.loads(subprocess.check_output(['gh','api','repos/'+REPO+'/'+path],text=True,encoding='utf8',timeout=20))

def pages(path,key):
    result=[]
    for number in range(1,1001):
        batch=gh(path+('&' if '?' in path else '?')+'per_page=100&page='+str(number))[key]
        if not isinstance(batch,list):raise ValueError('Invalid GitHub page')
        result.extend(batch)
        if len(batch)<100:return result
    raise ValueError('Incomplete GitHub pagination')

def bounded_evidence_reads(identities,read):
    """At most four independent evidence readers, with no retry/partial result.

    Existing request/deadline guards and every cost check remain in force.
    Used only for completed billing records and exact immutable receipts.
    """
    if not identities:return {}
    pool=ThreadPoolExecutor(max_workers=min(4,len(identities)))
    futures={identity:pool.submit(copy_context().run,read,identity) for identity in identities}
    try:
        return {identity:future.result() for identity,future in futures.items()}
    finally:
        # Wait only for already active bounded reads; cancel queued work on error.
        # No writer can start until the complete evidence set was returned.
        pool.shutdown(wait=True,cancel_futures=True)


def billing_witness(run):
    return {**run_witness(run),'workflow_id':run.get('workflow_id')}


def validate_billing_cache(cache):
    if (not isinstance(cache,dict) or cache.get('schema_version')!=1
        or not isinstance(cache.get('inventory_from'),str)
        or set(cache.get('jobs',{}))!=set(cache.get('verified_runs',{}))
        or set(cache.get('jobs',{}))!=set(cache.get('job_sha256',{}))):
        raise ValueError('Incomplete billing cache')
    for identity,rows in cache['jobs'].items():
        run=cache['verified_runs'][identity]
        if (str(run.get('id'))!=identity or run.get('status')!='completed' or run.get('run_attempt')!=1
            or type(run.get('workflow_id')) is not int or run['workflow_id']<=0 or not run.get('path') or not run.get('head_sha')
            or digest(rows)!=cache['job_sha256'][identity]):raise ValueError('Invalid billing cache binding')
        billing_cost(run,rows)
    return cache


def validate_billing_seed(cache,policy=None):
    seed=billing_addendum(policy)['billing_seed']
    for identity,witness in seed['verified_runs'].items():
        if (cache['verified_runs'].get(identity)!=witness or cache['job_sha256'].get(identity)!=seed['job_sha256'][identity]):
            raise ValueError('Required sealed billing evidence missing/changed')


def billing_cost(run,rows):
    if (run.get('status')!='completed' or run.get('run_attempt')!=1 or not rows
        or run.get('conclusion') not in {'success','failure','cancelled','skipped','neutral','timed_out','action_required'}):
        raise ValueError('Unconfirmed billing run/jobs')
    total=0;seen=set()
    for row in rows:
        if (type(row.get('id')) is not int or row['id']<=0 or row.get('id') in seen or row.get('status')!='completed'
            or str(row.get('run_id'))!=str(run['id']) or row.get('run_attempt')!=run['run_attempt']):
            raise ValueError('Billing job identity/attempt mismatch')
        seen.add(row['id'])
        if row.get('conclusion')=='skipped':continue
        if row.get('conclusion') not in {'success','failure','cancelled'} or 'ubuntu-latest' not in row.get('labels',[]):
            raise ValueError('Unverified billing runner/conclusion')
        seconds=(instant(row['completed_at'])-instant(row['started_at'])).total_seconds()
        if seconds<0:raise ValueError('Invalid billing job duration')
        total+=max(1,math.ceil(seconds/60))
    return total


def billing_job_reads(runs,*,complete_inventory=False):
    cache=_billing_jobs.get()
    if cache is None:
        # Legacy epochs stay unchanged. Billing never contaminates the separate
        # Foundation run inventory used by admission/continuation lineage.
        token=_admission_jobs.set(None)
        try:return completed_job_reads(runs)
        finally:_admission_jobs.reset(token)
    validate_billing_cache(cache)
    fresh={str(r['id']):r for r in runs}
    if len(fresh)!=len(runs):raise ValueError('Duplicate billing inventory')
    if complete_inventory and not set(cache['verified_runs'])<=set(fresh):
        raise ValueError('Previously verified billing run missing')
    result={};missing=[]
    for identity,run in fresh.items():
        if run.get('status')!='completed' or run.get('run_attempt')!=1:raise ValueError('Unfinished/repeated billing run')
        if identity in cache['jobs']:
            if billing_witness(run)!=cache['verified_runs'][identity]:raise ValueError('Completed billing evidence changed')
            result[identity]=deepcopy(cache['jobs'][identity])
        else:missing.append(identity)
    new=bounded_evidence_reads(missing,lambda i:pages('actions/runs/'+i+'/jobs?filter=all','jobs'))
    for identity,rows in new.items():billing_cost(fresh[identity],rows)
    result.update(new)
    # Publish only a fully verified set; partial reads are never saved.
    cache['jobs'].update(deepcopy(new))
    cache['verified_runs'].update({i:billing_witness(fresh[i]) for i in new})
    cache['job_sha256'].update({i:digest(rows) for i,rows in new.items()})
    return result


def billing_delta_since(cutoff,policy=None):
    cache=_billing_jobs.get()
    if cache is None:raise ValueError('Missing current billing reconciliation')
    seed=billing_addendum(policy)['billing_seed']['verified_runs']
    return sum(billing_cost(run,cache['jobs'][identity]) for identity,run in cache['verified_runs'].items()
               if identity not in seed and instant(run['created_at'])>=instant(cutoff))


def check_continuation_billing(context,policy):
    if not context or 'billing_cache' not in context:return
    cache=validate_billing_cache(deepcopy(context['billing_cache']))
    fresh=pages('actions/runs?created=%3E'+cache['inventory_from'],'workflow_runs')
    prefix='PSP foundation history ['+policy['operation_id']+'] after '
    observed={str(r['id']):r for r in fresh if not r.get('display_title','').startswith(prefix)}
    if set(observed)!=set(cache['verified_runs']):raise ValueError('Billing inventory changed after admission; recompute before dispatch')
    for identity,run in observed.items():
        if billing_witness(run)!=cache['verified_runs'][identity]:raise ValueError('Billing metadata changed after admission')


def completed_job_reads(runs):
    identities=[str(r['id']) for r in runs]
    if len(set(identities))!=len(identities) or any(r.get('status')!='completed' for r in runs):
        raise ValueError('Unconfirmed completed-job evidence set')
    cache=_admission_jobs.get()
    result={};missing=[]
    for run in runs:
        identity=str(run['id'])
        if cache and identity in cache['jobs']:
            if cache['verified_runs'].get(identity)!=run_witness(run):
                raise ValueError('Completed historical evidence changed across admissions')
            result[identity]=deepcopy(cache['jobs'][identity])
        else:missing.append(identity)
    result.update(bounded_evidence_reads(missing,lambda identity:pages('actions/runs/'+identity+'/jobs?filter=all','jobs')))
    if cache is not None:
        cache['jobs'].update(deepcopy(result))
        cache['verified_runs'].update({str(r['id']):run_witness(r) for r in runs})
    return result


def admission_job_witness(record,parent,policy,all_runs):
    """Reuse only a freshly downloaded, exact parent artifact's completed rows.

    No balance, mutable DB state, running job, backup or monitoring is cached.
    An old-policy checkpoint is allowed only by the exact approved STOP repair.
    """
    proof=record.get('continuation_preflight_proof')
    if not proof:return {'verified_runs':{},'jobs':{}}
    waiting=waiting_checkpoint(record,parent,policy) or retry_resume.checkpoint(record,parent,policy) or billing_checkpoint(record,parent,policy)
    retry_wait=policy.get('execution_addendum_path') in {RETRY_ADDENDUM,*BILLING_ADDENDA} and retry_resume.valid_retry_witness(record,instant)
    renewed=extension_checkpoint(record,parent,policy) or final_checkpoint(record,parent,policy) or waiting
    if (record.get('run_id')!=str(parent['id']) or record.get('rpc_confirmed') is not True or record.get('lease_released') is not True
        or (record.get('state')!='READY' and not (waiting or retry_wait)) or record.get('operation_id')!=policy['operation_id']
        or record.get('manifest_sha256')!=policy['manifest_sha256']
        or proof.get('schema_version')!=1 or digest(proof)!=record.get('continuation_preflight_sha256')
        or proof.get('run_id')!=str(parent['id']) or proof.get('run_attempt')!=parent['run_attempt']
        or proof.get('head')!=parent['head_sha'] or parent['status']!='completed'
        or (parent['conclusion']!='success' and not renewed) or parent['run_attempt']!=1):
        raise ValueError('Invalid cross-cycle completed evidence proof')
    checkpoint=(str(parent['id'])==CACHE_WITNESS and parent['head_sha']==CACHE_HEAD
                and digest(record)==CACHE_RECEIPT and digest(proof)==CACHE_PROOF
                and proof['policy_sha256']==CACHE_POLICY)
    if not (checkpoint or renewed) and (proof['policy_sha256']!=digest(policy)
                           or parent['head_sha']!=policy['execution_commit']):
        raise ValueError('Cross-cycle evidence policy drift')
    fresh={str(r['id']):r for r in all_runs}
    for identity,expected in proof['verified_runs'].items():
        run=fresh.get(identity)
        if not run or run.get('status')!='completed' or run_witness(run)!=expected:
            raise ValueError('Completed historical evidence changed across admissions')
    if not set(proof['jobs'])<=set(proof['verified_runs']):raise ValueError('Unbound cached billing rows')
    extra={}
    if 'billing_cache' in proof:extra['billing_cache']=deepcopy(validate_billing_cache(proof['billing_cache']))
    if 'execution_checkpoint' in proof:
        # An exact, newly approved checkpoint must be freshly compiled below.
        # Do not mistake the predecessor epoch's seal for the new epoch's seal.
        if not billing_checkpoint(record,parent,policy):extra['execution_checkpoint']=deepcopy(proof['execution_checkpoint'])
    return {**extra,'verified_runs':deepcopy(proof['verified_runs']),'jobs':deepcopy(proof['jobs']),
            'parent_receipt':(str(parent['id']),deepcopy(record))}


def admission_receipt(identity):
    cache=_admission_jobs.get();saved=(cache or {}).get('parent_receipt')
    return deepcopy(saved[1]) if saved and saved[0]==identity else load_receipt(identity)


def validate(manifest,policy,now,head):
    if policy.get('enabled') is not True:raise ValueError('History activation disabled')
    if policy.get('execution_commit')!=head or digest(manifest)!=policy.get('manifest_sha256'):
        raise ValueError('History manifest/commit mismatch')
    if manifest.get('purpose')!='active_historical_completion_without_pass_c' or manifest.get('execution_mode')!='scheduled_spare_capacity_v1':
        raise ValueError('Unsupported historical contract')
    if manifest.get('input_change_policy')!='hold_before_claim_never_rebind':raise ValueError('Unapproved input-change policy')
    expiry=manifest['proposed_expiry_utc']
    if policy.get('execution_addendum_path')==PAYMENT_ADDENDUM:
        addon=payment_addendum();payment_contract(manifest,policy)
        expiry=addon['authorization_expires_utc']
        if policy.get('authorization_expires_utc')!=expiry:raise ValueError('Exact renewed authorization missing')
    if policy.get('execution_addendum_path')==RETRY_ADDENDUM:
        retry_resume.contract(manifest,policy);expiry=retry_resume.addendum()['authorization_expires_utc']
    if policy.get('execution_addendum_path') in BILLING_ADDENDA:
        billing_contract(manifest,policy);expiry=billing_addendum(policy)['authorization_expires_utc']
    if policy['not_before']!=manifest['authorization_not_before'] or not instant(policy['not_before'])<=now<instant(expiry):raise ValueError('History authorization expired/not started')
    b=manifest['budget']
    if (type(b['max_billed_actions_minutes']) is not int or not 0<b['max_billed_actions_minutes']<=1000
        or type(b['max_cycles']) is not int or not 1<=b['max_cycles']<=123
        or b['workflow_timeout_minutes']!=6 or b['reservation_minutes_per_cycle']!=RESERVE
        or b['ocr_pages']!=0 or b['processing_seconds_per_cycle']!=180
        or not 0<=b['preparation_ci_minutes_reserved_conservatively']<=100):
        raise ValueError('Invalid history budget')
    if b['max_cycles']*RESERVE+b['preparation_ci_minutes_reserved_conservatively']>b['max_billed_actions_minutes']:
        raise ValueError('Unfunded historical reservations')
    roots=manifest['conditional_source_validation_jobs']
    if not roots or len({j['job_id'] for j in roots})!=len(roots):raise ValueError('Missing/duplicate roots')
    expected_roots=manifest.get('root_identity_sha256') if current_operation(policy) else ROOT_IDENTITY
    expected_addendum=(policy['execution_addendum_path'] if policy.get('execution_addendum_path') in REPAIR_ADDENDA else RESUME_ADDENDUM) if policy.get('manifest_path')==RESUME_MANIFEST else CURRENT_ADDENDUM
    if current_operation(policy) and (not policy.get('execution_addendum_sha256') or policy.get('execution_addendum_path')!=expected_addendum):
        raise ValueError('New operation requires its exact execution supplement')
    if digest(sorted((j['job_id'],j['job_type'],j['input_version']) for j in roots))!=expected_roots:
        raise ValueError('Historical root scope differs from the approved base')
    held=set(manifest.get('held_root_job_ids',[]))
    if {j['job_id'] for j in roots}&set(manifest.get('preserved_held_job_ids',[])):
        raise ValueError('Previously held historical root')
    if not held<={j['job_id'] for j in roots}:raise ValueError('Unknown historical HOLD identity')
    for j in roots:
        if j.get('document_id') in manifest.get('preserved_held_document_ids',[]):raise ValueError('Protected historical document')
        allowed_types=TYPES|{'revalidate_document'} if manifest.get('selection_mode')=='bounded_snapshot_v2' else TYPES
        if j['job_type'] not in allowed_types or j['case_id'] in STOPPED_DISCOVERY_CASES or not j.get('input_version'):
            raise ValueError('Protected/invalid historical root')
        if j['job_type']=='interpret_document' and j.get('payload',{}).get('version_id') in HELD_INTERPRETATION_VERSIONS:
            raise ValueError('Protected historical version')
        if not j.get('entity_metadata_hash') or not j.get('source_binding'):raise ValueError('Unbound historical entity revision')
        bound=(j['input_version']==j['entity_metadata_hash'] or
               manifest.get('selection_mode')=='bounded_snapshot_v2' and j['job_type']=='discover_case' and
               j.get('payload',{}).get('reason')=='bounded_active_case_watchdog' and
               j['payload'].get('case_metadata_hash')==j['entity_metadata_hash'] or
               manifest.get('selection_mode')=='bounded_snapshot_v2' and j['job_type']=='discover_case' and
               j.get('payload',{}).get('reason')=='bounded_active_case_watchdog' and j.get('watchdog_completed_at') and
               j['input_version']==stable_key('watchdog',j['entity_metadata_hash'],j['watchdog_completed_at']) or
               manifest.get('selection_mode')=='bounded_snapshot_v2' and j['job_type']=='interpret_document' and
               j.get('content_sha256') and j['input_version']==j.get('payload',{}).get('version_id') or
               j['job_type'] in ({'extract_document','discover_document','revalidate_document'} if manifest.get('selection_mode')=='bounded_snapshot_v2' else {'extract_document'}) and ((j.get('payload') or {}).get('document_metadata_hash')==j['entity_metadata_hash'] or
               (j.get('payload') or {}).get('url') and j['input_version']==stable_key('part-input',j['entity_metadata_hash'],j['payload']['url'])))
        if not bound and j['job_id'] not in held:raise ValueError('Unverified historical input must remain HOLD')
    children=['extract_document','interpret_document','revalidate_document'] if manifest.get('selection_mode')=='bounded_snapshot_v2' else ['extract_document','interpret_document']
    if manifest.get('allowed_descendants')!={'confirmed_parent_commit_only':True,'job_types':children,'same_case_only':True}:
        raise ValueError('Unapproved descendant rule')

def cost(run,jobs,*,confirmed_failure=False):
    conclusion='failure' if confirmed_failure else 'success'
    if run['status']!='completed' or run['conclusion']!=conclusion or run['run_attempt']!=1:
        raise ValueError('Unconfirmed/replayed previous cycle')
    total=0
    for j in jobs:
        if j.get('status')!='completed':raise ValueError('Unknown billing state')
        if j.get('conclusion')=='skipped':continue
        if j['name']!='foundation' or j['conclusion']!=conclusion or 'ubuntu-latest' not in j.get('labels',[]):
            raise ValueError('Unapproved billable job/runner')
        seconds=(instant(j['completed_at'])-instant(j['started_at'])).total_seconds()
        if seconds<0:raise ValueError('Invalid billing duration')
        total+=math.ceil(seconds/60)
    if not 0<total<=RESERVE:raise ValueError('Unknown/excessive previous cycle cost')
    return total

def reconcile(manifest,policy,runs,receipts,jobs,*,latest_receipt_id=None):
    """Recompute ALL previous cycle costs, never trust a cached balance."""
    spent=manifest['budget']['preparation_ci_minutes_reserved_conservatively'];last=None
    roots={j['job_id']:j for j in manifest['conditional_source_validation_jobs']}
    deferred=[];lineage=[]
    for run in sorted(runs,key=lambda r:(r['created_at'],r['id'])):
        if (run['head_sha']!=policy['execution_commit'] or run['head_branch']!='main'
            or run['path']!='.github/workflows/foundation.yml'):raise ValueError('History run lineage drift')
        spent+=cost(run,jobs[str(run['id'])]);lineage.append(str(run['id']))
        if str(run['id']) not in receipts:
            last=str(run['id']);continue
        receipt=receipts[str(run['id'])]
        if (receipt.get('manifest_sha256')!=policy['manifest_sha256'] or receipt.get('run_id')!=str(run['id'])
            or receipt.get('parent_run_id')!=last or receipt.get('lineage')!=lineage[:-1]
            or receipt.get('state') not in {'READY','WAITING','COMPLETE','PARTIAL'}
            or receipt.get('lease_released') is not True or receipt.get('rpc_confirmed') is not True):
            raise ValueError('Missing/STOP/invalid history receipt')
        if receipt['state'] in {'COMPLETE','PARTIAL'}:raise ValueError('History operation already terminal')
        delta=billing_delta_since(run['created_at'],policy) if policy.get('execution_addendum_path') in BILLING_ADDENDA else 0
        if receipt.get('confirmed_prior_minutes')!=spent-cost(run,jobs[str(run['id'])])-delta:raise ValueError('Cost witness mismatch')
        if receipt.get('reserved_this_cycle_minutes')!=RESERVE or receipt.get('remaining_after_reservation')!=manifest['budget']['max_billed_actions_minutes']-receipt['confirmed_prior_minutes']-RESERVE:
            raise ValueError('Invalid reservation witness')
        last=str(run['id'])
        # Require an exact cumulative witness; each artifact retains the full set.
        if not set(roots)<=set(receipt['approved_jobs']):raise ValueError('Lost approved history identities')
        if any(receipt['approved_jobs'][key]!=value for key,value in roots.items()):raise ValueError('Changed approved history identities')
        roots=receipt['approved_jobs'];deferred=receipt['deferred']
    required=latest_receipt_id or (str(sorted(runs,key=lambda r:(r['created_at'],r['id']))[-1]['id']) if runs else None)
    if required and required not in receipts:raise ValueError('Missing latest cumulative receipt')
    b=manifest['budget']
    if len(runs)>=b['max_cycles'] or spent+RESERVE>b['max_billed_actions_minutes']:
        raise ValueError('Cumulative historical budget exhausted')
    return roots,deferred,spent,last,lineage

def validate_descendants(manifest,approved):
    if set(approved)&set(manifest.get('preserved_held_job_ids',[])):
        raise ValueError('Previously held historical descendant')
    roots={r['job_id'] for r in manifest['conditional_source_validation_jobs']}
    for key,spec in approved.items():
        if key in roots:continue
        seen={key};child=spec
        while child['job_id'] not in roots:
            parent=approved.get(child.get('parent_job_id'))
            if (not parent or parent['job_id'] in seen or child['case_id']!=parent['case_id']
                or child['job_type'] not in set(manifest['allowed_descendants']['job_types'])
                or child['job_id']!=stable_key('psp:job','document',child['document_id'],child['job_type'],child['input_version'])
                or child['job_type'] in {'extract_document','revalidate_document'} and parent['job_type'] not in {'discover_case','discover_document'}
                or child['job_type']=='interpret_document' and parent['job_type'] not in {'extract_document','revalidate_document'}):
                raise ValueError('Unproved historical descendant')
            seen.add(parent['job_id']);child=parent

def load_receipt(run_id,artifact=ARTIFACT,filename='foundation-history.json'):
    artifacts=artifact_inventory(run_id)
    found=[a for a in artifacts if a['name']==artifact]
    if len(found)!=1 or found[0]['expired']:raise ValueError('Missing/ambiguous history artifact')
    if found[0]['size_in_bytes']>20_000_000:raise ValueError('Oversized history artifact')
    data=subprocess.check_output(['gh','api','repos/'+REPO+'/actions/artifacts/'+str(found[0]['id'])+'/zip'],timeout=20)
    if len(data)>20_000_000:raise ValueError('Oversized history artifact')
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if z.namelist()!=[filename] or z.getinfo(z.namelist()[0]).file_size>20_000_000:
            raise ValueError('Invalid history artifact members')
        return json.loads(z.read(z.namelist()[0]))

def verified_backup(now):
    backups=gh('actions/workflows/backup.yml/runs?branch=main&status=success&per_page=1')['workflow_runs']
    if not backups or not timedelta(0)<=now-instant(backups[0]['created_at'])<=timedelta(hours=24):raise ValueError('No fresh verified backup')
    backup=backups[0]
    if _billing_jobs.get() is not None and str(backup['id']) not in _billing_jobs.get()['verified_runs']:
        raise ValueError('Backup changed after billing admission; recompute budget')
    bj=(billing_job_reads([backup])[str(backup['id'])] if _billing_jobs.get() is not None else pages('actions/runs/'+str(backup['id'])+'/jobs','jobs'))
    steps=[s for j in bj if j['name']=='backup' and j['conclusion']=='success' for s in j['steps']]
    if not any(s['name']=='Package and restore the exact upload artifact' and s['conclusion']=='success' for s in steps):
        raise ValueError('Backup restore proof missing')
    artifacts=pages('actions/runs/'+str(backup['id'])+'/artifacts','artifacts')
    if not any(a['name']=='psp-application-'+str(backup['id']) and not a['expired'] for a in artifacts):raise ValueError('Backup artifact missing')
    if (_admission_jobs.get() or {}).get('artifact_inventory') is not None:_admission_jobs.get()['fresh_backup_run']=deepcopy(backup)
    return str(backup['id'])

def resume_activation_backup(policy,backup):
    if (str(policy.get('activation_backup_run_id',''))!=str(backup['id'])
        or backup.get('head_branch')!='main' or backup.get('conclusion')!='success'
        or instant(backup['created_at'])<instant(policy['not_before'])):
        raise ValueError('Exact fresh resume activation backup not proven')

def prepare(policy_text):
    token=_admission_jobs.set(None);billing_token=_billing_jobs.set(None)
    try:return prepare_admission(policy_text)
    finally:_admission_jobs.reset(token);_billing_jobs.reset(billing_token)


def prepare_admission(policy_text):
    global _deadline
    _deadline=time.monotonic()+60
    policy=json.loads(policy_text);manifest=load_manifest(policy)
    now=datetime.now(timezone.utc);head=os.environ['GITHUB_SHA'];validate(manifest,policy,now,head)
    manifest=execution_contract(manifest,policy)
    current=gh('actions/runs/'+os.environ['GITHUB_RUN_ID'])
    if current['run_attempt']!=1 or current['head_branch']!='main' or current['head_sha']!=head:
        raise ValueError('Invalid current historical execution')
    ci=gh('actions/workflows/test.yml/runs?branch=main&status=success&head_sha='+head+'&per_page=1')['workflow_runs']
    if not ci or ci[0]['head_sha']!=head or ci[0]['head_branch']!='main':raise ValueError('Main CI proof missing')
    runs=[]
    latest_receipt_id=None
    if policy.get('execution_addendum_sha256'):
        since=policy['resume_from']['operation_started_at'] if policy.get('execution_addendum_path') in {BILLING_CONTEXT_ADDENDUM,BILLING_ADDENDUM,RETRY_ADDENDUM,CACHE_ADDENDUM,EXT_ADDENDUM,FINAL_ADDENDUM,WAITING_ADDENDUM,EVIDENCE_ADDENDUM,CI_RESUME_ADDENDUM,PAYMENT_ADDENDUM} else policy['not_before']
        all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+since,'workflow_runs')
        chain=immediate_runs(policy,all_runs,current,os.getenv('HISTORY_PARENT',''))
        if policy.get('execution_addendum_path') in {BILLING_CONTEXT_ADDENDUM,BILLING_ADDENDUM,RETRY_ADDENDUM,CACHE_ADDENDUM,EXT_ADDENDUM,FINAL_ADDENDUM,WAITING_ADDENDUM,EVIDENCE_ADDENDUM,CI_RESUME_ADDENDUM,PAYMENT_ADDENDUM}:
            checkpoint=str(billing_addendum(policy)['cumulative_run']['id']) if policy['execution_addendum_path'] in BILLING_ADDENDA else retry_resume.addendum()['resume_from']['run_id'] if policy['execution_addendum_path']==RETRY_ADDENDUM else WAITING_PARENT if policy['execution_addendum_path'] in {WAITING_ADDENDUM,EVIDENCE_ADDENDUM,CI_RESUME_ADDENDUM,PAYMENT_ADDENDUM} else FINAL_PARENT if policy['execution_addendum_path']==FINAL_ADDENDUM else EXT_PARENT if policy['execution_addendum_path']==EXT_ADDENDUM else CACHE_WITNESS
            parent=chain[-2] if len(chain)>1 else next(r for r in all_runs if str(r['id'])==checkpoint)
            transient={'artifact_inventory':{},'current_run':current} if policy['execution_addendum_path'] in BILLING_ADDENDA else {}
            if transient:_admission_jobs.set({'verified_runs':{},'jobs':{},**transient})
            cached_record=load_receipt(str(parent['id']))
            witness_policy=(evidence_addendum()['prior_policy'] if policy['execution_addendum_path'] in {EVIDENCE_ADDENDUM,CI_RESUME_ADDENDUM,PAYMENT_ADDENDUM} and len(chain)==1 else policy)
            cache=admission_job_witness(cached_record,parent,witness_policy,all_runs)
            cache.update(transient)
            if policy['execution_addendum_path']==EVIDENCE_ADDENDUM:cache['preparation_ci']=evidence_ci_cache()
            elif policy['execution_addendum_path'] in {BILLING_CONTEXT_ADDENDUM,BILLING_ADDENDUM,RETRY_ADDENDUM,CI_RESUME_ADDENDUM,PAYMENT_ADDENDUM}:cache['preparation_ci']=ci_resume_ci_cache()
            _admission_jobs.set(cache)
            if policy['execution_addendum_path'] in BILLING_ADDENDA:
                if len(chain)>1 and ('billing_cache' not in cache or 'execution_checkpoint' not in cache):raise ValueError('Required continuation evidence missing')
                billing=validate_billing_cache(deepcopy(cache.get('billing_cache',billing_addendum(policy)['billing_seed'])))
                validate_billing_seed(billing,policy)
                _billing_jobs.set(billing)
        manifest=resume_budget(manifest,policy,chain[0]['created_at'],all_runs=all_runs)
        active=monitoring_runs(parallel=True) if policy.get('execution_addendum_path') in BILLING_ADDENDA else monitoring_runs()
        check_monitoring(active,current['id'],now,entry=True)
        runs=[r for r in all_runs if chain[0]['created_at']<=r['created_at']<=current['created_at'] and r['id']!=current['id']]
        latest_receipt_id=str(chain[-2]['id']) if len(chain)>1 else None
    else:
        runs=[r for r in pages('actions/workflows/foundation.yml/runs?branch=main','workflow_runs')
              if instant(policy['not_before'])<=instant(r['created_at'])<=instant(current['created_at']) and r['id']!=current['id']]
    latest=max(runs,key=lambda r:(r['created_at'],r['id'])) if runs else None
    if latest_receipt_id:latest=next(r for r in runs if str(r['id'])==latest_receipt_id)
    receipts={str(latest['id']):admission_receipt(str(latest['id']))} if latest else {}
    if latest and receipts[str(latest['id'])].get('state') in {'STOP','COMPLETE','PARTIAL'}:
        raise HistoryTerminal(receipts[str(latest['id'])]['state'],receipts[str(latest['id'])].get('approved_jobs',{}),receipts[str(latest['id'])].get('input_holds',{}))
    jobs=completed_job_reads(runs)
    if policy.get('execution_addendum_sha256') and latest:
        record=receipts[str(latest['id'])]
        if not continuation_ready(record,manifest,policy):raise ValueError('No productive parent')
        if record.get('execution_addendum_sha256')!=policy['execution_addendum_sha256'] or record.get('operation_id')!=policy['operation_id']:raise ValueError('Parent execution contract mismatch')
    approved,deferred,spent,parent,lineage=reconcile(manifest,policy,runs,receipts,jobs,latest_receipt_id=latest_receipt_id)
    repair_witness=manifest.pop('_repair_witness',{})
    verified_resume_runs=manifest.pop('_verified_resume_runs',[])
    if repair_witness and latest_receipt_id is None:
        approved=repair_witness['approved_jobs'];deferred=repair_witness['deferred']
    # Require the latest normal backup, including its successful actual restore
    # step. No additional backup/restore workflow is dispatched by this guard.
    backup=verified_backup(now)
    if policy.get('manifest_path')==RESUME_MANIFEST and latest_receipt_id is None:
        fresh=(_admission_jobs.get() or {}).get('fresh_backup_run')
        resume_activation_backup(policy,fresh if fresh is not None else gh('actions/runs/'+backup))
    history=History(manifest,policy,approved,deferred,spent,parent,backup,lineage)
    witness=receipts.get(latest_receipt_id or parent,{}) or repair_witness
    history.retained=set(witness.get('retained_valid',[]))|set(witness.get('completed_this_cycle',[]))
    history.reconciled_effects=manifest.pop('_reconciled_effects',witness.get('independently_reconciled_effects',[]))
    history.retained.update(history.reconciled_effects)
    history.enqueued=set(witness.get('enqueued_valid',[]))|set(witness.get('seeded_this_cycle',[]))
    history.initial_deferred=set(history.deferred)
    history.input_holds=witness.get('input_holds',{})
    history.previous_empty=(witness.get('retry_wait') or {}).get('empty_cycles',0)
    history.parent_retry_wait=witness.get('retry_wait')
    history.source_retry_attempted=set(witness.get('source_retry_attempted',[]))
    history.source_retry_evidence=list(witness.get('source_retry_evidence',[]))
    if not history.retained<=set(approved):raise ValueError('Invalid retained-job witness')
    if policy.get('execution_addendum_path') in {BILLING_CONTEXT_ADDENDUM,BILLING_ADDENDUM,RETRY_ADDENDUM,CYCLE_TIME_ADDENDUM,RECONCILIATION_ADDENDUM,TRANSPORT_ADDENDUM,CONTINUATION_ADDENDUM,ADMISSION_ADDENDUM,SETUP_ADDENDUM,CACHE_ADDENDUM,EXT_ADDENDUM,FINAL_ADDENDUM,WAITING_ADDENDUM,EVIDENCE_ADDENDUM,CI_RESUME_ADDENDUM,PAYMENT_ADDENDUM}:
        bind_cycle_budget(history,pages('actions/runs/'+str(current['id'])+'/jobs?filter=all','jobs'))
    if (manifest.get('selection_mode')=='bounded_snapshot_v2' and policy.get('execution_addendum_sha256')
        and (verified_resume_runs or not policy.get('resume_from'))):
        history.continuation_context_sha256=save_continuation_context(
            policy,history.manifest,current,verified_resume_runs+runs,receipts,jobs)
    return history


def run_witness(run):
    # A completed run's artifacts/job costs can be reused in THIS job only if
    # a fresh, fully paginated run list proves no rerun or metadata change.
    return {k:run.get(k) for k in ('id','run_attempt','head_sha','head_branch','path',
        'created_at','updated_at','status','conclusion','display_title')}


def save_continuation_context(policy,manifest,current,runs,receipts,jobs):
    proof=dict(schema_version=1,run_id=str(current['id']),run_attempt=current['run_attempt'],
        head=current['head_sha'],policy_sha256=digest(policy),manifest=manifest,
        created_at=datetime.now(timezone.utc).isoformat(),
        verified_runs={str(r['id']):run_witness(r) for r in runs},
        receipt_sha256={k:digest(v) for k,v in receipts.items()},
        # Do not recursively embed the preceding cycle's own admission proof.
        # Retain its original artifact hash and all reconciliation fields.
        receipts={k:{field:value for field,value in v.items() if field!='continuation_preflight_proof'}
                  for k,v in receipts.items()},jobs=deepcopy((_admission_jobs.get() or {}).get('jobs',{}))|jobs)
    if _billing_jobs.get() is not None:proof['billing_cache']=deepcopy(validate_billing_cache(_billing_jobs.get()))
    if (_admission_jobs.get() or {}).get('execution_checkpoint') is not None:proof['execution_checkpoint']=deepcopy(_admission_jobs.get()['execution_checkpoint'])
    path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-history-preflight.json'
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(proof,sort_keys=True,ensure_ascii=False),encoding='utf8');tmp.replace(path)
    return digest(proof)


def continuation_context(policy,current,runs,record,now):
    expected=record.get('continuation_preflight_sha256')
    if not expected:return None  # older receipts still require full verification
    path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-history-preflight.json'
    proof=json.loads(path.read_text(encoding='utf8'))
    if (proof!=record.get('continuation_preflight_proof')
        or digest(proof)!=expected or proof.get('schema_version')!=1
        or proof.get('run_id')!=str(current['id']) or proof.get('run_attempt')!=current['run_attempt']
        or proof.get('head')!=current['head_sha'] or proof.get('policy_sha256')!=digest(policy)
        or not 0<=(now-instant(proof['created_at'])).total_seconds()<=360):
        raise ValueError('Invalid same-cycle continuation proof')
    if policy.get('execution_addendum_path') in BILLING_ADDENDA:
        if proof.get('execution_checkpoint')!=billing_addendum(policy)['execution_checkpoint']:raise ValueError('Required execution checkpoint missing/changed')
        validate_billing_seed(validate_billing_cache(proof.get('billing_cache')),policy)
    before={str(r['id']):run_witness(r) for r in runs if r['id']!=current['id'] and r['created_at']<=current['created_at']}
    if before!=proof['verified_runs'] or any(r['status']!='completed' for r in before.values()):
        raise ValueError('Completed historical evidence changed since admission')
    # Receipt cost/lineage is reconciled below using the validated job records.
    # No cached backup, lease, active-run list, current job cost or POST result.
    return proof


def bind_cycle_budget(history,jobs,now=None,clock=time.monotonic):
    """One absolute job clock, never reset after setup, selection or processing."""
    billed=[j for j in jobs if j.get('conclusion')!='skipped']
    if (len(billed)!=1 or billed[0]['name']!='foundation'
            or 'ubuntu-latest' not in billed[0].get('labels',[])):
        raise ValueError('Unverified historical job clock')
    elapsed=((now or datetime.now(timezone.utc))-instant(billed[0]['started_at'])).total_seconds()
    if elapsed<0:raise ValueError('Invalid historical job clock')
    origin=clock()-elapsed
    history.work_deadline=origin+CYCLE_WORK_SECONDS
    history.receipt_deadline=origin+CYCLE_RECEIPT_SECONDS
    history.job_started_at=billed[0]['started_at']

def current_ids(store,rows,now):
    """Existing recent-document/PN signals and periodic checks, not enqueue age."""
    cutoff=(instant(now)-timedelta(days=7)).date().isoformat()
    recent=lambda v:bool(v and cutoff<=v[:10]<=now[:10])
    documents=store.read('psp_documents?select=id,published_on,metadata_hash')
    docs={d['id'] for d in documents if recent(d.get('published_on'))}
    # New attachments/byte revisions of OLD documents have canonical publication
    # evidence. Merely extracting old text today must not promote history.
    epoch=getattr(store,'history_epoch',now)
    fresh=lambda value:bool(value and instant(value)>=instant(epoch) and recent(value))
    changed={e['id'] for e in store.read('psp_parliamentary_events?select=id,first_detected_at,metadata&change_type=eq.document_publication')
             if fresh(e.get('first_detected_at')) and any(e.get('metadata',{}).get('evidence',{}).get(k) for k in ('files','content_sha256'))}
    changed_docs={r['document_id'] for r in store.read('psp_event_documents?select=event_id,document_id') if r['event_id'] in changed}
    docs.update(changed_docs)
    docs.update(a['document_id'] for a in store.read('psp_amendments?select=document_id,submitted_at,submitted_on') if recent(a.get('submitted_at')) or recent(a.get('submitted_on')))
    cases=set(getattr(store,'priority_discovery_cases',set()))
    case_rows=store.read('psp_cases?select=id,metadata_hash,first_detected_at,registry_history:source_metadata->registry_history')
    cases.update(c['id'] for c in case_rows if fresh(c.get('first_detected_at')) or
                 any(recent(e.get('date')) for e in c.get('registry_history') or []))
    entities={r['id']:r for r in documents+case_rows}
    urgent=set();maintenance=set()
    for j in rows:
        reason=(j.get('payload') or {}).get('reason')
        periodic=reason in {'bounded_active_case_watchdog','bounded_content_hash_watchdog'} or j['job_type']=='revalidate_document'
        entity=entities.get(j.get('document_id') or j.get('case_id'),{})
        new_context=(j['job_type'] in {'discover_case','discover_document'} and not periodic and
                     fresh(j.get('enqueued_at')) and j.get('input_version') is not None and j.get('input_version')==entity.get('metadata_hash'))
        durable_regular=getattr(store,'regular_input_priority',False) and (j.get('payload') or {}).get('origin')=='regular_sync'
        if ((j.get('document_id') in docs and (not periodic or j.get('document_id') in changed_docs))
            or j['job_type']=='discover_case' and j.get('case_id') in cases and not periodic
            or j['job_type']=='discover_debate' and recent((j.get('payload') or {}).get('occurred_on')) or new_context or durable_regular):urgent.add(j['id'])
        elif periodic:maintenance.add(j['id'])
    store.history_urgent_ids=urgent
    return urgent|maintenance

class History:
    def __init__(self,manifest,policy,approved,deferred,spent,parent,backup,lineage=None):
        self.manifest,self.policy=manifest,policy
        self.approved=deepcopy(approved);self.deferred=set(deferred)|set(manifest.get('held_root_job_ids',[]));self.spent=spent
        validate_descendants(manifest,self.approved)
        self.parent,self.backup=parent,backup;self.completed=set();self.active=None;self.state='WAITING'
        self.lineage=lineage or []
        self.preflight_passed=False
        self.retained=set()
        self.input_holds={}
        self.previous_empty=0;self.source_retry_attempted=set();self.source_retry_evidence=[]
        self.seeded=[]
        self.enqueue_unconfirmed=False
        self.enqueued=set();self.initial_deferred=set(self.deferred)
    def seed_missing(self,store):
        """Only explicit, standard deterministic queue identities in the manifest."""
        seeds=[s for i,s in self.approved.items() if s.get('enqueue_job') and i not in self.enqueued|self.deferred|self.retained][:8]
        tasks=[];exhausted=False
        for spec in seeds:
            identity=spec['job_id'];j=spec['enqueue_job']
            if (j['id']!=identity or identity!=stable_key('psp:job','document' if spec.get('document_id') else 'case',
                    spec.get('document_id') or spec['case_id'],spec['job_type'],spec['input_version'])
                or any(j.get(k)!=spec.get(k) for k in ('job_type','document_id','input_version'))
                or j.get('state')!='pending' or j.get('attempts')!=0
                or any(j.get(k) is not None for k in ('lease_owner','lease_until','completed_at'))):
                raise ValueError('Unapproved historical queue identity')
            try:
                existing=store.by_ids('psp_processing_jobs',[identity])
                if existing:self.enqueued.add(identity);continue
                entity=store.one('psp_documents',spec['document_id']) if spec.get('document_id') else store.one('psp_cases',spec['case_id'])
                if entity['metadata_hash']!=spec['entity_metadata_hash'] or source_binding(entity)!=spec['source_binding']:
                    self.hold_input(identity,entity);continue
                # Never create a parallel unfinished job for the same operation/input.
                rows=store.rows('psp_processing_jobs','document_id' if spec.get('document_id') else 'case_id',spec.get('document_id') or spec['case_id'])
            except SelectionReadBudgetExhausted:
                exhausted=True
                break # This incomplete candidate is not queued, held or completed.
            if any(r['job_type']==j['job_type'] and r['state']!='completed' and r['input_version']==j['input_version'] for r in rows):
                raise ValueError('Conflicting historical queue identity')
            tasks.append(j)
        if tasks:
            try:
                answer=store.rpc('psp_apply_discovery',{'p_payload':{'psp_processing_jobs':tasks}})
                if type(answer) is not int or answer!=len(tasks):raise ValueError('Unconfirmed historical enqueue')
            except Exception:
                self.enqueue_unconfirmed=True;self.state='STOP'
                raise
            self.seeded=[j['id'] for j in tasks];self.enqueued.update(self.seeded)
        return not exhausted # Only fully validated tasks reached the atomic RPC.
    def hold_input(self,identity,entity):
        self.deferred.add(identity)
        prior=self.approved[identity]
        self.input_holds[identity]=dict(reason='input_revision_changed_before_claim',
            observed_metadata_hash=entity.get('metadata_hash'),observed_source_binding=source_binding(entity),
            metadata_changed=entity.get('metadata_hash')!=prior['entity_metadata_hash'],
            source_binding_changed=source_binding(entity)!=prior['source_binding'],
            content_change='NOT_ESTABLISHED_BY_METADATA')
    def preflight(self,store,now):
        if self.preflight_passed:return
        rows=store.by_ids('psp_processing_jobs',self.approved)
        if {r['id'] for r in rows}!=set(self.approved):raise ValueError('Missing historical job')
        docs=store.by_ids('psp_documents',{s['document_id'] for s in self.approved.values() if s.get('document_id')})
        cases=store.by_ids('psp_cases',{s['case_id'] for s in self.approved.values()})
        entities={r['id']:r for r in docs+cases}
        for row in rows:
            if row['state']=='completed':continue
            if row['id'] in self.deferred:continue
            spec=self.approved[row['id']];entity=entities.get(spec.get('document_id') or spec['case_id'])
            if not entity or row['input_version']!=spec['input_version']:raise ValueError('Historical job identity/input mutation')
            if entity['metadata_hash']!=spec['entity_metadata_hash'] or source_binding(entity)!=spec['source_binding']:
                self.hold_input(row['id'],entity)
        if any(instant(j['lease_until'])>instant(now) for j in store.read('psp_processing_jobs?select=lease_until&state=eq.running') if j.get('lease_until')):
            raise ValueError('Conflicting historical running job')
        self.preflight_passed=True
    def check(self,store,current,*,light=False):
        spec=self.approved[current['id']]
        if current.get('document_id') in self.manifest.get('preserved_held_document_ids',[]):raise ValueError('Protected historical document')
        permitted=TYPES|{'revalidate_document'} if self.manifest.get('selection_mode')=='bounded_snapshot_v2' else TYPES
        if (current['job_type'] not in permitted or current['job_type']!=spec['job_type'] or current['input_version']!=spec['input_version']
            or current.get('document_id')!=spec.get('document_id')):
            raise ValueError('Historical job identity/version drift')
        for key in ('url','version_id','document_metadata_hash','case_metadata_hash','reason'):
            if (current.get('payload') or {}).get(key)!=(spec.get('payload') or {}).get(key):raise ValueError('Historical source binding drift')
        doc=store.one('psp_documents',current['document_id']) if current.get('document_id') else None
        case=store.one('psp_cases',doc['case_id'] if doc else current['case_id'])
        if case['id']!=spec['case_id'] or case['processing_scope']!='active' or case['id'] in STOPPED_DISCOVERY_CASES:
            raise ValueError('Protected/outside historical scope')
        entity=doc or case
        if entity['metadata_hash']!=spec['entity_metadata_hash'] or source_binding(entity)!=spec['source_binding']:raise InputRevisionChanged('Historical entity revision drift')
        if current['job_type']=='interpret_document' and not light:
            vid=current['payload']['version_id']
            if vid in HELD_INTERPRETATION_VERSIONS:raise ValueError('Historical HOLD')
            v=store.one('psp_document_versions',vid)
            if v['document_id']!=doc['id'] or v['extraction_state']!='read' or not v.get('extracted_text') or v['content_sha256']!=spec['content_sha256']:
                raise ValueError('Historical content/hash drift')
            links=store.rows('psp_source_links','version_id',vid)
            if not any(store.one('psp_source_references',r['source_id']).get('source_metadata',{}).get('content_sha256')==v['content_sha256'] for r in links):
                raise ValueError('Historical source provenance missing')
        return case,doc
    def bounded_selector(self,store,now):
        """One <=32 identity window, native eligibility, no whole-frontier scan.

        A cycle-local visited set also covers empty claims/source failures. The
        cumulative receipt retains confirmed completions, valid work and drift;
        source retry deadlines are always rechecked by native eligibility.
        """
        visited=set();window=[]
        def scope_ids():
            nonlocal window
            readmit=({v['job_id'] for v in retry_resume.addendum()['source_retry_candidates']}-self.source_retry_attempted-set(self.input_holds) if self.policy.get('execution_addendum_path') in {RETRY_ADDENDUM,*BILLING_ADDENDA} else set())
            excluded=visited|(self.deferred-readmit)|self.retained|self.completed|set(self.manifest.get('preserved_held_job_ids',[]))
            pending=[s for i,s in self.approved.items() if i not in excluded and (not s.get('enqueue_job') or i in self.enqueued)]
            # New PN descendants inherit their parent's current lane; rotation
            # between job types keeps discovery from starving content.
            lanes={k:[] for k in ('interpret_document','extract_document','revalidate_document','discover_document','discover_case')}
            pending.sort(key=lambda s:(s.get('lane')!='current_monitoring',s.get('available_at',''),s['job_id']))
            urgent=[s['job_id'] for s in pending if s.get('lane')=='current_monitoring']
            for s in pending:
                if s.get('lane')!='current_monitoring':lanes[s['job_type']].append(s['job_id'])
            ordered=list(urgent)
            while any(lanes.values()) and len(ordered)<32:
                for lane in lanes.values():
                    if lane:ordered.append(lane.pop(0))
            window=ordered[:32]
            return window
        def select(eligible):
            if self.state=='STOP':return []
            skipped=set(window)-set(eligible)
            visited.update(skipped)
            if skipped:
                # Native eligibility deliberately omits stale case revisions.
                # Record their evidence, rather than silently losing them from
                # the final inventory or scanning them again next cycle.
                rows=store.by_ids('psp_processing_jobs',skipped)
                cases={c['id']:c for c in store.by_ids('psp_cases',
                    {r['case_id'] for r in rows if r['job_type']=='discover_case' and r.get('case_id')})}
                for row in rows:
                    spec=self.approved[row['id']]
                    if row['input_version']!=spec['input_version'] or row['job_type']!=spec['job_type']:
                        raise ValueError('Historical ineligible identity mutated')
                    if row['state']=='completed':self.retained.add(row['id'])
                    elif row['state']=='blocked':self.deferred.add(row['id'])
                    elif row['job_type']=='discover_case':
                        entity=cases[row['case_id']]
                        if entity['metadata_hash']!=spec['entity_metadata_hash'] or source_binding(entity)!=spec['source_binding']:
                            self.hold_input(row['id'],entity)
            for identity in eligible:
                visited.add(identity)
                current=store.one('psp_processing_jobs',identity)
                if current['state']=='completed':self.retained.add(identity);continue
                try:self.check(store,current,light=True)
                except InputRevisionChanged:
                    e=store.one('psp_documents',current['document_id']) if current.get('document_id') else store.one('psp_cases',current['case_id'])
                    self.hold_input(identity,e);continue
                if identity in self.deferred:
                    if not retry_resume.admit_source(self,store,identity,self.retry_fetch,now()):continue
                if current['job_type']=='interpret_document':
                    v=store.one('psp_document_versions',current['payload']['version_id'])
                    if v['document_id']!=current['document_id'] or v['content_sha256']!=self.approved[identity]['content_sha256'] or v['extraction_state']!='read':
                        raise ValueError('Historical interpretation input/hash drift')
                    if v.get('metadata',{}).get('interpreter_version'):
                        self.retained.add(identity);continue # valid stored interpretation, not an upgrade campaign
                return [identity]
            if scope_ids():
                return select(store.eligible_for_ids(TYPES|{'revalidate_document'},now(),window))
            return []
        select.scope_ids=scope_ids
        return select
    def select(self,store,types,now):
        rows=store.read('psp_processing_jobs?select=id,case_id,document_id,job_type,input_version,enqueued_at,payload')
        current=current_ids(store,rows,now)
        # Store.eligible and the worker still enforce availability, stale
        # revisions, retry, STOP/HOLD and atomic scoped claims.
        ordered=[i for i in store.eligible(types,now) if i not in self.manifest.get('preserved_held_job_ids',[])]
        if self.state=='STOP':return [i for i in ordered if i in current and i not in self.approved]
        ready=[i for i in ordered if i in current and i not in self.deferred and i not in self.retained]
        urgent=[i for i in ready if i in getattr(store,'history_urgent_ids',set())]
        historical=[i for i in ordered if i in self.approved and i not in self.deferred and i not in self.retained]
        selected=urgent or (ready if ready and (getattr(store,'current_priority_turn',0)%4!=3 or not historical) else historical)
        if not ready:self.preflight(store,now)
        for i in selected:
            if i in self.deferred:continue
            if i not in self.approved:return [i]
            self.preflight(store,now);j=store.one('psp_processing_jobs',i)
            if i in self.deferred:continue
            try:self.check(store,j)
            except InputRevisionChanged:
                entity=store.one('psp_documents',j['document_id']) if j.get('document_id') else store.one('psp_cases',j['case_id'])
                self.hold_input(i,entity);continue
            valid=False
            if j['job_type']=='interpret_document':
                from amendment_interpretation import VERSION
                valid=store.one('psp_document_versions',j['payload']['version_id']).get('metadata',{}).get('interpreter_version')==VERSION
            elif j['job_type']=='extract_document':
                valid=any(v['extraction_state']=='read' and j['input_version'] in [v['metadata'].get('input_version'),*v['metadata'].get('input_versions',[])] for v in store.rows('psp_document_versions','document_id',j['document_id']))
            if valid:self.retained.add(i)
            else:return [i]
        if ready and all(i in self.retained or i in self.deferred for i in ready):return self.select(store,types,now)
        return []
    def wrap(self,worker):
        if self.policy.get('execution_addendum_path') in {RETRY_ADDENDUM,*BILLING_ADDENDA}:
            retry_resume.wait_in_existing_worker(self,worker,time.monotonic,time.sleep,worker.now)
        self.retry_fetch=worker.get
        store=worker.store;original=store.rpc
        def rpc(name,args):
            if self.active and name=='psp_claim_scoped_job':raise ValueError('Nested historical claim')
            children=[]
            if self.active and name in {'psp_apply_processing','psp_apply_processing_v2','psp_apply_processing_delta'}:
                if args['p_job']!=self.active['id']:raise ValueError('Historical write job mismatch')
                try:
                    payload=args['p_payload'];case=self.approved[self.active['id']]['case_id']
                    if self.manifest.get('selection_mode')=='bounded_snapshot_v2' and 'psp_processing_jobs' in payload:
                        payload['psp_processing_jobs']=[j for j in payload['psp_processing_jobs']
                            if j.get('document_id') not in self.manifest.get('preserved_held_document_ids',[])
                            and not (j['job_type']=='interpret_document' and j.get('payload',{}).get('version_id') in HELD_INTERPRETATION_VERSIONS)]
                    for table in ('psp_documents','psp_amendments','psp_event_cases'):
                        if any(r.get('case_id')!=case for r in payload.get(table,[])):raise ValueError('Cross-case historical payload')
                    for delta in payload.get('psp_amendment_metadata_deltas',[]):
                        if set(delta.get('changes',{}))-{'result_checks','description','source_url','interpretation_state','relevance'} or delta.get('audit_append'):
                            raise ValueError('Historical result reconstruction forbidden')
                    documents={d['id']:d for d in payload.get('psp_documents',[])}
                    versions={v['id']:v for v in payload.get('psp_document_versions',[])}
                    for child in payload.get('psp_processing_jobs',[]):
                        if child['job_type'] not in set(self.manifest['allowed_descendants']['job_types']):continue
                        if child['id'] in self.manifest.get('preserved_held_job_ids',[]):continue
                        d=documents.get(child['document_id']) or store.one('psp_documents',child['document_id'])
                        if d['case_id']!=case:raise ValueError('Cross-case historical child')
                        spec=dict(job_id=child['id'],job_type=child['job_type'],case_id=case,document_id=d['id'],input_version=child['input_version'],payload=deepcopy(child.get('payload',{})),entity_metadata_hash=d['metadata_hash'],source_binding=source_binding(d),parent_job_id=self.active['id'])
                        if self.manifest.get('selection_mode')=='bounded_snapshot_v2':
                            cutoff=(instant(worker.now())-timedelta(days=7)).date().isoformat()
                            recent_pn=any(a.get('document_id')==d['id'] and any(
                                value and cutoff<=value[:10]<=worker.now()[:10]
                                for value in (a.get('submitted_at'),a.get('submitted_on')))
                                for a in payload.get('psp_amendments',[]))
                            spec['lane']='current_monitoring' if recent_pn else self.approved[self.active['id']].get('lane','older_completion')
                        if child['job_type']=='interpret_document':
                            v=versions.get(child['payload']['version_id']) or store.one('psp_document_versions',child['payload']['version_id'])
                            if v['document_id']!=d['id'] or v['extraction_state']!='read':raise ValueError('Invalid historical child version')
                            spec['content_sha256']=v['content_sha256']
                        children.append(spec)
                    validate_descendants(self.manifest,{**self.approved,**{s['job_id']:s for s in children if s['job_id'] not in self.approved}})
                    for child in children:
                        old=self.approved.get(child['job_id'])
                        if old and any(old.get(k)!=child.get(k) for k in ('job_type','document_id','case_id','input_version','entity_metadata_hash')):
                            raise ValueError('Conflicting historical child identity')
                except SelectionReadBudgetExhausted as exc:
                    # This wrapper has not called the mutating transport yet.
                    # Do not mislabel a known read-only expiry as ambiguous RPC.
                    exc.foundation_write_not_started=True
                    raise
            result=original(name,args)
            if self.active and name in {'psp_apply_processing','psp_apply_processing_v2','psp_apply_processing_delta'}:
                if result is not True:raise ValueError('Unconfirmed historical RPC')
                for child in children:
                    old=self.approved.get(child['job_id'])
                    if old and any(old.get(k)!=child.get(k) for k in ('job_type','document_id','case_id','input_version','entity_metadata_hash')):
                        raise ValueError('Conflicting historical child identity')
                    if not old:self.approved[child['job_id']]=child
                if args.get('p_finish',True):self.completed.add(self.active['id']);self.state='READY'
            return result
        store.rpc=rpc
        for kind in TYPES|({'revalidate_document'} if self.manifest.get('selection_mode')=='bounded_snapshot_v2' else set()):
            handler=getattr(worker,kind)
            def guarded(current,handler=handler):
                if current['id'] not in self.approved:return handler(current)  # regular current-monitoring lane only
                self.check(store,current);self.active=current
                old=(worker.page_ocr,worker.ocr,worker.result_reconstruction,getattr(worker,'ocr_forbidden',False),getattr(worker,'history_content_only',False))
                worker.page_ocr=None;worker.ocr=None
                worker.ocr_forbidden=True
                worker.history_content_only=True
                if current['job_type']=='interpret_document':worker.result_reconstruction=False
                try:return handler(current)
                finally:self.active=None;worker.page_ocr,worker.ocr,worker.result_reconstruction,worker.ocr_forbidden,worker.history_content_only=old
            setattr(worker,kind,guarded)
    def receipt(self,result,lease_released,store):
        context=None
        if getattr(self,'continuation_context_sha256',None):
            context=json.loads((Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-history-preflight.json').read_text(encoding='utf8'))
            if digest(context)!=self.continuation_context_sha256:self.state='STOP'
        processing=result.get('diagnostics',{}).get('runtime',{}).get('processing',{})
        # Preserve native retry/backoff for transient transport and exhausted
        # capacity. Only authoritative missing-source responses are quarantined;
        # OCR/size/HOLD already remain blocked by the existing queue contract.
        bounded=self.manifest.get('selection_mode')=='bounded_snapshot_v2'
        missing_sources={'HTTP_404','HTTP_410'}|({'SourceUnavailable','SourceRejected','Timeout','ConnectionError','HTTP_403'} if bounded else set())
        self.deferred.update(f['job_id'] for f in processing.get('failed_sources',[])
                             if f['job_id'] in self.approved and f['reason'] in missing_sources)
        confirmed=not self.enqueue_unconfirmed and all(w.get('confirmed') is True for w in result.get('processing_writes',[]))
        if result.get('status')=='failed' or result.get('cleanup_errors') or not confirmed or not lease_released:self.state='STOP'
        if self.state!='STOP':
            # Every approved identity remains checked; payloads/source text are
            # irrelevant to this final state reconciliation and can be huge.
            rows=store.job_states(self.approved) if bounded else store.by_ids('psp_processing_jobs',self.approved)
            planned={i for i,s in self.approved.items() if s.get('enqueue_job') and i not in self.enqueued}
            if {r['id'] for r in rows}|planned!=set(self.approved):self.state='STOP'
            elif bounded:
                self.retained.update(r['id'] for r in rows if r['state']=='completed')
                self.deferred.update(r['id'] for r in rows if r['state']=='blocked')
                if self.deferred-self.initial_deferred and self.state=='WAITING':self.state='READY'
            if self.state!='STOP' and not planned and all(r['state']=='completed' or r['id'] in self.deferred or r['state']=='blocked' or r['id'] in self.retained for r in rows):
                self.state='PARTIAL' if self.deferred or any(r['state']=='blocked' for r in rows) else 'COMPLETE'
        retry_wait=None
        if self.policy.get('execution_addendum_path') in {RETRY_ADDENDUM,*BILLING_ADDENDA} and self.state=='WAITING' and not self.completed:
            candidates=set(self.approved)-self.deferred-self.retained
            rows=store.by_ids('psp_processing_jobs',candidates) if candidates else []
            retry_wait=retry_resume.retry_witness(rows,self.approved,self.deferred|set(self.input_holds),datetime.now(timezone.utc),instant,self.previous_empty)
        return dict(retry_wait=retry_wait,source_retry_attempted=sorted(self.source_retry_attempted),source_retry_evidence=self.source_retry_evidence,continuation_preflight_proof=context,continuation_preflight_sha256=getattr(self,'continuation_context_sha256',None),independently_reconciled_effects=sorted(getattr(self,'reconciled_effects',[])),schema_version=1,run_id=os.environ['GITHUB_RUN_ID'],manifest_sha256=self.policy['manifest_sha256'],execution_addendum_sha256=self.policy.get('execution_addendum_sha256'),operation_id=self.policy.get('operation_id'),parent_run_id=self.parent,lineage=self.lineage,state=self.state,approved_jobs=self.approved,deferred=sorted(self.deferred),input_holds=self.input_holds,retained_valid=sorted(self.retained),enqueued_valid=sorted(self.enqueued),seeded_this_cycle=self.seeded,resolved_this_cycle=sorted(self.deferred-self.initial_deferred) if bounded else [],completed_this_cycle=sorted(self.completed),confirmed_prior_minutes=self.spent,reserved_this_cycle_minutes=RESERVE,remaining_after_reservation=self.manifest['budget']['max_billed_actions_minutes']-self.spent-RESERVE,backup_run=self.backup,rpc_confirmed=confirmed,lease_released=lease_released)

def save_receipt(value):
    path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-history.json'
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,sort_keys=True,ensure_ascii=False),encoding='utf8');tmp.replace(path)

def receipt_progress(record,manifest):
    return bool(record.get('completed_this_cycle') or manifest.get('selection_mode')=='bounded_snapshot_v2' and record.get('resolved_this_cycle'))

def continuation_ready(record,manifest,policy):
    return (record.get('state')=='READY' and receipt_progress(record,manifest) or policy.get('execution_addendum_path') in {RETRY_ADDENDUM,*BILLING_ADDENDA} and retry_resume.valid_retry_witness(record,instant))

def productive_receipt(record,manifest,policy):
    if (not continuation_ready(record,manifest,policy)
        or record.get('rpc_confirmed') is not True or record.get('lease_released') is not True
        or record.get('manifest_sha256')!=policy['manifest_sha256']
        or record.get('execution_addendum_sha256')!=policy['execution_addendum_sha256']
        or record.get('operation_id')!=policy['operation_id']):raise ValueError('Missing productive confirmed receipt')
    approved=record['approved_jobs']
    if not set(record.get('resolved_this_cycle',[]))<=set(record.get('deferred',[]))&set(approved):raise ValueError('Unproven exception progress')
    if not set(record['completed_this_cycle'])<=set(approved):raise ValueError('Unapproved progress')
    for spec in manifest['conditional_source_validation_jobs']:
        if approved.get(spec['job_id'])!=spec:raise ValueError('Receipt root drift')
    validate_descendants(manifest,approved)

def successor_budget(manifest,policy,current,prior,record,jobs,now):
    """Completed runs are exact; current6m job is covered by its hard8m reserve.

    Next worker MUST wait for current to finish and verify its exact cost.
    No pending/unknown prior cost is ever replaced by a guess.
    """
    if current['run_attempt']!=1 or current['head_sha']!=policy['execution_commit'] or current['head_branch']!='main':raise ValueError('Invalid dispatching run')
    active=jobs[str(current['id'])]
    billed=[j for j in active if j.get('conclusion')!='skipped']
    if len(billed)!=1 or billed[0]['name']!='foundation' or 'ubuntu-latest' not in billed[0].get('labels',[]):raise ValueError('Unapproved dispatch job cost')
    elapsed=(now-instant(billed[0]['started_at'])).total_seconds()
    if not 0<=elapsed<=300:raise ValueError('No safe dispatch time reserve')
    spent=manifest['budget']['preparation_ci_minutes_reserved_conservatively']+sum(cost(r,jobs[str(r['id'])]) for r in prior)
    if spent+2*RESERVE>manifest['budget']['max_billed_actions_minutes'] or len(prior)+2>manifest['budget']['max_cycles']:
        raise ValueError('No funded successor reservation')
    return spent

def check_dispatch_leases():
    # Existing exclusive DB lease is probed and confirmed released. No new lock
    # or table; another writer can still win afterward, and successor then stops.
    import uuid
    owner=str(uuid.uuid4())
    if _deadline is not None and time.monotonic()+20>_deadline:raise ValueError('No lease probe cleanup reserve')
    acquired=False
    try:
        acquired=guard_rpc('acquire_sync_lease',{'p_owner':owner}) is True
        if not acquired:raise ValueError('Conflicting sync lease')
        if running_jobs():raise ValueError('Conflicting running processing jobs')
    finally:
        # Also attempt owner-scoped cleanup after uncertain acquisition. Never
        # releases another writer's lease; the original exception still stops.
        release_lease_confirmed(guard_rpc,owner)


def release_lease_confirmed(rpc,owner):
    """A successful void RPC is necessary; owner absence is separate evidence.

    Never retry a failed/uncertain mutation. A new owner's lease is untouched.
    Preserve the primary exception while retaining cleanup failure evidence.
    """
    import sys
    primary=sys.exc_info()[1]
    try:
        value=rpc('release_sync_lease',{'p_owner':owner})
        if value is not None:raise ValueError('Invalid void lease release response')
        if rpc('sync_lease_owned',{'p_owner':owner}) is not False:
            raise ValueError('Unconfirmed lease release ownership proof')
    except Exception as exc:
        if primary is None:raise
        primary.add_note('Lease cleanup failed: '+type(exc).__name__+': '+str(exc))
        raise primary from exc

def guard_rpc(name,payload):
    import requests
    from runtime import headers
    from rpc_response import rpc_result
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    return rpc_result(requests.post(api+'/rest/v1/rpc/'+name,headers=headers(os.environ['SUPABASE_SERVICE_ROLE_KEY']),json=payload,timeout=5))

def running_jobs():
    import requests
    from runtime import headers
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    # Existence query, not an incomplete inventory: any matching row blocks.
    response=requests.get(api+'/rest/v1/psp_processing_jobs?select=id&state=eq.running&limit=1',headers=headers(os.environ['SUPABASE_SERVICE_ROLE_KEY']),timeout=5)
    response.raise_for_status();rows=response.json()
    if not isinstance(rows,list):raise ValueError('Invalid running-job proof')
    return bool(rows)

def dispatch_once(policy,parent):
    body={'ref':'main','inputs':{'history_operation':policy['operation_id'],'history_parent':str(parent)}}
    # Exactly one POST. Timeout/nonzero/ambiguous result fails this parent;
    # any already-created child cannot pass the successful-parent guard.
    subprocess.run(['gh','api','--method','POST','repos/'+REPO+'/actions/workflows/foundation.yml/dispatches','--input','-'],
        input=json.dumps(body),text=True,check=True,timeout=15,capture_output=True)

def already_dispatched(parent,prior):
    # Acknowledgment is durable even if a newly queued child has not yet become
    # visible in the runs list. Absence from that list is NOT permission to retry.
    for run in sorted(prior,key=lambda r:(r['created_at'],r['id']),reverse=True):
        if run['created_at']<parent['created_at']:continue
        report=load_receipt(str(run['id']),'foundation-history-continuation','foundation-history-continuation.json')
        if report.get('state')=='STOP':raise ValueError('Prior continuation STOP')
        if report.get('parent')==str(parent['id']) and report.get('state')=='DISPATCH_ACKNOWLEDGED':return True
    return False

def continue_once(policy_text):
    # Admission and continuation run in separate processes. Rehydrate only the
    # verified same-cycle billing proof, and never leak it to another invocation.
    token=_billing_jobs.set(None)
    try:return _continue_once(policy_text)
    finally:_billing_jobs.reset(token)


def _continue_once(policy_text):
    global _deadline
    # A repository policy is not an instruction for an ordinary Foundation run.
    # Only an explicitly identified historical child may inspect its lineage or
    # dispatch a successor. In particular, regular slots cannot resume a STOP.
    operation=os.getenv('HISTORY_OPERATION','')
    if not operation:return {'state':'INACTIVE'}
    _deadline=time.monotonic()+55
    policy=json.loads(policy_text)
    if not policy.get('enabled') or not policy.get('execution_addendum_sha256'):return {'state':'INACTIVE'}
    if operation!=policy.get('operation_id') or not os.getenv('HISTORY_PARENT'):
        raise ValueError('Historical continuation identity mismatch')
    now=datetime.now(timezone.utc);head=os.environ['GITHUB_SHA']
    source=load_manifest(policy)
    validate(source,policy,now,head);manifest=execution_contract(source,policy)
    ci=gh('actions/workflows/test.yml/runs?branch=main&status=success&head_sha='+head+'&per_page=1')['workflow_runs']
    if not ci or ci[0]['head_sha']!=head or ci[0]['head_branch']!='main':raise ValueError('Main CI proof missing')
    current=gh('actions/runs/'+os.environ['GITHUB_RUN_ID'])
    if current.get('display_title')!=history_title(policy,os.environ['HISTORY_PARENT']):
        raise ValueError('Historical continuation run identity mismatch')
    record=json.loads((Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-history.json').read_text(encoding='utf8'))
    since=policy.get('resume_from',{}).get('operation_started_at',policy['not_before']) if record.get('continuation_preflight_sha256') else policy['not_before']
    all_runs=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+since,'workflow_runs')
    prefix='PSP foundation history ['+policy['operation_id']+'] after '
    history=[r for r in all_runs if r.get('display_title','').startswith(prefix)]
    if not history:return {'state':'NOT_STARTED'}  # regular slots cannot start an operation
    is_history=current.get('display_title','').startswith(prefix)
    chain=immediate_runs(policy,all_runs,current if is_history else None,os.getenv('HISTORY_PARENT',''))
    context=continuation_context(policy,current,all_runs,record,now)
    if policy.get('execution_addendum_path') in BILLING_ADDENDA:
        if not context or 'billing_cache' not in context:raise ValueError('Missing current billing reconciliation')
        # Bind before reconcile(), not only around the later backup check.
        # The proof loader checked hash/identity/seed; this scan is still fresh.
        _billing_jobs.set(deepcopy(context['billing_cache']))
        check_continuation_billing(context,policy)
    manifest=context['manifest'] if context else resume_budget(manifest,policy,chain[0]['created_at'])
    parent=current if is_history else chain[-1]
    if not is_history and parent['status']!='completed':return {'state':'YIELD','reason':'historical successor already queued/running'}
    if not is_history and parent['conclusion']!='success':raise ValueError('Unconfirmed historical parent')
    if not is_history:record=load_receipt(str(parent['id']))
    if not continuation_ready(record,manifest,policy):
        return {'state':'FINISHED','parent':str(parent['id']),'reason':'terminal_or_no_progress'}
    productive_receipt(record,manifest,policy)
    if record['run_id']!=str(parent['id']):raise ValueError('Receipt parent mismatch')
    # Existing successor (even failed/cancelled) is NEVER dispatched again.
    if any(r.get('display_title')==history_title(policy,str(parent['id'])) for r in all_runs):raise ValueError('Successor already exists')
    prior=[r for r in all_runs if chain[0]['created_at']<=r['created_at']<=current['created_at'] and r['id']!=current['id']]
    jobs={str(r['id']):(context['jobs'][str(r['id'])] if context else pages('actions/runs/'+str(r['id'])+'/jobs?filter=all','jobs')) for r in prior}
    jobs[str(current['id'])]=pages('actions/runs/'+str(current['id'])+'/jobs?filter=all','jobs')
    spent=successor_budget(manifest,policy,current,prior,record,jobs,now)
    # Reconcile the latest cumulative witness against ALL completed costs.
    receipts={str(parent['id']):record} if not is_history else {}
    if is_history and len(chain)>1:
        previous=str(chain[-2]['id'])
        receipts={previous:context['receipts'][previous] if context else load_receipt(previous)}
    last_receipt=next(iter(receipts),None)
    if prior:reconcile(manifest,policy,prior,receipts,jobs,latest_receipt_id=last_receipt)
    if is_history and (record.get('confirmed_prior_minutes')!=spent or record.get('lineage')!=[str(r['id']) for r in sorted(prior,key=lambda r:(r['created_at'],r['id']))]):raise ValueError('Current cost/lineage witness mismatch')
    if not is_history and already_dispatched(parent,prior):return {'state':'ALREADY_DISPATCHED','parent':str(parent['id'])}
    check_continuation_billing(context,policy)
    verified_backup(now)
    try:check_monitoring(monitoring_runs(),current['id'],now)
    except ValueError as exc:return {'state':'YIELD','reason':str(exc),'parent':str(parent['id'])}
    check_dispatch_leases()
    # Check again immediately before POST, not only at the start of preflight.
    check_monitoring(monitoring_runs(),current['id'],datetime.now(timezone.utc))
    successor_budget(manifest,policy,current,prior,record,jobs,datetime.now(timezone.utc))
    if time.monotonic()+15>_deadline:raise ValueError('Historical dispatch confirmation time reserve')
    dispatch_once(policy,parent['id'])
    return {'state':'DISPATCH_ACKNOWLEDGED','parent':str(parent['id']),'confirmed_prior_minutes':spent,
            'current_reserved_minutes':RESERVE,'next_reserved_minutes':RESERVE}

def continuation_main():
    path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-history-continuation.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    try:result=continue_once(os.getenv('PSP_HISTORICAL_COMPLETION_POLICY','{}'))
    except Exception as exc:
        path.write_text(json.dumps({'state':'STOP','reason':type(exc).__name__+': '+str(exc)}),encoding='utf8')
        raise
    path.write_text(json.dumps(result),encoding='utf8')
    print(json.dumps(result))

def optional_gh(path):
    result=subprocess.run(['gh','api','repos/'+REPO+'/'+path],capture_output=True,text=True,timeout=20)
    if result.returncode:
        if 'HTTP 404' in result.stderr:return None
        raise ValueError('Unverified GitHub read: '+path)
    return json.loads(result.stdout)

def gh_post(path,body):
    # No automatic retry after a mutation. Explicit API version returns a run ID.
    result=subprocess.run(['gh','api','--method','POST','-H','X-GitHub-Api-Version:2026-03-10',
        'repos/'+REPO+'/'+path,'--input','-'],input=json.dumps(body),capture_output=True,text=True,check=True,timeout=15)
    return json.loads(result.stdout)

def validate_activation_arm(arm):
    policy=arm['policy']
    if (arm.get('enabled') is not True or arm.get('not_before')!=ACTIVATION_START
        or arm.get('expires_at')!=ACTIVATION_END or arm.get('max_attempts')!=1
        or arm.get('activation_reserved_minutes')!=RESERVE
        or policy.get('operation_id')!='final-active-historical-20261022'
        or not isinstance(arm.get('new_ci_run_ids'),list)
        or not arm['new_ci_run_ids'] or len(set(arm['new_ci_run_ids']))!=len(arm['new_ci_run_ids'])
        or set(arm['new_ci_run_ids'])&set(PREPARATION_BASELINE)):
        raise ValueError('Invalid one-time activation arm')
    source=json.loads(Path('config/final-active-historical-completion-20261021.json').read_text(encoding='utf8'))
    addon=execution_contract(source,policy)
    if addon['budget']['max_cycles']!=110 or addon['budget']['preparation_ci_minutes_reserved_conservatively']!=112:
        raise ValueError('Activation changed funded scope')
    if policy['execution_commit']!=os.environ['GITHUB_SHA']:raise ValueError('Activation main drift')
    return source,addon

def preparation_cost(arm):
    total=0;baseline=0
    for identity in [*PREPARATION_BASELINE,*arm['new_ci_run_ids']]:
        run=gh('actions/runs/'+identity)
        if run['status']!='completed' or run['path']!='.github/workflows/test.yml' or run['run_attempt']!=1:
            raise ValueError('Unknown preparation cost')
        amount=0
        for j in pages('actions/runs/'+identity+'/jobs?filter=all','jobs'):
            if j.get('status')!='completed':raise ValueError('Incomplete preparation job')
            if j.get('conclusion')=='skipped':continue
            if 'ubuntu-latest' not in j.get('labels',[]):raise ValueError('Unknown preparation runner')
            seconds=(instant(j['completed_at'])-instant(j['started_at'])).total_seconds()
            if seconds<0:raise ValueError('Unknown preparation duration')
            amount+=math.ceil(seconds/60)
        if identity in PREPARATION_BASELINE:baseline+=amount
        total+=amount
    if baseline!=88 or total!=arm['preparation_minutes'] or total+RESERVE>112:
        raise ValueError('Unfunded activation/preparation reservation')
    return total

def reserve_activation(arm,current):
    tag=gh_post('git/tags',{'tag':ACTIVATION_REF,'message':json.dumps({'arm_sha256':digest(arm),'run_id':str(current['id'])}),
        'object':arm['policy']['execution_commit'],'type':'commit'})
    if not tag.get('sha'):raise ValueError('Unconfirmed activation tag object')
    # Atomic create-if-absent is the durable attempt reservation. A failed
    # preflight consumes it; no update/delete/recovery path exists here.
    ref=gh_post('git/refs',{'ref':'refs/tags/'+ACTIVATION_REF,'sha':tag['sha']})
    if ref.get('object',{}).get('sha')!=tag['sha']:raise ValueError('Unconfirmed activation reservation')

def activation_data_preflight(manifest,policy,now):
    import runtime,uuid
    from foundation_worker import Store
    from urllib.parse import urlsplit
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    projections={'psp_processing_jobs':'id,job_type,case_id,document_id,input_version,payload,state,available_at,enqueued_at,attempts,lease_until',
        'psp_cases':'id,print_no,processing_scope,metadata_hash,source_metadata',
        'psp_documents':'id,case_id,metadata_hash,source_metadata',
        'psp_source_links':'id,source_id,case_id,document_id',
        'psp_source_references':'id,canonical_url,original_url'}
    def read(query):
        if _deadline is not None and time.monotonic()+45>_deadline:raise ValueError('No DB preflight cleanup reserve')
        table=query.partition('?')[0]
        return runtime.get_all(api,key,query.replace('select=*','select='+projections[table]))
    store=Store(guard_rpc,read);owner=str(uuid.uuid4());acquired=False
    try:
        acquired=guard_rpc('acquire_sync_lease',{'p_owner':owner}) is True
        if not acquired:raise ValueError('Activation lease conflict')
        if running_jobs():raise ValueError('Activation running-job conflict')
        approved={s['job_id']:s for s in manifest['conditional_source_validation_jobs']}
        history=History(manifest,policy,approved,[],112,None,'preflight')
        history.preflight(store,now.isoformat())
        if history.input_holds:raise ValueError('Activation input revisions changed')
        rows=store.by_ids('psp_processing_jobs',approved)
        documents=store.by_ids('psp_documents',{s['document_id'] for s in approved.values() if s.get('document_id')})
        cases=store.by_ids('psp_cases',{s['case_id'] for s in approved.values()})
        entities={r['id']:r for r in documents+cases}
        class Snapshot:
            def one(self,table,identity):return entities[identity]
        for row in rows:
            if row['id'] in history.deferred or row['state']=='completed':continue
            history.check(Snapshot(),row)
        required={identity for row in rows if row['id'] not in history.deferred and row['state']!='completed'
                  for identity in (approved[row['id']]['case_id'],row.get('document_id')) if identity}
        links=store.by_ids('psp_source_links',{r['id'] for r in cases if r['id'] in required},'case_id')+store.by_ids('psp_source_links',{r['id'] for r in documents if r['id'] in required},'document_id')
        refs=store.by_ids('psp_source_references',{r['source_id'] for r in links})
        official={r['id'] for r in refs if (urlsplit(r.get('canonical_url') or r.get('original_url') or '').hostname or '').lower() in {'www.psp.cz','psp.cz'}}
        linked={identity for r in links if r['source_id'] in official for identity in (r.get('case_id'),r.get('document_id')) if identity}
        if not required<=linked:raise ValueError('Missing official activation provenance')
        ready=set(store.eligible(TYPES,now.isoformat()))&set(approved)-history.deferred
        if not ready:raise ValueError('No eligible historical work')
        return {'eligible':len(ready),'held':len(history.deferred),'identities':len(approved),'source_bindings':'PASS','lease_released':True}
    finally:
        release_lease_confirmed(guard_rpc,owner)

def activate_once(arm):
    global _deadline
    _deadline=time.monotonic()+240
    now=datetime.now(timezone.utc)
    # Cron has no year field. Outside this exact2026 date it is a no-op, not an
    # activation attempt. Its single business execution is protected by the ref.
    if not instant(ACTIVATION_START)<=now<instant(ACTIVATION_END):return {'state':'OUTSIDE_ACTIVATION_DATE'}
    source,manifest=validate_activation_arm(arm);policy=arm['policy']
    current=gh('actions/runs/'+os.environ['GITHUB_RUN_ID'])
    if current['event']!='schedule' or current['run_attempt']!=1 or current['head_branch']!='main' or current['head_sha']!=policy['execution_commit']:
        raise ValueError('Invalid scheduled activation identity')
    reserve_activation(arm,current)  # even a subsequent preflight STOP is final
    validate(source,policy,now,policy['execution_commit'])
    main=gh('git/ref/heads/main')
    if main['object']['sha']!=policy['execution_commit']:raise ValueError('Activation main changed')
    ci=gh('actions/workflows/test.yml/runs?branch=main&status=success&head_sha='+policy['execution_commit']+'&per_page=1')['workflow_runs']
    if not ci or ci[0]['head_sha']!=policy['execution_commit']:raise ValueError('Activation main CI missing')
    prep=preparation_cost(arm)
    backup=verified_backup(now)
    check_monitoring(monitoring_runs(),current['id'],now)
    existing=pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+policy['not_before'],'workflow_runs')
    if any(r.get('display_title','').startswith('PSP foundation history ['+policy['operation_id']+'] after ') for r in existing):raise ValueError('Historical operation already exists')
    data=activation_data_preflight(manifest,policy,now)
    check_monitoring(monitoring_runs(),current['id'],datetime.now(timezone.utc))
    child=gh_post('actions/workflows/foundation.yml/dispatches',{'ref':'main','inputs':{'history_operation':policy['operation_id'],'history_parent':'root'}})
    if type(child.get('workflow_run_id')) is not int or child['workflow_run_id']<=0:raise ValueError('Unconfirmed first dispatch')
    return {'state':'ACTIVE','activation_run_id':str(current['id']),'root_run_id':str(child['workflow_run_id']),
        'arm_sha256':digest(arm),'policy':policy,'backup_run':backup,'preparation_minutes':prep,
        'activation_reserved_minutes':RESERVE,'total_reserved_minutes':992,**data}

def resolved_activation(arm):
    now=datetime.now(timezone.utc)
    if now<instant(ACTIVATION_START):return None
    source=json.loads(Path('config/final-active-historical-completion-20261021.json').read_text(encoding='utf8'))
    if now>=instant(source['proposed_expiry_utc']):return None
    validate_activation_arm(arm)
    ref=optional_gh('git/ref/tags/'+ACTIVATION_REF)
    if ref is None:return None
    if ref['object']['type']!='tag':raise ValueError('Invalid activation reservation')
    tag=gh('git/tags/'+ref['object']['sha']);marker=json.loads(tag['message'])
    if marker['arm_sha256']!=digest(arm) or tag['object']['sha']!=arm['policy']['execution_commit']:raise ValueError('Activation arm/commit changed')
    run=gh('actions/runs/'+marker['run_id'])
    if run['status']!='completed' or run['conclusion']!='success':return None
    if run['run_attempt']!=1 or run['head_branch']!='main' or run.get('event')!='schedule' or run['head_sha']!=arm['policy']['execution_commit'] or run['path']!='.github/workflows/foundation.yml':raise ValueError('Invalid activation witness')
    amount=0
    for job in pages('actions/runs/'+marker['run_id']+'/jobs?filter=all','jobs'):
        if job.get('conclusion')=='skipped':continue
        if job['status']!='completed' or job['conclusion']!='success' or job['name']!='activate_history' or 'ubuntu-latest' not in job.get('labels',[]):raise ValueError('Unknown activation cost')
        amount+=math.ceil((instant(job['completed_at'])-instant(job['started_at'])).total_seconds()/60)
    if not 0<amount<=RESERVE:raise ValueError('Activation exceeded funded reservation')
    record=load_receipt(marker['run_id'],'foundation-history-activation','foundation-history-activation.json')
    if record.get('state')!='ACTIVE' or record.get('arm_sha256')!=digest(arm) or record.get('policy')!=arm['policy'] or record.get('lease_released') is not True:
        raise ValueError('Missing successful activation receipt')
    if record.get('preparation_minutes')!=arm['preparation_minutes'] or arm['preparation_minutes']+amount>112:raise ValueError('Activation accounting drift')
    if os.getenv('HISTORY_PARENT')=='root' and os.environ['GITHUB_RUN_ID']!=record['root_run_id']:raise ValueError('Unapproved duplicate root')
    return arm['policy']

def activation_main(mode):
    path=Path(os.getenv('SYNC_STATE_DIR','.sync-state'))/'foundation-history-activation.json'
    arm=json.loads(os.environ['PSP_HISTORICAL_ACTIVATION_POLICY'])
    if mode=='resolve-activation':
        policy=resolved_activation(arm)
        if policy:
            if os.getenv('PSP_HISTORICAL_COMPLETION_POLICY') and json.loads(os.environ['PSP_HISTORICAL_COMPLETION_POLICY'])!=policy:raise ValueError('Conflicting activation policy')
            with open(os.environ['GITHUB_ENV'],'a',encoding='utf8') as stream:stream.write('PSP_HISTORICAL_COMPLETION_POLICY='+json.dumps(policy,separators=(',',':'))+'\n')
        return
    path.parent.mkdir(parents=True,exist_ok=True)
    try:record=activate_once(arm)
    except Exception as exc:
        path.write_text(json.dumps({'state':'STOP','reason':type(exc).__name__+': '+str(exc)}),encoding='utf8');raise
    path.write_text(json.dumps(record,ensure_ascii=False),encoding='utf8');print(json.dumps(record))

if __name__=='__main__':
    import sys
    if len(sys.argv)>1:activation_main(sys.argv[1])
    else:continuation_main()
