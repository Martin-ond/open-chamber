from pathlib import Path
from copy import deepcopy
import pytest
from foundation_events import transcript_votes
from amendment_interpretation import vote_result
from voting_scope import direct_sd_sequence,suitability,pn_event_scope,verify_vote_proof
from phase_review import reconcile

BASE=Path(__file__).parent/'fixtures/interpretation'
URL='https://www.psp.cz/eknih/2025ps/stenprot/029schuz/bqbs/b12300201.htm'
CASE={'id':'psp:10:print:144','print_no':'144','period':10}
NOW='2026-09-27T00:00:00Z'

def real():
    return transcript_votes((BASE/'pn1435-transcript.html').read_text(encoding='utf8'),CASE,URL,NOW,'2026-09-11',{'1435'})

def test_real_1435_106_is_global_88521_not_whole_bill_107():
    rows=real();v=next(r for r in rows if r['metadata']['official_id']=='vote:88521');m=v['metadata']
    assert m['vote_no']==106 and m['meeting_no']==29 and m['present']==134
    assert m['yes']==43 and m['no']==69 and m['outcome']=='rejected'
    assert [l['sd_no'] for l in m['amendment_links']]==['1435']
    assert m['amendment_link_state']=='candidate'
    proof=vote_result((BASE/'pn1435-vote.html').read_text(encoding='utf8'))
    assert all(proof[k]==m[k] for k in ('meeting_no','vote_no','yes','no','outcome'))
    verify_vote_proof(m,proof,'https://www.psp.cz/sqw/hlasy.sqw?g=88521')
    with pytest.raises(ValueError,match='Global vote'):
        verify_vote_proof(m,proof,'https://www.psp.cz/sqw/hlasy.sqw?g=106')
    with pytest.raises(ValueError,match='meeting'):
        verify_vote_proof(m,{**proof,'meeting_no':30},m['vote_url'])
    with pytest.raises(ValueError,match='result conflict'):
        verify_vote_proof(m,{**proof,'vote_no':88521},m['vote_url'])
    m.update(vote_result=proof,amendment_link_state='verified')
    assert suitability(v,'1435')=='VALID_FOR_PN_RESULT'
    bill=next(r for r in rows if r['metadata']['official_id']=='vote:88522')
    assert not bill['metadata'].get('amendment_links')

def test_short_statements_between_subject_and_vote_and_group():
    p=['Nyní budeme hlasovat pozměňovací návrh pod sněmovním dokumentem 1435.',
       'Stanovisko výboru nebylo přijato. Stanovisko navrhovatele nesouhlasné.', 'Zahajuji hlasování.']
    assert direct_sd_sequence(p,{'1435'},URL)[0]['sd_no']=='1435'
    assert len(direct_sd_sequence(['Hlasujeme společně o PN 1435 a PN 1436.'],{'1435','1436'},URL))==2
    assert not direct_sd_sequence(['Hlasujeme o PN 1435 a PN 1436.'],{'1435','1436'},URL)
    assert not direct_sd_sequence(p+['Hlasujeme o návrhu zákona jako celku.'],{'1435'},URL)
    assert not direct_sd_sequence(p+['Dlouhá rozprava.']*7,{'1435'},URL)
    assert not direct_sd_sequence(p+['x'*1801],{'1435'},URL)

def test_scope_without_vote_proof_remains_review_required():
    e=next(r for r in real() if r['metadata']['official_id']=='vote:88521')
    assert suitability(e)=='REVIEW_REQUIRED'
    assert pn_event_scope(e,'1435') and not pn_event_scope(e,'999')
    e['metadata']['summary']='Hlasování bylo prohlášeno za zmatečné.'
    assert suitability(e)=='CONFUSED / INVALIDATED' and not pn_event_scope(e,'1435')
    e['metadata']['voting_suitability']={'state':'SOURCE_UNAVAILABLE'}
    assert suitability(e)=='SOURCE_UNAVAILABLE'

@pytest.mark.parametrize('metadata',[
 {'official_id':'vote:87939','outcome':'review_required','summary':'Zmatečné hlasování'},
 {'official_id':'vote:88448','outcome':'adopted','summary':'Sloučení rozpravy ST76 a ST77','voting_suitability':{'state':'SOURCE_UNAVAILABLE'}},
 {'official_id':'vote:88522','summary':'Sněmovna návrh zákona schválila'},
 {'official_id':'vote:87898','summary':'Garanční výbor se návrhem nezabýval'},
])
def test_same_print_is_not_individual_pn_dependency(metadata):
    a={'id':'pn','sd_no':'1435','submitted_on':'2026-06-24','source_metadata':{'result_checks':{'plenary':{}}}}
    e={'id':'event','change_type':'vote','body_id':'PSP','occurred_on':'2026-09-11','metadata':metadata}
    result=reconcile([a],{}, {},{'event':e},[],[],[],NOW,case_event_ids=['event'])[0]
    check=result['source_metadata']['result_checks']['plenary']
    assert 'event:event' not in check['required_sources']
    assert not check['source_review_complete']  # Removing false dependencies is not completion.
