"""Local wall-clock telemetry only. No admission decisions or database reads.

Leaf categories are exclusive; inclusive spans expose snapshot/audit envelopes.
REST/RPC timings include transport, not server SQL execution in isolation.
"""
from collections import Counter
from contextlib import contextmanager
from math import ceil
import time

CATEGORIES = ('preflight_backup_verification', 'before_snapshot',
    'job_selection_orchestration', 'psp_network', 'extraction_parsing',
    'result_reconstruction', 'db_reads', 'db_writes', 'targeted_heavy_reads',
    'after_snapshot_integrity_audit', 'other_orchestration_overhead')


class Telemetry:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.started = clock()
        self.exclusive = Counter()
        self.inclusive = Counter()
        self.stack = []
        self.heavy_calls = 0
        self.created = set()
        self.completed = set()
        self.known_jobs = set()

    @contextmanager
    def span(self, category):
        frame = [category, self.clock(), 0.0]
        self.stack.append(frame)
        try:
            yield
        finally:
            elapsed = max(0., self.clock()-frame[1])
            self.stack.pop()
            self.inclusive[category] += elapsed
            self.exclusive[category] += max(0., elapsed-frame[2])
            if self.stack:
                self.stack[-1][2] += elapsed

    def call(self, category, function, *args, **kwargs):
        with self.span(category):
            return function(*args, **kwargs)

    def mark(self):
        return dict(at=self.clock(), exclusive=dict(self.exclusive),
                    inclusive=dict(self.inclusive), heavy_calls=self.heavy_calls,
                    created=set(self.created), completed=set(self.completed))

    def since(self, mark):
        elapsed = max(0., self.clock()-mark['at'])
        seconds = {c:self.exclusive[c]-mark['exclusive'].get(c,0.) for c in CATEGORIES}
        seconds['other_orchestration_overhead'] += max(0., elapsed-sum(seconds.values()))
        return dict(elapsed_seconds=elapsed, seconds_by_category=seconds,
                    inclusive_seconds={c:self.inclusive[c]-mark['inclusive'].get(c,0.) for c in CATEGORIES},
                    targeted_heavy_read_calls=self.heavy_calls-mark['heavy_calls'],
                    jobs_created_by_fixpoint=len(self.created-mark['created']),
                    jobs_completed=len(self.completed-mark['completed']))


def distribution(values):
    values = sorted(values)
    return dict(count=len(values), average_seconds=sum(values)/len(values) if values else None,
                p95_seconds=values[ceil(.95*len(values))-1] if values else None)


def performance(reports):
    """Aggregate only fully audited successful windows. Never count attempts as completions."""
    windows = [w for r in reports for w in r.get('windows', [])
               if w.get('audit_completed') and w.get('lease_released') and w.get('integrity') and all(w['integrity'].values()) and w.get('telemetry')]
    seconds = sum(w['telemetry']['elapsed_seconds'] for w in windows)
    hours = seconds/3600
    categories = {c:sum(w['telemetry']['seconds_by_category'][c] for w in windows) for c in CATEGORIES}
    jobs=[]
    for report in reports:
        successful={w['number'] for w in report.get('windows',[]) if any(w is valid for valid in windows)}
        jobs.extend(j for j in report.get('jobs',[]) if j.get('window') in successful and j.get('telemetry'))
    case_seconds = Counter()
    for w in windows:
        if w.get('case_id'):
            case_seconds[w['case_id']] += w['telemetry']['elapsed_seconds']
    reductions = [w['result_before']['runnable']-w['result_after']['runnable'] for w in windows
                  if 'result_before' in w and 'result_after' in w]
    completed = sum(w['telemetry']['jobs_completed'] for w in windows)
    created = sum(w['telemetry']['jobs_created_by_fixpoint'] for w in windows)
    observed={c:0. for c in CATEGORIES}
    inclusive={c:0. for c in CATEGORIES}
    observed_seconds=0.
    for report in reports:
        for key in ('telemetry','startup_telemetry'):
            sample=report.get(key,{})
            observed_seconds+=sample.get('elapsed_seconds',0.)
            for category, value in sample.get('seconds_by_category',{}).items():observed[category]+=value
            for category, value in sample.get('inclusive_seconds',{}).items():inclusive[category]+=value
        restore=report.get('backup_restore_telemetry',{}).get('seconds',0.)
        observed['preflight_backup_verification']+=restore
        inclusive['preflight_backup_verification']+=restore
        observed_seconds+=restore
    return dict(successful_windows=len(windows), production_sample_ready=len(windows)>=3,
        rate_denominator='audited_window_wall_seconds_including_snapshot_audit_and_lease_release',
        elapsed_seconds=seconds, seconds_by_category=categories,
        all_observed_seconds=observed_seconds, all_observed_seconds_by_category=observed,
        all_observed_inclusive_seconds=inclusive,
        inclusive_time_definition='nested phase envelopes; do not sum with exclusive categories',
        completed_audited_jobs_per_observed_hour=completed*3600/observed_seconds if observed_seconds else None,
        observed_time_excludes='Actions runner setup, dependency install, artifact upload and between-run queue/wait',
        jobs_completed=completed, jobs_completed_per_hour=completed/hours if hours else None,
        net_runnable_backlog_reduction=sum(reductions) if len(reductions)==len(windows) else None,
        net_runnable_backlog_reduction_per_hour=sum(reductions)/hours if hours and len(reductions)==len(windows) else None,
        jobs_created_by_fixpoint=created, jobs_created_by_fixpoint_per_hour=created/hours if hours else None,
        job_duration=distribution([j['telemetry']['elapsed_seconds'] for j in jobs]),
        case_duration=distribution(list(case_seconds.values())),
        window_duration=distribution([w['telemetry']['elapsed_seconds'] for w in windows]),
        minimum_safety_reserve_seconds=min((w['safety_reserve_seconds'] for w in windows if 'safety_reserve_seconds' in w),default=None),
        case_duration_definition='sum of observed audited windows per case, not full case completion time',
        admission='fixed_one_case_per_window_unchanged')
