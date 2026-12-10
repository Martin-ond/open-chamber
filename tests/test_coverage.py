from datetime import datetime, timezone
import pytest
from coverage import compare_coverage, backlog_report


def test_equal_counts_of_different_ids_are_not_complete():
    result = compare_coverage(['a','b'], ['a','c'], source_complete=True)
    assert result['status'] == 'partial'
    assert result['details'] == {'missing_ids': ['b'], 'extra_ids': ['c']}


@pytest.mark.parametrize('complete,expected', [(False,['a']), (True,None)])
def test_unknown_denominator_or_partial_fetch_never_verified(complete, expected):
    assert compare_coverage(expected, ['a'], source_complete=complete)['status'] == 'unverified'


def test_dimensions_can_disagree_and_failed_fetch_is_not_zero_source():
    assert compare_coverage(['a','b'], ['a','b'], source_complete=True)['status'] == 'verified'
    assert compare_coverage(['a','b'], ['a'], source_complete=True, dimension='content')['status'] == 'partial'
    assert compare_coverage(None, ['a','b'], source_complete=False, failed=True)['status'] == 'failed'


def test_blocked_backlog_age_is_not_hidden_or_reset():
    report = backlog_report([{'state': 'blocked', 'enqueued_at': '2026-09-01T00:00:00Z'},
                             {'state': 'retry', 'enqueued_at': '2026-09-23T00:00:00Z'}],
                            datetime(2026,9,24,tzinfo=timezone.utc))
    assert report['oldest_age_seconds'] == {'blocked': 23*86400, 'retry': 86400}


def test_backlog_growth_uses_wall_clock_and_does_not_claim_health_from_completion():
    first=backlog_report([{'state':'pending','enqueued_at':'2026-09-01T00:00:00Z'}],datetime(2026,9,24,tzinfo=timezone.utc))
    second=backlog_report([{'state':'pending','enqueued_at':'2026-09-01T00:00:00Z'},
                          {'state':'retry','enqueued_at':'2026-09-23T00:00:00Z'}],datetime(2026,9,24,1,tzinfo=timezone.utc),first)
    assert second['oldest_pending_age']==23*86400+3600
    assert second['retry_age'] is None  # Legacy rows have no actual state-entry evidence.
    assert second['queue_growth_per_hour']==1
    assert second['health']=='growing'
    assert first['health']=='unverified'


def test_retry_and_blocked_state_age_is_distinct_from_total_wait():
    report=backlog_report([{'state':'retry','enqueued_at':'2026-09-01T00:00:00Z','payload':{'first_retry_at':'2026-09-23T23:00:00Z'}},
        {'state':'blocked','enqueued_at':'2026-09-01T00:00:00Z','payload':{'blocked_since':'2026-09-23T22:00:00Z'}}],datetime(2026,9,24,tzinfo=timezone.utc))
    assert report['retry_age']==3600 and report['blocked_age']==7200
    assert report['oldest_age_seconds']['retry']==23*86400
