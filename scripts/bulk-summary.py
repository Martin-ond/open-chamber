"""Small, allowlisted Actions summary; never emit source texts or credentials."""
import json
import os
from pathlib import Path


def render(report, restore):
    windows=report.get('windows',[])
    last=next((w['after'] for w in reversed(windows) if 'after' in w),None)
    complete=bool(windows) and all(w.get('integrity') and all(w['integrity'].values()) for w in windows)
    lines=['## Bulk acquisition / processing report','',
           '| Metric | Value |','|---|---|',
           f"| Acquired | {last['acquired'] if last else 'UNVERIFIED'} |",
           f"| Interpreted | {last.get('interpreted','UNVERIFIED') if last else 'UNVERIFIED'} |",
           f"| Remaining acquisition | {len(last['awaiting_acquisition']) if last else 'UNVERIFIED'} |",
           f"| Exception jobs (not unique documents) | {len(report.get('exceptions',[])) if last else 'UNVERIFIED'} |",
           f"| Integrity | {'PASS' if complete else 'NOT VERIFIED / FAILED'} |",
           f"| Restore verification | {'PASS' if restore.get('restore')=='passed' else 'NOT VERIFIED / FAILED'} |",
           f"| Restored tables | {len(restore.get('restored_rows',{}))} |",
           f"| Restored rows | {sum(restore.get('restored_rows',{}).values())} |",
           f"| PSP requests | {report.get('psp_requests','UNKNOWN')} |",
           f"| Runtime seconds | {round(report.get('runtime_seconds',0),1)} |",'',
           'Full per-document inventory and checksum/restore evidence are attached to this run.',
           'Acquisition does not imply interpretation or verified parliamentary results.']
    metrics=report.get('performance',{})
    if report.get('phase')=='C':
        result=report.get('result_completion',{})
        lines+=['',f"Result scope: {'COMPLETE' if result.get('complete') is True else 'NOT COMPLETE'}.",
                f"Completed jobs: {metrics.get('jobs_completed',0)}.",
                f"Remaining runnable work: {result.get('runnable','UNKNOWN')}.",
                f"Stop reason: {report.get('stop_reason','UNKNOWN')}.",
                'Integrity PASS confirms safety of the audited window, not completion of result processing.']
        if not metrics.get('jobs_completed') and result.get('complete') is not True:
            lines.append('No completed processing work. Result scope remains incomplete; do not treat this run as result completion.')
    if report.get('execution_scope')=='targeted_result_validation':
        lines+=['','Targeted result validation: ST 67 and ST 83 only.',
                'Any completion flag applies only to these cases. Historical PASS C completion is NOT established.']
    if report.get('execution_scope')=='bounded_result_producers':
        batch=report.get('result_completion',{})
        lines+=['','Bounded stored PN producers: exactly 11 admitted IDs; no source acquisition or descendants.',
                f"Producer batch complete: {batch.get('producer_batch_complete',False)}.",
                f"Target PN/venue positions with evidenced outcomes: {len(batch.get('verified_outcome_positions',[]))} (not a completeness count).",
                'Producer completion does not establish complete phase coverage or historical PASS C completion.']
    if metrics:
        lines+=['','### Performance telemetry','',
                'Exclusive wall-clock categories; DB timings include REST/RPC transport.',
                '| Category | Seconds (all observed work) |','|---|---|']
        for category,seconds in metrics.get('all_observed_seconds_by_category',{}).items():
            # Fixed categories emitted by our telemetry, never source-controlled labels.
            if category in ('preflight_backup_verification','before_snapshot','job_selection_orchestration',
                'psp_network','extraction_parsing','result_reconstruction','db_reads','db_writes',
                'targeted_heavy_reads','after_snapshot_integrity_audit','other_orchestration_overhead'):
                lines.append(f'| {category} | {seconds:.3f} |')
        lines+=['',f"Audited successful windows: {metrics.get('successful_windows',0)}.",
                'Rates below use audited window wall time (including snapshot/audit/release).',
                f"Completed jobs/hour: {metrics.get('jobs_completed_per_hour')}",
                f"Net runnable reduction/hour: {metrics.get('net_runnable_backlog_reduction_per_hour')}",
                f"Fixpoint jobs created/hour: {metrics.get('jobs_created_by_fixpoint_per_hour')}",
                f"Job mean / p95 seconds: {metrics.get('job_duration',{}).get('average_seconds')} / {metrics.get('job_duration',{}).get('p95_seconds')}",
                f"Mean observed cumulative case seconds: {metrics.get('case_duration',{}).get('average_seconds')}",
                ('Case timing is observed work, not a claim of case completion. Bounded producer selection may cross the six approved cases within the unchanged lease reserve.'
                 if report.get('execution_scope')=='bounded_result_producers' else
                 'Case timing is observed work, not a claim of case completion. Fixed one-case/window remains unchanged.')]
    return '\n'.join(lines)+'\n'


if __name__=='__main__':
    def read(path):return json.loads(path.read_text()) if path.exists() else {}
    text=render(read(Path('.sync-state/bulk-report.json')),read(Path('.backups/bootstrap-restore/verification.json')))
    with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf8') as f:f.write(text)
