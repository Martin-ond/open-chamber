from copy import deepcopy
import hashlib
import pytest
from dependency_assessment import procedure_vote, scoped_rule_effect, mapped_scope, preserve_assessed_sources
from amendment_interpretation import procedure_map


@pytest.mark.parametrize('context',[
    'Nyní budeme hlasovat o proceduře, tak jak byla přednesena paní zpravodajkou. Zahajuji hlasování.',
    'Budeme tedy hlasovat o návrhu procedury, kterou přednesl zpravodaj. Zahajuji hlasování.',
    'Já bych dal hlasovat o té proceduře, takže kdo souhlasí? Zahajuji hlasování.',
])
def test_live_procedure_approval(context):
    assert procedure_vote(context, 'Hlasování číslo 12. Návrh byl přijat.')


@pytest.mark.parametrize('context',[
    'Děkuji za schválení procedury. Nyní hlasujeme o pozměňovacím návrhu B.',
    'Budeme hlasovat o proceduře. Námitka proti hlasování.',
    'Budeme hlasovat o proceduře. Nyní budeme hlasovat o návrhu zákona jako celku.',
])
def test_procedure_mention_is_not_approval(context):
    assert not procedure_vote(context, 'Návrh byl přijat.')


def evidence(quote):
    return dict(quote=quote, source_url='https://www.psp.cz/sqw/text/orig2.sqw?idd=269851',
                quote_sha256=hashlib.sha256(quote.encode()).hexdigest())


def sample():
    scope=dict(case_id='77',body_id='PSP',phase='plenary_vote',proceeding_id='24:2026-07-01:77')
    rule=dict(**scope,source_decision_id='g88019',target_amendment_id='sd866',target_part='G2',
              condition='source_adopted',effect='target_unvotable',procedure_approved=True,
              provenance=[evidence('C5 (SD 813) – pokud bude schválen, je nehlasovatelný G2 (SD 866)')])
    decision=dict(**scope,id='g88019',verification='verified',outcome='adopted',suitability='VALID_FOR_PN_RESULT')
    return scope,rule,decision


def test_accepted_trigger_is_unvotable_not_rejected():
    scope,rule,decision=sample()
    assert scoped_rule_effect(rule,decision,scope)=='CONDITION_MET_UNVOTABLE'


def test_rejected_trigger_does_not_decide_target():
    scope,rule,decision=sample();decision['outcome']='rejected'
    assert scoped_rule_effect(rule,decision,scope)=='CONDITION_NOT_MET'


@pytest.mark.parametrize('field,value',[
    ('case_id','246'),('proceeding_id','other'),('body_id','committee'),
    ('verification','unverified'),('suitability','CONFUSED / INVALIDATED')])
def test_scope_and_verification_fail_closed(field,value):
    scope,rule,decision=sample();decision[field]=value
    assert scoped_rule_effect(rule,decision,scope)=='UNRESOLVED'


def test_ordering_or_removal_does_not_create_result():
    scope,rule,decision=sample();rule['effect']='ordering_only'
    assert scoped_rule_effect(rule,decision,scope)=='UNRESOLVED'
    rule.pop('provenance')
    assert scoped_rule_effect(rule,decision,scope)=='UNRESOLVED'


def test_mutated_quote_does_not_create_result():
    scope,rule,decision=sample();rule['provenance'][0]['quote']='different rule'
    assert scoped_rule_effect(rule,decision,scope)=='UNRESOLVED'


@pytest.mark.parametrize('trigger,target,sd,quote',[
 ('D','B','1437','- bude-li přijat, stane se nehlasovatelným PN B posl. Volpeho'),
 ('A','B2','1733','• budou-li přijaty, stane se nehlasovatelným B2 posl. Papajanovského'),
 ('C5','G2','866','C5 (SD 813) – pokud bude schválen, je nehlasovatelný G2 (SD 866)'),
])
def test_documented_conditional_rules_keep_target_identity(trigger,target,sd,quote):
    scope,rule,decision=sample()
    rule.update(source_part=trigger,target_part=target,target_amendment_id='sd'+sd,
                provenance=[evidence(quote)])
    assert scoped_rule_effect(rule,decision,scope)=='CONDITION_MET_UNVOTABLE'
    assert rule['target_part']==target  # no whole-PN boolean inference


def test_group_labels_remain_individual_identites():
    mapping=procedure_map('E1 (SD 790) + E2 (SD 791) + E4 (SD 792)',
                          {'790','791','792'},evidence('x')['source_url'])
    assert {k:v['sd_no'] for k,v in mapping.items()}=={'E1':'790','E2':'791','E4':'792'}


def test_scope_survives_refresh_but_not_transfer_to_other_proceeding():
    from test_dependency_assessment import source, PN
    a=deepcopy(PN);a['case_id']='case'
    s=source('PROCEDURAL_REQUIRED')
    s['dependency_assessment']['evidence']['event_id']='x'
    m=dict(case_id='case',body_id='PSP',phase='plenary_vote',proceeding_id='meeting:item',
           target_amendment_id=a['id'],target_part='B',source_entity='x',occurred_on='2026-09-01',
           provenance=[evidence('B (SD Y)'),evidence('Hlasujeme o proceduře')])
    s['dependency_assessment']['procedure_mapping']=m
    fresh={'phase':'plenary_vote','body_id':'PSP','venue':'plenary','event_ids':['x'],'occurred_on':'2026-09-01'}
    refreshed=preserve_assessed_sources(a,'plenary',{'event:x':fresh},{'event:x':s})['event:x']
    assert mapped_scope(a,'plenary',refreshed)==m
    refreshed['event_ids']=['other-event']
    assert mapped_scope(a,'plenary',refreshed) is None
    a['case_id']='other-case'
    assert mapped_scope(a,'plenary',refreshed) is None
