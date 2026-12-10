from datetime import datetime, timezone

from legislative_evidence import select_evidence_prints
from run_sync import NORMAL
from pathlib import Path
from legislative_evidence import parse_votes
from sync_committee_watch import amendment_catalog, recommendation_changes


NOW=datetime(2026,9,23,22,tzinfo=timezone.utc)


def row(no, **metadata):
    return {'id':f'PSP:{no}','print_no':str(no),'metadata':metadata}


def relevance(no, score=6):
    return {'entity_type':'print','entity_id':f'PSP:{no}','score':score}


def test_all_prints_included_regardless_of_parent_or_linked_relevance():
    rows=[row(n) for n in (145,58,69,83,99)]
    rels=[relevance(145),relevance(83,9),relevance(99,3),
          {'entity_type':'amendment','entity_id':'pn-58','score':6},
          {'entity_type':'agenda_item','entity_id':'agenda-69','score':9}]
    selected=select_evidence_prints(rows,rels,[{'id':'agenda-69','print_no':'69'}],
                                    [{'id':'pn-58','print_no':'58'}],10,NOW)
    assert {p['print_no'] for p in selected}=={'145','58','69','83','99'}


def test_failure_rotates_behind_unchecked_prints_and_budget_is_preserved():
    rows=[row(145,evidence_status='retry',evidence_attempt_at='2026-09-22T12:00:00Z'),row(58),row(69)]
    rels=[relevance(n) for n in (145,58,69)]
    assert [p['print_no'] for p in select_evidence_prints(rows,rels,[],[],2,NOW)]==['58','69']
    rows[1]['metadata']['evidence_attempt_at']=NOW.isoformat()
    rows[2]['metadata']['evidence_attempt_at']=NOW.isoformat()
    assert [p['print_no'] for p in select_evidence_prints(rows,rels,[],[],2,NOW)]==['145']


def test_changed_sources_retry_without_repeated_unchanged_full_checks():
    rows=[row(58,content_hash='same',evidence_history_hash='same',evidence_attempt_at='2026-09-21T12:00:00Z'),
          row(69,content_hash='new',evidence_history_hash='old',evidence_attempt_at='2026-09-21T12:00:00Z'),
          row(145,plenary_status='pending_source',evidence_attempt_at='2026-09-23T20:00:00Z')]
    rels=[relevance(n) for n in (58,69,145)]
    assert [p['print_no'] for p in select_evidence_prints(rows,rels,[],[],3,NOW)]==['69']
    rows[0]['metadata']['evidence_attempt_at']='2026-09-15T12:00:00Z'
    assert {p['print_no'] for p in select_evidence_prints(rows,rels,[],[],3,NOW)}=={'58','69'}


def test_zero_budget_defers_but_missing_relevance_does_not_exclude():
    assert select_evidence_prints([row(83)],[relevance(83)],[],[],0,NOW)==[]
    assert select_evidence_prints([row(83)],[],[],[],3,NOW)==[row(83)]


def test_fresh_relevance_precedes_evidence_in_regular_pipeline():
    assert NORMAL[:2]==['legislative_enrich','sync_changes']
    assert NORMAL.index('sync_thematic_relevance')<NORMAL.index('legislative_evidence')


def test_other_print_statement_and_votes_use_official_label_mapping():
    fixtures=Path(__file__).parent/'fixtures'
    catalog=amendment_catalog((fixtures/'print145.html').read_text(encoding='utf8'),'https://www.psp.cz/')
    positions=recommendation_changes((fixtures/'statement145.txt').read_text(encoding='utf8'),catalog)
    mapping={r['label']:r['sd'] for r in positions}
    assert len(positions)==17
    assert mapping['F3']=='1415'
    assert mapping['A1'] is None  # Committee PN is not an individual SD.
    page=(fixtures/'steno145.html').read_text(encoding='utf8')
    votes=parse_votes(page,'145','https://public.psp.cz/eknih/2025ps/stenprot/029schuz/bqbs/b11000401.htm','2026-09-11T12:00:00+02:00',catalog,mapping)
    by_no={v['vote_no']:v for v in votes}
    assert set(by_no)==set(range(89,105))
    assert (by_no[99]['label'],by_no[99]['sd'],by_no[99]['result'])==('F3','1415','zamítnut')
    assert (by_no[104]['kind'],by_no[104]['yes'],by_no[104]['no'],by_no[104]['result'])==('bill',134,0,'přijat')
    assert by_no[95]['sd']=='1284'  # H modifies D, but this vote is on H.
    assert all(v['label']!='A2' for v in votes)  # Explicitly unvotable.
    # A label alone is insufficient without the official mapping.
    assert all(v['kind']=='bill' for v in parse_votes(page,'145','https://public.psp.cz/','2026-09-11',catalog))
