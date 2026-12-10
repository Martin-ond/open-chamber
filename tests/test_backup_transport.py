from unittest.mock import Mock
import json
import pytest
import backup_transport as b


def response(value, range='0-0/1'):
    return Mock(content=json.dumps(value).encode(),headers={'Content-Range':range},
                json=lambda:value,raise_for_status=lambda:None,raw=None)


def test_one_session_exact_pagination_and_rpc(monkeypatch):
    session=Mock()
    session.request.side_effect=[response([{'id':'a'}]),response(True)]
    api=b.BackupTransport('https://db.test','secret',session=session)
    assert api.rows('ignored','ignored','table?select=id&order=id')==[{'id':'a'}]
    assert api.rpc('psp_snapshot_fingerprints',{}) is True
    assert session.request.call_count==2  # No final empty REST page.
    assert all(c.kwargs['timeout']==30 for c in session.request.call_args_list)
    assert api.calls==2


def test_export_deadline_is_independent_of_longer_actions_budget(monkeypatch):
    monkeypatch.setattr(b.time,'monotonic',lambda:100)
    api=b.BackupTransport('https://db.test','secret',session=Mock())
    api.start_lease(100)
    assert api.deadline==api.read_deadline==700  # 120s before unchanged lease expiry.
    monkeypatch.setattr(b.time,'monotonic',lambda:701)
    with pytest.raises(RuntimeError,match='reserve'):api.check()
    with pytest.raises(RuntimeError,match='reserve'):api.rpc('psp_snapshot_fingerprints',{})
    api.session.request.assert_not_called()
    api.session.request.return_value=response(True)
    assert api.rpc('release_sync_lease',{}) is True  # Cleanup still permitted.


def test_timing_is_flushed_and_contains_no_rows_credentials(monkeypatch,capsys):
    api=b.BackupTransport('https://db.test','secret')
    result=api.measure('export','psp_amendments',lambda:[{'private':'value'}])
    assert result==[{'private':'value'}]
    line=json.loads(capsys.readouterr().out)
    assert line['passed'] and line['calls']==0
    assert not any(x in json.dumps(line) for x in ['secret','private','https://'])


def test_failure_is_measured_not_retried(capsys):
    api=b.BackupTransport('https://db.test','secret')
    operation=Mock(side_effect=ValueError('no response'))
    with pytest.raises(ValueError):api.measure('export','psp_amendments',operation)
    operation.assert_called_once()
    assert json.loads(capsys.readouterr().out)['passed'] is False


def test_rpc_http_status_and_database_code_are_safe_and_visible(capsys):
    import requests
    r=requests.Response();r.status_code=500;r._content=b'{"code":"57014","details":"private-row"}'
    session=Mock();session.request.side_effect=requests.HTTPError(response=r)
    api=b.BackupTransport('https://db.test','secret',session=session)
    with pytest.raises(requests.HTTPError):api.rpc('psp_snapshot_fingerprints',{'p_table':'psp_amendments','p_ids':['private-id']})
    record=json.loads(capsys.readouterr().out)
    assert record['http_status']==500 and record['database_code']=='57014' and record['ids_count']==1
    assert not any(x in json.dumps(record) for x in ['secret','private-row','private-id','https://'])


def test_reproduces_two_successful_pages_then_request_time_reserve(monkeypatch,capsys):
    from backup_application import verify_heavy
    instant=[0.];monkeypatch.setattr(b.time,'monotonic',lambda:instant[0])
    known={f'{i:03}':f'{i+1:064x}' for i in range(604)}
    receipts=[dict(id=i,row_hash=h) for i,h in known.items()]
    session=Mock()
    def request(*args,**kwargs):
        offset=0 if kwargs['json']['p_after'] is None else 32
        rows=receipts[offset:offset+32];instant[0]+=2.85
        return response(dict(contract=1,table='psp_amendments',total=604,rows=rows,
                             complete=False,next=rows[-1]['id']))
    session.request.side_effect=request
    api=b.BackupTransport('https://db.test','secret',session=session);api.start_lease(0)
    instant[0]=566
    with pytest.raises(RuntimeError,match='Insufficient lease reserve for database request'):
        api.measure('consistency_verification','psp_amendments',lambda:verify_heavy('api','key','psp_amendments',known,
            call=lambda api_,key,name,args:api.rpc(name,args)))
    assert session.request.call_count==api.calls==2 and instant[0]<600
    assert api.deadline==600 and len(known)==604
    assert json.loads(capsys.readouterr().out)['reason_code']=='DB_REQUEST_TIME_RESERVE'


@pytest.mark.parametrize('message,code',[
    ('Data changed during backup; row fingerprint','ROW_FINGERPRINT_CHANGED'),
    ('Data changed during backup; membership','MEMBERSHIP_CHANGED'),
    ('Invalid backup fingerprint continuation','FINGERPRINT_CONTINUATION'),
    ('secret-value https://private.test','UNCLASSIFIED')])
def test_failure_reasons_are_distinct_and_redacted(message,code,capsys):
    api=b.BackupTransport('https://db.test','secret')
    def fail():raise RuntimeError(message)
    with pytest.raises(RuntimeError):api.measure('consistency_verification','psp_amendments',fail)
    output=capsys.readouterr().out
    assert json.loads(output)['reason_code']==code and 'secret' not in output and 'private' not in output


def test_two_sessions_bounded_parallelism_preserves_all_rows_and_receipts(monkeypatch):
    from threading import Barrier,Lock
    from backup_application import heavy_export
    barrier=Barrier(2,timeout=3);lock=Lock();active=[0];maximum=[0];sessions=[];calls=[]
    rows=[dict(id=str(i),source_metadata={'evidence':'preserved'}) for i in range(8)]
    def request(*args,**kwargs):
        ids=kwargs['json']['p_ids']
        with lock:
            active[0]+=1;maximum[0]=max(maximum[0],active[0]);calls.append(ids)
        try:
            if ids[0] in ('0','2'):barrier.wait()
            return response(dict(contract=1,table='psp_amendments',complete=True,next=None,total=len(ids),
                rows=[dict(id=i,row_hash=str(int(i)+1)*64,full_row=rows[int(i)]) for i in ids]))
        finally:
            with lock:active[0]-=1
    def session():
        value=Mock();value.request.side_effect=request;sessions.append(value);return value
    monkeypatch.setattr(b.requests,'Session',session)
    api=b.BackupTransport('https://db.test','secret',session=Mock());api.start_lease(b.time.monotonic())
    result,known=heavy_export('api','key','psp_amendments',read=lambda *args,**kwargs:[{'id':r['id']} for r in rows],
                             parallel=api.full_read_batches)
    assert result==rows and set(known)=={r['id'] for r in rows}
    assert maximum[0]==2 and active[0]==0 and api.calls==4 and len(sessions)==2
    assert all(s.close.call_count==1 for s in sessions)
    assert all(call.kwargs['timeout']==30 for s in sessions for call in s.request.call_args_list)
    from backup_application import verify_heavy
    verify_heavy('api','key','psp_amendments',known,call=lambda *args:dict(contract=1,table='psp_amendments',
        total=8,complete=True,next=None,rows=[dict(id=i,row_hash=h) for i,h in known.items()]))


def test_parallel_read_keeps_existing_pair_to_singleton_fallback(monkeypatch):
    import requests
    from backup_application import heavy_export
    calls=[];session=Mock()
    def request(*args,**kwargs):
        ids=kwargs['json']['p_ids'];calls.append(ids)
        if len(ids)==2:
            failed=requests.Response();failed.status_code=500;failed._content=b'{"code":"57014"}'
            raise requests.HTTPError(response=failed)
        return response(dict(contract=1,table='psp_amendments',total=1,complete=True,next=None,
            rows=[dict(id=ids[0],row_hash=ids[0]*64,full_row={'id':ids[0]})]))
    session.request.side_effect=request;monkeypatch.setattr(b.requests,'Session',lambda:session)
    api=b.BackupTransport('https://db.test','secret',session=Mock());api.start_lease(b.time.monotonic())
    rows,known=heavy_export('api','key','psp_amendments',read=lambda *args,**kwargs:[{'id':'a'},{'id':'b'}],parallel=api.full_read_batches)
    assert rows==[{'id':'a'},{'id':'b'}] and known=={'a':'a'*64,'b':'b'*64}
    assert calls==[['a','b'],['a'],['b']] and api.calls==3
    session.close.assert_called_once()


def test_validation_failure_does_not_eagerly_queue_remaining_inventory(monkeypatch):
    from backup_application import heavy_export
    sessions=[]
    def session():
        value=Mock();value.request.return_value=response(dict(contract=1,table='psp_amendments',
            complete=True,next=None,total=2,rows=[]));sessions.append(value);return value
    monkeypatch.setattr(b.requests,'Session',session)
    api=b.BackupTransport('https://db.test','secret',session=Mock());api.start_lease(b.time.monotonic())
    with pytest.raises(RuntimeError,match='membership'):
        heavy_export('api','key','psp_amendments',read=lambda *args,**kwargs:[{'id':str(i)} for i in range(100)],
                     parallel=api.full_read_batches)
    assert 1<=api.calls<=2 and all(s.close.call_count==1 for s in sessions)


def test_parallel_reader_rejects_write_rpc(monkeypatch):
    session=Mock();monkeypatch.setattr(b.requests,'Session',lambda:session)
    api=b.BackupTransport('https://db.test','secret',session=Mock());api.start_lease(b.time.monotonic())
    def fetch(group,rpc):return rpc('api','secret','psp_apply_processing',{'p_ids':group})
    with pytest.raises(ValueError,match='read-only'):
        with api.full_read_batches([['a']],fetch) as pages:list(pages)
    session.request.assert_not_called();session.close.assert_called_once()


def test_parallel_reader_requires_existing_lease_budget():
    api=b.BackupTransport('https://db.test','secret',session=Mock())
    with pytest.raises(RuntimeError,match='lease budget'):
        with api.full_read_batches([['a']],Mock()) as pages:list(pages)
