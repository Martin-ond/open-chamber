from copy import deepcopy
from unittest.mock import Mock
import pytest
import backup_application as b


def page(rows, total=None, complete=True, next=None):
    return dict(contract=1,table='psp_amendments',rows=rows,
                total=len(rows) if total is None else total,complete=complete,next=next)


def test_export_and_verification_same_full_row_receipts(monkeypatch):
    rows=[dict(id=str(i),source_metadata={'result_check_audit':{'old':'preserved'}}) for i in range(3)]
    hashes={r['id']:str(i+1)*64 for i,r in enumerate(rows)}
    monkeypatch.setattr(b,'get_all',Mock(return_value=[{'id':r['id']} for r in rows]))
    calls=[]
    def rpc(api,key,name,args):
        calls.append(args)
        if args.get('p_full'):
            return page([dict(id=r['id'],row_hash=hashes[r['id']],full_row=deepcopy(r))
                         for r in rows if r['id'] in args['p_ids']])
        assert args['p_known']==hashes
        return page([dict(id=k,row_hash=v) for k,v in hashes.items()])
    monkeypatch.setattr(b,'rpc',rpc)
    exported,known=b.heavy_export('api','key','psp_amendments')
    assert exported==rows and known==hashes
    b.verify_heavy('api','key','psp_amendments',known)
    assert len(calls)==3 and calls[-1].get('p_full') is None


@pytest.mark.parametrize('change',['hash','removed','added','identity','duplicate','truncated','order'])
def test_second_observation_rejects_all_drift_and_incomplete_pages(monkeypatch,change):
    rows=[dict(id='a',row_hash='a'*64),dict(id='b',row_hash='b'*64)]
    result=page(rows)
    if change=='hash': rows[0]['row_hash']='c'*64
    if change=='removed': result=page(rows[:1])
    if change=='added': result=page(rows+[dict(id='c',row_hash='c'*64)])
    if change=='identity': rows[0]['id']='c'
    if change=='duplicate': rows[1]=rows[0]
    if change=='truncated': result=page(rows[:1],total=2)
    if change=='order': rows.reverse()
    monkeypatch.setattr(b,'rpc',Mock(return_value=result))
    with pytest.raises(RuntimeError): b.verify_heavy('api','key','psp_amendments',{'a':'a'*64,'b':'b'*64})


def test_keyset_verifies_every_identity_and_empty_table(monkeypatch):
    known={f'{i:03}':f'{i+1:064x}' for i in range(65)}
    rows=[dict(id=k,row_hash=v) for k,v in known.items()]
    rpc=Mock(side_effect=[page(rows[:32],total=65,complete=False,next='031'),
                         page(rows[32:64],total=65,complete=False,next='063'),page(rows[64:],total=65)])
    monkeypatch.setattr(b,'rpc',rpc)
    b.verify_heavy('api','key','psp_amendments',known)
    assert rpc.call_args.args[3]['p_after']=='063'
    assert rpc.call_args.args[3]['p_known']=={'064':f'{65:064x}'}
    assert all(c.args[3]['p_limit']==32 and len(c.args[3]['p_known'])<=32 for c in rpc.call_args_list)
    assert set().union(*(c.args[3]['p_known'] for c in rpc.call_args_list))==set(known)
    rpc.side_effect=None;rpc.return_value=page([])
    b.verify_heavy('api','key','psp_amendments',{})


def test_full_read_timeout_subdivides_once_and_preserves_full_rows_and_receipts():
    import requests
    rows=[dict(id='a',source_metadata={'result_check_audit':{'original':'kept'}}),dict(id='b')]
    response=requests.Response();response.status_code=500
    calls=[]
    def rpc(api,key,name,args):
        calls.append(args['p_ids'])
        if len(args['p_ids'])==2:raise requests.HTTPError(response=response)
        selected=[r for r in rows if r['id'] in args['p_ids']]
        return page([dict(id=r['id'],row_hash=r['id']*64,full_row=deepcopy(r)) for r in selected])
    result,known=b.heavy_export('api','key','psp_amendments',call=rpc,
                               read=lambda *a,**k:[{'id':r['id']} for r in rows])
    assert result==rows and known=={'a':'a'*64,'b':'b'*64}
    assert calls==[['a','b'],['a'],['b']]


@pytest.mark.parametrize('status',[400,401,403,409])
def test_full_read_non_capacity_errors_never_retry(status):
    import requests
    response=requests.Response();response.status_code=status
    rpc=Mock(side_effect=requests.HTTPError(response=response))
    with pytest.raises(requests.HTTPError):
        b.heavy_export('api','key','psp_amendments',call=rpc,read=lambda *a,**k:[{'id':'a'},{'id':'b'}])
    assert rpc.call_count==1


def test_subdivided_read_failure_stops_without_publishing_partial_backup():
    import requests
    response=requests.Response();response.status_code=500
    rpc=Mock(side_effect=requests.HTTPError(response=response))
    with pytest.raises(requests.HTTPError):
        b.heavy_export('api','key','psp_amendments',call=rpc,read=lambda *a,**k:[{'id':'a'},{'id':'b'}])
    assert rpc.call_count==2  # Pair and first singleton only, never an unbounded retry.
