from copy import deepcopy
from urllib.parse import parse_qs,urlsplit
import json

import pytest
import requests
import runtime
import run_sync
import legislative_enrich as enrich
import pn_inventory as inventory
from test_pn_recovery import clock,setup_discovery,response


@pytest.mark.parametrize('legacy',[False,True])
def test_latest_report_removes_confirmed_from_stale_pending(legacy):
    confirmed=[str(i)for i in range(1,25)]+['47','58','69']
    missing=['46','114','235'];old={n:{'reason':'host_circuit','first_deferred_at':123}
                                  for n in confirmed[:17]+confirmed[24:]+missing}
    stage={'stage':'legislative_enrich','pn_register_pending':old,
           'pn_register_failures':[{'print_no':n,'deferral':'source_error'}for n in missing]}
    if legacy:stage['pn_inventory']={'supplementary_sd':{'html_comparisons':{n:{}for n in confirmed}}}
    else:stage['confirmed_registers']=confirmed
    result=run_sync.prior_register_pending([{'started_at':'2026-11-22T00:00:00Z','stages':[stage]}])
    assert set(result)==set(missing) and all(v['first_deferred_at']==123 for v in result.values())
    assert len(old)==23 # Caller-owned old evidence is not modified.


@pytest.mark.parametrize('old_checkpoint_supplied',[False,True])
def test_run185_recovery_prefix_survives_partial_and_progress_reload(monkeypatch,clock,old_checkpoint_supplied):
    import psp_registry
    good=[str(i)for i in range(1,25)];recover=['47','58','69'];missing=['46','114','235']
    allprints=set(good+recover+missing);rows,writes=setup_discovery(monkeypatch,allprints)
    for no in allprints:rows['pn:'+no]={'id':'pn:'+no,'print_no':no,'metadata':{'outcomes':['retained']}}
    old={n:{'reason':'host_circuit','first_deferred_at':1}for n in good[:17]+recover+missing}
    monkeypatch.setattr(psp_registry,'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'publication_history_hints',lambda:{})
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    phase=['discovery'];calls=[]
    def parse(no,*args,**kw):
        assert kw.get('amendment_only');calls.append((phase[0],no))
        if no in missing or (phase[0]=='discovery'and no in recover):
            if phase[0]=='recovery'and no=='114':raise runtime.SourceStageDeferred('partial after recovered prefix')
            raise runtime.SourceUnavailable('offline')
        if phase[0]=='recovery':runtime.source_request('https://www.psp.cz/sqw/ppn.sqw?o=10&ct='+no)
        return None,[{**deepcopy(rows['pn:'+no]),'metadata':{'outcomes':['retained'],'source_verified':True}}]
    monkeypatch.setattr(enrich,'parse_print',parse)
    monkeypatch.setattr(requests.sessions.Session,'get',lambda *a,**kw:response())
    monkeypatch.setattr(enrich,'hydrate_pending',lambda *a:(_ for _ in ()).throw(runtime.SourceStageDeferred('hydration later')))
    with runtime.regular_io():
        runtime._active_stage='legislative_enrich';p=runtime.stage_progress()
        p.update(discovery_first=True,pn_previous_pending=old)
        enrich.main();assert len(p['confirmed_registers'])==24 and len(inventory.pending_registers())==6
        phase[0]='recovery'
        with pytest.raises(runtime.SourceStageDeferred):enrich.recover_registers(p,6)
        assert len(p['confirmed_registers'])==27 and p['pn_recovery']['attempts']==3
        assert set(p['pn_recovery']['checked'])==set(recover)
        p['history_ids']=[];p['continuation']=True
        restored=json.loads(json.dumps(run_sync.progress_fields(p)))
        # Lose disposable SQLite, retaining only the current JSON progress.
        with runtime.cache_db()as db:db.execute('delete from parsed where key=?',(inventory._key(10),))
        assert not inventory.pending_registers()
        restored.update(continuation=True,registry_process=p['registry_process'])
        # Also cover an old caller supplying the original checkpoint again.
        if old_checkpoint_supplied:restored['pn_previous_pending']=old
        runtime._stage_results['legislative_enrich']=restored;phase[0]='ordinary'
        before=len(writes)
        for _ in range(2):
            with pytest.raises(runtime.SourceStageDeferred):enrich.main()
            assert set(inventory.pending_registers())==set(missing)
            assert set(restored['pn_register_pending'])==set(missing)
            assert restored['pn_register_coverage']['checked']==27
            assert restored['pn_recovery']['attempts']==3
            assert restored['resume_pending']==['history','hydration']
        assert len(writes)==before and not any(p=='ordinary'for p,n in calls)
    assert len(rows)==30 and all(r['metadata']['outcomes']==['retained']for r in rows.values())


def test_history_success_failure_defer_survive_late_yield_and_reload(monkeypatch):
    import psp_registry
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setattr(psp_registry,'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    monkeypatch.setattr(inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:set())
    monkeypatch.setattr(enrich,'publication_history_hints',lambda:{})
    successful=['370','371','113','372','366','365','311'];failed=['10','100']
    deferred=['1','2','3','4','5','6'] # Synthetic remaining selection, not a production claim.
    known=[{'id':f'PSP:{n}','print_no':n,'title':'Print','metadata':{}}for n in successful+failed+deferred]
    monkeypatch.setattr(enrich,'get',lambda a,k,q:deepcopy(known)if q.startswith('legislative_prints?')else [])
    monkeypatch.setattr(enrich,'upsert',lambda *a:None)
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    mode=['mixed'];calls=[]
    def parse(no,*a,**kw):
        calls.append(no)
        if mode[0]=='mixed':
            if no in failed:raise runtime.SourceUnavailable('failed source')
            if no in deferred:raise runtime.SourceStageDeferred('not admitted')
        return {'id':'PSP:'+no,'print_no':no,'metadata':{}},[]
    monkeypatch.setattr(enrich,'parse_print',parse)
    def hydrate(*a):
        if mode[0]=='mixed':raise runtime.SourceStageDeferred('late hydration yield')
        return 0,0
    monkeypatch.setattr(enrich,'hydrate_pending',hydrate)
    with runtime.regular_io():
        runtime._active_stage='legislative_enrich'
        with pytest.raises(runtime.SourceStageDeferred):enrich.main()
        p=runtime.stage_progress()
        assert set(p['history_attempted'])==set(successful+failed)
        assert set(p['relevance_verified']['print'])=={f'PSP:{n}'for n in successful}
        assert p['resume_pending']==['history','hydration']
        reloaded=json.loads(json.dumps(run_sync.progress_fields(p)));runtime._stage_results['legislative_enrich']=reloaded
        mode[0]='ready';calls.clear();enrich.main()
        assert set(calls)==set(deferred) # No replay of seven confirmed writes or two failed attempts.
        assert reloaded['resume_pending']==['history'] # Failed10/100 are not called complete.
        calls.clear();runtime._stage_results['legislative_enrich']={};enrich.main()
        assert set(failed)<=set(calls) # New invocation still selects incomplete histories.


def test_run185_ready_document_precedes_history_and_retains_pending(monkeypatch,clock):
    import psp_registry
    row={'id':'pn:300:2350','print_no':'300','submitted_at':enrich.datetime.now(enrich.timezone.utc).isoformat(),'document_url':'https://www.psp.cz/official.docx','metadata':{'outcomes':['retained']}}
    known=[{'id':'PSP:300','print_no':'300','title':'Print','metadata':{}}]
    monkeypatch.setattr(psp_registry,'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    monkeypatch.setattr(inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:set())
    monkeypatch.setattr(enrich,'publication_history_hints',lambda:{})
    monkeypatch.setattr(enrich,'get',lambda a,k,q:deepcopy([row])if q.startswith('amendments?')else deepcopy(known)if q.startswith('legislative_prints?')else [])
    writes=[];order=[];preimages=[]
    def write(a,k,t,rr):
        writes.extend((t,deepcopy(r))for r in rr)
        if t=='amendments':
            for r in rr:row.update(deepcopy(r))
    monkeypatch.setattr(enrich,'upsert',write)
    def extract(url):
        order.append('hydration');clock.advance(1);return 'Official document text '*5
    monkeypatch.setattr(enrich,'extract_document_text',extract)
    monkeypatch.setattr(enrich,'document_info',lambda _: {'method':'docx'})
    def history(no,title,existing,budget,**kw):
        order.append('history')
        preimages.append(deepcopy(existing[row['id']]))
        assert existing[row['id']]['raw_text']=='Official document text '*5
        assert existing[row['id']]['metadata']['outcomes']==['retained']
        clock.advance(26.135) # #185 history left 13.865s, below existing20s admission.
        raise runtime.SourceStageDeferred('history needs remaining source capacity')
    monkeypatch.setattr(enrich,'parse_print',history)
    with runtime.regular_io():
        runtime._active_stage='legislative_enrich';runtime._stage_deadline=clock.now+41
        progress=runtime.stage_progress();progress.update(discovery_first=True,continuation=True)
        enrich.main()
        assert order==['hydration','history']
        assert progress['hydration_done']==[row['id']]
        assert progress['relevance_verified']['amendment']==[row['id']]
        assert progress['resume_pending']==['history']
        assert progress['history_attempted']==[] and progress['history_ids']==['300']
        # JSON reload retains history eligibility and does not repeat confirmed hydration.
        reloaded=json.loads(json.dumps(run_sync.progress_fields(progress)))
        runtime._stage_results['legislative_enrich']=reloaded
        before=len(writes);enrich.main()
        assert order==['hydration','history','history'] and len(writes)==before
        assert reloaded['resume_pending']==['history']
    assert len(preimages)==2 and all(p.get('raw_text')=='Official document text '*5 for p in preimages)
    assert len(writes)==1 and writes[0][0]=='amendments'
    assert writes[0][1]['metadata']['outcomes']==['retained']


def test_early_and_final_hydration_share_attempt_allowance_even_on_failure(monkeypatch,clock):
    rows=[{'id':'pn:'+str(i),'document_url':'https://www.psp.cz/'+str(i)+'.docx','metadata':{}}for i in range(2)]
    calls=[]
    def extract(url):
        calls.append(url);raise ValueError('incomplete official document')
    monkeypatch.setattr(enrich,'extract_document_text',extract)
    monkeypatch.setattr(enrich,'upsert',lambda *a:None)
    with runtime.regular_io():
        runtime._active_stage='legislative_enrich'
        assert enrich.hydrate_pending('offline','offline',rows,1)==(2,1)
        assert enrich.hydrate_pending('offline','offline',rows,1)==(1,0)
        assert len(calls)==1 and len(runtime.stage_progress()['hydration_done'])==1
        assert rows[0]['metadata']=={} # Generic hydration still leaves caller inputs untouched.


@pytest.mark.parametrize('interrupted',[False,True,'cooldown'])
def test_current_hydration_targeted_history_old_hydration_then_routine(monkeypatch,clock,interrupted):
    import psp_registry
    now=enrich.datetime.now(enrich.timezone.utc).isoformat()
    rows={name:{'id':name,'print_no':'300','submitted_at':now if name=='new'else'2020-01-01',
               'document_url':'https://www.psp.cz/'+name,'metadata':{}}
          for name in ['new','changed','old']}
    rows['changed']['metadata']['pending_document_url']='https://www.psp.cz/revised'
    known=[{'id':'PSP:'+n,'print_no':n,'metadata':{},'title':'Print'}for n in ['300','301']]
    monkeypatch.setattr(psp_registry,'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    monkeypatch.setattr(inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:set())
    monkeypatch.setattr(enrich,'publication_history_hints',lambda:{})
    monkeypatch.setattr(enrich,'get',lambda a,k,q:deepcopy(list(rows.values()))if q.startswith('amendments?')else deepcopy(known)if q.startswith('legislative_prints?')else [])
    monkeypatch.setattr(enrich,'history_inputs',lambda *a:({n:{'_history_priority':int(n=='301')}for n in ['300','301']},set()))
    order=[];writes=[];blocked=[interrupted]
    def save(a,k,t,rr):
        writes.extend((t,deepcopy(r))for r in rr)
        if t=='amendments':
            for row in rr:rows[row['id']]=deepcopy(row)
    monkeypatch.setattr(enrich,'upsert',save)
    def extract(url):
        name=url.rsplit('/',1)[-1];order.append(name)
        if name=='old'and blocked[0]is True:
            clock.advance(200);raise runtime.SourceStageDeferred('interrupted before old document acknowledgement')
        clock.advance(2);return 'Official '+name+' text '*30
    monkeypatch.setattr(enrich,'extract_document_text',extract)
    monkeypatch.setattr(enrich,'document_info',lambda _: {'method':'text'})
    monkeypatch.setattr(runtime,'source_retry_at',lambda url:(enrich.datetime.now(enrich.timezone.utc)+enrich.timedelta(days=1)).isoformat()if url.endswith('/old')and blocked[0]=='cooldown'else None)
    def history(no,*a,**kw):
        order.append('history:'+no);clock.advance(2)
        return {'id':'PSP:'+no,'print_no':no,'metadata':{}},[]
    monkeypatch.setattr(enrich,'parse_print',history)
    with runtime.regular_io():
        runtime._active_stage='legislative_enrich';runtime._stage_deadline=clock.now+180
        progress=runtime.stage_progress();progress.update(discovery_first=True,continuation=True)
        if interrupted is True:
            with pytest.raises(runtime.SourceStageDeferred):enrich.main()
            assert order==['new','revised','history:300','old']
            assert progress['resume_pending']==['history','hydration']
        else:
            enrich.main()
            assert order==(['new','revised','history:300','history:301']if interrupted=='cooldown'else['new','revised','history:300','old','history:301'])
            assert progress['resume_pending']==(['hydration']if interrupted=='cooldown'else[])
        reloaded=json.loads(json.dumps(run_sync.progress_fields(progress)))
        runtime._stage_results['legislative_enrich']=reloaded;blocked[0]=False;runtime._stage_deadline=clock.now+180
        enrich.main()
        assert reloaded['resume_pending']==[]
        assert order.count('new')==order.count('revised')==order.count('history:300')==order.count('history:301')==1
        assert len([r for t,r in writes if t=='amendments'])==3
        assert set(reloaded['hydration_done'])==set(rows)
        assert set(reloaded['relevance_verified']['print'])=={'PSP:300','PSP:301'}
    assert all(r['metadata']['document_status']=='read'for r in rows.values())



def test_cooperative_recovery_noop_then_cumulative_over_six_and_reload(monkeypatch,clock):
    from test_pn_recovery import html
    prints={'46','114','235',*map(str,range(1,11))}
    _,writes=setup_discovery(monkeypatch,prints)
    for no in prints:inventory.defer_register(no,'host_circuit')
    p={'pn_register_plan':sorted(prints,key=int),'resume_pending':['history','hydration'],
       'pn_register_coverage':{'expected':len(prints),'source_complete':True}}
    ready=[False];actual=runtime.source_ready
    monkeypatch.setattr(runtime,'source_ready',lambda u:ready[0]and actual(u))
    calls=[]
    def get(session,url,**kwargs):
        from urllib.parse import parse_qs,urlsplit
        no=parse_qs(urlsplit(url).query)['ct'][0];calls.append(no)
        return response(html(no).encode('utf-8'))
    monkeypatch.setattr(requests.sessions.Session,'get',get)
    with runtime.regular_io():
        enrich.recover_registers(p,6,cooperative=True)
        assert 'pn_recovery'not in p and not calls
        ready[0]=True
        for i in range(8):
            enrich.recover_registers(p,6,cooperative=True)
            assert p['pn_recovery']['attempts']==i+1
        assert len(p['confirmed_registers'])==8 and p['pn_recovery']['limit']is None
        restored=json.loads(json.dumps(run_sync.progress_fields(p)))
        with runtime.cache_db()as db:db.execute('delete from parsed where key=?',(inventory._key(10),))
        assert not inventory.pending_registers()
        enrich.recover_registers(restored,6)
        assert set(restored['confirmed_registers'])==prints and not inventory.pending_registers()
        before=list(calls);enrich.recover_registers(restored,6)
        assert calls==before
    assert len(calls)==len(set(calls))==len(writes)==len(prints)


def test_cooperative_content_alternates_document_and_targeted_history(monkeypatch,clock):
    import psp_registry
    rows={f'pn:{i}':{'id':f'pn:{i}','print_no':'373',
          'submitted_at':enrich.datetime.now(enrich.timezone.utc).isoformat(),
          'document_url':f'https://www.psp.cz/doc{i}.docx','metadata':{'outcomes':['keep']}}
          for i in range(3)}
    prints=[{'id':'PSP:373','print_no':'373','title':'New print','metadata':{}}]
    monkeypatch.setattr(psp_registry,'cached_process_snapshot',lambda **_: {'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'publication_history_hints',lambda:{})
    monkeypatch.setattr(enrich,'get',lambda a,k,q:deepcopy(list(rows.values()))if q.startswith('amendments?')else deepcopy(prints)if q.startswith('legislative_prints?')else[])
    order=[]
    def write(a,k,table,values):
        if table=='amendments':
            for row in values:rows[row['id']]=deepcopy(row);order.append('hydration')
        else:order.append('history')
    monkeypatch.setattr(enrich,'upsert',write)
    monkeypatch.setattr(enrich,'extract_document_text',lambda _: 'Official document text '*10)
    monkeypatch.setattr(enrich,'document_info',lambda _: {'method':'docx'})
    monkeypatch.setattr(enrich,'parse_print',lambda no,*a,**k:({'id':'PSP:'+no,'print_no':no,'metadata':{}},[]))
    with runtime.regular_io():
        runtime._active_stage='legislative_enrich';p=runtime.stage_progress()
        p.update(_item_continuation=True,continuation=True,pn_register_plan=[],
                 registry_process={'applied':True},resume_pending=['history','hydration'])
        enrich.main();assert order==['hydration']
        enrich.main();assert order==['hydration','history']
        enrich.main();assert order==['hydration','history','hydration']
        assert p['history_attempted']==['373'] and len(p['hydration_done'])==2
        assert p['resume_pending']==['history','hydration']
        assert all(row['metadata']['outcomes']==['keep']for row in rows.values())
        assert sum(row['metadata'].get('document_status')=='read'for row in rows.values())==2



def test_uncertain_handoff_write_keeps_confirmed_prefix_and_releases_lease(monkeypatch,clock,tmp_path):
    from types import SimpleNamespace
    from test_pn_recovery import html
    from test_regular_resilience import sync_stages
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true');monkeypatch.setenv('PN_REGISTER_RECOVERY_ATTEMPTS','6')
    rows,writes=setup_discovery(monkeypatch,{'46','114'})
    successful=enrich.upsert;rpc_calls=[]
    def upsert(*args):
        if writes:
            exc=runtime.DatabaseUnavailable('unknown acknowledgement');exc.uncertain_write=True;raise exc
        successful(*args)
    monkeypatch.setattr(enrich,'upsert',upsert)
    monkeypatch.setattr(requests.sessions.Session,'get',lambda session,url,**kw:
        response(html(parse_qs(urlsplit(url).query)['ct'][0]).encode('utf-8')))
    def initial():
        p=runtime.stage_progress()
        if 'pn_register_plan'not in p:
            p.update(native_pn_handoff=True,pn_register_plan=['46','114'],confirmed_registers=[],resume_pending=['history'],
                pn_register_coverage={'expected':2,'source_complete':True,'complete':False})
            for n in ('46','114'):inventory.defer_register(n,'host_circuit')
        return p
    def committee():clock.advance(1);runtime.handoff()
    stages={'legislative_enrich':initial,'sync_committee_originals':committee,'pn_documents':lambda:None,
            'sync_thematic_relevance':lambda **kw:{},'sync_changes':lambda:None}
    sync_stages(monkeypatch,stages)
    monkeypatch.setattr(run_sync.importlib,'import_module',lambda name:
        SimpleNamespace(main=initial,recover_registers=enrich.recover_registers)if name=='legislative_enrich'
        else SimpleNamespace(main=stages[name]))
    def rpc(a,k,name,payload):rpc_calls.append(name);return name!='sync_lease_owned'
    monkeypatch.setattr(run_sync,'rpc',rpc);monkeypatch.setattr(runtime,'prune_cache',lambda:None)
    assert run_sync.main(['--apply'])==1
    record=json.loads((tmp_path/'last-run.json').read_text(encoding='utf-8'))
    assert record['operational_status']=='BLOCKED'and record['uncertain_write']
    stage=next(s for s in record['stats']['stages']if s['stage']=='pn_documents')
    assert stage['confirmed_registers']==['46']
    assert set(stage['pn_register_pending'])=={'114'}
    assert len(writes)==1 and rpc_calls.count('acquire_sync_lease')==rpc_calls.count('release_sync_lease')==1



def test_single_scoped_relevance_write_stops_without_losing_verified_inputs(monkeypatch,clock,tmp_path):
    from test_regular_resilience import sync_stages
    monkeypatch.setenv('PSP_REGULAR_RESILIENCE','true');monkeypatch.setenv('PN_REGISTER_RECOVERY_ATTEMPTS','0')
    def ingestion():
        p=runtime.stage_progress()
        p.update(resume_pending=[],relevance_verified={'print':['first','second']})
        return p
    calls=[]
    def relevance(**kw):
        calls.append(kw)
        exc=runtime.DatabaseUnavailable('unknown full pass acknowledgement');exc.uncertain_write=True;raise exc
    sync_stages(monkeypatch,{'legislative_enrich':ingestion,'sync_thematic_relevance':relevance,'sync_changes':lambda:None})
    monkeypatch.setattr(runtime,'prune_cache',lambda:None)
    assert run_sync.main(['--apply'])==1
    record=json.loads((tmp_path/'last-run.json').read_text(encoding='utf-8'))
    rel=[s for s in record['stats']['stages']if s['stage']=='sync_thematic_relevance']
    assert record['operational_status']=='BLOCKED'and len(rel)==1
    assert len(calls)==1 and calls[0]['only_entities']=={('print','first'),('print','second')}
    assert rel[0]['status']=='failed'
    assert record['stats']['stages'][0]['relevance_verified']['print']==['first','second']
def test_confirmed_registry_is_reopened_only_for_owed_canonical_admission():
    import run_sync
    registry={'stage':'legislative_enrich','pn_register_pending':{},'confirmed_registers':['173','300']}
    report={'started_at':'2026-12-05T06:15:00Z','message':'collect','stages':[registry]}
    deferred={'stage':'pn_admission','status':'partial','foundation':{'source_pending':['psp:10:print:173']}}
    assert set(run_sync.prior_register_pending([report]))=={'173','300'}
    assert set(run_sync.prior_register_pending([{**report,'stages':[registry,deferred]}]))=={'173'}
    done={**deferred,'status':'success','foundation':{'source_pending':[]}}
    assert run_sync.prior_register_pending([{**report,'stages':[registry,done]},report])=={}
