"""Offline same-input regression and deterministic connection delay experiments."""
from copy import deepcopy
from datetime import datetime,timezone
import json
from unittest.mock import Mock
import pytest
import requests
import runtime
import public_agenda
import run_sync


def test_current_discovery_precedes_every_owed_stage():
    for stage in run_sync.NORMAL:
        order=run_sync.fair_stage_order(run_sync.NORMAL,[{'stages':[{'stage':stage,'status':'partial','reason':'stage_reserve'}]}])
        assert order[0]=='legislative_enrich'
        assert len(order)==len(set(order))==len(run_sync.NORMAL)
        assert order[1]=='sync_changes' # Current changes precede historical interpretation.


@pytest.mark.parametrize('delay,old_ok,new_ok',[(3,True,True),(7,False,True),(12,False,False)])
def test_delayed_connection_uses_real_timeout_argument(monkeypatch,delay,old_ok,new_ok):
    for configured,expected in [(5,old_ok),(10,new_ok)]:
        monkeypatch.setenv('PSP_CONNECT_TIMEOUT_SECONDS',str(configured))
        monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
        runtime._host_failures.clear();runtime._host_opened.clear();runtime._host_probed.clear()
        session=Mock()
        def get(url,**kw):
            connect,read=kw['timeout'];assert read==15
            if delay>connect:raise requests.ConnectTimeout('simulated')
            return 'official'
        session.get.side_effect=get
        monkeypatch.setattr(runtime,'_source_session',session)
        if expected:assert runtime.source_request('https://www.psp.cz/registry')=='official'
        else:
            with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/registry')
        assert session.get.call_args.kwargs['timeout']==(configured,15)


def test_timeout_scoped_to_official_psp_and_read_unchanged(monkeypatch):
    assert runtime.source_timeout('https://www.psp.cz/x',12)==(10,12)
    assert runtime.source_timeout('https://public.psp.cz/x')==(10,15)
    assert runtime.source_timeout('https://db.supabase.co/x')==(5,15)
    assert runtime.source_timeout('https://psp.cz.evil.test/x')==(5,15)
    monkeypatch.setenv('PSP_CONNECT_TIMEOUT_SECONDS','11')
    with pytest.raises(ValueError):runtime.source_timeout('https://psp.cz/x')


def test_deferred_programme_bookkeeping_one_batch_same_postimages(monkeypatch):
    rows=[dict(id=str(i),institution='PSP',event_date='2026-11-20',event_type='seminar',title='Event '+str(i),source_url='https://public.psp.cz/zprava/'+str(i),raw={'unrelated':'keep'})for i in range(164)]
    monkeypatch.setattr(public_agenda,'programme_now',lambda:datetime(2026,11,21,tzinfo=timezone.utc))
    monkeypatch.setattr(public_agenda,'invitation_batch',lambda events,limit:events)
    monkeypatch.setenv('PUBLIC_INVITATION_LIMIT','0')
    batches=[]
    monkeypatch.setattr(public_agenda,'upsert_changed',lambda a,k,t,rs:batches.append(deepcopy(rs)))
    public_agenda.enrich_public_events('offline','fake',deepcopy(rows),[])
    assert len(batches)==1 and len(batches[0])==164
    assert {r['id']for r in batches[0]}=={r['id']for r in rows}
    assert all(r['raw']['unrelated']=='keep' and r['raw']['invitation_status']=='retry'for r in batches[0])
    assert all(not r['raw'].get('invitation_checked_at')for r in batches[0])
    assert runtime.STATS['public_programmes']['waiting']==164


def test_batched_event_preimages_keep_raw_aliases_and_idempotence(monkeypatch):
    from urllib.parse import parse_qs
    stored={str(i):{'id':str(i),'institution':'PSP','event_type':'seminar','source_url':'https://public.psp.cz/'+str(i),'raw':{'keep':'provenance','source_aliases':[]}}for i in range(164)}
    reads=[];writes=[]
    def read(api,key,path):
        reads.append(path);q=parse_qs(path.partition('?')[2]);cols=q['select'][0].split(',')
        if 'source_aliases:raw->source_aliases'in cols:return [dict(id=r['id'],institution=r['institution'],event_type=r['event_type'],source_url=r['source_url'],source_aliases=[])for r in stored.values()]
        ids=json.loads('['+q['id'][0][4:-1]+']')
        return [{k:deepcopy(stored[i].get(k))for k in cols}for i in ids]
    def post(url,**kw):
        writes.append(deepcopy(kw['json']))
        for r in kw['json']:stored[r['id']].update(deepcopy(r))
        result=requests.Response();result.status_code=200;result._content=b'null';return result
    monkeypatch.setattr(runtime,'get_all',read);monkeypatch.setattr(requests,'post',post)
    updates=[{'id':i,'title':'Event '+i,'source_url':stored[i]['source_url'],'raw':{'invitation_status':'retry'}}for i in stored]
    with runtime.regular_io():
        runtime.upsert_changed('https://db.test','fake','events',updates)
        first=len(writes)
        runtime.upsert_changed('https://db.test','fake','events',updates)
        assert len(writes)==first==1
    assert all(r['raw']['keep']=='provenance'for r in stored.values())
    assert len(reads)==6 # catalogue + four 50-ID pages, then catalogue only


@pytest.mark.parametrize('failures',[1,2,3])
def test_circuit_recovers_on_admitted_success_without_extra_proactive_io(monkeypatch,failures):
    clock=[0.0];monkeypatch.setattr(runtime.time,'monotonic',lambda:clock[0])
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    session=Mock();session.get.side_effect=[requests.ConnectTimeout()for _ in range(failures)]+['official']
    monkeypatch.setattr(runtime,'_source_session',session)
    for _ in range(failures):
        with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/registry')
    if failures==3:
        with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://www.psp.cz/deferred')
        assert session.get.call_count==3
        clock[0]=31
    assert runtime.source_request('https://www.psp.cz/next')=='official'
    assert not runtime._host_failures and not runtime._host_probed
    assert session.get.call_count==failures+1


def test_ten_second_connection_is_reserved_before_transport(monkeypatch):
    seen=[]
    monkeypatch.setattr(runtime,'check_stage_source',lambda cost:seen.append(cost))
    monkeypatch.setattr(runtime,'source_request',lambda url,**kw: (_ for _ in ()).throw(runtime.SourceStageDeferred('defer')))
    with pytest.raises(runtime.SourceStageDeferred):runtime.regular_source_request('https://www.psp.cz/x')
    assert seen==[25]


def test_distinct_existing_equal_occurrences_not_coalesced(monkeypatch):
    rows=[dict(id=str(i),title='Same occurrence',institution='PSP',event_date='2026-11-20',event_type='seminar',source_url='https://public.psp.cz/'+str(i),raw={})for i in range(2)]
    monkeypatch.setenv('PUBLIC_INVITATION_LIMIT','0')
    monkeypatch.setattr(public_agenda,'programme_now',lambda:datetime(2026,11,21,tzinfo=timezone.utc))
    monkeypatch.setattr(public_agenda,'invitation_batch',lambda events,limit:events)
    batches=[];monkeypatch.setattr(public_agenda,'upsert_changed',lambda a,k,t,rs:batches.append(deepcopy(rs)))
    public_agenda.enrich_public_events('offline','fake',rows,[])
    assert [[r['id']for r in b]for b in batches]==[['0'],['1']]


def test_all_eleven_ST300_inputs_have_priority_without_starving_history():
    from types import SimpleNamespace
    from foundation_watchdog import prioritize_current
    rows=[{'id':'pn'+str(n),'document_id':'d'+str(n),'case_id':'psp:10:print:300','job_type':'extract_document','attempts':0}for n in range(2350,2361)]
    rows.append({'id':'historical','document_id':'old','job_type':'extract_document','attempts':0})
    def read(path):
        if path.startswith('psp_documents?'):return [{'id':'d'+str(n),'case_id':'psp:10:print:300'}for n in range(2350,2361)]
        if path.startswith('psp_amendments?'):return [{'document_id':'d'+str(n),'submitted_at':'2026-11-19T18:21:03Z'}for n in range(2350,2361)]
        if path.startswith('psp_cases?'):return [{'id':'psp:10:print:300','psp_type':'law'}]
        raise AssertionError(path)
    store=SimpleNamespace(read=read,regular_input_priority=True,current_priority_turn=0)
    order=prioritize_current(store,rows,['historical']+[r['id']for r in rows[:-1]],'2026-11-21T06:00:00Z',{'psp:10:print:300'})
    assert order[:3]==['pn2350','pn2351','pn2352']
    assert order[3]=='historical'
    assert set(order)=={r['id']for r in rows}
