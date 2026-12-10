import json,sys
from pathlib import Path
from copy import deepcopy
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.prepare_conditional45 import reconstruct
from dependency_assessment import confirmed_conditional_nonvote

BASE=Path(__file__).parent/'fixtures/interpretation'
INPUTS=json.loads((BASE/'conditional45-inputs.json').read_text(encoding='utf8'))
EVIDENCE=json.loads((BASE/'conditional45-evidence.json').read_text(encoding='utf8'))

@pytest.mark.parametrize('input',INPUTS)
def test_real_adopted_rule_then_actual_nonvote(input):
    data=deepcopy(input);expected=data.pop('expected_event_id')
    data['transcript']=(BASE/f"procedure{data['case']['print_no']}-transcript.html").read_bytes()
    result=reconstruct(**data,now='2026-09-28T00:00:00Z')
    assert result['event']['id']==expected
    assert result['outcome']['state']=='unvotable'
    assert result['outcome']['vote_no'] is None  # target was not voted
    assert result['outcome']['canonical_event_id']!=result['decision']['id']

@pytest.mark.parametrize('change',['rejected','other-proceeding','unresolved','too-far','wrong-hash','other-label'])
def test_conditional_result_fails_closed(change):
    r=deepcopy(EVIDENCE[0]);rule=r['rule'];decision=r['decision'];declaration=r['declaration']
    scope={k:rule[k] for k in ('case_id','body_id','phase','proceeding_id')}
    if change=='rejected':decision['outcome']='rejected'
    if change=='other-proceeding':declaration['proceeding_id']='other'
    if change=='unresolved':decision['verification']='unverified'
    if change=='too-far':declaration['paragraph_index']=decision['paragraph_index']+7
    if change=='wrong-hash':declaration['transcript_sha256']='wrong'
    if change=='other-label':rule['target_part']='B2'
    assert confirmed_conditional_nonvote(rule,decision,scope,declaration) is None

def test_official_vote_date_conflict_stops_reconstruction():
    data=deepcopy(INPUTS[0]);data.pop('expected_event_id')
    data['transcript']=(BASE/'procedure83-transcript.html').read_bytes();data['on']='2026-09-24'
    with pytest.raises(AssertionError,match='date mismatch'):
        reconstruct(**data,now='2026-09-28T00:00:00Z')
