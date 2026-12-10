import json
from pathlib import Path
from datetime import date
import pytest

def fixture(name):
    return json.loads((Path(__file__).parent/'fixtures'/name).read_text(encoding='utf-8'))

def test_older_unverified_print_precedes_routine_title_repair(monkeypatch):
    import legislative_enrich as le
    monkeypatch.setattr(le,'source_checked',lambda url:100 if '290' in url else 0)
    known={'290':{'title':'Stav projednávání ke dni: 17. září'},'222':{'title':'Návrh zákona'}}
    # Title repair must not starve a print that has never been checked.
    assert le.print_priority('222',known)<le.print_priority('290',known)
    monkeypatch.setattr(le,'source_checked',lambda url:0)
    assert le.print_priority('290',known)<le.print_priority('222',known)

def test_agriculture_timed_multiday_programme_is_not_numbered():
    from sync_committee_originals import programme
    from sync_agenda import programme_rows
    lines=fixture('psp_290990_lines.json')
    assert programme(lines)==[]
    rows=programme_rows(lines)
    assert any(x.startswith('15. 9. 2026') and 'stavu sucha' in x for x in rows)
    assert any(x.startswith('16. 9. 2026') and 'pěstování zeleniny' in x for x in rows)
    assert not any('hodin' in x or 'OBORNÁ' in x or 'Za předkladatele' in x for x in rows)

def test_senate_timed_programme_preserves_wrapped_titles(monkeypatch):
    import sync_senate as senate
    monkeypatch.setattr(senate,'document_text',lambda url:'\n'.join(fixture('senate_121244_lines.json')))
    rows=list(senate.extract_items('https://www.senat.cz/document','event','2026-09-20',date(2026,9,23),'33').values())
    fiscal=next(x for x in rows if x['print_no']=='278')
    assert '2027 až 2030' in fiscal['title']
    assert fiscal['print_institution']=='Senát'
    assert len(rows)==7
    assert not any('Přizván' in x['title'] or 'Plevný' in x['title'] for x in rows)

def test_official_link_to_different_event_is_rejected(monkeypatch):
    import sync_senate as senate
    monkeypatch.setattr(senate,'document_text',lambda url:'\n'.join(fixture('senate_mismatched_invitation.json')))
    with pytest.raises(ValueError,match='expected meeting'):
        senate.extract_items('https://www.senat.cz/document','event','2026-09-20',date(2026,9,23),'33')
