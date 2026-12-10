"""Bounded retry evidence for the existing historical controller (no writers)."""
from datetime import timedelta
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit


def source_url(row):
    meta=row.get('source_metadata') or {}
    if row['job_type']=='discover_case':return meta.get('history_url')
    if row['job_type']=='discover_document':return meta.get('document_url') or meta.get('source_url')
    return (row.get('payload') or {}).get('url') or meta.get('document_url') or meta.get('source_url')


def source_evidence(row,fetch,now):
    """One bounded GET; never retry or infer availability from a HEAD response."""
    url=source_url(row)
    parsed=urlsplit(url or '')
    if parsed.scheme!='https' or parsed.hostname not in {'www.psp.cz','public.psp.cz'}:
        raise ValueError('Unverified official retry URL')
    response=fetch(url)
    if response.status_code!=200 or response.url!=url:
        raise ValueError('Retry source not available at exact official URL')
    data=response.content
    if not data or len(data)>2_000_000:raise ValueError('Retry source outside bounded content size')
    binary=data.startswith((b'%PDF',b'PK',bytes.fromhex('d0cf11e0')))
    text=data[:200000].decode('utf8',errors='ignore').lower()
    if not binary and ('<html' not in text or not any(x in text for x in ('psp.cz','poslaneck','sněmov'))
        or any(x in text for x in ('access denied','captcha','too many requests','service unavailable'))):
        raise ValueError('Unverified retry source content')
    if row['job_type'] in {'extract_document','revalidate_document'} and '/orig' in parsed.path and not binary:
        raise ValueError('Expected document bytes, received HTML')
    return dict(job_id=row['id'],url=url,checked_at=now,status=200,
        content_sha256=hashlib.sha256(data).hexdigest(),bytes=len(data))


def retry_witness(rows,approved,excluded,now,instant,previous_empty=0):
    """One empty successor at most; no waiting job is promoted past native eligibility."""
    if previous_empty>=1:return None
    candidates=[]
    for row in rows:
        identity=row['id']
        if identity in excluded or identity not in approved or row['state'] not in {'pending','retry'}:continue
        spec=approved[identity]
        if row['input_version']!=spec['input_version'] or row['job_type']!=spec['job_type']:
            raise ValueError('Retry witness input drift')
        # Already due retry is also recoverable. Far-future work is WAITING,
        # not a reason to burn empty Actions cycles until it becomes due.
        if instant(row['available_at'])<=now+timedelta(seconds=120):candidates.append(row)
    if not candidates:return None
    row=min(candidates,key=lambda r:(instant(r['available_at']),r['id']))
    return dict(job_id=row['id'],input_version=row['input_version'],
        available_at=row['available_at'],observed_at=now.isoformat(),empty_cycles=previous_empty+1)


def valid_retry_witness(record,instant):
    witness=record.get('retry_wait')
    if not witness or record.get('state')!='WAITING' or witness.get('empty_cycles')!=1:return False
    identity=witness.get('job_id');spec=record.get('approved_jobs',{}).get(identity)
    if (not spec or identity in set(record.get('deferred',[]))|set(record.get('input_holds',{}))|set(record.get('retained_valid',[]))
        or witness.get('input_version')!=spec['input_version']):return False
    delta=(instant(witness['available_at'])-instant(witness['observed_at'])).total_seconds()
    return delta<=120


ADDENDUM='config/active-historical-execution-retry-waiting-20261102.json'
SHA='24b711b94d6449b971b7b431c778e68548a7bcf66f49824e276cbf50e923d316'


def addendum():
    import foundation_history as h
    value=json.loads(Path(ADDENDUM).read_text(encoding='utf8'))
    if h.digest(value)!=SHA:raise ValueError('Exact retry resume supplement changed')
    return value


def funding(manifest,inherited):
    import foundation_history as h
    a=addendum()
    if inherited<a['incoming_floor']:raise ValueError('Retry reservation floor lost')
    result=deepcopy(manifest);b=result['budget'];reserved=inherited+a['preparation_reserve']
    cycles=min(a['max_additional_cycles'],(a['planning_limit']-reserved)//h.RESERVE)
    if cycles<1:raise ValueError('No funded retry successor')
    b.update(max_billed_actions_minutes=a['planning_limit'],max_cycles=cycles,
        preparation_ci_minutes_reserved_conservatively=reserved)
    return result


def contract(manifest,policy):
    import foundation_history as h
    a=addendum()
    if (any(policy.get(k)!=a[k] for k in ('operation_id','manifest_path','manifest_sha256','resume_from','authorization_expires_utc'))
        or h.digest(manifest)!=a['manifest_sha256'] or policy.get('execution_addendum_sha256')!=SHA):
        raise ValueError('Unapproved retry execution identity')
    return funding(manifest,a['incoming_floor'])


def checkpoint(record,parent,policy):
    import foundation_history as h
    if policy.get('execution_addendum_path')!=ADDENDUM:return False
    a=addendum()
    return (h.run_witness(parent)==a['parent_run'] and h.digest(record)==a['parent_receipt_sha256']
        and record.get('state')=='WAITING' and record.get('rpc_confirmed') is True
        and record.get('lease_released') is True
        and record.get('continuation_preflight_proof',{}).get('policy_sha256')==a['prior_policy_sha256'])


def budget(manifest,policy,first_created,all_runs=None):
    import foundation_history as h
    a=addendum();parent=h.gh('actions/runs/'+a['resume_from']['run_id'])
    record=h.load_receipt(str(parent['id']))
    if not checkpoint(record,parent,policy):raise ValueError('Retry predecessor evidence changed')
    continuation=h.load_receipt(str(parent['id']),'foundation-history-continuation','foundation-history-continuation.json')
    if (h.digest(continuation)!=a['parent_continuation_sha256']
        or continuation!={'state':'FINISHED','parent':str(parent['id']),'reason':'terminal_or_no_progress'}):
        raise ValueError('Retry predecessor continuation changed')
    if all_runs is None:all_runs=h.pages('actions/workflows/foundation.yml/runs?created=%3E%3D'+a['resume_from']['operation_started_at'],'workflow_runs')
    old=a['prior_policy'];prefix='PSP foundation history ['+policy['operation_id']+'] after '
    inherited={str(r['id']) for r in old['resume_from']['prior_history']}
    epoch=sorted([r for r in all_runs if r.get('display_title','').startswith(prefix) and str(r['id']) not in inherited
        and r['created_at']<=parent['created_at']],key=lambda r:(r['created_at'],r['id']))
    h.immediate_runs(old,[r for r in all_runs if r['created_at']<=parent['created_at']],None,'')
    jobs=h.completed_job_reads(epoch)
    # Reconcile the old witness against ITS original funding, never a new balance.
    h.reconcile(record['continuation_preflight_proof']['manifest'],old,epoch,{str(parent['id']):record},jobs)
    base=h.payment_budget(h.load_manifest(policy),old,first_created,all_runs=all_runs)
    floor=base['budget']['preparation_ci_minutes_reserved_conservatively']+sum(h.cost(r,jobs[str(r['id'])]) for r in epoch)
    result=funding(h.load_manifest(policy),max(a['incoming_floor'],floor))
    result['_repair_witness']=record
    result['_reconciled_effects']=record.get('independently_reconciled_effects',[])
    previous=[r for r in all_runs if r['created_at']<first_created]
    if any(r['status']!='completed' for r in previous):raise ValueError('Unfinished pre-resume evidence')
    result['_verified_resume_runs']=previous
    return result


def admit_source(history,store,identity,fetch,now):
    """Exact allowlist; once per epoch, fresh availability BEFORE a claim."""
    import foundation_history as h
    allowed={v['job_id']:v for v in addendum()['source_retry_candidates']}
    if identity not in allowed or identity in history.source_retry_attempted or identity in history.input_holds:return False
    row=store.one('psp_processing_jobs',identity)
    if (row['state']!='retry' or row.get('last_error_code') not in {'Timeout','SourceUnavailable'}
        or h.instant(row['available_at'])>h.instant(now)):return False
    history.check(store,row,light=True)  # drift is HOLD/STOP, never silently rebound
    entity=store.one('psp_documents',row['document_id']) if row.get('document_id') else store.one('psp_cases',row['case_id'])
    history.source_retry_attempted.add(identity)
    try:evidence=source_evidence({**row,'source_metadata':entity.get('source_metadata',{})},fetch,now)
    except Exception as exc:
        if isinstance(exc,h.SelectionReadBudgetExhausted) or 'budget exhausted' in str(exc).lower() or 'time budget' in str(exc).lower():
            history.source_retry_attempted.remove(identity)
            raise
        # Only a source read occurred. No DB mutation or claim to retry.
        history.source_retry_evidence.append(dict(job_id=identity,checked_at=now,error=type(exc).__name__))
        return False
    if evidence['url']!=allowed[identity]['url']:raise ValueError('Retry source URL drift')
    evidence['input_version']=row['input_version'];evidence['source_binding']=h.source_binding(entity)
    history.source_retry_evidence.append(evidence);history.deferred.remove(identity)
    return True


def wait_in_existing_worker(history,worker,clock,sleep,now):
    """Wait inside the funded child, before selection's15s read clock starts.

    Both absolute job time and remaining worker time must retain60s. Never
    extend either clock; no scheduler, queue mutation or extra dispatch.
    """
    import foundation_history as h
    witness=getattr(history,'parent_retry_wait',None)
    if not witness:return
    row=worker.store.one('psp_processing_jobs',witness['job_id'])
    if row['state'] not in {'pending','retry'} or row['id'] in history.deferred:return
    spec=history.approved[row['id']]
    if row['input_version']!=spec['input_version'] or row['job_type']!=spec['job_type']:
        raise ValueError('Retry wait input drift')
    delay=max(0,(h.instant(row['available_at'])-h.instant(now())).total_seconds())
    if not 0<delay<=120:return
    if worker.seconds<delay+60 or getattr(history,'work_deadline',0)-clock()<delay+60:return
    start=clock();remaining=delay
    while remaining>0:
        sleep(min(30,remaining));remaining=delay-(clock()-start)
    worker.seconds=max(0,worker.seconds-(clock()-start))
