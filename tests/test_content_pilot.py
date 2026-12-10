from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from content_pilot import prepare,execute,main,check_idempotence,snapshot
from foundation_pilot import digest

BASE=Path(__file__).parent/'fixtures/foundation'

def fetch(url):
    if 'historie.sqw' in url:
        text=(BASE/'pilot-history145.html').read_text(encoding='utf8')
        return SimpleNamespace(content=text.encode(),text=text)
    sd={'270058':'1056','270231':'1081'}[url.rsplit('=',1)[1]]
    return SimpleNamespace(content=(BASE/f'pn-{sd}.docx').read_bytes())


def test_content_manifest_enumerates_scope_and_jobs_no_ocr():
    plan=prepare(fetch)
    assert len(plan['expected_pn_ids'])==18
    assert len(plan['allowed_job_ids'])==len(set(plan['allowed_job_ids']))==5
    assert len(plan['source_hashes'])==3
    assert sum(plan['expected_counts'].values())==277
    assert plan['ocr'] is False


@pytest.mark.parametrize('mode',['wrong_hash','expired','source_changed'])
def test_unapproved_content_never_reaches_db(mode):
    plan=prepare(fetch);approval=digest(plan);source=fetch
    if mode=='wrong_hash':approval='bad'
    if mode=='expired':plan['prepared_at']='2000-01-01T00:00:00+00:00';approval=digest(plan)
    if mode=='source_changed':
        def source(url):
            r=fetch(url)
            if '270058' in url:r.content+=b'changed'
            return r
    rpc=Mock(side_effect=AssertionError('No DB calls'))
    with pytest.raises(ValueError):execute(plan,approval,source,rpc,Mock())
    rpc.assert_not_called()


def test_content_default_is_offline_and_apply_requires_approval(monkeypatch,capsys):
    main([])
    assert '"writes": false' in capsys.readouterr().out
    with pytest.raises(ValueError):main(['--apply','does-not-exist'])
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','true')
    with pytest.raises(ValueError):main(['--apply','does-not-exist','--approval-sha256','x'])


def test_completed_pilot_replay_uses_same_ids_without_fetch_or_data_changes():
    plan=prepare(fetch)
    rpc=Mock(return_value=[]);read=Mock(return_value=[])
    result=check_idempotence(plan,SimpleNamespace(rpc=rpc),read,snapshot(read))
    assert result['status']=='passed' and result['processed']==result['source_requests']==0
    assert rpc.call_count==1
    assert rpc.call_args.args[0]=='psp_claim_scoped_job'
    assert rpc.call_args.args[1]['p_ids']==plan['allowed_job_ids']


def test_replay_rejects_changed_snapshot():
    plan=prepare(fetch);read=Mock(return_value=[])
    with pytest.raises(ValueError,match='idempotence'):
        check_idempotence(plan,SimpleNamespace(rpc=Mock(return_value=[])),read,{})
