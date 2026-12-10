"""Coverage compares source identity sets, never client scores or just counts."""
from datetime import datetime, timezone


def compare_coverage(expected_ids, actual_ids, *, source_complete, dimension='evidence', failed=False):
    if dimension not in {'evidence', 'content', 'interpretation'}:
        raise ValueError('Unknown coverage dimension')
    actual = set(actual_ids)
    expected = None if expected_ids is None else set(expected_ids)
    missing = None if expected is None else sorted(expected - actual)
    extra = None if expected is None else sorted(actual - expected)
    verified = source_complete and expected is not None and not missing and not extra and not failed
    status = 'verified' if verified else 'failed' if failed else 'partial' if source_complete and expected is not None else 'unverified'
    return {'dimension': dimension, 'status': status, 'source_complete': bool(source_complete and not failed),
            'expected_count': None if expected is None else len(expected), 'actual_count': len(actual),
            'details': {'missing_ids': missing, 'extra_ids': extra}}


def backlog_report(jobs, now=None, previous=None):
    now = now or datetime.now(timezone.utc)
    counts, oldest, first, state_ages = {}, {}, {}, {}
    for job in jobs:
        state = job['state']
        counts[state] = counts.get(state, 0) + 1
        if state != 'completed':
            stamp = datetime.fromisoformat(job['enqueued_at'].replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                raise ValueError('Backlog timestamp requires timezone')
            age = max(0, (now - stamp).total_seconds())
            oldest[state] = max(oldest.get(state, 0), age)
            first[state] = min(first.get(state, stamp), stamp)
            state_stamp=(job.get('payload') or {}).get('first_retry_at' if state=='retry' else 'blocked_since' if state=='blocked' else 'state_entered_at')
            if state_stamp:
                entered=datetime.fromisoformat(state_stamp.replace('Z','+00:00'))
                if entered.tzinfo is None:raise ValueError('State timestamp requires timezone')
                state_ages[state]=max(state_ages.get(state,0),max(0,(now-entered).total_seconds()))
    backlog = sum(v for k, v in counts.items() if k != 'completed')
    rate = None
    if previous:
        elapsed = (now-datetime.fromisoformat(previous['observed_at'])).total_seconds()
        if elapsed > 0:
            rate = (backlog-previous['backlog_size'])*3600/elapsed
    return {'counts': counts, 'oldest_age_seconds': oldest,
            'first_enqueued_at': {k:v.isoformat() for k,v in first.items()},
            'oldest_pending_age': oldest.get('pending'), 'retry_age': state_ages.get('retry'),
            'blocked_age': state_ages.get('blocked'), 'observed_at': now.isoformat(),
            'backlog_size': backlog, 'queue_growth_per_hour': rate,
            'health': 'blocked' if counts.get('blocked') else 'growing' if rate is not None and rate > 0 else 'unverified'}
