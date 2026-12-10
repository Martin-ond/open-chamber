import pytest
from relevance import score
from thematic_inputs import calendar_sources


def block(text, identity='source-1'):
    return {'text': text, 'id': identity, 'label': 'Bod 1 → ST 235 / PN 1813',
            'url': 'https://www.psp.cz/sqw/historie.sqw?o=10&t=235'}


def test_source_identity_and_print_period_linkage_preserved():
    events = [{'id': 'e', 'institution': 'PSP', 'period': 10, 'organ_name': 'Platformová práce', 'title': 'Výbor'}]
    agenda = [{'id': 'i', 'event_id': 'e', 'position': 1, 'title': 'Novela', 'print_no': '235'}]
    pn = [{'id': 'right', 'institution': 'PSP', 'period': 10, 'print_no': '235', 'amendment_no': '1813',
           'raw_text': 'Pracovní podmínky kurýrů digitálních platforem', 'source_url': 'https://www.psp.cz/source',
           'document_url': 'https://www.psp.cz/sqw/text/orig2.sqw?idd=1', 'metadata': {'content_hash': 'confirmed-hash'}},
          {'id': 'wrong', 'institution': 'PSP', 'period': 9, 'print_no': '235', 'raw_text': 'Taxislužba'}]
    evidence = calendar_sources(events, agenda, [], pn)
    blocks=evidence['agenda_item','i']
    assert any(b['id']=='right' and b['url'].endswith('idd=1') and b['content_hash']=='confirmed-hash' for b in blocks)
    assert all(b['id']!='wrong' for b in blocks)
    assert len(pn) == 2  # No source mutation or deletion.


def test_procedural_item_cannot_inherit_print_relevance():
    evidence = calendar_sources([{'id': 'e'}], [{'id': 'i', 'event_id': 'e', 'title': 'Různé', 'print_no': '1'}],
                                [{'id': 'p', 'print_no': '1', 'title': 'Platformová práce'}], [])
    assert evidence['agenda_item', 'i'] == []


@pytest.mark.parametrize('failed', ['sync_plenary','sync_committee_originals','legislative_enrich'])
def test_partial_areas_preserve_dependency_boundaries(failed):
    from sync_thematic_relevance import verified_for_relevance as ready
    stages={s:'success' for s in ('sync_plenary','sync_calendar','sync_committee_originals','legislative_enrich','sync_senate','sync_committee_watch')}
    stages[failed]='partial'
    plenary={'id':'psp:plenary:10:34','institution':'PSP'}
    committee={'id':'psp:invite:1','institution':'PSP'}
    assert ready('event',{'id':'senate','institution':'Senat'},None,stages)
    assert ready('agenda_item',{'print_no':'67'},plenary,stages)==(failed=='sync_committee_originals')
    assert ready('agenda_item',{'print_no':'67'},committee,stages)==(failed=='sync_plenary')
    assert not ready('amendment',{'metadata':{'document_status':'retry'}},None,stages)


def test_completed_print_inside_partial_enrichment_is_independent():
    from sync_thematic_relevance import verified_for_relevance as ready
    stages={'legislative_enrich':'partial','sync_plenary':'success'}
    confirmed={'print':['PSP:83'],'amendment':['pn1010']}
    assert ready('print',{'id':'PSP:83'},None,stages,confirmed)
    assert not ready('print',{'id':'PSP:67'},None,stages,confirmed)
    assert ready('amendment',{'id':'pn1010'},None,stages,confirmed)
    assert not ready('amendment',{'id':'pn1040'},None,stages,confirmed)
    assert ready('agenda_item',{'print_no':'83'},{'id':'psp:plenary:10:34'},stages,confirmed)
    assert not ready('agenda_item',{'print_no':'67'},{'id':'psp:plenary:10:34'},stages,confirmed)
