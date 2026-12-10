from copy import deepcopy
from unittest.mock import Mock
from pathlib import Path
import pytest
from content_scenario import scenario
from test_content_pilot import fetch
from content_pilot import prepare,snapshot
from content_verification import verify,main
from foundation_pilot import digest


def existing():
    data=scenario();tables={t:{r['id']:deepcopy(r) for r in rows} for t,rows in data['initial'].items()}
    for step in data['steps']:
        for t,rows in step['p_payload'].items():
            for row in rows:
                key=row.get('id') or str(sorted(row.items()))
                tables.setdefault(t,{})[key]=deepcopy(row)
        tables['psp_processing_jobs'][step['p_job']]['state']='completed'
    def read(query):
        return sorted(deepcopy(list(tables.get(query.split('?')[0],{}).values())),key=lambda row:str(sorted(row.items())))
    def call(name,args):
        assert name in ('acquire_sync_lease','psp_claim_scoped_job','release_sync_lease')
        if name=='acquire_sync_lease':return True
        if name=='release_sync_lease':return None
        assert all(tables['psp_processing_jobs'][identity]['state']=='completed' for identity in args['p_ids'])
        return []
    return tables,read,call


def test_existing_pilot_verification_no_content_processing_and_stable_all_rows():
    tables,read,call=existing();plan=prepare(fetch);before=snapshot(read)
    rpc=Mock(side_effect=call);source=Mock(side_effect=fetch);checkpoint=Mock()
    result=verify(plan,digest(plan),source,rpc,read,checkpoint)
    assert result['status']=='passed' and result['processed']==result['docx_requests']==0
    assert result['before']==result['after']==before
    assert sum(before[t]['count'] for t in plan['expected_counts'])==277
    source.assert_called_once();assert 'historie.sqw' in source.call_args.args[0]
    assert [c.args[0] for c in rpc.call_args_list]==['acquire_sync_lease','psp_claim_scoped_job','psp_claim_scoped_job','release_sync_lease']
    assert checkpoint.call_count==1 and not result['cleanup_errors']
    assert result['backlog']['counts']=={'pending':30,'completed':5}


@pytest.mark.parametrize('primary_fails',[False,True])
@pytest.mark.parametrize('cleanup_fails',[False,True])
def test_verification_primary_and_cleanup_independent(primary_fails,cleanup_fails):
    tables,read,call=existing();plan=prepare(fetch);checkpoints=[]
    if primary_fails:tables['psp_documents'].pop(next(iter(tables['psp_documents'])))
    def rpc(name,args):
        if name=='release_sync_lease' and cleanup_fails:raise RuntimeError('cleanup failed')
        return call(name,args)
    if primary_fails:
        with pytest.raises(ValueError,match='counts changed'):verify(plan,digest(plan),fetch,rpc,read,checkpoints.append)
        assert not checkpoints
    else:
        result=verify(plan,digest(plan),fetch,rpc,read,lambda r:checkpoints.append(deepcopy(r)))
        assert result['status']=='passed'
        assert len(result['cleanup_errors'])==int(cleanup_fails)
        assert checkpoints[0]['status']=='passed' and checkpoints[0]['cleanup_errors']==[]


def test_verification_rejects_changed_source_before_lease():
    plan=prepare(fetch);rpc=Mock()
    source=fetch(next(u for u in plan['source_hashes'] if 'historie' in u));source.content+=b'changed'
    with pytest.raises(ValueError,match='snapshot changed'):
        verify(plan,digest(plan),lambda _:source,rpc,Mock())
    rpc.assert_not_called()


def test_verification_default_offline_and_gate(monkeypatch,capsys):
    main([]);assert '"network": false' in capsys.readouterr().out
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true')
    with pytest.raises(ValueError):main(['--apply','missing','--approval-sha256','x'])


def test_unexpected_claim_stops_without_handlers():
    tables,read,call=existing();plan=prepare(fetch);calls=[]
    def rpc(name,args):
        calls.append(name)
        if name=='psp_claim_scoped_job':return [{'id':'unexpected'}]
        return call(name,args)
    with pytest.raises(ValueError,match='Unexpected claim'):
        verify(plan,digest(plan),fetch,rpc,read)
    assert calls==['acquire_sync_lease','psp_claim_scoped_job','release_sync_lease']


def test_verification_workflow_manual_off_gate_and_separate_diagnostics():
    import yaml
    workflow=yaml.safe_load(Path('.github/workflows/backup.yml').read_text())
    job=workflow['jobs']['foundation_content_verification']
    assert "github.event_name == 'workflow_dispatch'" in job['if']
    assert "inputs.operation == 'content-verification'" in job['if']
    assert "vars.PSP_FOUNDATION_ENABLED != 'true'" in job['if']
    assert job['timeout-minutes']==5
    step=next(s for s in job['steps'] if 'content_verification.py' in s.get('run',''))
    assert step['env']['PSP_FOUNDATION_ENABLED']=='false'
    assert '--report content-verification-result.json' in step['run']
    assert 'content-verification-cleanup.jsonl' in step['run']
