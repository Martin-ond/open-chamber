import base64
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('retry_preflight',ROOT/'scripts/processing-retry-preflight.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def test_git_line_endings_do_not_change_code_identity():
    assert module.code_bytes(b'a\r\nb\r\n')==module.code_bytes(b'a\nb\n')
    assert module.code_bytes(b'a\r\nb\r\n')!=module.code_bytes(b'a\nc\n')


@pytest.mark.parametrize('fault',[None,'branch','workflow','campaign','legacy_code','phase','scope','missing_report','invalid_receipt','stale_directory'])
def test_artifact_origin_and_scope_are_checked(tmp_path,monkeypatch,fault):
    monkeypatch.chdir(tmp_path)
    campaign={'documents':[{'id':'d','case_id':'c'}]}
    (tmp_path/'scraper').mkdir()
    for f in module.RESULT_CODE:(tmp_path/'scraper'/f).write_bytes(b'exact parser code')
    state=dict(id=123,workflow_id=369145529,path=module.WORKFLOW_PATH,run_attempt=1,
        head_branch='main',name='PASS C continuation after 38037798464',status='completed',conclusion='success',
        event='workflow_dispatch',repository={'full_name':'example-org/open-chamber'},head_sha='a'*40)
    if fault=='branch':state['head_branch']='other'
    if fault=='workflow':state['path']='.github/workflows/foreign.yml'
    if fault=='stale_directory':Path('.sync-state/retry-download').mkdir(parents=True)
    def call(args):
        if args[0]=='api':
            path=args[1]
            if '/actions/workflows/' in path:return json.dumps(dict(id=369145529,path=module.WORKFLOW_PATH))
            if '/actions/runs/' in path:return json.dumps(state)
            if '/contents/config/' in path:
                raw=json.dumps({} if fault=='campaign' else campaign).encode()
            else:raw=b'changed code' if fault=='legacy_code' else b'exact parser code'
            return json.dumps({'content':base64.b64encode(raw).decode()})
        target=Path(args[-1]);target.mkdir(parents=True)
        report=dict(phase='B' if fault=='phase' else 'C',windows=[dict(event_write_receipts={
            'e':dict(event_id='e',rpc_confirmed=True)})])
        if fault=='scope':report['campaign_sha256']='wrong'
        if fault=='invalid_receipt':report['retry_receipts']={'e':{'event_id':'wrong','rpc_confirmed':True}}
        if fault=='missing_report':return ''
        if fault=='invalid_receipt':report['windows']=[]
        (target/'bulk-report.json').write_text(json.dumps(report))
        return ''
    if fault:
        with pytest.raises(ValueError):module.load('123',campaign,call)
    else:
        result=module.load('123',campaign,call)
        assert result['legacy_code_verified'] and result['receipts']['e']['rpc_confirmed']
        assert result['origin']['artifact_report_sha256']


@pytest.mark.parametrize('name',['Historical content maintenance','PASS C continuation after 38037798464'])
def test_stable_identity_accepts_both_real_names(name):
    state=real_origin('38044142225');state['name']=name
    module.validate_origin(str(state['id']),state,dict(id=369145529,path=module.WORKFLOW_PATH))


def real_origin(identity):
    return json.loads((ROOT/'tests/fixtures/pass-c-run-origins.json').read_text())[identity]


@pytest.mark.parametrize('identity',['38037798464','38044142225','38049495957'])
def test_actual_production_origin_metadata(identity):
    state=real_origin(identity);workflow=dict(id=369145529,path=module.WORKFLOW_PATH)
    if identity=='38049495957':
        with pytest.raises(ValueError):module.validate_origin(identity,state,workflow)
    else:module.validate_origin(identity,state,workflow)


@pytest.mark.parametrize('field,value',[
    ('path','.github/workflows/foreign.yml'),('workflow_id',1),('workflow_id','369145529'),
    ('head_branch','other'),('head_sha','invalid'),('id',123),('run_attempt',2),
    ('status','in_progress'),('conclusion','failure'),('event','push'),
    ('repository',{'full_name':'foreign/repository'}),
])
def test_wrong_origin_rejected_even_with_matching_display_name(field,value):
    state=real_origin('38044142225');state['name']='Historical content maintenance';state[field]=value
    with pytest.raises(ValueError):
        module.validate_origin('38044142225',state,dict(id=369145529,path=module.WORKFLOW_PATH))


def test_wrong_workflow_resolution_rejected():
    with pytest.raises(ValueError):
        module.validate_origin('38044142225',real_origin('38044142225'),dict(id=369145529,path='wrong'))
