from copy import deepcopy
from datetime import datetime,timezone
import json

import pytest
import requests
import runtime

PROJECTION='id,case_id,document_id,outcomes:source_metadata->outcomes'


def path(ids):
    return 'psp_amendments?select='+PROJECTION+'&id=in.('+','.join(ids)+')'


@pytest.mark.parametrize('cap',[1,2,500])
def test_exact_outcome_pages_preserve_all_rows_with_server_cap(monkeypatch,cap):
    rows=[{'id':f'psp:10:sd:{i}','case_id':'case','document_id':f'doc:{i}',
           'outcomes':[{'state':'adopted','evidence':'official'}]}for i in range(5)]
    monkeypatch.setattr(runtime,'_regular_active',False)
    calls=[]
    def get(url,**kw):
        assert kw['headers']['Prefer']=='count=exact'
        params=dict(kw['params']);start=params['offset'];page=rows[start:start+cap]
        response=requests.Response();response.status_code=200;response._content=json.dumps(page).encode()
        response.headers.update({'Preference-Applied':'count=exact','Content-Range':f'{start}-{start+len(page)-1}/{len(rows)}'})
        calls.append(start);return response
    monkeypatch.setattr(requests,'get',get)
    assert runtime.get_all('db','key',path([r['id']for r in rows]))==rows
    assert len(calls)==(len(rows)+cap-1)//cap # no terminal empty query


@pytest.mark.parametrize('header',[{}, {'Content-Range':'0-1/2'},
    {'Preference-Applied':'count=planned','Content-Range':'0-1/2'},
    {'Preference-Applied':'count=exact','Content-Range':'0-1/*'},
    {'Preference-Applied':'count=exact','Content-Range':'0-9/10'}])
def test_absent_estimated_or_inconsistent_count_keeps_safe_pagination(monkeypatch,header):
    rows=[{'id':f'psp:10:sd:{i}'}for i in range(4)];calls=[]
    def get(url,**kw):
        start=dict(kw['params'])['offset'];page=rows[start:start+2]
        response=requests.Response();response.status_code=200;response._content=json.dumps(page).encode()
        response.headers.update(header);calls.append(start);return response
    monkeypatch.setattr(requests,'get',get)
    assert runtime.get_all('db','key',path([r['id']for r in rows]))==rows
    assert calls==[0,2,4]


def test_relevance_equal_with_exact_count_and_outcome_changes_invalidate(monkeypatch):
    from test_pn_independent_relevance import StoredPN,queue_rows
    from pn_relevance import sync
    api='https://db.invalid';monkeypatch.setenv('SUPABASE_URL',api)
    now=datetime(2026,11,22,tzinfo=timezone.utc);results=[];costs=[]
    for exact in (False,True):
        db=StoredPN(queue_rows(2,submitted='2026-11-22'));outcomes=[];calls=[];body_bytes=[]
        def transport(self,method,url,**kw):
            response=requests.Response();response.status_code=200;response.url=url
            if method.upper()=='GET':
                params=dict(kw['params']);start=params['offset'];calls.append(start)
                records=db.records();ids=params['id'][4:-1].split(',')
                allrows=[{k:r[k]for k in ('id','case_id','document_id')}|{'outcomes':deepcopy(outcomes)}
                         for r in records if r['id']in ids]
                rows=allrows[start:start+500]
                if exact and rows:
                    response.headers.update({'Preference-Applied':'count=exact',
                        'Content-Range':f'{start}-{start+len(rows)-1}/{len(allrows)}'})
            else:rows=[]
            response._content=json.dumps(rows).encode();body_bytes.append(len(response._content));return response
        monkeypatch.setattr(requests.sessions.Session,'request',transport)
        def read(query):
            return runtime.get_all(api,'key',query)if query.startswith('psp_amendments?')else db.read(query)
        with runtime.regular_io():
            first=sync(read,db.write,db.rows,now=now)
            assert first['pn_assessed']==2
            costs.append((len(calls),sum(body_bytes)));results.append(deepcopy(db.alerts))
            outcomes.append({'state':'adopted','link_state':'verified','evidence':'official vote'})
            requests.patch(api+'/rest/v1/psp_amendments',json={})
            changed=sync(read,db.write,db.rows,now=now)
            assert changed['pn_assessed']==2
            assert all(r['metadata']['phase']['verified_outcomes']==outcomes
                       for r in db.alerts.values()if r['alert_type']=='pn_relevance_assessment')
    assert results[0]==results[1]
    assert costs[0][0]==2 and costs[1][0]==1
    assert costs[0][1]-costs[1][1]==2 # removed empty [] body; header bytes excluded
    print('initial outcome batch GET/body bytes:',costs)
