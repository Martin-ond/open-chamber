"""Offline daily acceptance: real existing handlers, synthetic official fixtures.

No network, production database, clock-dependent authorizations or new queue.
"""
from copy import deepcopy
from datetime import datetime,timezone
from io import BytesIO
import hashlib
import json
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
import requests
from docx import Document
import runtime
from daily_budget import DailyBudget,DailyStageDeferred,DailyBudgetStop
from legislative_enrich import PN_STATE,parse_print


def response(data):
    r=requests.Response();r.status_code=200;r._content=json.dumps(data,ensure_ascii=False).encode();return r


def test_partial_upsert_reads_only_owned_columns_and_expands_before_compare(monkeypatch):
    database={'id':'pn','raw_text':'official retained text '*20000,'metadata':{'revision':'v1'},'summary':'old'}
    calls=[];writes=[]
    def read(_api,_key,path):
        calls.append(path);select=parse_qs(path.partition('?')[2])['select'][0].split(',')
        return [{k:deepcopy(database[k])for k in select}]
    def post(*_a,**kw):
        writes.extend(kw['json']);database.update(kw['json'][0]);return response(None)
    monkeypatch.setattr(runtime,'get_all',read);monkeypatch.setattr(requests,'post',post)
    with runtime.regular_io():
        assert runtime.upsert_changed('db','key','amendments',[{'id':'pn','metadata':{'revision':'v2'}}])==1
        assert runtime.upsert_changed('db','key','amendments',[{'id':'pn','summary':'old'}])==0
        assert runtime.upsert_changed('db','key','amendments',[{'id':'pn','summary':'new'}])==1
    assert all('raw_text'not in c and 'select=*'not in c for c in calls)
    assert len(calls)==2 and database['raw_text']=='official retained text '*20000
    assert writes==[{'id':'pn','metadata':{'revision':'v2'}},{'id':'pn','summary':'new'}]


def test_light_discovery_plan_preserves_full_text_hash_and_other_metadata(monkeypatch):
    import legislative_enrich as enrich
    raw='Official retained proposal '*1000
    old=dict(id='psp:amend:90:12',document_url='https://www.psp.cz/sqw/text/orig2.sqw?idd=12',
             raw_text=raw,summary='Verified summary',metadata={'document_hydrated':True,
             'content_hash':hashlib.sha256(raw.encode()).hexdigest(),'provenance':{'keep':'yes'}})
    html='<main><h1>Sněmovní tisk 90</h1><h2>Písemné pozměňovací návrhy</h2><table><tr><td>12</td><td>Author</td><td><a href="/sqw/text/orig2.sqw?idd=12">PN</a></td><td>Proposal</td><td>20. 11. 2026</td></tr></table></main>'
    monkeypatch.setattr(enrich,'fetch',lambda _:html)
    _,before=parse_print('90','',{old['id']:old},amendment_only=True)
    light={k:v for k,v in old.items()if k!='raw_text'}
    _,after=parse_print('90','',{old['id']:light},amendment_only=True)
    assert 'raw_text'not in after[0]
    assert after[0]['metadata']['content_hash']==old['metadata']['content_hash']
    # Same effective database postimage; only network/read requirements differ.
    assert {**old,**after[0]}=={**old,**before[0]}


def test_identical_inventory_metadata_work_transfers_no_document_text():
    rows=[{'id':f'pn{i}','institution':'PSP','period':10,'print_no':'90','amendment_no':str(i),
           'proposer':'A','title':'PN','summary':'Retained','source_url':'https://www.psp.cz/sqw/ppn.sqw',
           'submitted_at':'2026-11-20T00:00:00Z','document_url':f'https://www.psp.cz/sqw/text/orig2.sqw?idd={i}',
           'metadata':{'content_hash':'a'*64,'document_hydrated':True},'raw_text':'text '*9000}for i in range(703)]
    projected=[{k:r[k]for k in PN_STATE.split(',')}for r in rows]
    wire=lambda data:len(json.dumps(data,ensure_ascii=False,separators=(',',':')).encode())
    assert wire(projected)<wire(rows)/50
    assert [(r['id'],r['metadata'])for r in rows]==[(r['id'],r['metadata'])for r in projected]


def test_stage_yield_retains_other_stages_and_never_resets_global_accounting():
    budget=DailyBudget(active_limit=900_000,reconcile_limit=100_000,requests_limit=90)
    budget.begin_stage('legislative_enrich',9)
    admitted=budget.stage_db_end
    budget.consume(admitted-100,True)
    with pytest.raises(DailyStageDeferred):budget.start(True)
    assert not budget.stopped
    budget.end_stage();before=budget.db['active'];budget.begin_stage('sync_changes',1)
    budget.start(True);budget.consume(100,True)
    assert budget.db['active']==before+100 and budget.stage_db_end==900_000
    budget.phase='reconcile';budget.start(True);budget.consume(1,True)
    assert budget.db=={'active':before+100,'reconcile':1}


def test_all_stages_are_admitted_after_large_first_stage(monkeypatch):
    import run_sync,importlib
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true');monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','isolated');monkeypatch.setenv('PSP_FOUNDATION_ENABLED','false')
    monkeypatch.setattr(run_sync,'rpc',lambda _a,_k,n,_p:n!='sync_lease_owned')
    monkeypatch.setattr(run_sync,'previous_stage_reports',lambda *_:[{'stages':[{'stage':'legislative_evidence','status':'skipped','reason':'response_budget'}]}])
    monkeypatch.setattr(runtime,'prune_cache',lambda:None)
    monkeypatch.setattr(requests,'post',lambda *_a,**_kw:response(None))
    seen=[];modules={}
    for name in run_sync.NORMAL:
        def main(name=name,**_kwargs):
            seen.append(name);b=runtime._daily_budget
            if name=='legislative_enrich':
                b.consume(b.stage_db_end-b.db['active']-1,True)
                b.start(True) # defer before another request; not a failed write
            else:b.start(True);b.consume(100,True)
        modules[name]=SimpleNamespace(main=main)
    original=importlib.import_module
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda n:modules[n]if n in modules or n=='sync_thematic_relevance' else original(n))
    monkeypatch.setattr(run_sync,'process_daily_documents',lambda *_:modules['pn_documents'].main())
    assert run_sync.main(['--apply'])==1
    assert len(seen)==len(run_sync.NORMAL) and set(seen)==set(run_sync.NORMAL)
    from pathlib import Path
    import os
    saved=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    stages=saved['stats']['stages']
    assert stages[0]['status']=='partial'and stages[0]['reason']=='stage_response_reserve'
    assert all(s['status']=='success'for s in stages[1:])
    assert saved['operational_status']=='PARTIAL'


def test_failed_stream_bytes_are_attributed_without_filter_values(monkeypatch):
    b=DailyBudget(active_limit=900_000);b.begin_stage('legislative_enrich',9)
    original=requests.sessions.Session.request
    def send(_s,_m,_u,**_kw):
        b.consume(123,True);raise DailyStageDeferred('isolated read allocation')
    monkeypatch.setattr(requests.sessions.Session,'request',send)
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setattr(runtime,'_daily_budget',b)
    with runtime.regular_io():
        with pytest.raises(DailyStageDeferred):requests.get('https://db.test/rest/v1/amendments',params={'select':'id,metadata','id':'eq.PRIVATE_VALUE'})
        assert runtime.DB_STATS['response_bytes']==123
        assert 'PRIVATE_VALUE'not in json.dumps(runtime.DB_OPERATIONS)
        assert runtime._regular_error is None
    assert original is not None


def test_many_pending_pn_progress_without_losing_new_arrivals_or_duplicating_alerts():
    from test_pn_independent_relevance import StoredPN,queue_rows
    store=StoredPN(queue_rows(40,submitted='2026-11-20'))
    now=datetime(2026,11,20,tzinfo=timezone.utc);processed=set()
    for _ in range(5):
        store.run(now);processed.update(store.processed)
    assert len(processed)==40
    snapshot=deepcopy(store.alerts);store.run(now)
    assert store.alerts==snapshot


def test_source_outage_recovers_next_run_without_fabricating_empty_inventory(monkeypatch):
    import legislative_enrich as enrich
    clock=[1000.0];calls=[]
    monkeypatch.setattr(runtime.time,'time',lambda:clock[0]);monkeypatch.setattr(runtime.time,'sleep',lambda _:None)
    html='<main><h1>Písemné pozměňovací návrhy</h1><a href="/sqw/ppn.sqw?o=10&ct=324">ST324</a></main>'
    def source(*_a,**_kw):
        calls.append(clock[0])
        if len(calls)<=2:raise requests.ConnectTimeout('isolated official-source outage')
        r=requests.Response();r.status_code=200;r._content=html.encode();r.headers['Content-Type']='text/html; charset=utf-8';return r
    monkeypatch.setattr(runtime,'source_request',source)
    with runtime.regular_io():
        with pytest.raises(runtime.SourceUnavailable):enrich.discover_central_amendment_prints()
        assert enrich.stale_central_amendment_prints()==(set(),None)
    assert len(calls)==2
    clock[0]+=901
    with runtime.regular_io():assert enrich.discover_central_amendment_prints()=={'324'}
    assert len(calls)==3


@pytest.mark.parametrize('identity',[2091,2115])
def test_relevance_never_uses_a_held_pn_as_new_public_evidence(identity):
    from test_pn_independent_relevance import pn
    from pn_relevance import sync
    row={**pn(),'amendment_no':str(identity),'id':f'psp:amend:48:{identity}','print_no':'48'}
    forbidden=lambda *_:pytest.fail('HOLD must not trigger reads or publication')
    result=sync(forbidden,forbidden,[row])
    assert result['pn_assessed']==0 and result['pn_held']==1


@pytest.mark.parametrize('problem',[None,'missing_part','conflicting_revision'])
def test_multipart_current_revision_requires_every_linked_attachment(problem):
    from pn_relevance import sync
    from test_pn_independent_relevance import TEXT,pn
    p=pn();identity='psp:10:sd:'+p['amendment_no']
    p.update(raw_text='',_text_deferred=True,metadata={'canonical_amendment_id':identity,'document_status':'read'})
    urls=[p['document_url'],'https://www.psp.cz/sqw/text/orig2.sqw?idd=2']
    versions=[{'id':'v'+str(i),'document_id':'d','content_sha256':str(i+1)*64,
        'extracted_text':TEXT if i==0 else 'Odůvodnění doprovodné přílohy: upřesnění návrhu.',
        'extraction_state':'read','input_version':'current','source_url':url}for i,url in enumerate(urls)]
    if problem=='missing_part':versions.pop()
    if problem=='conflicting_revision':versions.append({**versions[0],'id':'conflict','content_sha256':'f'*64})
    def read(q):
        if q.startswith('monitor_alerts'):return []
        if q.startswith('psp_amendments'):return [{'id':identity,'case_id':'psp:10:print:189','document_id':'d'}]
        if q.startswith('psp_cases'):return []
        if 'full_reference='in q:return []
        if q.startswith('psp_documents'):return [{'id':'d','metadata_hash':'current','required_parts':[{'url':u}for u in urls]}]
        if q.startswith('psp_document_versions'):return deepcopy(versions)
        if q.startswith('psp_source_links'):return [{'version_id':v['id']}for v in versions]
        raise AssertionError(q)
    rows=[];r=sync(read,rows.extend,[p],freshness=lambda _:True)
    assert r['pn_high']==(problem is None)
    assert r['pn_unverified']==(problem is not None)
    if problem is None:assert len(rows[0]['metadata']['pn_relevance']['source_versions'])==2


def test_shared_cache_never_trusts_a_corrupted_body(monkeypatch):
    body=b'Captured official fixture body';url='https://www.psp.cz/sqw/example'
    with runtime.cache_db()as db:
        db.execute('insert into sources values(?,?,?,?,?,?,?)',(url,b'corrupted','text/plain',None,None,runtime.time.time(),'0'*64))
    calls=[]
    def fetch(*_a,**_kw):
        calls.append(url);r=requests.Response();r.status_code=200;r._content=body;return r
    monkeypatch.setattr(runtime,'source_request',fetch)
    with runtime.regular_io():assert runtime.source_get(url).content==body
    assert calls==[url]


def test_attachment_network_outage_is_shared_but_not_html_or_other_host(monkeypatch):
    clock=[0.0];calls=[]
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    monkeypatch.setattr(runtime.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(runtime,'_last_source_request',0.0)
    def get(url,**_kwargs):
        calls.append(url)
        if len(calls)<=3:raise requests.ConnectTimeout('endpoint unavailable')
        return response({'official':'fixture'})
    # Each failed connection now closes its public session before bounded retry.
    monkeypatch.setattr(runtime,'_source_session',SimpleNamespace(get=get,close=lambda:None))
    monkeypatch.setattr(requests,'Session',lambda:SimpleNamespace(get=get,close=lambda:None))
    with runtime.regular_io():
        for i in range(3):
            with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/sqw/text/orig2.sqw?idd='+str(i))
        with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://www.psp.cz/sqw/text/orig2.sqw?idd=4')
        assert len(calls)==3
        assert runtime.source_request('https://www.psp.cz/sqw/ppn.sqw').status_code==200
        assert runtime.source_request('https://public.psp.cz/sqw/text/orig2.sqw?idd=4').status_code==200
        clock[0]+=31
        assert runtime.source_request('https://www.psp.cz/sqw/text/orig2.sqw?idd=4').status_code==200
        assert runtime.source_request('https://www.psp.cz/sqw/text/orig2.sqw?idd=5').status_code==200


def test_normal_workflow_never_resolves_or_renews_historical_activation():
    from pathlib import Path
    import yaml
    workflow=yaml.safe_load((Path(__file__).parents[1]/'.github/workflows/foundation.yml').read_text(encoding='utf-8'))
    job=workflow['jobs']['foundation'];steps=job['steps']
    resolve=next(s for s in steps if s.get('name')=='Resolve successfully activated historical policy')
    assert "inputs.history_operation != ''"in resolve['if']
    assert "inputs.daily_pn_ids == ''"in resolve['if']
    caches=[s for s in steps if str(s.get('uses','')).startswith('actions/cache/')]
    assert len(caches)==2 and all(s['with']['key'].startswith('parliament-sources-v2-')for s in caches)
    assert 'psp-foundation-sources-v1-'in caches[0]['with']['restore-keys']
    assert "vars.PSP_FOUNDATION_ENABLED == 'true'"in job['if']
    assert "vars.PSP_PROCESSING_ENABLED == 'true'"in job['if']


@pytest.mark.parametrize('batch_size',[1,18])
def test_overnight_official_inventory_to_content_and_thematic_alert(monkeypatch,batch_size):
    """Archived official inventory + synthetic source body, never live evidence."""
    from pathlib import Path
    from test_daily_scoped_pipeline import Queue
    from foundation_worker import Worker
    from test_pn_independent_relevance import TEXT
    from pn_relevance import sync
    from sync_thematic_relevance import canonical_inputs
    from processing_queue import make_job
    s=Queue();case_id='psp:10:print:145';now='2026-11-25T06:20:00Z'
    s.tables={'psp_cases':{case_id:dict(id=case_id,print_no='145',title='Archived fixture',period=10,psp_type='law',
        processing_scope='active',metadata_hash='evening-registry',source_metadata={
        'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=145'})},
        'psp_documents':{},'psp_document_versions':{},'psp_amendments':{},'psp_processing_jobs':{},
        'protected':{str(i):{'analysis':i}for i in range(500)},'receipts':{'existing':44},'complete':{'existing':246}}
    protected=deepcopy({k:s.tables[k]for k in ('protected','receipts','complete')})
    html=(Path(__file__).parent/'fixtures/foundation/pilot-history145.html').read_text(encoding='utf-8')
    b=BytesIO();doc=Document();doc.add_paragraph(TEXT);doc.save(b)
    calls=[]
    def fetch(url):
        calls.append(url)
        return SimpleNamespace(content=html.encode(),text=html)if 'historie.sqw' in url else SimpleNamespace(content=b.getvalue())
    w=Worker(s,fetch,now=lambda:now,max_jobs=100,follow_events=True)
    s.regular_input_priority=True
    root=make_job('psp:10:registry','case',case_id,'discover_case','evening-registry',now,{'origin':'regular_sync'})
    root.update(lease_owner='isolated',state='running');s.tables['psp_processing_jobs'][root['id']]=root
    w.discover_case(root)
    from interpretation_refresh import CONTENT_HOLD_PN
    selected=[a for a in s.tables['psp_amendments'].values()if a['id']not in CONTENT_HOLD_PN][:batch_size]
    assert len(selected)==batch_size
    docids={a['document_id']for a in selected}
    def live():
        jobs=[j for j in s.tables['psp_processing_jobs'].values() if j.get('document_id')in docids
              and j['state']in ('pending','retry') and (j['job_type']in ('discover_document','extract_document')
              or j.get('payload',{}).get('reason')=='content_analysis_refresh')]
        return [j['id']for j in jobs]
    def select(eligible=None):return live()if eligible is None else [j for j in eligible if j in live()]
    select.scope_ids=live
    result=w.run(selector=select,stop_on_technical=True)
    assert not result['technical_errors']
    versions=[v for v in s.tables['psp_document_versions'].values()if v['document_id']in docids]
    assert {v['document_id']for v in versions if v['metadata'].get('content_analysis')}==docids,(result,s.finishes)
    source_calls=len(calls)
    assert source_calls==len(docids)+1 and result['processed']==2*len(docids)
    assert w.run(selector=select)['processed']==0 and len(calls)==source_calls
    # Exercise the actual incremental relevance/alert engine with its canonical
    # version/link proofs. The API fixture projects stored immutable versions.
    def read(q):
        table=q.partition('?')[0];p=parse_qs(q.partition('?')[2]);rows=list(s.tables.get(table,{}).values())
        if 'full_reference' in p:return []
        for field in ('id','case_id','document_id','version_id'):
            if field in p:
                value=p[field][0];ids=[x.strip('"') for x in value[4:-1].split(',')]if value.startswith('in.')else[value[3:]]
                rows=[r for r in rows if str(r.get(field))in ids]
        out=[]
        for row in rows:
            item=deepcopy(row);meta=row.get('metadata')or{}
            for key in ('input_version','input_versions','source_url','source_urls','summary'):
                if key in meta:item[key]=meta[key]
            if 'required_parts' in row.get('source_metadata',{}):item['required_parts']=row['source_metadata']['required_parts']
            if table=='psp_cases':item['history_url']=row['source_metadata']['history_url']
            if 'extracted_text'not in p.get('select',['*'])[0]and p.get('select')!=['*']:item.pop('extracted_text',None)
            out.append(item)
        return out
    import sync_thematic_relevance as relevance
    monkeypatch.setattr(relevance,'get_all',lambda _a,_k,q:read(q))
    published=[]
    def write(_a,_k,table,rows,*_args):
        if table=='monitor_alerts':
            published.extend(rows);s.tables.setdefault(table,{}).update({r['id']:deepcopy(r)for r in rows})
        return len(rows)
    monkeypatch.setattr(relevance,'upsert_changed',write)
    assessment=relevance.publish_ready_content('unused','isolated',docids)
    assert assessment['pn_high']==min(len(docids),12)
    if len(docids)>12:
        assert relevance.publish_ready_content('unused','isolated',docids)['pn_high']==len(docids)-12
    assert any(r['alert_type']=='relevant_pn'and r['metadata']['pn_relevance']['source_versions']for r in published)
    assert relevance.publish_ready_content('unused','isolated',docids)['pn_assessed']==0
    assert {k:s.tables[k]for k in protected}==protected


@pytest.mark.parametrize('corrupt',[False,True])
def test_parent_context_is_loaded_by_exact_version_only_and_checks_hash(corrupt):
    from sync_thematic_relevance import materialize_context
    row={'id':'pn','institution':'PSP','period':10,'print_no':'90','raw_text':'',
         '_text_deferred':True,'_canonical_unverified':False,
         'metadata':{'source_versions':[{'id':'immutable','sha256':'a'*64,'url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'}]}}
    other={**row,'id':'other','print_no':'91','metadata':{'source_versions':[{'id':'unrelated','sha256':'b'*64}]}}
    calls=[]
    def read(q):
        calls.append(q)
        return [{'id':'immutable','content_sha256':'b'*64 if corrupt else 'a'*64,'extracted_text':'Full official context fixture'}]
    if corrupt:
        with pytest.raises(ValueError,match='version changed'):materialize_context(read,[row,other],{('PSP',10,'90')})
    else:
        result=materialize_context(read,[row,other],{('PSP',10,'90')})
        assert result[0]['raw_text']=='Full official context fixture' and result[1]==other
    assert len(calls)==1 and '&id=in.(immutable)'in calls[0]and 'unrelated'not in calls[0]


def test_new_pn_relevance_is_processed_before_large_parent_context(monkeypatch):
    import sync_thematic_relevance as module
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','isolated')
    monkeypatch.setattr(module,'get_all',lambda *_:[])
    order=[]
    monkeypatch.setattr(module,'sync_pn',lambda *_a,**_kw:(order.append('new_pn')or{'pn_assessed':1}))
    def context(*_):
        order.append('context');raise DailyStageDeferred('isolated oversized parent context')
    monkeypatch.setattr(module,'materialize_context',context)
    with pytest.raises(DailyStageDeferred):module.main(stage_status={},canonical_case_ids=[])
    assert order==['new_pn','context']


@pytest.mark.parametrize('configured,total',[(None,660),('660',660),('480',480)])
def test_normal_run_has_one_time_budget_without_changing_transfer_caps(monkeypatch,configured,total):
    import run_sync
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    if configured is None:monkeypatch.delenv('MAX_SYNC_SECONDS',raising=False)
    else:monkeypatch.setenv('MAX_SYNC_SECONDS',configured)
    captured=[]
    def run(arguments):
        b=runtime._daily_budget;captured.append(b.receipt()['limits'])
        assert b.started==runtime._started
        assert b.active_seconds==total-60 and b.reconcile_reports
        return 0
    monkeypatch.setattr(run_sync,'regular_main',run)
    assert run_sync.main(['--mode','normal','--apply'])==0
    assert captured==[{'db_bytes':{'active':32_000_000,'reconcile':4_000_000},
        'http_requests':160,'http_bytes':64_000_000,'seconds':total,'active_seconds':total-60}]


def test_workflow_and_runtime_share660_with_existing12minute_lease():
    import yaml
    from pathlib import Path
    from daily_budget import DEFAULT_SYNC_SECONDS,SYNC_CLEANUP_SECONDS
    workflow=yaml.safe_load((Path(__file__).parents[1]/'.github/workflows/sync.yml').read_text())
    job=workflow['jobs']['sync']
    assert int(job['env']['MAX_SYNC_SECONDS'])==DEFAULT_SYNC_SECONDS==660
    assert SYNC_CLEANUP_SECONDS==60 and job['timeout-minutes']==20
    assert job['env']['PN_HYDRATION_LIMIT']=='36'and job['env']['PRINT_CHECK_LIMIT']=='15'
    assert job['env']['COMMITTEE_CHECK_LIMIT']=='6'
    # Existing SQL definition, also read-only verified in the production audit.
    sql=(Path(__file__).parents[1]/'supabase/migrations/20260917210807_safe_incremental_sync.sql').read_text()
    assert "now()+interval '12 minutes'" in sql
    assert DEFAULT_SYNC_SECONDS < 12*60


def test_late_db_io_and_cleanup_finish_before_lease_without_another_writer(monkeypatch):
    from test_pn_recovery import Clock
    clock=Clock();lease={'owner':'daily','expires':clock.now+720};calls=[]
    budget=DailyBudget(clock=clock.monotonic,requests_limit=160,http_limit=64_000_000,
        active_limit=32_000_000,reconcile_limit=4_000_000,seconds=660,active_seconds=600,reconcile_reports=True)
    def send(session,request,**kw):
        assert clock.now<lease['expires']
        t=kw['timeout'];assert t.total==pytest.approx(1)
        assert t.connect_timeout==pytest.approx(.5)and t.read_timeout==pytest.approx(.5)
        calls.append(request.url);clock.advance(.8)
        if request.url.endswith('release_sync_lease'):lease['owner']=None
        r=requests.Response();r.status_code=200;r.raw=SimpleNamespace(read=lambda *a,**kw:b'');r.headers['Content-Length']='0'
        return r
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    with budget.transport('https://db.test'):
        clock.advance(599)
        requests.Session().send(requests.Request('GET','https://db.test/rest/v1/amendments').prepare(),timeout=60)
        clock.advance(.2)
        with pytest.raises(DailyBudgetStop):requests.Session().send(requests.Request('GET','https://db.test/rest/v1/amendments').prepare(),timeout=60)
        budget.phase='reconcile';clock.advance(59)
        requests.Session().send(requests.Request('POST','https://db.test/rest/v1/rpc/release_sync_lease',json={'p_owner':'daily'}).prepare(),timeout=30)
        assert lease['owner']is None and clock.now<lease['expires']
        clock.advance(.2)
        with pytest.raises(DailyBudgetStop):requests.Session().send(requests.Request('POST','https://db.test/rest/v1/rpc/release_sync_lease').prepare(),timeout=30)
    assert len(calls)==2 and clock.now<lease['expires']


def test_time_interrupted_mutation_keeps_uncertain_write_stop(monkeypatch):
    from test_pn_recovery import Clock
    clock=Clock();b=DailyBudget(clock=clock.monotonic,seconds=660,active_seconds=600,reconcile_reports=True)
    calls=[]
    def send(session,request,**kw):
        calls.append(request.url);clock.advance(2)
        raise requests.Timeout('response acknowledgement not received')
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    with b.transport('https://db.test'):
        # Admit the full existing 60s connect + 60s read window first. The
        # transport then loses acknowledgement; a later write must still stop.
        clock.advance(479)
        with pytest.raises(requests.Timeout)as err:requests.Session().send(requests.Request('POST','https://db.test/rest/v1/amendments').prepare(),timeout=60)
        assert err.value.uncertain_write and err.value.foundation_rpc_unconfirmed
        with pytest.raises(DailyBudgetStop):requests.Session().send(requests.Request('POST','https://db.test/rest/v1/amendments').prepare(),timeout=60)
    assert len(calls)==1


def test_existing_shorter_db_connect_read_timeouts_are_not_reduced(monkeypatch):
    from test_pn_recovery import Clock
    clock=Clock();b=DailyBudget(clock=clock.monotonic,seconds=660,active_seconds=600,reconcile_reports=True)
    def send(session,request,**kw):
        t=kw['timeout'];assert t.total==30 and t.connect_timeout==5 and t.read_timeout==15
        r=requests.Response();r.status_code=200;r.raw=SimpleNamespace(read=lambda *a,**kw:b'');return r
    monkeypatch.setattr(requests.sessions.Session,'send',send)
    with b.transport('https://db.test'):
        clock.advance(570)
        requests.Session().send(requests.Request('GET','https://db.test/rest/v1/amendments').prepare(),timeout=(5,15))



@pytest.mark.parametrize('document_outcome',['pending','budget','source_outage'])
def test_monitoring_and_feed_finish_before_document_backlog(monkeypatch,tmp_path,document_outcome):
    import run_sync,importlib
    trace=[]
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','isolated')
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','false')
    monkeypatch.setattr(run_sync,'rpc',lambda a,k,n,p:n!='sync_lease_owned')
    monkeypatch.setattr(run_sync,'previous_stage_reports',lambda *a:[{'stages':[
        {'stage':'sync_thematic_relevance','status':'skipped','reason':'time_reserve'}]}])
    monkeypatch.setattr(requests,'post',lambda *a,**k:response(None))
    monkeypatch.setattr(runtime,'prune_cache',lambda:None)
    def collect(name):
        def main(**kwargs):
            trace.append(name)
            if name=='legislative_enrich' and document_outcome=='source_outage':
                raise runtime.SourceUnavailable('official registry unavailable')
            if name=='sync_changes':
                runtime.stage_progress()['feed']={'status':'COMPLETE','changed_alerts':0}
            runtime.handoff() # Cannot enter a document worker from a collector.
            assert 'pn_documents' not in trace or name not in run_sync.MONITORING
            return {}
        return main
    modules={name:SimpleNamespace(main=collect(name))for name in run_sync.NORMAL}
    original=importlib.import_module
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda n:modules[
        n]
        if n in modules or n=='sync_thematic_relevance' else original(n))
    def documents(*_):
        assert set(run_sync.MONITORING)<=set(trace)
        trace.append('pn_documents')
        if document_outcome=='budget':
            from daily_budget import DailyStageDeferred
            raise DailyStageDeferred('document slice exhausted')
        return {'resume_pending':['pn_documents'],'foundation':{'pending_documents':['pending']}}
    monkeypatch.setattr(run_sync,'process_daily_documents',documents)
    assert run_sync.main(['--apply'])==1
    saved=json.loads((tmp_path/'last-run.json').read_text(encoding='utf8'))
    stages={x['stage']:x for x in saved['stats']['stages']}
    assert trace[:2]==['legislative_enrich','sync_changes']
    assert trace.index('pn_documents')==len(run_sync.MONITORING)
    assert stages['sync_changes']['status']=='success'
    assert stages['sync_changes']['feed']=={'status':'COMPLETE','changed_alerts':0}
    assert stages['pn_documents']['status']=='partial'
    assert stages['legislative_enrich']['status']==('failed' if document_outcome=='source_outage' else 'success')
    assert saved['operational_status']=='PARTIAL'
    assert len(stages)==len(run_sync.NORMAL)
    assert sum(x['database']['requests']for x in stages.values())==saved['stats']['database']['requests']
