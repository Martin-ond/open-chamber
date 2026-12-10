"""Pure foundation contracts, with no network, environment, or persistence IO."""
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from foundation_identity import case_id, source_reference_id


COVERAGE_START = date(2026, 9, 1)
CURRENT_PERIOD = 10
PRAGUE = ZoneInfo('Europe/Prague')


def calendar_date(value):
    """Preserve date precision; convert actual timestamps to the coverage timezone."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError('Timestamp requires timezone')
        return value.astimezone(PRAGUE).date()
    if isinstance(value, date):
        return value
    if len(value) == 10:
        return date.fromisoformat(value)
    return calendar_date(datetime.fromisoformat(value.replace('Z', '+00:00')))


@dataclass(frozen=True)
class SourceTime:
    value: str | None = None
    precision: Literal['unknown', 'date', 'timestamp'] = 'unknown'

    def __post_init__(self):
        if self.precision not in {'unknown', 'date', 'timestamp'}:
            raise ValueError('Invalid time precision')
        if self.value is None:
            if self.precision != 'unknown':
                raise ValueError('Missing date cannot have known precision')
        elif self.precision == 'unknown':
            raise ValueError('Known date requires precision')
        else:
            calendar_date(self.value)
            if (len(self.value) == 10) != (self.precision == 'date'):
                raise ValueError('Time precision does not match value')


@dataclass(frozen=True)
class Activity:
    kind: str
    on: str | None
    source_reference: str

    def __post_init__(self):
        if not self.kind or not self.source_reference:
            raise ValueError('Activity requires source evidence')
        calendar_date(self.on)


@dataclass(frozen=True)
class ScopeDecision:
    state: Literal['active', 'metadata_only', 'needs_verification', 'outside_period']
    reasons: tuple[str, ...]


def classify_scope(*, period, status, created_on, activity=(), start=COVERAGE_START):
    """Status is already source-verified by an adapter, not guessed from keywords.

    A recent observed content change may activate processing but its observation
    date must never become the occurred_at of a parliamentary event.
    """
    if period != CURRENT_PERIOD:
        return ScopeDecision('outside_period', ('different_period',))
    if status not in {'open', 'closed', 'unknown'}:
        raise ValueError('Expected verified lifecycle classification')
    created = calendar_date(created_on)
    reasons = []
    if status == 'open':
        reasons.append('live_case')
    if created is not None and created >= start:
        reasons.append('case_since_start')
    uncertain = created is None or status == 'unknown'
    for observation in activity:
        on = calendar_date(observation.on)
        if on is None:
            uncertain = True
        elif on >= start:
            reasons.append('activity:' + observation.kind)
    if reasons:
        return ScopeDecision('active', tuple(sorted(set(reasons))))
    if uncertain:
        return ScopeDecision('needs_verification', ('unknown_status_or_date',))
    return ScopeDecision('metadata_only', ('closed_before_start_without_new_activity',))


@dataclass(frozen=True)
class ParliamentaryCase:
    period: int
    print_no: str
    title: str
    psp_type: str
    lifecycle: Literal['open', 'closed', 'unknown'] = 'unknown'
    legacy_id: str | None = None
    official_registry_id: str | None = None

    @property
    def id(self):
        return case_id(self.period, self.print_no)


@dataclass(frozen=True)
class SourceReference:
    source_type: str
    original_url: str
    first_detected_at: str
    parser_version: str
    last_verified_at: str | None = None

    def __post_init__(self):
        source_reference_id(self.source_type, self.original_url)
        SourceTime(self.first_detected_at, 'timestamp')
        if self.last_verified_at:
            SourceTime(self.last_verified_at, 'timestamp')
        if not self.parser_version:
            raise ValueError('Parser version required')

    @property
    def id(self):
        return source_reference_id(self.source_type, self.original_url)


@dataclass(frozen=True)
class Document:
    id: str
    case_id: str
    title: str
    psp_type: str
    published_at: SourceTime = field(default_factory=SourceTime)
    source_reference_ids: tuple[str, ...] = ()
    # Separate individual SD proposals from collective print documents.
    kind: Literal['print_document', 'written_amendment', 'attachment'] = 'print_document'


@dataclass(frozen=True)
class ParliamentaryEvent:
    id: str
    case_id: str
    change_type: str
    occurred_at: SourceTime = field(default_factory=SourceTime)
    institution: str = 'PSP'
    body_id: str | None = None
    source_reference_ids: tuple[str, ...] = ()
    document_ids: tuple[str, ...] = ()
    parent_event_id: str | None = None
    interpretation_state: Literal['pending', 'verified', 'blocked'] = 'pending'


@dataclass(frozen=True)
class RelevanceAssessment:
    state: Literal['pending', 'evaluated'] = 'pending'
    score: int | None = None
    topics: tuple[str, ...] = ()
    reason: str | None = None

    def __post_init__(self):
        if self.state not in {'pending', 'evaluated'}:
            raise ValueError('Invalid relevance state')
        if self.state == 'pending' and self.score is not None:
            raise ValueError('Unprocessed is not low relevance')
        if self.state == 'evaluated' and (type(self.score) is not int or not 0 <= self.score <= 10):
            raise ValueError('Evaluated relevance requires score 0..10')
