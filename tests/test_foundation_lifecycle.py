from pathlib import Path
from psp_registry import parse_registry
from foundation_lifecycle import registry_events
from foundation_events import history_events

BASE=Path(__file__).parent/'fixtures/foundation'
NOW='2026-09-24T12:00:00Z'


def test_real_registry_lifecycle_and_vote_identity_agree_with_history():
    names=['tisky.unl','tisky_za.unl','druh_tisku.unl','stavy.unl','hist.unl','typ_stavu.unl','typ_akce.unl','prechody.unl']
    registry=parse_registry({name:(BASE/name).read_text(encoding='utf8') for name in names})
    case=next(c for c in registry['cases'] if c['print_no']=='145')
    rows=registry_events(case,NOW)
    assert rows and case['source_metadata']['lifecycle']['label']
    votes=[e for e in rows if e['change_type']=='vote']
    html,_=history_events((BASE/'pilot-history145.html').read_text(encoding='utf8'),case,NOW)
    assert {e['id'] for e in votes}&{e['id'] for e in html}
    assert all(e['metadata']['evidence']['history_id'] for e in rows)
    assert all(e['occurred_at'] is None for e in rows if e['metadata']['registry_history']['date'].endswith('00:00'))


def test_transition_identity_and_unknown_time_do_not_depend_on_title_or_ingestion():
    step={'id':'100','date':None,'transition_id':'10','action':'Předložen'}
    case={'period':10,'source_metadata':{'registry_history':[step]}}
    first=registry_events(case,NOW)[0]
    step['action']='Opravený popis'
    second=registry_events(case,'2026-09-25T00:00:00Z')[0]
    assert first['id']==second['id']
    assert first['occurred_precision']=='unknown'
    assert first['body_id'] is None
