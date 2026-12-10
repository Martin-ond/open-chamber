from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from urllib.parse import parse_qs

import requests
import runtime


def test_cooldown_documents_do_not_consume_ready_hydration_slots(monkeypatch):
    import legislative_enrich as le
    rows=[{'id':str(i),'print_no':'67','document_url':f'https://www.psp.cz/doc/{i}','metadata':{}}
          for i in range(4)]
    monkeypatch.setattr(runtime,'_regular_active',True)
    monkeypatch.setattr(runtime,'check_stage_source',lambda *_:None)
    later=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
    monkeypatch.setattr(runtime,'source_retry_at',lambda u:later if u.endswith(('/0','/1'))else None)
    calls=[];writes=[];progress={}
    monkeypatch.setattr(le,'extract_document_text',lambda u:calls.append(u)or'Official content long enough to pass extraction quality checks.')
    monkeypatch.setattr(le,'document_info',lambda _: {})
    monkeypatch.setattr(le,'upsert',lambda a,k,t,rs:writes.extend(rs))
    assert le.hydrate_pending('db','key',rows,2,progress=progress)==(4,2)
    assert [r['id']for r in writes]==['2','3']
    assert progress['hydration_done']==['2','3']
    assert rows[0]['metadata']=={} and len(calls)==2
    assert le.hydrate_pending('db','key',rows,2,progress=progress)==(2,0)


def test_twenty_five_changed_prints_continue_next_invocation(monkeypatch):
    # This assertion checks selection priority, not thread scheduling. With
    # three workers a later submitted parse may start before an earlier one.
    monkeypatch.setenv('PN_PRINT_WORKERS','1')
    import legislative_enrich as le
    import psp_registry as registry
    import pn_inventory
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    known=[{'id':f'PSP:{i}','print_no':str(i),'title':'Current print','metadata':{}}for i in range(1,26)]
    cases=[{'id':f'psp:10:print:{i}','print_no':str(i),'lifecycle':'open','metadata_hash':'changed'}for i in range(1,26)]
    snapshot={'state':'CACHED_SNAPSHOT_ONLY','registry':{'cases':cases,'documents':[]},'process_metadata':{}}
    monkeypatch.setattr(registry,'cached_process_snapshot',lambda **_:deepcopy(snapshot))
    monkeypatch.setattr(le,'get',lambda a,k,q:deepcopy(known)if q.startswith('legislative_prints?')else [])
    monkeypatch.setattr(le,'discover_central_amendment_prints',lambda:set())
    monkeypatch.setattr(pn_inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(le,'publication_history_hints',lambda:{})
    monkeypatch.setattr(le,'hydrate_pending',lambda *a:(0,0))
    monkeypatch.setattr(le,'upsert',lambda *a:None)
    checked={};calls=[]
    monkeypatch.setattr(le,'source_checked',lambda u:checked.get(u.rsplit('=',1)[-1],0))
    def parse(no,*args,**kw):
        calls.append(no);checked[no]=len(calls)
        return {'id':f'PSP:{no}','print_no':no,'metadata':{}},[]
    monkeypatch.setattr(le,'parse_print',parse)
    def cycle():
        return le._enrich_main({'continuation':True,'registry_process':{'applied':True}})
    first=cycle();assert len(calls)==15 and 'history'in first['resume_pending']
    second=cycle();assert len(set(calls))==25
    assert set(calls[15:25]).isdisjoint(first['history_ids'])


def test_committee_deferred_documents_finish_after_event_ages_out(monkeypatch):
    import sync_committee_watch as cw
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setenv('COMMITTEE_DOCUMENT_LIMIT','1')
    event={'id':'old','event_type':'výbor','event_date':'2020-01-01','source_url':'https://www.psp.cz/committee','institution':'PSP'}
    states={};documents={};calls=[]
    def read(a,k,q):
        if q.startswith('event_watch_state?'):return list(states.values())
        if q.startswith('events?'):return [deepcopy(event)]
        if q.startswith('committee_documents?'):return list(documents.values())
        return []
    def write(a,k,t,rows,*args):
        if t=='event_watch_state':states.update({r['event_id']:deepcopy(r)for r in rows})
        if t=='committee_documents':documents.update({r['id']:deepcopy(r)for r in rows})
    monkeypatch.setattr(cw,'get_json',read);monkeypatch.setattr(cw,'post',write)
    monkeypatch.setattr(cw,'fetch',lambda _: 'official')
    links=[('Document',f'https://www.psp.cz/doc/{i}','')for i in range(2)]
    monkeypatch.setattr(cw,'extract_links',lambda *a:links)
    monkeypatch.setattr(runtime,'source_checked',lambda _:0)
    monkeypatch.setattr(cw,'text_from_document',lambda u:calls.append(u)or'Official committee text')
    cw.main();assert len(documents)==1 and states['old']['metadata']['documents_deferred']==1
    cw.main();assert len(documents)==2 and states['old']['metadata']['documents_deferred']==0
    assert calls==[links[0][1],links[1][1]]
    cw.main();assert len(calls)==2 # Completed old event leaves routine selection.


def test_outcomes_subset_cache_preserves_values_and_invalidates_on_write(monkeypatch):
    api='https://db.invalid';monkeypatch.setenv('SUPABASE_URL',api)
    projection='id,case_id,document_id,outcomes:source_metadata->outcomes'
    ids=['psp:10:sd:1','psp:10:sd:2'];version=[1];calls=[]
    def transport(self,method,url,**kw):
        calls.append((method,url));response=requests.Response();response.status_code=200;response.url=url
        if method.upper()=='GET':
            params=dict(kw.get('params',[]))
            rows=[]if params.get('offset',0)else [{'id':i,'case_id':'case','document_id':'doc','outcomes':[version[0]]}for i in params['id'][4:-1].split(',')]
        else:version[0]+=1;rows=[]
        response._content=json.dumps(rows).encode();return response
    monkeypatch.setattr(requests.sessions.Session,'request',transport)
    path=lambda values:'psp_amendments?select='+projection+'&id=in.('+','.join(values)+')'
    with runtime.regular_io():
        full=runtime.get_all(api,'key',path(ids));before=len(calls)
        subset=runtime.get_all(api,'key',path(ids[:1]))
        assert subset==full[:1] and len(calls)==before
        subset[0]['outcomes'].append('must not mutate cache')
        assert runtime.get_all(api,'key',path(ids[:1]))==full[:1]
        requests.patch(api+'/rest/v1/psp_amendments',json={})
        fresh=runtime.get_all(api,'key',path(ids[:1]))
        assert fresh[0]['outcomes']==[2] and len(calls)==before+3
    with runtime.regular_io():
        before=len(calls);runtime.get_all(api,'key',path(ids[:1]));assert len(calls)==before+2


def test_cached_and_uncached_relevance_identical_and_outcome_change_reassessed(monkeypatch):
    from test_pn_independent_relevance import StoredPN,queue_rows
    from pn_relevance import sync
    api='https://db.invalid';monkeypatch.setenv('SUPABASE_URL',api)
    outcomes=[];calls=[];payloads=[]
    def transport(self,method,url,**kw):
        response=requests.Response();response.status_code=200;response.url=url
        if method.upper()=='GET':
            params=dict(kw['params']);calls.append(params)
            rows=[]if params.get('offset')else [{'id':i,'case_id':'psp:10:print:189',
                'document_id':'doc:'+i,'outcomes':deepcopy(outcomes)}for i in params['id'][4:-1].split(',')]
        else:rows=[]
        response._content=json.dumps(rows).encode();payloads.append(len(response._content));return response
    monkeypatch.setattr(requests.sessions.Session,'request',transport)
    now=datetime(2026,11,22,tzinfo=timezone.utc);results=[];costs=[]
    for cached in (False,True):
        db=StoredPN(queue_rows(2,submitted='2026-11-22'));outcomes.clear();calls.clear();payloads.clear()
        def read(path):
            if path.startswith('psp_amendments?'):
                if not cached:runtime._read_cache.clear()
                return runtime.get_all(api,'key',path)
            return db.read(path)
        with runtime.regular_io():
            sync(read,db.write,db.rows,now=now)
            before=len(calls);size=sum(payloads)
            report=sync(read,db.write,db.rows,now=now,only_entities={('amendment',db.rows[0]['id'])})
            costs.append((len(calls)-before,sum(payloads)-size))
            assert report['pn_assessed']==0
            results.append(deepcopy(db.alerts))
            outcomes.append({'link_state':'verified','evidence':'official vote','result':'adopted'})
            requests.patch(api+'/rest/v1/psp_amendments',json={})
            changed=sync(read,db.write,db.rows,now=now,only_entities={('amendment',db.rows[0]['id'])})
            assert changed['pn_assessed']==1
            row=db.alerts['psp:10:sd:1000:thematic-assessment']
            assert row['metadata']['phase']['verified_outcomes']==outcomes
    assert results[0]==results[1]
    assert costs[0][0]==2 and costs[1]==(0,0)
    assert costs[0][1]>0
    print('same-input outcome followup GET/bytes:',costs)
