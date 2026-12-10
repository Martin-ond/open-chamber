from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

import legislative_evidence as evidence


NOW = datetime(2026, 9, 24, 9, tzinfo=timezone.utc)


@pytest.mark.parametrize('score', [None, 0, 3, 6, 9, 10])
def test_relevance_cannot_change_selection_or_order(score):
    rows = [{'id': f'PSP:{n}', 'print_no': str(n), 'metadata': {}} for n in range(1, 13)]
    rels = [] if score is None else [{'entity_type': 'print', 'entity_id': p['id'], 'score': score} for p in rows]
    before = deepcopy(rows)
    assert [p['id'] for p in evidence.select_evidence_prints(rows, rels, [], [], 3, NOW)] == ['PSP:1', 'PSP:10', 'PSP:11']
    assert rows == before


def test_oldest_first_rotation_reaches_every_unrated_print():
    rows = [{'id': f'PSP:{n:02}', 'print_no': str(n), 'metadata': {}} for n in range(1, 13)]
    seen = []
    for run in range(4):
        now = NOW + timedelta(hours=12 * run)
        selected = evidence.select_evidence_prints(rows, [], [], [], 3, now)
        seen.extend(p['id'] for p in selected)
        for p in selected:
            p['metadata'] = {'evidence_attempt_at': now.isoformat(), 'evidence_status': 'retry'}
    assert len(seen) == len(set(seen)) == 12


def test_main_never_reads_client_relevance_and_preserves_failed_evidence(monkeypatch):
    row = {'id': 'PSP:1', 'print_no': '1', 'source_url': 'https://www.psp.cz/sqw/historie.sqw?o=10&t=1',
           'metadata': {'committee_positions': [{'source_url': 'known', 'recommendations': ['preserved']}]}}
    queries, writes = [], []
    monkeypatch.setenv('SUPABASE_URL', 'https://example.invalid')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY', 'test-only')
    def read(api, key, query):
        queries.append(query)
        assert query == 'legislative_prints?select=*&institution=eq.PSP'
        return [deepcopy(row)]
    def fail(_):
        raise ValueError('synthetic source failure')
    monkeypatch.setattr(evidence, 'get_all', read)
    monkeypatch.setattr(evidence, 'collect', fail)
    monkeypatch.setattr(evidence, 'upsert_changed', lambda api, key, table, data: writes.extend(data))
    evidence.main()
    assert len(queries) == 1 and len(writes) == 1
    assert writes[0]['metadata']['committee_positions'] == row['metadata']['committee_positions']
    assert writes[0]['metadata']['evidence_status'] == 'retry'


def test_one_urgent_slot_keeps_oldest_unrated_work_and_uses_injected_clock():
    rows = [{'id': f'PSP:{n}', 'print_no': str(n), 'metadata': {}} for n in range(1, 5)]
    rows[3]['metadata'] = {'content_hash': 'new', 'evidence_history_hash': 'old',
                           'page_text_excerpt': '3. Čtení proběhlo 23. 9. 2026',
                           'evidence_attempt_at': '2026-09-22T00:00:00Z'}
    assert [p['print_no'] for p in evidence.select_evidence_prints(rows, [], [], [], 3, NOW)] == ['4', '1', '2']
    assert evidence.select_evidence_prints(rows, [], [], [], 1, NOW) == [rows[0]]
