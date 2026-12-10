from copy import deepcopy
from result_source_inventory import build_inventory, complete, CATEGORIES
from foundation_identity import stable_key

PN = dict(id='pn:1', case_id='case:1', sd_no='1', submitted_on='2026-09-01')
SOURCE = dict(venue='plenary', body_id='PSP', phase='plenary_vote', occurred_on='2026-09-02',
              covered_sd=['1'], scope_evidence='explicit SD 1', source_url='https://www.psp.cz/2025/stenprot/1/001.htm')


def closed_inventory():
    prior = dict(categories={})
    initial = build_inventory(PN, 'plenary', {'transcript': SOURCE}, {}, {}, [], ['e'])
    for kind in CATEGORIES['plenary']:
        prior['categories'][kind] = dict(closure=dict(state='closed', case_id=PN['case_id'], amendment_id=PN['id'],
            venue='plenary', source_type=kind, source_ids=['transcript'] if kind == 'transcript' else [],
            case_event_ids=['e'], enumeration_method='explicit_proceeding_source_inventory',
            source_fingerprint=stable_key('inventory-category-input', initial['categories'][kind]['discovered_sources']),
            scope_reason='explicit PN phase proceeding', closure_reason='all official proceeding references enumerated',
            evidence=[dict(source_url='https://www.psp.cz/sqw/historie.sqw?t=1', sha256='abc',
                           checked_at='2026-09-28T00:00:00Z', scope_reason='scoped proceeding register')]))
    return build_inventory(PN, 'plenary', {'transcript': SOURCE}, {}, {}, [], ['e'], previous=prior)


def test_known_sources_or_pn_registry_cannot_close_categories():
    value = build_inventory(PN, 'plenary', {'transcript': SOURCE}, {}, {}, [], ['e'],
                            previous=dict(state='complete', expected_count=1))
    assert value['state'] == 'unknown'
    assert not complete(value, PN, 'plenary', {'transcript': SOURCE}, ['e'])
    assert value['categories']['transcript']['discovered_sources']['transcript']['applicability'] == 'applicable'


def test_enumeration_complete_is_not_processing_complete():
    value = closed_inventory()
    assert complete(value, PN, 'plenary', {'transcript': SOURCE}, ['e'])
    assert value['categories']['transcript']['processed_sources'] == []


def test_later_event_or_source_invalidates_closure():
    value = closed_inventory()
    assert not complete(value, PN, 'plenary', {'transcript': SOURCE}, ['e', 'later'])
    changed = build_inventory(PN, 'plenary', {'transcript': SOURCE, 'new': SOURCE}, {}, {}, [], ['e'], previous=value)
    assert changed['state'] == 'unknown'


def test_unavailable_and_unresolved_remain_distinct():
    source = {**SOURCE, 'covered_sd': [], 'scope_evidence': None}
    jobs = [dict(id='job', state='retry', payload=dict(url=SOURCE['source_url']), last_error_code='ReadTimeout')]
    value = build_inventory(PN, 'plenary', {'transcript': source}, {}, {}, jobs, ['e'])
    category = value['categories']['transcript']
    assert category['unavailable_sources']['transcript'][0]['reason'] == 'ReadTimeout'
    assert 'transcript' in category['unresolved_sources']
    assert value['state'] == 'unknown'


def test_predating_source_retained_but_excluded_from_current_phase():
    source = {**SOURCE, 'occurred_on': '2026-08-01'}
    value = build_inventory(PN, 'plenary', {'transcript': source}, {}, {}, [], ['e'])
    assert value['excluded_sources']['transcript']['reason'] == 'source_predates_amendment'
    assert value['source_ids'] == ['transcript']


def test_unknown_source_type_never_closes_inventory():
    source = {**SOURCE, 'source_url': 'https://www.psp.cz/unknown'}
    value = build_inventory(PN, 'plenary', {'unknown': source}, {}, {}, [], ['e'], previous=closed_inventory())
    assert value['state'] == 'unknown' and 'unclassified' in value['categories']


def test_different_pn_or_phase_cannot_reuse_closure():
    value = closed_inventory()
    assert not complete(value, {**PN, 'id': 'other'}, 'plenary', {'transcript': SOURCE}, ['e'])
    assert not complete(value, PN, 'committee', {'transcript': SOURCE}, ['e'])
