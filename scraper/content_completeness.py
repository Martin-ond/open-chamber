"""Scoped content observations in the existing sync report; no I/O or new queue."""
from collections import Counter

STATES = {'COMPLETE', 'NOT PUBLISHED', 'UNVERIFIED', 'MISSING', 'EXTRACTION FAILED', 'PARTIAL'}
_observations = {}


def reset():
    _observations.clear()


def observations(identity):
    return [dict(row) for row in _observations.values() if row['identity']==identity]


def forget(identity,kind):
    for key in list(_observations):
        if key[:2]==(identity,kind):del _observations[key]


def failure_reason(exc):
    message=str(exc).lower()
    for token,reason in [('cooldown','source_cooldown'),('host unavailable','host_circuit'),
                         ('reserve','time_reserve'),('budget','bounded_budget')]:
        if token in message:return reason
    status=getattr(getattr(exc,'response',None),'status_code',None)
    if status:return 'http_'+str(status)
    return type(exc).__name__+(':'+type(exc.__cause__).__name__ if exc.__cause__ else '')


def observe(identity, kind, source_url, *, verified=False, published=False,
            stored=False, extracted=False, extraction_failed=False, partial=False,
            absence_verified=False, reason=None, repair=None, checked_at=None):
    # A link is publication evidence, not proof of a successful download. A
    # previously stored text is not proof that a failed refresh is current.
    if not verified:
        state = 'UNVERIFIED'
    elif extraction_failed:
        state = 'EXTRACTION FAILED'
    elif partial:
        state = 'PARTIAL'
    elif published and stored and extracted:
        state = 'COMPLETE'
    elif published:
        state = 'MISSING'
    elif absence_verified:
        state = 'NOT PUBLISHED'
    else:
        state = 'UNVERIFIED'
    row = dict(identity=identity, kind=kind, source_url=source_url, state=state,
               reason=reason, repair=repair, checked_at=checked_at,
               scope='observed_source_only')
    _observations[(identity, kind, source_url)] = row
    return row


def report():
    rows = sorted(_observations.values(), key=lambda r:(r['kind'], r['identity'], r['source_url'] or ''))
    counts = dict(Counter(r['state'] for r in rows))
    gaps=[r for r in rows if r['state'] not in ('COMPLETE', 'NOT PUBLISHED')]
    return dict(scope='observed_sources_only_not_global_coverage', checked=len(rows),
                counts=counts, gaps=gaps[:100], gaps_truncated=max(0,len(gaps)-100),
                status='PARTIAL' if any(r['state'] not in ('COMPLETE', 'NOT PUBLISHED') for r in rows) else
                       'COMPLETE' if rows else 'UNVERIFIED')
