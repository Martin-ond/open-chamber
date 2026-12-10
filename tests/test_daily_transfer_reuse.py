"""Lease-scoped transfer reuse and bounded source recovery; no external I/O."""
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import parse_qs,unquote
from unittest.mock import Mock
import json
import pytest
import requests
import runtime


def response(value):
    r=requests.Response();r.status_code=200;r._content=json.dumps(value).encode();return r


def test_projection_growth_is_per_identity_and_fetches_only_missing_columns(monkeypatch):
    rows={'a':{'id':'a','title':'old','raw_text':'keep'},'b':{'id':'b','title':'old','raw_text':'other'}};reads=[]
    def read(api,key,path):
        reads.append(path);p=parse_qs(path.partition('?')[2]);cols=p['select'][0].split(',')
        ids=json.loads('['+p['id'][0][4:-1]+']')
        return [{k:rows[i].get(k)for k in cols}for i in ids]
    monkeypatch.setattr(runtime,'get_all',read);monkeypatch.setattr(requests,'post',Mock(return_value=response(None)))
    with runtime.regular_io():
        runtime.upsert_changed('https://db.test','fake','amendments',[{'id':'a','title':'new'}])
        runtime.upsert_changed('https://db.test','fake','amendments',[{'id':'a','raw_text':'updated'}])
        runtime.upsert_changed('https://db.test','fake','amendments',[{'id':'b','title':'new'}])
    assert parse_qs(reads[1].partition('?')[2])['select']==['id,raw_text']
    assert 'raw_text'not in reads[2]


def test_present_inventory_rows_seed_cas_but_filtered_absence_never_does(monkeypatch):
    read=Mock(return_value=[]);post=Mock(return_value=response(None));patch=Mock(return_value=response([{'id':'a'}]))
    monkeypatch.setattr(runtime,'get_all',read);monkeypatch.setattr(requests,'post',post);monkeypatch.setattr(requests,'patch',patch)
    with runtime.regular_io():
        runtime._read_cache['https://db.test','fake','monitor_alerts?select=id,relevance_score',500]=[{'id':'a','relevance_score':1}]
        runtime.upsert_changed('https://db.test','fake','monitor_alerts',[{'id':'a','relevance_score':8}])
        read.assert_not_called();assert patch.call_args.kwargs['params']['relevance_score']=='eq.1'
        with pytest.raises(ValueError,match='MISSING_IDENTITY'):
            runtime.upsert_changed('https://db.test','fake','monitor_alerts',[{'id':'missing','relevance_score':8}])
        assert read.call_count==1;post.assert_not_called()


def test_mixed_metadata_and_text_writers_do_not_widen_each_other(monkeypatch):
    reads=[]
    def read(api,key,path):
        reads.append(path);p=parse_qs(path.partition('?')[2]);cols=p['select'][0].split(',')
        ids=json.loads('['+p['id'][0][4:-1]+']')
        return [{k:(i if k=='id'else'old')for k in cols}for i in ids]
    monkeypatch.setattr(runtime,'get_all',read);monkeypatch.setattr(requests,'post',Mock(return_value=response(None)))
    with runtime.regular_io():
        runtime.upsert_changed('https://db.test','fake','amendments',[{'id':'a','title':'new'},{'id':'b','raw_text':'new'}])
    assert len(reads)==2
    assert 'raw_text'not in reads[0]and 'title'not in reads[1]


def test_unknown_rpc_and_direct_writes_invalidate_preimages_and_read_cache(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL','https://db.test');calls=[];rows=[{'id':'a','relevance_score':1}]
    def wire(session,method,url,**kw):
        calls.append((method,url));p=dict(kw.get('params')or [])
        if method=='get'and p.get('offset',0)>0:return response([])
        if method.lower()=='get':return response(deepcopy(rows))
        rows[0]['relevance_score']=9;return response(None)
    monkeypatch.setattr(requests.sessions.Session,'request',wire)
    with runtime.regular_io():
        path='monitor_alerts?select=id,relevance_score'
        assert runtime.get_all('https://db.test','fake',path)[0]['relevance_score']==1
        requests.post('https://db.test/rest/v1/rpc/unknown',json={})
        assert runtime.get_all('https://db.test','fake',path)[0]['relevance_score']==9
        before=len(calls);runtime.get_all('https://db.test','fake',path);assert len(calls)==before
        requests.patch('https://db.test/rest/v1/monitor_alerts',json={'relevance_score':9})
        runtime.get_all('https://db.test','fake',path);assert len(calls)>before+1


def test_print_catalogue_reused_across_handoffs_and_acknowledged_changes(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    records=[{'id':'PSP:1','institution':'PSP','title':'old','metadata':{'history':'x'*10000}}];calls=[];sizes=[]
    def wire(session,method,url,**kw):
        calls.append((method,url));params=dict(kw.get('params')or [])
        if method.lower()=='get':
            r=response(deepcopy(records)if not params.get('offset')else []);sizes.append(len(r.content));return r
        if url.endswith('/legislative_prints'):
            for patch in kw['json']:
                old=next((r for r in records if r['id']==patch['id']),None)
                if old is None:records.append(deepcopy(patch))
                else:old.update(deepcopy(patch))
        return response(None)
    monkeypatch.setattr(requests.sessions.Session,'request',wire)
    path='legislative_prints?select=id,institution,title,metadata&institution=eq.PSP'
    with runtime.regular_io():
        first=runtime.get_all('https://db.test','fake',path)
        assert runtime.get_all('https://db.test','fake','legislative_prints?select=id,title&institution=eq.PSP')==[{'id':'PSP:1','title':'old'}]
        for _ in range(9):
            requests.post('https://db.test/rest/v1/rpc/reconcile_agenda',json={})
            assert runtime.get_all('https://db.test','fake',path)==first
        assert sum(m.lower()=='get'for m,u in calls)==2 # body page + terminal []
        reused=(2,sum(sizes))
        runtime.upsert_changed('https://db.test','fake','legislative_prints',[{'id':'PSP:1','title':'new'}])
        assert runtime.get_all('https://db.test','fake',path)[0]['title']=='new'
        assert runtime.get_all('https://db.test','fake','legislative_prints?select=id,title&institution=eq.PSP')[0]['title']=='new'
        assert sum(m.lower()=='get'for m,u in calls)==2
        # A direct writer is not an acknowledged patch owned by this helper.
        requests.patch('https://db.test/rest/v1/legislative_prints',json={})
        runtime.get_all('https://db.test','fake',path)
        assert sum(m.lower()=='get'for m,u in calls)==4
        requests.post('https://db.test/rest/v1/rpc/unknown',json={})
        runtime.get_all('https://db.test','fake',path)
        assert sum(m.lower()=='get'for m,u in calls)==6
        before=len(sizes);before_bytes=sum(sizes)
        for _ in range(9):
            runtime._read_cache.clear() # Replay the former whole-cache invalidation.
            runtime.get_all('https://db.test','fake',path)
        old=(len(sizes)-before,sum(sizes)-before_bytes)
        assert old[0]==18 and old[1]==9*reused[1]
        print('same catalogue old invalidation/reuse GET/body bytes:',old,reused)


def test_print_cache_filters_insertions_and_unsupported_projections():
    plain=('api','key','legislative_prints?select=id,institution,title&institution=eq.PSP',500)
    expression=('api','key','legislative_prints?select=id,label:metadata->>label',500)
    runtime._read_cache[plain]=[{'id':'a','institution':'PSP','title':'old'}]
    runtime._read_cache[expression]=[{'id':'a','label':'old'}]
    runtime.update_print_reads('api','key',[{'id':'a','institution':'Senat'},{'id':'b','institution':'PSP','title':'new'}])
    assert runtime._read_cache[plain]==[{'id':'b','institution':'PSP','title':'new'}]
    assert expression not in runtime._read_cache
    runtime.update_print_reads('api','key',[{'id':'unknown','title':'cannot prove filter/defaults'}])
    assert plain not in runtime._read_cache


def test_event_delta_keeps_linked_agenda_context_without_global_reads(monkeypatch):
    import sync_thematic_relevance as module, thematic_relevance
    from datetime import datetime, timezone
    monkeypatch.setattr(thematic_relevance,'datetime',type('Clock',(),{'now':lambda *_:datetime(2026,11,26,tzinfo=timezone.utc)}))
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    outputs=[];costs=[]
    for scoped in (False,True):
        tables={'events':[{'id':f'e{i}','institution':'PSP','period':10,'event_type':'seminar','title':'Official tax meeting',
                       'source_url':f'https://www.psp.cz/event/{i}','raw':{},'status':'active'}for i in range(10)],
            'agenda_items':[{'id':'agenda','event_id':'e0','print_no':'1','title':'Tax reform','position':1,'status':'active'}],
            'legislative_prints':[{'id':f'PSP:{i}','institution':'PSP','period':10,'print_no':str(i),
                                  'title':'Tax reform','summary':'context '*1000,'source_url':'https://www.psp.cz/print'}for i in range(1,11)]}
        writes=[];queries=[];sizes=[]
        def read(api,key,path):
            queries.append(path);rows=deepcopy(tables.get(path.partition('?')[0],[]))
            for field,values in parse_qs(path.partition('?')[2]).items():
                term=values[0]
                if term.startswith('in.('):
                    ids=[i.strip('"')for i in unquote(term[4:-1]).split(',')]
                    rows=[r for r in rows if r.get(field)in ids]
            sizes.append(len(json.dumps(rows).encode()));return rows
        monkeypatch.setattr(module,'get_all',read)
        monkeypatch.setattr(module,'upsert_changed',lambda a,k,t,r,*args:writes.extend(deepcopy(r))or len(r))
        options={'stage_status':{'sync_calendar':'success','sync_committee_originals':'success','legislative_enrich':'success'},'canonical_case_ids':[]}
        if scoped:options['only_entities']={('event','e0')}
        module.main(**options)
        outputs.append([{k:v for k,v in r.items()if k!='updated_at'}for r in writes if r.get('entity_id')=='e0'])
        costs.append((len(queries),sum(sizes)))
        if scoped:
            assert any('agenda_items?'in q and '&event_id=in.'in q for q in queries)
            assert all('&id=in.'in q for q in queries if q.startswith('events?'))
            assert not any(q.startswith('committee_documents?')for q in queries)
    assert outputs[0] and outputs[0]==outputs[1]
    assert costs[1][1]<costs[0][1]
    print('same event full/delta SELECTs and fixture response bytes:',costs)


def test_session_is_rebuilt_for_existing_bounded_retry(monkeypatch):
    first=Mock();first.get.side_effect=requests.ConnectTimeout('SECRET')
    second=Mock();ok=response('official');second.get.return_value=ok
    factory=Mock(return_value=second);monkeypatch.setattr(runtime,'_source_session',first)
    monkeypatch.setattr(requests,'Session',factory);monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    monkeypatch.setattr(runtime.time,'sleep',lambda _:None)
    with runtime.regular_io():
        assert runtime.source_get('https://www.psp.cz/sqw/ppn.sqw?o=10&ct=47',timeout=(5,12)).status_code==200
    first.close.assert_called_once();factory.assert_called_once();assert first.get.call_count==second.get.call_count==1
    assert second.get.call_args.kwargs['allow_redirects']is False
    assert second.get.call_args.kwargs['timeout']==(5,12)
    assert runtime.STATS['requests']==2


def test_three_failures_and_single_probe_are_not_weakened_by_new_sessions(monkeypatch):
    sessions=[Mock()for _ in range(4)]
    for s in sessions:s.get.side_effect=requests.ConnectTimeout('SECRET')
    monkeypatch.setattr(runtime,'_source_session',sessions[0]);factory=Mock(side_effect=sessions[1:]);monkeypatch.setattr(requests,'Session',factory)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0');clock=[0.0];monkeypatch.setattr(runtime.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(runtime,'_last_source_request',0)
    with runtime.regular_io():
        for _ in range(3):
            with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/sqw/ppn.sqw')
        with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://www.psp.cz/other')
        assert factory.call_count==2
        clock[0]=31
        with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/probe')
        clock[0]=80
        with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://www.psp.cz/other')
    assert factory.call_count==3 and all(s.close.call_count==1 for s in sessions)


def test_network_context_is_safe_and_preserves_cause(monkeypatch):
    import legislative_enrich
    s=Mock();s.get.side_effect=requests.ConnectTimeout('SECRET URL OR TOKEN');monkeypatch.setattr(runtime,'_source_session',s)
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    with runtime.regular_io():
        try:runtime.source_request('https://www.psp.cz/sqw/ppn.sqw?o=10&ct=47')
        except requests.ConnectTimeout as cause:
            wrapper=runtime.SourceUnavailable('deferred');wrapper.__cause__=cause
            d=legislative_enrich.pn_source_failure(wrapper,'https://www.psp.cz/sqw/ppn.sqw?o=10&ct=47')
    assert d['cause_type']=='ConnectTimeout'and d['network']['phase']=='connection_establishment'
    assert d['network']['consecutive_failures']==1 and 'SECRET'not in json.dumps(d)


def test_seventeen_unattempted_registers_remain_due_and_catch_up(monkeypatch):
    urls=['https://www.psp.cz/sqw/ppn.sqw?o=10&ct='+str(n)for n in range(30)]
    calls=[]
    def first(url,**kw):
        calls.append(url)
        if int(url.rsplit('=',1)[1])>=13:raise runtime.SourceUnavailable('Source host unavailable')
        return response('official')
    monkeypatch.setattr(runtime,'source_request',first)
    with runtime.regular_io():
        for u in urls:
            try:runtime.source_get(u)
            except runtime.SourceUnavailable:pass
    due=sorted(urls,key=runtime.source_checked)[:17]
    assert set(due)==set(urls[13:])
    def next_run(url,**kw):return response('official')
    monkeypatch.setattr(runtime,'source_request',next_run)
    with runtime.regular_io():
        for u in due:assert runtime.source_get(u).status_code==200
    assert all(runtime.source_checked(u)>0 for u in urls)


def test_eleven_ST300_PN_promote_discovery_without_copying_legacy_evidence(monkeypatch):
    from test_foundation_sync import Store,registry
    import sync_foundation as sync
    data=registry();case=data['cases'][0];oldid=case['id'];case.update(id='psp:10:print:300',print_no='300',processing_scope='active')
    for doc in data['documents']:
        if doc.get('case_id')==oldid:doc['case_id']=case['id']
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(data))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[],'parser_version':'test','error':None})
    store=Store();store.tables['amendments']={str(n):{'id':'psp:amend:300:'+str(n),'print_no':'300','period':10,'submitted_at':'2026-11-19T18:21:03Z'}for n in range(2350,2361)}
    store.tables.setdefault('psp_coverage_checks',{})['old']={'scope_id':case['id']+':amendments','checked_at':'2026-11-14T06:27:19Z'}
    before=deepcopy(store.tables['amendments']);result=sync.synchronize(store,None)
    assert case['id']in result['pn_discovery_cases'];assert before==store.tables['amendments']
    assert all('psp_amendments'not in p for p in store.calls)
