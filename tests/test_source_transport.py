from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
import requests
import runtime


def test_curl_preserves_binary_headers_and_never_follows_redirects(monkeypatch):
    commands=[]
    def run(command,**kwargs):
        commands.append(command)
        Path(command[command.index('--output')+1]).write_bytes(b'PK\x00binary')
        Path(command[command.index('--dump-header')+1]).write_bytes(b'HTTP/1.1 200 Connection established\r\nProxy: ignored\r\n\r\nHTTP/1.1 302 Found\r\nLocation: https://other.invalid/file\r\nContent-Type: application/octet-stream\r\nETag: "v1"\r\n\r\n')
        assert kwargs['timeout']==23
        assert 'shell' not in kwargs
        return SimpleNamespace(returncode=0,stdout='302')
    monkeypatch.setattr(runtime.subprocess,'run',run)
    response=runtime.curl_request('https://www.psp.cz/document',headers={'If-None-Match':'"v0"'})
    assert response.content==b'PK\x00binary'
    assert response.status_code==302 and response.headers['ETag']=='"v1"'
    assert 'Proxy' not in response.headers
    assert commands[0][:2]==['curl','-q']
    assert '--location' not in commands[0] and '--insecure' not in commands[0]
    assert not Path(commands[0][commands[0].index('--output')+1]).exists()


@pytest.mark.parametrize('code,exception',[(28,requests.Timeout),(60,requests.ConnectionError),(63,ValueError)])
def test_curl_failure_never_returns_partial_body(monkeypatch,code,exception):
    monkeypatch.setattr(runtime.subprocess,'run',Mock(return_value=SimpleNamespace(returncode=code,stdout='000')))
    with pytest.raises(exception):runtime.curl_request('https://www.psp.cz/document')


@pytest.mark.parametrize('status',[204,304])
def test_curl_bodyless_response_does_not_require_output_file(monkeypatch,status):
    def run(command,**kwargs):
        Path(command[command.index('--dump-header')+1]).write_text(f'HTTP/1.1 {status}\r\n\r\n')
        return SimpleNamespace(returncode=0,stdout=str(status))
    monkeypatch.setattr(runtime.subprocess,'run',run)
    result=runtime.curl_request('https://www.psp.cz/document')
    assert result.status_code==status and result.content==b''


def test_curl_304_without_body_preserves_cached_content_and_hash(monkeypatch):
    monkeypatch.setenv('SOURCE_TRANSPORT','curl')
    monkeypatch.setenv('SOURCE_CACHE_SECONDS','0')
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    calls=[]
    def run(command,**kwargs):
        calls.append(command)
        status=200 if len(calls)==1 else 304
        Path(command[command.index('--dump-header')+1]).write_text(f'HTTP/1.1 {status}\r\nETag: "v1"\r\n\r\n')
        if status==200:Path(command[command.index('--output')+1]).write_bytes(b'PK original registry')
        return SimpleNamespace(returncode=0,stdout=str(status))
    monkeypatch.setattr(runtime.subprocess,'run',run)
    first=runtime.source_get('https://www.psp.cz/document')
    second=runtime.source_get('https://www.psp.cz/document')
    assert first.content==second.content==b'PK original registry'
    assert first.headers['X-Content-SHA256']==second.headers['X-Content-SHA256']
    assert 'If-None-Match: "v1"' in calls[1]
    with pytest.raises(ValueError,match='304 without cached'):
        runtime.source_get('https://www.psp.cz/uncached-document')


def test_missing_success_body_is_not_silently_accepted(monkeypatch):
    monkeypatch.setattr(runtime.subprocess,'run',Mock(return_value=SimpleNamespace(returncode=0,stdout='200')))
    with pytest.raises(FileNotFoundError):runtime.curl_request('https://www.psp.cz/document')


def test_curl_rejects_private_or_injected_headers_before_start(monkeypatch):
    run=Mock();monkeypatch.setattr(runtime.subprocess,'run',run)
    for headers in ({'Authorization':'private'},{'If-None-Match':'v1\r\nInjected: value'}):
        with pytest.raises(ValueError):runtime.curl_request('https://www.psp.cz/document',headers=headers)
    run.assert_not_called()


def test_public_transport_defaults_to_curl(monkeypatch):
    monkeypatch.delenv('SOURCE_TRANSPORT')
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    curl=Mock(return_value='response');monkeypatch.setattr(runtime,'curl_request',curl)
    assert runtime.source_request('https://www.psp.cz/document')=='response'
    curl.assert_called_once()


def test_http_200_access_rejection_is_not_cached_as_source(monkeypatch):
    response=requests.Response();response.status_code=200
    response._content=b'<html>The requested URL was rejected. Please consult with your administrator.</html>'
    response.headers['Content-Type']='text/html'
    monkeypatch.setattr(runtime,'source_request',Mock(return_value=response))
    with pytest.raises(runtime.SourceRejected):runtime.source_get('https://www.senat.cz/document')
    with runtime.cache_db() as db:assert db.execute('select count(*) from sources').fetchone()[0]==0
    assert runtime.STATS['failed']==1
