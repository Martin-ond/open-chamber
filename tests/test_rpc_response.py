import json
from unittest.mock import Mock
import pytest
import requests
from rpc_response import rpc_result,cleanup,InvalidRPCResponse


@pytest.mark.parametrize('status,body,expected',[(200,b'{"ok":true}',{'ok':True}),
    (200,b'[]',[]),(200,b'null',None),(200,b'',None),(200,b' \r\n',None),(204,b'',None)])
def test_rpc_responses(status,body,expected):
    response=requests.Response();response.status_code=status;response._content=body
    assert rpc_result(response)==expected


def test_nonempty_invalid_json_is_not_treated_as_void():
    response=requests.Response();response.status_code=200;response._content=b'private-server-error'
    with pytest.raises(InvalidRPCResponse,match='not valid JSON') as error:rpc_result(response)
    assert 'private' not in str(error.value)
    response.status_code=500;response._content=b''
    with pytest.raises(requests.HTTPError):rpc_result(response)


@pytest.mark.parametrize('primary_fails',[False,True])
@pytest.mark.parametrize('cleanup_fails',[False,True])
def test_cleanup_never_changes_primary_result(primary_fails,cleanup_fails,capsys):
    primary=RuntimeError('original');secondary=ValueError('private cleanup detail')
    errors=[];action=Mock(side_effect=secondary if cleanup_fails else None)
    def operation():
        try:
            if primary_fails:raise primary
            return {'status':'passed'}
        finally:cleanup('release_sync_lease',action,errors)
    if primary_fails:
        with pytest.raises(RuntimeError) as result:operation()
        assert result.value is primary
    else:assert operation()=={'status':'passed'}
    action.assert_called_once()
    output=capsys.readouterr()
    assert not output.out and 'private' not in output.err
    if cleanup_fails:
        assert json.loads(output.err)==errors[0]
        assert errors[0]['error_type']=='ValueError'
    else:assert not errors and not output.err
