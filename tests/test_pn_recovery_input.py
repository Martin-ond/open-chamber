"""Typed dispatch boundary; no live services or GitHub runner required."""
import json
import os
from pathlib import Path
import pytest
import yaml
import run_sync

PATH=Path(__file__).parents[1]/'.github/workflows/sync.yml'
def workflow():return yaml.safe_load(PATH.read_text(encoding='utf8'))


def evaluate(event='workflow_dispatch',mode='normal',slot='',value=False,missing=False,attempt='1'):
    inputs={'mode':mode,'scheduler_slot':slot}
    if not missing:inputs['pn_recovery']=value
    return run_sync.dispatch_recovery_limit(json.dumps(inputs),event,attempt)[0]


@pytest.mark.parametrize('event,mode,slot,value,missing,expected',[
    ('schedule','normal','',True,False,0),('push','normal','',True,False,0),
    ('workflow_dispatch','normal','',False,True,0),('workflow_dispatch','normal','',False,False,0),
    ('workflow_dispatch','normal','',True,False,6),
    *[('workflow_dispatch',mode,'',True,False,0)for mode in ['watchdog','documents','evidence','invitations','agendas']],
    ('workflow_dispatch','normal','2026-11-21-am',True,False,0),('workflow_dispatch','normal',' ',True,False,0),
])
def test_decision_matrix(event,mode,slot,value,missing,expected):
    assert evaluate(event,mode,slot,value,missing)==expected


@pytest.mark.parametrize('value',[None,'','true','false','TRUE','1',0,1,6,[],{},['true']])
def test_invalid_recovery_values_are_off(value):assert evaluate(value=value)==0


@pytest.mark.parametrize('slot',[None,False,0,[],{}])
def test_invalid_slot_cannot_look_like_empty(slot):assert evaluate(slot=slot,value=True)==0


@pytest.mark.parametrize('attempt',['2','3','',None,'garbage'])
def test_rerun_or_unknown_attempt_does_not_reactivate(attempt):
    assert evaluate(value=True,attempt=attempt)==0


@pytest.mark.parametrize('raw',['{','null','[]','true','"secret"',None])
def test_invalid_inputs_are_fail_closed(raw):
    limit,proof=run_sync.dispatch_recovery_limit(raw,'workflow_dispatch','1')
    assert limit==0 and not proof['inputs_object']and 'secret'not in json.dumps(proof)


@pytest.mark.parametrize('omitted_slot',[False,True])
def test_schema_and_actual_workflow_to_runtime_boundary(monkeypatch,capsys,omitted_slot):
    doc=workflow();triggers=doc.get('on',doc.get(True));config=triggers['workflow_dispatch']['inputs']['pn_recovery']
    assert config['type']=='boolean'and config['default']is False
    assert set(triggers)=={'schedule','workflow_dispatch'}
    job=doc['jobs']['sync'];assert job['timeout-minutes']==20 and job['env']['MAX_SYNC_SECONDS']=='660'
    step=next(s for s in job['steps']if s.get('name')=='Bounded pipeline')
    assert step['run'].splitlines()[-1]=='python -u scraper/run_sync.py --mode "$SYNC_MODE" --apply'
    assert step['env']['PN_REGISTER_RECOVERY_ATTEMPTS']=='0'
    assert step['env']['PN_RECOVERY_INPUTS']=='${{ toJSON(inputs) }}'
    # Exact preserved request44913465846. Exercise the real runner boundary,
    # not a second, Python approximation of a GitHub expression evaluator.
    payload={'ref':'main','inputs':{'mode':'normal','scheduler_slot':'','pn_recovery':True}}
    if omitted_slot:del payload['inputs']['scheduler_slot'] # Actual hosted inputs44924195633.
    monkeypatch.setenv('PN_RECOVERY_INPUTS',json.dumps(payload['inputs']))
    monkeypatch.setenv('GITHUB_EVENT_NAME','workflow_dispatch');monkeypatch.setenv('GITHUB_RUN_ATTEMPT','1')
    monkeypatch.setenv('PN_REGISTER_RECOVERY_ATTEMPTS','0');monkeypatch.delenv('PSP_REGULAR_RESILIENCE',raising=False)
    seen=[];monkeypatch.setattr(run_sync,'_main',lambda _:seen.append(os.environ['PN_REGISTER_RECOVERY_ATTEMPTS'])or 0)
    assert run_sync.main(['--apply'])==0 and seen==['6']
    proof=json.loads(capsys.readouterr().out)
    assert proof['transport_limit']==6 and proof['pn_recovery_gate']['explicit_boolean_true']
    monkeypatch.setenv('PN_RECOVERY_INPUTS','{}')
    assert run_sync.main(['--apply'])==0 and seen==['6','0']


def test_unknown_hosted_string_type_is_visible_and_off():
    limit,proof=run_sync.dispatch_recovery_limit(json.dumps({'mode':'normal','scheduler_slot':'','pn_recovery':'true'}),'workflow_dispatch','1')
    assert limit==0 and proof['recovery_type']=='str'and not proof['explicit_boolean_true']
