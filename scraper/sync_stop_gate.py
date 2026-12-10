"""Monotone admission from existing durable run history; never writes gate state.

Missing/uncertain receipts remain STOP even after later healthy runs. Only an
explicitly approved PSP_SYNC_RESUME_AFTER run advances the review boundary.
"""
import json
import os
import subprocess
from urllib.parse import quote
import runtime

REPO='example-org/open-chamber'
PATH='.github/workflows/sync.yml'
SOURCE_ERRORS={'SourceUnavailable','SourceRejected','ConnectTimeout','ReadTimeout'}


def unsafe(record):
    diagnostics=record.get('diagnostics')or{}
    stages=record.get('stages')or[]
    return (record.get('status')not in ('success','partial','skipped')
        or diagnostics.get('uncertain_write')is True
        or bool(diagnostics.get('cleanup_errors'))
        or any(diagnostics.get(k)is True for k in ('integrity_violation','hold_violation','cas_conflict','unrecoverable'))
        or any(s.get('status')=='failed'and s.get('error_type')not in SOURCE_ERRORS for s in stages))


def local_verdict(record):
    # This exit status becomes durable GitHub step metadata, even if the final
    # sync_runs INSERT committed but its HTTP acknowledgement was uncertain.
    return 1 if unsafe({'status':record.get('status'),'diagnostics':record,
                       'stages':record.get('stats',{}).get('stages',[])})else 0


class SyncStopped(runtime.DatabaseUnavailable):
    def __init__(self,reason):
        super().__init__('Persistent automatic sync STOP')
        self.gate_reason=reason
        self.uncertain_write=False


def github(path):
    # gh is already provided by the Actions runner. No shell or token logging.
    result=subprocess.run(['gh','api','repos/'+REPO+'/'+path],capture_output=True,
                          text=True,timeout=20,check=True)
    return json.loads(result.stdout)


def assess(runs,receipts):
    by_run={};feed_failures=0
    for row in receipts:
        identity=row.get('run_id')
        if identity is None:continue
        if str(identity)in by_run:raise SyncStopped('ambiguous_run_receipt')
        by_run[str(identity)]=row
    for run in sorted(runs,key=lambda r:int(r['id'])):
        row=by_run.get(str(run['id']))
        if row is None:raise SyncStopped('prior_run_without_confirmed_receipt')
        if unsafe(row)or not row.get('finished_at'):
            raise SyncStopped('latched_unsafe_run')
        stages=row.get('stages')
        if not isinstance(stages,list):raise SyncStopped('invalid_run_receipt')
        if row.get('message') in ('normal','collect'):
            feed=next((s for s in stages if s.get('stage')=='sync_changes'),None)
            complete=bool(feed and feed.get('status')=='success'and (feed.get('feed')or{}).get('status')=='COMPLETE')
            feed_failures=0 if complete else feed_failures+1
            if feed_failures>=2:raise SyncStopped('two_consecutive_critical_feed_failures')


def check(api,key,*,gh=github,read=None):
    marker=os.getenv('PSP_SYNC_RESUME_AFTER','')
    inputs=json.loads(os.getenv('PN_RECOVERY_INPUTS','{}'))
    automatic=os.getenv('GITHUB_EVENT_NAME')=='schedule' or bool(inputs.get('scheduler_slot'))
    if not automatic and not marker:return
    # Missing state is never interpreted as an empty/healthy gate.
    if not marker.isascii()or not marker.isdigit():raise SyncStopped('approved_resume_marker_required')
    current=os.getenv('GITHUB_RUN_ID','')
    if not current.isdigit()or int(marker)>=int(current):raise SyncStopped('invalid_run_identity')
    try:
        anchor=gh('actions/runs/'+marker)
        if (anchor.get('id')!=int(marker)or anchor.get('path')!=PATH or anchor.get('head_branch')!='main'
            or anchor.get('status')!='completed'):
            raise SyncStopped('invalid_resume_anchor')
        candidates=[]
        for page in range(1,11):
            data=gh('actions/workflows/sync.yml/runs?branch=main&per_page=100&page='+str(page))
            rows=data['workflow_runs']
            if not isinstance(rows,list):raise SyncStopped('invalid_workflow_history')
            candidates.extend(r for r in rows if int(marker)<int(r['id'])<int(current) and r.get('conclusion')!='skipped')
            if any(int(r['id'])<=int(marker)for r in rows):break
            if not rows:raise SyncStopped('resume_anchor_missing_from_history')
        else:raise SyncStopped('history_review_boundary_exceeded')
        if any(r.get('path')!=PATH or r.get('head_branch')!='main'for r in candidates):
            raise SyncStopped('workflow_identity_mismatch')
        reader=read or (lambda q:runtime.get_all(api,key,q))
        receipts=reader('sync_runs?select=id,status,message,finished_at,run_id:stats->diagnostics->>github_run_id,'
            'diagnostics:stats->diagnostics,stages:stats->stages&started_at=gte.'+quote(anchor['created_at'],safe='')+'&order=id.asc')
        correlated={str(r.get('run_id'))for r in receipts}
        used=[]
        for run in candidates:
            if run.get('status')!='completed':raise SyncStopped('prior_run_still_active')
            jobs=gh('actions/runs/'+str(run['id'])+'/jobs?per_page=100')['jobs']
            if len(jobs)!=1:raise SyncStopped('unverifiable_processing_boundary')
            steps=jobs[0].get('steps',[])
            step=next((s for s in steps if s.get('name')=='Bounded pipeline'),None)
            if step is None:raise SyncStopped('unverifiable_processing_boundary')
            if step.get('conclusion')=='skipped' or not step.get('started_at'):continue
            verdict=next((s for s in steps if s.get('name')=='Persistent safety verdict'),None)
            if not verdict or verdict.get('conclusion')!='success':raise SyncStopped('latched_workflow_safety_stop')
            skip=[s for s in steps if s.get('name')=='Confirmed pre-processing skip']
            if len(skip)>1:raise SyncStopped('ambiguous_skip_attestation')
            if skip and skip[0].get('conclusion')=='success':
                # Status/exit code/absent receipt alone never grants admission.
                # This trusted workflow step runs only on a branch-specific output
                # emitted before processing, plus a successful independent verdict.
                if str(run['id'])in correlated:raise SyncStopped('contradictory_skip_receipt')
                continue
            used.append(run)
        assess(used,receipts)
    except SyncStopped:raise
    except Exception:
        # Read/permission/parse/history failures fail closed; no DB mutation,
        # alternate service, auto-reset or disclosure of captured CLI output.
        raise SyncStopped('persistent_gate_state_unavailable')from None
