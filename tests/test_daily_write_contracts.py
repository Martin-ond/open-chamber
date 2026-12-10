"""Write contracts from read-only production schema; no external HTTP."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs
import pytest,requests
import runtime,run_sync


@pytest.mark.parametrize('column,value,expected',[
    ('id','alert:,()."\\ +&= č','eq.alert:,()."\\ +&= č'),
    ('relevance_level','none','eq.none'),
    ('relevance_level',None,'is.null'),
    ('relevance_score',6,'eq.6'),
    ('occurred_at','2026-11-20T20:00:00.123456+01:00','eq.2026-11-20T20:00:00.123456+01:00'),
    ('metadata',{'official':True,'version':2},'eq.{"official":true,"version":2}'),
])
def test_alert_cas_filter_matches_postgrest_scalar_contract(column,value,expected):
    params={column:runtime._alert_cas_filter(column,value)}
    url=requests.Request('PATCH','https://db.test/monitor_alerts',params=params).prepare().url
    assert parse_qs(url.partition('?')[2])[column]==[expected]


def test_alert_cas_rejects_nonfinite_value_before_http():
    with pytest.raises(ValueError):runtime._alert_cas_filter('relevance_score',float('nan'))


def response(value):
    r=requests.Response();r.status_code=200;r._content=json.dumps(value).encode();return r

@pytest.fixture
def alerts(monkeypatch):
    rows={'a':{'id':'a','alert_type':'relevant_pn','title':'Retained','metadata':{'provenance':'official'},'relevance_score':1,'relevance_level':'none','summary':'retained body','entity_id':'PN1'}}
    calls=[]
    def read(_api,_key,path):
        p=parse_qs(path.partition('?')[2]);cols=p.get('select',['*'])[0].split(',')
        return [deepcopy(r)if cols==['*']else {k:deepcopy(r.get(k))for k in cols}for r in rows.values()]
    def patch(url,**kw):
        calls.append(('PATCH',deepcopy(kw)));p=kw['params'];identity=p['id'][3:];old=rows.get(identity)
        if old is None:return response([])
        for key,val in p.items():
            if key in ('id','select'):continue
            expected=None if val=='is.null'else (json.loads(val[3:])if key in ('metadata','relevance_score')else val[3:])
            if old.get(key)!=expected:return response([])
        old.update(deepcopy(kw['json']));return response([{'id':identity}])
    def post(url,**kw):
        calls.append(('POST',deepcopy(kw)))
        for r in kw['json']:
            assert {'id','alert_type','title'}<=r.keys()
            rows[r['id']]={**rows.get(r['id'],{}),**deepcopy(r)}
        return response(None)
    monkeypatch.setattr(runtime,'get_all',read);monkeypatch.setattr(requests,'patch',patch);monkeypatch.setattr(requests,'post',post)
    return rows,calls,patch

@pytest.mark.parametrize('patch',[{'relevance_score':8,'relevance_level':'high'},{'metadata':{'reviewed':True}},{'status':'superseded'}],ids=['relevance','metadata','status'])
def test_partial_alert_update_is_patch_idempotent_and_preserves_other_fields(alerts,patch):
    rows,calls,_=alerts;before=deepcopy(rows['a'])
    with runtime.regular_io():
        assert runtime.upsert_changed('https://db.test','offline','monitor_alerts',[{'id':'a',**patch}])==1
        assert runtime.upsert_changed('https://db.test','offline','monitor_alerts',[{'id':'a',**patch}])==0
    expected={**before,**patch}
    if 'metadata'in patch:expected['metadata']={**before['metadata'],**patch['metadata']}
    assert rows['a']==expected;assert len(rows)==1
    assert [c[0]for c in calls]==['PATCH']
    assert calls[0][1]['params']['select']=='id'
    assert calls[0][1]['json']=={k:expected[k]for k in patch}


def test_new_complete_alert_is_insert_and_second_pass_is_noop(alerts):
    rows,calls,_=alerts;new={'id':'new','alert_type':'relevant_pn','title':'New','metadata':{'source':'official'}}
    with runtime.regular_io():
        assert runtime.upsert_changed('https://db.test','offline','monitor_alerts',[new])==1
        assert runtime.upsert_changed('https://db.test','offline','monitor_alerts',[new])==0
    assert rows['new']==new and [c[0]for c in calls]==['POST']


def test_missing_partial_alert_never_inserts_or_creates_duplicate(alerts):
    rows,calls,_=alerts
    with runtime.regular_io(),pytest.raises(ValueError,match='ALERT_PARTIAL_UPDATE_MISSING_IDENTITY'):
        runtime.upsert_changed('https://db.test','offline','monitor_alerts',[{'id':'missing','metadata':{}}])
    assert calls==[] and len(rows)==1


@pytest.mark.parametrize('deleted',[False,True])
def test_cas_drift_or_deleted_identity_cannot_be_overwritten(alerts,monkeypatch,deleted):
    rows,calls,patch=alerts
    def concurrent(url,**kw):
        if deleted:del rows['a']
        else:rows['a']['metadata']={'other_writer':'preserved'}
        return patch(url,**kw)
    monkeypatch.setattr(requests,'patch',concurrent)
    with runtime.regular_io(),pytest.raises(ValueError,match='ALERT_UPDATE_CAS_CONFLICT'):
        runtime.upsert_changed('https://db.test','offline','monitor_alerts',[{'id':'a','metadata':{'new':'analysis'}}])
    assert len(calls)==1
    if not deleted:assert rows['a']['metadata']=={'other_writer':'preserved'}


def test_unconfirmed_patch_ack_is_uncertain_and_not_replayed(alerts,monkeypatch):
    call=Mock(return_value=response(None));monkeypatch.setattr(requests,'patch',call)
    with runtime.regular_io():
        with pytest.raises(runtime.DatabaseUnavailable)as err:
            runtime.upsert_changed('https://db.test','offline','monitor_alerts',[{'id':'a','relevance_score':8}])
        with pytest.raises(runtime.DatabaseUnavailable):runtime.regular_check()
    assert err.value.uncertain_write and call.call_count==1
    intent=runtime.STATS['unconfirmed_alert_update']
    assert intent['id']=='a' and intent['columns']==['relevance_score']
    assert len(intent['preimage_sha256'])==len(intent['postimage_sha256'])==64
    assert intent['preimage_sha256']!=intent['postimage_sha256']
    assert 'Retained' not in json.dumps(intent)


@pytest.mark.parametrize('committed',[False,True])
def test_fresh_invocation_reconciles_transport_loss_before_any_patch(alerts,monkeypatch,committed):
    rows,calls,patch=alerts
    def interrupted(url,**kw):
        if committed:patch(url,**kw)
        error=runtime.DatabaseUnavailable('Unconfirmed');error.uncertain_write=True
        raise error
    monkeypatch.setattr(requests,'patch',interrupted)
    with runtime.regular_io(),pytest.raises(runtime.DatabaseUnavailable):
        runtime.upsert_changed('https://db.test','offline','monitor_alerts',[{'id':'a','relevance_score':8}])
    monkeypatch.setattr(requests,'patch',patch);calls.clear()
    with runtime.regular_io():
        assert runtime.upsert_changed('https://db.test','offline','monitor_alerts',[{'id':'a','relevance_score':8}])==int(not committed)
    assert len(calls)==int(not committed) and rows['a']['relevance_score']==8 and len(rows)==1


@pytest.mark.parametrize('status',['success','partial','failed'])
def test_sync_run_payload_uses_exact_columns_and_preserves_diagnostics(status):
    local={'started_at':'2026-11-20T00:00:00Z','finished_at':'2026-11-20T00:01:00Z','status':status,'message':'normal',
           'active_stage':'sync_changes','operational_status':'FAILED'if status!='success'else'COMPLETE',
           'error_type':'HTTPError','error_message':'[redacted]','traceback':[{'file':'sync_changes.py','line':101,'function':'main'}],
           'stats':{'budget':{'db_bytes':{'active':10,'reconcile':0}},'stages':[{'stage':'discovery','status':'partial'}],
                    'discovery_window':{'complete':False}}}
    before=deepcopy(local);payload=run_sync.sync_run_payload(local)
    assert set(payload)=={'started_at','finished_at','status','message','stats'}
    assert payload['stats']['diagnostics']['active_stage']=='sync_changes'
    assert payload['stats']['diagnostics']['traceback']==local['traceback']
    assert payload['stats']['budget']==local['stats']['budget']
    assert payload['stats']['discovery_window']=={'complete':False}and local==before


def test_normal_success_payload_stays_unchanged(monkeypatch):
    monkeypatch.delenv('GITHUB_RUN_ID', raising=False)
    record={'started_at':'2026-11-20T00:00:00Z','status':'success','message':'normal','stats':{'stages':[]}}
    assert run_sync.sync_run_payload(record)==record


def test_partial_metadata_null_cannot_erase_provenance(alerts):
    rows,calls,_=alerts;before=deepcopy(rows)
    with runtime.regular_io(),pytest.raises(ValueError,match='ALERT_METADATA_OBJECT_REQUIRED'):
        runtime.upsert_changed('https://db.test','offline','monitor_alerts',[{'id':'a','metadata':None}])
    assert rows==before and calls==[]
