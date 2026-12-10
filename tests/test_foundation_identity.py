import json
from pathlib import Path

import pytest

from foundation_identity import (case_id, document_id, amendment_id, history_event_id,
                                 vote_id, source_reference_id, document_version_id, stable_key)
from foundation_models import (Activity, SourceTime, SourceReference, ParliamentaryCase,
                               Document, ParliamentaryEvent, RelevanceAssessment, classify_scope)


SCENARIOS = json.loads((Path(__file__).parent / 'fixtures/foundation/scope_cases.json').read_text(encoding='utf8'))['cases']


@pytest.mark.parametrize('scenario', SCENARIOS, ids=lambda c: c['name'])
def test_approved_scope_boundary(scenario):
    activities = [Activity(a['kind'], a['on'], 'synthetic-source') for a in scenario['activity']]
    decision = classify_scope(period=10, status=scenario['status'], created_on=scenario['created_on'], activity=activities)
    assert decision.state == scenario['expected']
    assert decision.reasons


def test_scope_uses_prague_boundary_not_utc_day_and_unknown_is_not_closed():
    assert classify_scope(period=10, status='closed', created_on='2026-08-31T22:00:00Z').state == 'active'
    assert classify_scope(period=10, status='closed', created_on='2026-08-31T21:59:59Z').state == 'metadata_only'
    assert classify_scope(period=9, status='open', created_on='2026-09-01').state == 'outside_period'
    with pytest.raises(ValueError):
        classify_scope(period=10, status='closed', created_on='2026-09-01T00:00:00')


def test_ids_include_period_and_complete_suffix_and_preserve_legacy():
    record = ParliamentaryCase(10, '83', 'Any title', 'bill', legacy_id='PSP:83')
    assert record.id == case_id('10', '083') == 'psp:10:print:83'
    assert record.legacy_id == 'PSP:83'
    assert case_id(9, 83) != record.id
    suffixes = ['0', '1', '1a', 'Z', 'Z1', 'E']
    assert len({document_id(10, 83, suffix) for suffix in suffixes}) == len(suffixes)
    assert amendment_id(10, 1436) != document_id(10, 1436, '0')
    assert history_event_id(10, 123) != vote_id(10, 123)
    assert stable_key('x', 'a:b', 'c') != stable_key('x', 'a', 'b:c')


@pytest.mark.parametrize('bad', ['', '-1', '1/0', True, None, '1.2'])
def test_ambiguous_official_numbers_are_rejected(bad):
    with pytest.raises(ValueError):
        case_id(10, bad)


def test_url_alias_normalizes_only_safe_parts_and_keeps_provenance():
    url = 'https://www.psp.cz/sqw/historie.sqw?T=83&O=10'
    ref = SourceReference('history', url, '2026-09-24T09:00:00Z', 'fixture-1')
    assert ref.original_url == url
    assert ref.id == source_reference_id('history', 'https://www.psp.cz/sqw/historie.sqw?o=10&t=83')
    assert ref.id != source_reference_id('history', url.replace('www.', 'public.'))
    assert ref.id != source_reference_id('history', url + '#different-action')
    with pytest.raises(ValueError):
        source_reference_id('history', url + '&t=84')
    with pytest.raises(ValueError):
        source_reference_id('history', 'https://www.psp.cz.evil.invalid/sqw/historie.sqw')


def test_same_bytes_do_not_merge_different_documents_or_formats():
    a, b = document_id(10, 83, '1'), document_id(10, 83, '2')
    digest = 'a' * 64
    assert document_version_id(a, 'application/pdf', digest) != document_version_id(b, 'application/pdf', digest)
    assert document_version_id(a, 'application/pdf', digest) != document_version_id(a, 'text/html', digest)
    assert document_version_id(a, 'application/pdf', digest) == document_version_id(a, 'application/pdf', digest)


def test_document_publication_is_not_action_or_ingestion_time():
    doc = Document(document_id(10, 83, '5'), case_id(10, 83), 'Statement', 'guarantor', SourceTime('2026-09-18', 'date'))
    event = ParliamentaryEvent(history_event_id(10, 123), doc.case_id, 'statement', document_ids=(doc.id,))
    assert event.occurred_at.value is None
    assert doc.published_at.precision == 'date'
    assert event.id != doc.id
    with pytest.raises(ValueError):
        SourceTime('2026-09-18', 'timestamp')
    assert RelevanceAssessment().score is None
    assert RelevanceAssessment('evaluated', 0).score == 0
    with pytest.raises(ValueError):
        RelevanceAssessment('pending', 0)
