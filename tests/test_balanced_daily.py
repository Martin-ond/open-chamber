"""Offline balanced variant regressions. No live PSP or database operations."""
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs
from unittest.mock import Mock
import pytest
import requests
from docx import Document
import runtime


def test_confirmed_proofs_are_merged_not_overwritten():
    from run_sync import verified_inputs
    assert verified_inputs([{'relevance_verified':{'print':['one']}},
                            {'relevance_verified':{'print':['two','one']}}])=={'print':['one','two']}


@pytest.mark.parametrize('unavailable',[False,True])
def test_actual_senate_collect_separates_coverage_and_success(monkeypatch,unavailable):
    import senate_sync as s
    from datetime import date
    monkeypatch.setattr(s,'rss',lambda _:[])
    row={'id':'senat:event:123','institution':'Senate','event_date':'2026-11-21',
         'event_type':'seminar','status':'active','title':'Offline event','raw':{'availability':'verified'}}
    monkeypatch.setattr(s,'parse_week',lambda *_:[deepcopy(row)])
    monkeypatch.setattr(s,'parse_unassigned',lambda _:{'ordinary':[],'eu':[],'rows':0})
    monkeypatch.setattr(s,'parse_index',lambda _:[])
    monkeypatch.setattr(s,'index_coverage',lambda _:{'complete':True})
    def fetch(url):
        if unavailable and url==s.EVENTS_RSS:raise requests.ConnectTimeout('offline')
        return 'offline fixture'
    report=s.collect(fetch,[],[],date(2026,11,21),'now',lookback=0,lookahead=0)['report']
    assert report['status']==('PARTIAL'if unavailable else'SUCCESS')
    assert report['coverage']['status']=='PARTIAL'
    assert report['relevance_verified']['event']==['senat:event:123']


def test_partial_senate_proof_does_not_bypass_linked_print_dependency():
    from sync_thematic_relevance import verified_for_relevance as allowed
    event={'id':'senat:event:1','institution':'Senate','period':15}
    row={'id':'agenda','print_no':'300'}
    partial={'sync_senate':'partial','legislative_enrich':'success'}
    proof={'agenda_item':['agenda']}
    assert not allowed('agenda_item',row,event,partial,proof)
    proof['print']=['senat:15:print:300']
    assert allowed('agenda_item',row,event,partial,proof)
    proof['print']=['senat:14:print:300']
    assert not allowed('agenda_item',row,event,partial,proof)


@pytest.mark.parametrize('partial',[False,True])
def test_senate_operational_success_is_not_inventory_completeness(monkeypatch,partial):
    import senate_sync
    from datetime import date
    monkeypatch.setattr(runtime,'get_all',lambda *_:[])
    confirmed=[]
    monkeypatch.setattr(runtime,'upsert_changed',lambda _a,_k,t,rows:confirmed.append(t))
    failure=Mock();monkeypatch.setattr(runtime,'record_failure',failure)
    report={'calendar':{},'legislation':{},'errors':[{'error':'offline source'}]if partial else [],
            'status':'PARTIAL'if partial else'SUCCESS','operational_status':'PARTIAL'if partial else'SUCCESS',
            'coverage':{'status':'PARTIAL'},'relevance_verified':{'event':['verified']}}
    monkeypatch.setattr(senate_sync,'collect',lambda *_a,**_k:{'events':[],'agenda_items':[],
        'legislative_prints':[],'report':deepcopy(report)})
    monkeypatch.setattr(runtime,'_regular_active',True)
    monkeypatch.setattr(runtime,'_stage_results',{})
    monkeypatch.setattr(runtime,'_active_stage','sync_senate')
    result=senate_sync.run('api','key',lambda _:'fixture','now',date(2026,11,21),None)
    assert result['status']==report['status'] and result['coverage']['status']=='PARTIAL'
    assert failure.call_count==int(partial) and confirmed==['events','agenda_items','legislative_prints']
    assert runtime.stage_progress()['relevance_verified']['event']==['verified']


def test_enrichment_late_yield_retains_only_confirmed_prefix(monkeypatch):
    import legislative_enrich as enrich
    monkeypatch.setattr(runtime,'_regular_active',True)
    monkeypatch.setattr(runtime,'_stage_results',{})
    monkeypatch.setattr(runtime,'_active_stage','legislative_enrich')
    committed=[]
    def work(progress):
        for identity in ['one','two']:
            if identity in progress.setdefault('confirmed_registers',[]):continue
            if identity=='two' and len(committed)==1:raise runtime.SourceStageDeferred('yield')
            committed.append(identity)
            progress['confirmed_registers'].append(identity)
            progress.setdefault('relevance_verified',{}).setdefault('amendment',[]).append(identity)
        progress['resume_pending']=[]
        return progress
    monkeypatch.setattr(enrich,'_enrich_main',work)
    with pytest.raises(runtime.SourceStageDeferred):enrich.main()
    assert runtime.stage_progress()['relevance_verified']=={'amendment':['one']}
    assert runtime.stage_progress()['resume_pending']
    # Existing CAS/idempotent writer is exercised separately; this tests transfer
    # of confirmed progress even when the stage has no normal return value.
    committed.append('external-condition-resolved')
    assert enrich.main()['resume_pending']==[]
    assert committed.count('one')==committed.count('two')==1


def test_uncertain_write_is_not_converted_to_local_yield(monkeypatch):
    import legislative_enrich as enrich
    failure=runtime.DatabaseUnavailable('uncertain commit');failure.uncertain_write=True
    monkeypatch.setattr(enrich,'_enrich_main',Mock(side_effect=failure))
    with pytest.raises(runtime.DatabaseUnavailable)as caught:enrich.main()
    assert caught.value is failure


def test_actual_hydration_yield_preserves_confirmed_text_without_duplicate(monkeypatch):
    import legislative_enrich as enrich
    monkeypatch.setattr(runtime,'_regular_active',True)
    monkeypatch.setattr(runtime,'_active_stage','legislative_enrich')
    monkeypatch.setattr(runtime,'_stage_results',{})
    monkeypatch.setattr(runtime,'check_stage_source',lambda *_:None)
    monkeypatch.setattr(runtime,'source_retry_at',lambda _:None)
    raw='Official offline source fixture. '*20
    extract=Mock(side_effect=[raw,runtime.SourceStageDeferred('local reserve'),raw])
    monkeypatch.setattr(enrich,'extract_document_text',extract)
    monkeypatch.setattr(enrich,'document_info',lambda _:{'method':'text'})
    writes=[];monkeypatch.setattr(enrich,'upsert',lambda _a,_k,_t,rows:writes.extend(deepcopy(rows)))
    rows=[{'id':identity,'document_url':'https://www.psp.cz/'+identity,'metadata':{}}for identity in ('first','second')]
    with pytest.raises(runtime.SourceStageDeferred):enrich.hydrate_pending('api','key',rows,12)
    assert [r['id']for r in writes]==['first']
    assert runtime.stage_progress()['relevance_verified']['amendment']==['first']
    enrich.hydrate_pending('api','key',rows,12)
    assert [r['id']for r in writes]==['first','second']
    assert extract.call_count==3
    assert all(r['raw_text']==raw and r['metadata']['document_status']=='read'for r in writes)


def test_regular_source_diagnostics_do_not_invent_dns_tcp_tls(monkeypatch):
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SOURCE_TRANSPORT','requests')
    monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    monkeypatch.setattr(runtime.time,'sleep',lambda _:None)
    response=requests.Response();response.status_code=200;response._content=b'offline'
    source=Mock(side_effect=[requests.ConnectTimeout('SECRET DOCUMENT'),response])
    monkeypatch.setattr(requests.sessions.Session,'get',source)
    with runtime.regular_io():
        with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/fixture?secret=hidden')
        runtime.source_request('https://www.psp.cz/fixture?secret=hidden')
        diagnostic=runtime.source_diagnostics()
    assert diagnostic['transport_invocations']==2
    first,second=diagnostic['events']
    assert first['error_type']=='ConnectTimeout' and first['session_reset']
    assert first['phase']=='connection_establishment' and second['session_created']
    assert all(e['dns_seconds']is None and e['tcp_seconds']is None and e['tls_seconds']is None for e in diagnostic['events'])
    assert 'SECRET'not in str(diagnostic) and 'hidden'not in str(diagnostic)


def test_borrowed_capacity_preserves_later_phase_minima():
    from daily_budget import DailyBudget,DailyStageDeferred
    budget=DailyBudget(requests_limit=160,active_limit=32_000_000,reconcile_limit=4_000_000,seconds=480,active_seconds=420)
    budget.begin_stage('legislative_enrich',['legislative_enrich','sync_thematic_relevance','sync_changes'])
    assert budget.stage_db_end==25_000_000
    budget.consume(24_000_000,True)
    budget.end_stage()
    budget.begin_stage('sync_thematic_relevance',['sync_thematic_relevance','sync_changes'])
    assert budget.stage_db_end==29_000_000
    budget.consume(4_000_000,True)
    budget.end_stage();budget.begin_stage('sync_changes',['sync_changes'])
    assert budget.read_remaining(True)==4_000_000
    assert budget.limits=={'active':32_000_000,'reconcile':4_000_000}


def test_actual_enrichment_resumes_registry_without_replaying_confirmed_write(monkeypatch):
    monkeypatch.setattr(__import__('psp_registry'),'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    import legislative_enrich as enrich
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.setattr(enrich,'get',lambda *_:[])
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{'1','2'})
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    monkeypatch.setattr(enrich,'print_priority',lambda no,_:int(no))
    monkeypatch.setattr(enrich,'hydrate_pending',lambda *_a,**_k:(0,0))
    writes=[];reads=[];late=[True]
    def parse(no,*_a,**kw):
        reads.append((no,bool(kw.get('amendment_only'))))
        if no=='2'and kw.get('amendment_only')and late[0]:raise runtime.SourceStageDeferred('late yield')
        if kw.get('amendment_only'):return None,[{'id':'pn:'+no,'metadata':{}}]
        return {'id':'print:'+no,'metadata':{}},[]
    monkeypatch.setattr(enrich,'parse_print',parse)
    monkeypatch.setattr(enrich,'upsert',lambda _a,_k,table,rows:writes.extend((table,r['id'])for r in rows))
    monkeypatch.setattr(runtime,'_regular_active',True)
    monkeypatch.setattr(runtime,'_stage_results',{})
    monkeypatch.setattr(runtime,'_active_stage','legislative_enrich')
    with pytest.raises(runtime.SourceStageDeferred):enrich.main()
    assert runtime.stage_progress()['pn_register_coverage']['checked']==1
    late[0]=False
    result=enrich.main()
    assert result['pn_register_coverage']['complete']
    assert writes.count(('amendments','pn:1'))==1
    assert reads.count(('1',True))==1 and reads.count(('2',True))==2


@pytest.mark.parametrize('relevance_yield',[False,True])
def test_metadata_yield_keeps_confirmed_prefix_without_nested_reentry(monkeypatch,relevance_yield):
    import json,os
    from pathlib import Path
    import run_sync
    from test_regular_resilience import sync_stages,response
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.delenv('PSP_HISTORICAL_COMPLETION_POLICY',raising=False)
    seen=[];passes=[]
    def enrich():
        p=runtime.stage_progress()
        if not p.get('continuation'):
            p.update(relevance_verified={'print':['first']},resume_pending=['history'],
                     pn_register_coverage={'complete':True})
            passes.append('confirmed-first')
            raise runtime.SourceStageDeferred('bounded first pass')
        p['relevance_verified']['print'].append('second');p['resume_pending']=[]
        passes.append('confirmed-second')
        return p
    def relevance(**kw):
        seen.append(deepcopy(kw))
        if relevance_yield and kw.get('only_entities'):raise runtime.SourceStageDeferred('bounded relevance')
        return {}
    sync_stages(monkeypatch,{'legislative_enrich':enrich,'sync_thematic_relevance':relevance})
    assert run_sync.main(['--apply'])==1
    assert passes==['confirmed-first'] # No recursive metadata/document work.
    assert len(seen)==1 and seen[0]['verified_entities']['print']==['first']
    assert seen[0]['only_entities']=={('print','first')}
    data=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    assert data['status']=='partial'
    assert data['stats']['stages'][0]['status']=='partial'
    assert data['stats']['stages'][1]['status']==('partial'if relevance_yield else'success')


@pytest.mark.parametrize('total,elapsed,continued',[(480,300,True),(480,400,False),
    (660,480,True),(660,580,False)])
def test_document_turn_uses_remaining_capacity_after_feed(monkeypatch,total,elapsed,continued):
    import json,os,run_sync,sync_foundation
    from pathlib import Path
    from test_pn_recovery import Clock
    from test_regular_resilience import sync_stages
    clock=Clock();monkeypatch.setattr(runtime.time,'monotonic',clock.monotonic)
    monkeypatch.setattr(runtime,'_started',clock.now)
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setenv('PN_REGISTER_RECOVERY_ATTEMPTS','0')
    monkeypatch.setenv('MAX_SYNC_SECONDS',str(total))
    passes=[]
    def enrich():
        p=runtime.stage_progress()
        p.update(native_pn_handoff=True,resume_pending=[],pn_register_coverage={'complete':True,'checked':40,'expected':40})
        return p
    def feed():
        clock.advance(elapsed)
        runtime.stage_progress()['feed']={'status':'COMPLETE','changed_alerts':0}
    def documents(a,k,p,deadline,**kw):
        assert runtime._active_stage=='pn_documents'
        runtime.check_stage_source(20) # Existing source admission envelope.
        passes.append('documents');clock.advance(3)
        return p.setdefault('foundation',{'ready_documents':[]})
    monkeypatch.setattr(sync_foundation,'continue_pn',documents)
    sync_stages(monkeypatch,{'legislative_enrich':enrich,'sync_changes':feed,
                            'pn_documents':lambda:None,'sync_thematic_relevance':lambda **_:None})
    assert run_sync.main(['--apply'])==int(not continued)
    assert passes==(['documents']if continued else[])
    report=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    stages={r['stage']:r for r in report['stats']['stages']}
    assert stages['legislative_enrich']['pn_register_coverage']['checked']==40
    assert stages['legislative_enrich']['status']=='success'
    assert stages['sync_changes']['feed']['status']=='COMPLETE'
    assert stages['pn_documents']['status']==('success'if continued else'partial')
    assert report['stats']['budget']['limits']['seconds']==total


def test_all_eleven_st300_tasks_have_priority_without_starving_history():
    from foundation_watchdog import prioritize_current
    rows=[dict(id='history',document_id='historical',job_type='extract_document')]
    rows.extend(dict(id=str(pn),document_id='psp:10:sd:'+str(pn)+':document',job_type='extract_document')for pn in range(2350,2361))
    def read(q):
        if q.startswith('psp_amendments'):
            return [dict(document_id=r['document_id'],submitted_at='2026-11-20T18:00:00Z')for r in rows[1:]]
        return []
    store=SimpleNamespace(read=read,current_priority_turn=0)
    result=prioritize_current(store,rows,[r['id']for r in rows],'2026-11-21T06:00:00Z',set())
    assert set(result)=={r['id']for r in rows}
    assert 'history'not in result[:3] and result[3]=='history'


@pytest.mark.parametrize('appended',[False,True])
def test_collect_and_content_emit_confirmed_receipts_and_release_lease(monkeypatch,appended):
    import json
    import os
    from pathlib import Path
    import run_sync
    import short_collect
    import sync_foundation
    import sync_thematic_relevance
    from test_regular_resilience import sync_stages

    calls=[]
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.delenv('GITHUB_ACTIONS',raising=False)
    monkeypatch.delenv('PSP_SYNC_RESUME_AFTER',raising=False)

    def enrich():
        calls.append('collect')
        progress=runtime.stage_progress()
        assert progress['monitoring_only']
        progress.update(native_pn_handoff=True,confirmed_registers=['300'])
        return progress

    def feed():
        calls.append('feed')
        runtime.stage_progress()['feed']={'status':'COMPLETE','changed_alerts':1}

    def foundation(_api,_key,progress,_deadline,*,admission_only=False,on_ready=None):
        if admission_only:
            assert progress['confirmed_registers']==['300'] and on_ready is None
            calls.append('admit')
        else:
            assert not progress.get('confirmed_registers') and callable(on_ready)
            calls.append('consume')
            on_ready('psp:10:sd:300:document')
        progress['foundation']={'source_pending':[],'ready_documents':[]}
        return progress['foundation']

    def publish(_api,_key,ids):
        assert ids==['psp:10:sd:300:document']
        calls.append('themes')
        return {'pn_assessed':1,'ready_entities':[('amendment','psp:10:sd:300')]}

    monkeypatch.setattr(run_sync,'MONITORING',['legislative_enrich','sync_changes'])
    monkeypatch.setattr(run_sync,'COLLECTION',['legislative_enrich','sync_changes','pn_admission'])
    monkeypatch.setattr(run_sync,'previous_stage_reports',lambda *_:[])
    monkeypatch.setattr(short_collect,'previous_checkpoint',lambda *_:{})
    monkeypatch.setattr(sync_foundation,'continue_pn',foundation)
    monkeypatch.setattr(sync_thematic_relevance,'publish_ready_content',publish)
    sync_stages(monkeypatch,{'legislative_enrich':enrich,'sync_changes':feed})
    leases=[]

    def rpc(_api,_key,name,payload):
        if name in ('acquire_sync_lease','release_sync_lease'):
            leases.append((name,payload['p_owner']))
        return name!='sync_lease_owned'

    monkeypatch.setattr(run_sync,'rpc',rpc)
    path=Path(os.environ['SYNC_STATE_DIR'])/'last-run.json'
    if appended:
        monkeypatch.setenv('GITHUB_EVENT_NAME','workflow_dispatch')
        monkeypatch.setenv('PN_RECOVERY_INPUTS','{"mode":"collect","with_pn_content":true}')
    assert run_sync.main(['--mode','collect','--apply'])==0
    collection=json.loads(path.read_text(encoding='utf8'))
    assert collection['message']=='collect'
    assert [s['stage'] for s in collection['stats']['stages']]==[
        'legislative_enrich','sync_changes','pn_admission']+(['pn_documents'] if appended else [])
    if appended:
        content=collection
        assert [name for name,_ in leases]==['acquire_sync_lease','release_sync_lease']
    else:
        assert run_sync.main(['--mode','pn-content','--apply'])==0
        content=json.loads(path.read_text(encoding='utf8'))
        assert content['message']=='pn-content'
        assert [s['stage'] for s in content['stats']['stages']]==['pn_documents']
        assert [name for name,_ in leases]==['acquire_sync_lease','release_sync_lease']*2
        assert leases[2][1]==leases[3][1] and leases[0][1]!=leases[2][1]
    assert calls==['collect','feed','admit','consume','themes']
    assert leases[0][1]==leases[1][1]
    assert content['stats']['stages'][-1]['foundation']['thematic']['pn_assessed']==1

    monkeypatch.setattr(run_sync,'rpc',lambda api,key,name,payload:
                        None if name=='sync_lease_owned' else rpc(api,key,name,payload))
    assert run_sync.main(['--mode','pn-content','--apply'])==1
    assert json.loads(path.read_text(encoding='utf8'))['cleanup_errors'][0]['operation']=='verify_sync_lease_release'
    assert run_sync.main(['--safety-verdict'])==1


@pytest.mark.parametrize('recovery_deferred',[False,True,'uncertain'])
def test_metadata_history_and_feed_precede_recovery_and_document_turn(monkeypatch,recovery_deferred):
    import json,os,run_sync,sync_foundation,legislative_enrich
    from pathlib import Path
    from test_pn_recovery import Clock
    from test_regular_resilience import sync_stages
    clock=Clock();monkeypatch.setattr(runtime.time,'monotonic',clock.monotonic)
    monkeypatch.setattr(runtime,'_started',clock.now)
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setenv('PN_REGISTER_RECOVERY_ATTEMPTS','6')
    calls=[];relevance=[]
    def enrich():
        calls.append('metadata/history')
        p=runtime.stage_progress()
        p.update(native_pn_handoff=True,pn_register_plan=['300','48'],confirmed_registers=['300'],
                 resume_pending=[],history_attempted=['300'],relevance_verified={'print':['PSP:300']},
                 pn_register_coverage={'complete':False})
        return p
    def feed():calls.append('feed');clock.advance(300)
    def recover(progress,limit):
        calls.append('recovery');clock.advance(3)
        assert limit==6
        progress['pn_recovery']={'attempts':0 if recovery_deferred else 1}
        if recovery_deferred=='uncertain':
            error=runtime.DatabaseUnavailable('uncertain COMMIT');error.uncertain_write=True
            raise error
        if recovery_deferred:raise runtime.SourceStageDeferred('cooldown/stage')
        return progress
    def documents(a,k,p,deadline,**kw):
        calls.append('documents')
        return p.setdefault('foundation',{'ready_documents':[],'pending_documents':['pending']})
    monkeypatch.setattr(legislative_enrich,'recover_registers',recover)
    monkeypatch.setattr(sync_foundation,'continue_pn',documents)
    sync_stages(monkeypatch,{'legislative_enrich':enrich,'sync_changes':feed,
        'pn_documents':lambda:None,'sync_thematic_relevance':lambda **kw:relevance.append(kw)})
    assert run_sync.main(['--apply'])==1
    report=json.loads((Path(os.environ['SYNC_STATE_DIR'])/'last-run.json').read_text())
    if recovery_deferred=='uncertain':
        assert calls==['metadata/history','feed','recovery'] and not relevance
        assert report['operational_status']=='BLOCKED' and report['uncertain_write']
    else:
        assert calls==['metadata/history','feed','recovery','documents']
        assert len(relevance)==1 and relevance[0]['only_entities']=={('print','PSP:300')}
        assert report['operational_status']=='PARTIAL'
    assert report['stats']['stages'][0]['history_attempted']==['300']
    assert report['stats']['budget']['limits']['seconds']==660


@pytest.mark.parametrize('failures',[1,2,3])
def test_diagnostic_counters_do_not_change_circuit_or_probe(monkeypatch,failures):
    monkeypatch.setenv('SOURCE_TRANSPORT','requests');monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    clock=[0.];monkeypatch.setattr(runtime.time,'monotonic',lambda:clock[0])
    ok=requests.Response();ok.status_code=200;ok._content=b'offline'
    get=Mock(side_effect=[requests.ConnectTimeout('offline')for _ in range(failures)]+[ok])
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    with runtime.regular_io():
        for _ in range(failures):
            with pytest.raises(requests.ConnectTimeout):runtime.source_request('https://www.psp.cz/fixture')
        if failures==3:
            with pytest.raises(runtime.SourceUnavailable):runtime.source_request('https://www.psp.cz/deferred')
            assert get.call_count==3
            assert runtime.source_diagnostics()['counts']['circuit_deferred']==1
            clock[0]=31
        runtime.source_request('https://www.psp.cz/fixture')
        diagnostic=runtime.source_diagnostics()
    assert get.call_count==failures+1
    assert diagnostic['counts']['network_error']==failures
    assert diagnostic['events'][-1]['half_open_probe']==(failures==3)

def test_all_st300_new_pn_to_content_and_relevance(monkeypatch):
    """Accepted identities with synthetic registry/body, never live content evidence."""
    from pathlib import Path
    from test_daily_scoped_pipeline import Queue
    from foundation_worker import Worker
    from test_pn_independent_relevance import TEXT
    from pn_relevance import sync
    from sync_thematic_relevance import canonical_inputs
    from processing_queue import make_job
    s=Queue();case_id='psp:10:print:300';now='2026-11-25T06:20:00Z'
    s.tables={'psp_cases':{case_id:dict(id=case_id,print_no='300',title='Archived fixture',period=10,psp_type='law',
        processing_scope='active',metadata_hash='evening-registry',source_metadata={
        'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=300'})},
        'psp_documents':{},'psp_document_versions':{},'psp_amendments':{},'psp_processing_jobs':{},
        'protected':{str(i):{'analysis':i}for i in range(500)},'receipts':{'existing':44},'complete':{'existing':246}}
    protected=deepcopy({k:s.tables[k]for k in ('protected','receipts','complete')})
    # Accepted identity/URL mapping; synthetic registry/body, NOT official content proof.
    from bs4 import BeautifulSoup
    soup=BeautifulSoup('<main><table><tr><th>\u010d\u00edslo</th><th>p\u0159edkladatel</th><th>dokument</th><th>popis</th><th>datum</th></tr></table></main>','html.parser')
    table=soup.table
    for pn in range(2350,2361):
        url='https://www.psp.cz/sqw/text/orig2.sqw?idd='+str(282791+2*(pn-2350))
        row=BeautifulSoup(f'<tr><td>{pn}</td><td>Offline proposer</td><td><a href="{url}">Official identity</a></td><td>Offline content fixture</td><td>20. 11. 2026</td></tr>','html.parser').tr
        table.append(row)
    html=str(soup);batch_size=11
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
    assert {a['id']for a in selected}=={'psp:10:sd:'+str(i)for i in range(2350,2361)}
    assert {a['case_id']for a in selected}=={case_id}
    assert {a['source_metadata']['source_url']for a in selected}=={'https://www.psp.cz/sqw/text/orig2.sqw?idd='+str(282791+2*i)for i in range(11)}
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
    assert assessment['pn_high']==len(docids)
    assert any(r['alert_type']=='relevant_pn'and r['metadata']['pn_relevance']['source_versions']for r in published)
    assert relevance.publish_ready_content('unused','isolated',docids)['pn_assessed']==0
    assert {k:s.tables[k]for k in protected}==protected




@pytest.mark.parametrize('feed_state',['COMPLETE','PARTIAL'])
def test_collect_recovers_after_complete_feed_before_canonical_admission(monkeypatch,feed_state):
    from datetime import date
    import legislative_enrich as enrich
    import run_sync
    import sync_calendar as calendar
    from test_regular_resilience import sync_stages

    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true')
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.delenv('GITHUB_ACTIONS',raising=False)
    monkeypatch.delenv('PSP_SYNC_RESUME_AFTER',raising=False)
    day=date(2026,12,8)
    calls=[]

    def discover():
        calls.append('registers')
        runtime.stage_progress()['native_pn_handoff']=True

    def feed():
        calls.append('feed')
        runtime.stage_progress()['feed']={'status':feed_state}

    def collect_calendar():
        calls.append('calendar')
        runtime.stage_progress()['_calendar_deferred']=[day]

    def reserve(source,identity,url):
        calls.append('reserve '+source)
        return identity,url

    def replay(candidates,results):
        calls.append('replay')
        assert list(candidates)==['legislative_enrich','sync_calendar']
        assert any(row.get('feed',{}).get('status')=='COMPLETE' for row in results)
        return {'sync_calendar':{'status':'verified','requests':1}}

    def admit(*,admission_only=False):
        assert admission_only
        calls.append('admit')
        return {}

    base=['legislative_enrich','sync_changes','sync_calendar']
    monkeypatch.setattr(run_sync,'MONITORING',base)
    monkeypatch.setattr(run_sync,'COLLECTION',[*base,'pn_admission'])
    monkeypatch.setattr(run_sync,'previous_stage_reports',lambda *_:[])
    monkeypatch.setattr(run_sync,'rpc',lambda _api,_key,name,_payload:name!='sync_lease_owned')
    monkeypatch.setattr(run_sync,'recover_collect_sources',replay)
    monkeypatch.setattr(run_sync,'process_daily_documents',admit)
    monkeypatch.setattr(enrich,'priority_deferred_register',
                        lambda _:reserve('PN','300','https://www.psp.cz/sqw/ppn.sqw?o=10&ct=300'))
    monkeypatch.setattr(calendar,'priority_deferred_day',lambda _:reserve('calendar',day,calendar.day_url(day)))
    sync_stages(monkeypatch,{'legislative_enrich':discover,'sync_changes':feed,'sync_calendar':collect_calendar})
    run_sync.main(['--mode','collect','--apply'])
    expected=(['registers','feed','reserve PN','calendar','reserve calendar','replay','admit']
              if feed_state=='COMPLETE' else ['registers','feed','calendar','admit'])
    assert calls==expected
