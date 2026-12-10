from pathlib import Path
import pytest
from agenda_structure import metadata_kind
from sync_agenda import programme_rows
from sync_committee_originals import programme
from amendment_interpretation import procedure_map,merge_procedures,vote_result,amendment_summary,dependency_outcomes,explicit_nonvote
from foundation_events import transcript_votes,committee_recommendations
from test_foundation_events import case,NOW

BASE=Path(__file__).parent/'fixtures'
URL='https://www.psp.cz/sqw/text/orig2.sqw?idd=277852'

def test_actual_organizing_invitation_has_six_items_not_term_header():
    lines=(BASE/'interpretation/committee291011.txt').read_text(encoding='utf8').splitlines()
    rows=programme(lines)
    assert len(rows)==6
    assert [r['position'] for r in rows]==list(range(1,7))
    assert all('volební období' not in r['title'] for r in rows)
    assert len(programme_rows(lines))==6
    assert 'zahraničních návštěv' in rows[3]['title']
    for line in ['10. volební období','na 20. schůzi','2026','v místnosti č. A106','PROGRAM JEDNÁNÍ']:
        assert metadata_kind(line)
    for line in ['10. Informace o volebním období','Návrh termínu a pořadu 21. schůze','Zpráva o místě konání']:
        assert not metadata_kind(line)

def mapping():
    return procedure_map((BASE/'statement145.txt').read_text(encoding='utf8'),
        {'1149','1150','1081','1063','1168','1416','1419','1452','1284','1261','1415','1453','1454','1455','1456'},URL,'version')

def test_real_procedure_and_transcript_reconstruct_1149_without_guessing_vote_order():
    html=(BASE/'interpretation/transcript145.html').read_text(encoding='utf8')
    rows=transcript_votes(html,case('145'),'https://www.psp.cz/eknih/2025ps/stenprot/029schuz/bqbs/b11000401.htm',NOW,known_sd={x['sd_no'] for x in mapping().values()},procedures=mapping())
    b=next(e for e in rows if e['metadata']['vote_no']==91)
    assert b['metadata']['amendment_links'][0]['sd_no']=='1149'
    assert b['metadata']['amendment_link_state']=='candidate'
    proof=vote_result((BASE/'interpretation/vote88506.html').read_text(encoding='utf8'))
    assert all(proof[k]==b['metadata'][k] for k in ['vote_no','yes','no','outcome'])
    assert proof['outcome']=='adopted' # User's rejected example was illustrative, not factual.
    f3=next(e for e in rows if e['metadata']['vote_no']==99)
    assert f3['metadata']['amendment_links'][0]['label']=='F3' # explicit stenographic correction E3 -> F3
    assert f3['metadata']['outcome']=='rejected'

def test_group_vote_exact_members_and_uncertain_subject():
    base='<div id="main-content"><p align="center">sněmovní tisk 145</p><p>{}</p><p><a href="/sqw/hlasy.sqw?g=1">Hlasování číslo 1</a> pro 100 proti 20 návrh byl přijat</p></div>'
    for subject,expected in [('Hlasujeme společně pod písmeny B1 a C1.',2),('Hlasujeme o celém návrhu zákona.',0),('Hlasujeme pod písmenem Z9.',0)]:
        row=transcript_votes(base.format(subject),case('145'),URL,NOW,procedures=mapping())[0]
        assert len(row['metadata'].get('amendment_links',[]))==expected
        if expected:assert all(x['group_vote'] for x in row['metadata']['amendment_links'])
    assert merge_procedures([mapping(),{'B1':{'sd_no':'999'}}]).get('B1') is None

def test_transcript_stops_before_next_print():
    html='<div id="main-content"><p>sněmovní tisk 145</p><p>Končím projednávání tohoto bodu.</p><p>Hlasujeme pod písmenem B1.</p><p><a href="/sqw/hlasy.sqw?g=1">Hlasování číslo 1</a> pro 100 proti 20 návrh byl přijat</p></div>'
    assert transcript_votes(html,case('145'),URL,NOW,procedures=mapping())==[]

def test_conditional_unvotability_requires_approved_rule_and_verified_trigger():
    rule='při přijetí A4 je B2 nehlasovatelný'
    votes=[{'id':'vote1','metadata':{'outcome':'adopted','amendment_link_state':'verified','amendment_links':[{'label':'A4'}]}}]
    assert not dependency_outcomes(rule,mapping(),votes)
    result=dependency_outcomes(rule,mapping(),votes,procedure_approved=True)
    assert result[0]['state']=='unvotable' and result[0]['dependency_event_id']=='vote1'
    assert not explicit_nonvote(rule,mapping(),URL)
    assert explicit_nonvote('B2 je stažen.',mapping(),URL)[0]['state']=='withdrawn'
    assert explicit_nonvote('O B2 nebylo hlasováno.',mapping(),URL)[0]['state']=='not_voted'
    assert not explicit_nonvote('Pokud projde A4, o B2 nebude hlasováno.',mapping(),URL)
    votes[0]['metadata']['amendment_link_state']='unverified'
    assert not dependency_outcomes(rule,mapping(),votes,procedure_approved=True)

def test_summary_is_exact_source_extract_not_outcome_inference():
    raw='Pozměňovací návrh\nOdůvodnění\nNavrhuje se rozšíření práva být zapomenut i na hypotéky. Cílem úpravy je zlepšit přístup ke spotřebitelskému úvěru.'
    summary=amendment_summary(raw,URL,'v1')
    assert summary['state']=='verified_extract' and summary['version_id']=='v1'
    assert all(q in raw for q in summary['quotes'])
    assert amendment_summary('Pozměňovací návrh bez čitelného věcného textu.',URL,'v1')['state']=='unverified'
    contextual='Odůvodnění: Směrnice rozšiřuje svou působnost i na spotřebitelské úvěry poskytované zdarma. Cílem tohoto pozměňovacího návrhu je zavést zjednodušený postup pro elektronické posouzení úvěruschopnosti u odložených plateb.'
    assert amendment_summary(contextual,URL,'v1')['text'].startswith('Cílem tohoto pozměňovacího návrhu')

def test_conflicting_committee_positions_stay_unverified():
    assert committee_recommendations('B1 (SD 1149). B1 doporučující. B1 nedoporučující.',{'1149'},URL,'body')==[]

def test_real_read_pn_has_concrete_sourced_summary():
    from docx import Document
    from docx_text import lines
    text='\n'.join(lines(Document(BASE/'foundation/pn-1056.docx')))
    result=amendment_summary(text,URL,'version-1056')
    assert result['state']=='verified_extract' and '§ 116a' in result['text']
    assert 'překročení' in result['text']
