"""Public PoC bytes, offline transport, isolated SQLite and fake DB boundaries."""
from copy import deepcopy
from datetime import datetime,timezone,timedelta
from email.utils import format_datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile
import hashlib,json,time
import pytest,requests
import runtime,psp_registry as registry

FIX=json.loads((Path(__file__).parent/'fixtures/registry-process-three.json').read_text(encoding='utf8'))


def packed(files=None):
    stream=BytesIO()
    with ZipFile(stream,'w')as z:
        for name,text in (files or FIX['files']).items():z.writestr(name,text.encode('cp1250'))
    return stream.getvalue()


def cache(body=None,age=3600,checked_age=0,modified=True):
    body=packed()if body is None else body
    stamp=format_datetime(datetime.now(timezone.utc)-timedelta(seconds=age),usegmt=True)if modified else None
    with runtime.cache_db()as db,db:
        db.execute('insert or replace into sources values (?,?,?,?,?,?,?)',
            (registry.REGISTRY_URL,body,'application/zip','"snapshot"',stamp,time.time()-checked_age,hashlib.sha256(body).hexdigest()))
    return body


def snapshot():
    cache();return registry.cached_process_snapshot()


@pytest.mark.parametrize('no,count,history,person',[('300',2,5,'6463'),('48',7,17,'6513'),('324',4,3,None)])
def test_real_poc_identity_history_committee_documents(no,count,history,person):
    parsed=registry.shared_registry(packed());facts=parsed['process_metadata'][no]
    assert len(facts['history'])==history and len(facts['committee_assignments'])==2
    assert not facts['issues']and not facts['current_state_verified']and not facts['complete']
    assert facts['period']==10 and facts['print_no']==no
    assert len([d for d in parsed['documents']if d['case_id']=='psp:10:print:'+no])==count
    refs=facts['proposer_references']
    assert ([r['person_id']for r in refs]if person else refs)==([person]if person else[])
    assert all(not r['organ_name_verified']for r in facts['committee_assignments'])
    assert all(not r['person_name_verified']for r in refs)
    if no=='48':assert any(h['vote_id']=='87504'for h in facts['history'])


def test_foundation_cases_and_documents_unchanged_and_cache_isolation(monkeypatch):
    body=packed();original=registry.parse_registry(registry.registry_files(body))
    first=registry.discover_registry(lambda url:SimpleNamespace(content=body))
    assert {k:first[k]for k in original}==original
    first['cases'][0]['title']='consumer mutation'
    parse=Mock(side_effect=AssertionError('same snapshot must not be reparsed'))
    monkeypatch.setattr(registry,'parse_registry',parse)
    second=registry.discover_registry(lambda url:SimpleNamespace(content=body))
    assert second['cases']==original['cases'];parse.assert_not_called()


def test_cached_only_no_fetch_and_unchanged_checked_time(monkeypatch):
    body=cache();wire=Mock(side_effect=AssertionError('no new ZIP request'))
    monkeypatch.setattr(runtime,'source_get',wire)
    with runtime.cache_db()as db:before=db.execute('select checked from sources').fetchone()[0]
    result=registry.cached_process_snapshot()
    assert result['snapshot_hash']==hashlib.sha256(body).hexdigest()
    assert result['state']=='CACHED_SNAPSHOT_ONLY'
    with runtime.cache_db()as db:assert db.execute('select checked from sources').fetchone()[0]==before
    wire.assert_not_called()


@pytest.mark.parametrize('kind',['missing','old_checked','old_modified','unknown_age','corrupt_hash','not_zip'])
def test_unavailable_cache_never_fetches_or_confirms(kind,monkeypatch):
    if kind!='missing':cache(age=8*86400 if kind=='old_modified'else 3600,
                            checked_age=8*86400 if kind=='old_checked'else 0,
                            modified=kind!='unknown_age',body=b'not zip'if kind=='not_zip'else None)
    if kind=='corrupt_hash':
        with runtime.cache_db()as db,db:db.execute("update sources set hash='invalid'")
    wire=Mock(side_effect=AssertionError('no fallback download'));monkeypatch.setattr(runtime,'source_get',wire)
    assert registry.cached_process_snapshot()['state']=='UNAVAILABLE';wire.assert_not_called()


def test_304_retains_real_bytes_and_modified_not_live_coverage(monkeypatch):
    body=cache(checked_age=60);response=requests.Response();response.status_code=304;response._content=b''
    wire=Mock(return_value=response);monkeypatch.setattr(runtime,'source_request',wire);monkeypatch.setenv('SOURCE_CACHE_SECONDS','0')
    fresh=runtime.source_get(registry.REGISTRY_URL)
    assert fresh.content==body and wire.call_args.kwargs['headers']['If-None-Match']=='"snapshot"'
    facts=registry.cached_process_snapshot();assert facts['snapshot_hash']==hashlib.sha256(body).hexdigest()
    assert facts['state']=='CACHED_SNAPSHOT_ONLY'


def test_unchanged_no_metadata_write_and_html_fields_preserved():
    snap=snapshot();meta={'outcomes':['protected'],'content_analysis':{'hash':'protected'},'page_text_excerpt':'new HTML','status':'current'}
    first=registry.merge_process_metadata(meta,snap,'48')
    assert all(first[k]==v for k,v in meta.items()) and 'registry_process'not in meta
    next_snap=deepcopy(snap);next_snap['snapshot_hash']='another archive with same print facts'
    assert registry.merge_process_metadata(first,next_snap,'48') is first
    assert first['registry_process']['snapshot_hash']==snap['snapshot_hash']
    assert first['registry_process']['facts']['complete']is False


@pytest.mark.parametrize('when',['2020-01-01T00:00:00+00:00','2100-01-01T00:00:00+00:00'])
def test_older_or_newer_process_revision_only_affects_own_key(when):
    snap=snapshot();meta=registry.merge_process_metadata({'html_status':'newest'},snap,'300')
    candidate=deepcopy(snap);candidate['snapshot_modified']=when
    candidate['process_metadata']['300']['row_hash']='changed';candidate['process_metadata']['300']['state_id']='other'
    merged=registry.merge_process_metadata(meta,candidate,'300')
    if when.startswith('2020'):assert merged is meta
    else:assert merged['registry_process']['facts']['state_id']=='other'
    assert merged['html_status']=='newest'


@pytest.mark.parametrize('kind',['wrong_history','duplicate_conflict','missing_optional','malformed_optional'])
def test_ambiguous_or_missing_optional_facts_do_not_change_foundation(kind):
    files=deepcopy(FIX['files'])
    if kind=='wrong_history':files['hist_vybory.unl']=files['hist_vybory.unl'].replace('212261','999999')
    if kind=='duplicate_conflict':
        row=next(r for r in files['hist_vybory.unl'].splitlines()if r.startswith('43422|')).split('|')
        row[5]='2';files['hist_vybory.unl']+='|'.join(row)+'\n'
    if kind=='missing_optional':files.pop('hist_vybory.unl');files.pop('predkladatel.unl')
    if kind=='malformed_optional':files['hist_vybory.unl']='broken|\n'
    value=registry.shared_registry(packed(files));facts=value['process_metadata']['300']
    assert len(value['cases'])==3
    if kind=='missing_optional':assert facts['committee_assignments']is None
    else:assert facts['issues']


def test_interrupted_parse_does_not_publish_checkpoint_and_resume(monkeypatch):
    body=cache();real=registry.process_projection
    monkeypatch.setattr(registry,'process_projection',Mock(side_effect=ValueError('interrupted')))
    assert registry.cached_process_snapshot()['state']=='UNAVAILABLE'
    with runtime.cache_db()as db:assert db.execute('select count(*) from parsed').fetchone()[0]==0
    monkeypatch.setattr(registry,'process_projection',real)
    assert registry.cached_process_snapshot()['state']=='CACHED_SNAPSHOT_ONLY'


def test_cache_payload_corruption_reparsed_from_validated_source():
    snap=snapshot()
    with runtime.cache_db()as db,db:db.execute("update parsed set value='{}'")
    assert registry.cached_process_snapshot()['process_metadata']==snap['process_metadata']


def test_cached_source_stage_budget_defers_optional_work_without_fetch(monkeypatch):
    cache();monkeypatch.setattr(runtime,'check_stage_source',Mock(side_effect=runtime.SourceStageDeferred('reserve')))
    assert registry.cached_process_snapshot()['state']=='UNAVAILABLE'


def test_unknown_or_conflicting_print_never_attaches():
    snap=snapshot();assert registry.merge_process_metadata({},snap,'999999')=={}
    meta=registry.merge_process_metadata({},snap,'48');meta['registry_process']['facts']['official_print_id']='other'
    assert registry.merge_process_metadata(meta,snap,'48')is meta


@pytest.mark.parametrize('cached',[True,False])
def test_daily_html_path_remains_independent_and_does_not_repeat_confirmed(monkeypatch,cached):
    import legislative_enrich as enrich,pn_inventory
    monkeypatch.setattr(runtime,'source_get',Mock(side_effect=runtime.SourceUnavailable('offline ZIP')))
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    old={'keep':'historical','content_analysis':{'protected':True}}
    def read(api,key,path):
        if path.startswith('psp_cases?'):return registry.shared_registry(packed())['cases']
        if path.startswith('psp_documents?'):return registry.shared_registry(packed())['documents']
        if path.startswith('legislative_prints?select=id,institution'):return [{'id':'psp:print:300','print_no':'300','title':'known','status':'HTML','metadata':deepcopy(old)}]
        if path.startswith('legislative_prints?select=id,metadata'):return [{'id':'psp:print:300','metadata':deepcopy(old)}]
        return []
    monkeypatch.setattr(enrich,'get',read);monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{'300'})
    monkeypatch.setattr(pn_inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'source_checked',lambda url:0);monkeypatch.setattr(enrich,'hydrate_pending',lambda *a:(0,0))
    calls=[];writes=[]
    def parse(no,*args,**kw):
        calls.append((no,kw.get('amendment_only',False)))
        return {'id':'psp:print:300','print_no':'300','status':'new HTML','metadata':{'html':'keep'}},[]
    monkeypatch.setattr(enrich,'parse_print',parse)
    monkeypatch.setattr(enrich,'upsert',lambda a,k,t,rows:writes.extend(deepcopy(rows)))
    if cached:cache()
    progress={};enrich._enrich_main(progress)
    assert calls==[('300',True),('300',False)]
    assert writes[-1]['status']=='new HTML'and writes[-1]['metadata']['keep']=='historical'
    assert writes[-1]['metadata']['content_analysis']=={'protected':True}
    if cached:assert writes[-1]['metadata']['registry_process']['facts']['official_print_id']=='43422'
    else:assert 'registry_process'not in writes[-1]['metadata']
    assert 'registry_process_snapshot'not in progress
    enrich._enrich_main(progress);assert len(writes)==(2 if cached else 1)


@pytest.mark.parametrize('cache_state',['valid','missing','old'])
def test_discovery_continuation_uses_cache_and_keeps_unfinished_hydration(monkeypatch,cache_state):
    import legislative_enrich as enrich,pn_inventory
    monkeypatch.setattr(runtime,'source_get',Mock(side_effect=runtime.SourceUnavailable('offline ZIP')))
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    if cache_state=='valid':cache()
    if cache_state=='old':cache(age=8*86400)
    old={'keep':'provenance','content_analysis':{'protected':True}}
    def read(_a,_k,path):
        if path.startswith('psp_cases?'):return registry.shared_registry(packed())['cases']
        if path.startswith('psp_documents?'):return registry.shared_registry(packed())['documents']
        if path.startswith('legislative_prints?select=id,institution'):
            return [{'id':'psp:print:300','print_no':'300','title':'known','status':'HTML','metadata':deepcopy(old)}]
        if path.startswith('legislative_prints?select=id,metadata'):
            return [{'id':'psp:print:300','metadata':deepcopy(old)}]
        return []
    monkeypatch.setattr(enrich,'get',read);monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{'300'})
    monkeypatch.setattr(pn_inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    calls=[];writes=[];pending=[True]
    def parse(no,*args,**kw):
        calls.append(bool(kw.get('amendment_only')))
        return {'id':'psp:print:300','print_no':'300','status':'HTML','metadata':{}},[]
    def hydrate(*args):
        # A cooldown/unattempted document is still pending, not complete.
        if pending[0]:return 1,0
        return 0,0
    monkeypatch.setattr(enrich,'parse_print',parse);monkeypatch.setattr(enrich,'hydrate_pending',hydrate)
    monkeypatch.setattr(enrich,'upsert',lambda _a,_k,_t,rows:writes.extend(deepcopy(rows)))
    progress={'discovery_first':True};enrich._enrich_main(progress)
    assert calls==[True]and len(writes)==int(cache_state=='valid') and progress['resume_pending']==['history','hydration']
    progress['continuation']=True;enrich._enrich_main(progress)
    assert calls==[True,False]and len(writes)==(2 if cache_state=='valid'else 1)
    assert progress['history_attempted']==['300']and progress['resume_pending']==['hydration']
    assert ('registry_process'in writes[0]['metadata'])==(cache_state=='valid')
    assert writes[0]['metadata']['keep']=='provenance'and writes[0]['metadata']['content_analysis']=={'protected':True}
    pending[0]=False;enrich._enrich_main(progress)
    assert calls==[True,False]and len(writes)==(2 if cache_state=='valid'else 1) and progress['resume_pending']==[]


@pytest.mark.parametrize('field',['committee_assignments','proposer_references'])
def test_invalid_link_never_published(field):
    snap=snapshot();snap['process_metadata']['300']['issues']=['ambiguous_'+field]
    metadata={'protected':'keep'}
    assert registry.merge_process_metadata(metadata,snap,'300')is metadata


def test_process_merge_preserves_unrelated_later_change_and_unknown_revision():
    snap=snapshot();first=registry.merge_process_metadata({'html':'current'},snap,'300')
    first['registry_process']['snapshot_modified']='unknown'
    newer=deepcopy(snap);newer['process_metadata']['300']['row_hash']='different'
    assert registry.merge_process_metadata(first,newer,'300')is first
    assert first['html']=='current'


def test_same_metadata_does_not_generate_second_database_write(monkeypatch):
    from urllib.parse import parse_qs
    snap=snapshot();stored={'id':'print300','metadata':{'keep':'value'}};writes=[]
    def read(api,key,path):
        cols=parse_qs(path.partition('?')[2])['select'][0].split(',')
        return [{k:deepcopy(stored.get(k))for k in cols}]
    def post(url,**kw):
        writes.append(deepcopy(kw['json']));stored.update(deepcopy(kw['json'][0]))
        r=requests.Response();r.status_code=200;r._content=b'null';return r
    monkeypatch.setattr(runtime,'get_all',read);monkeypatch.setattr(requests,'post',post)
    update={'id':stored['id'],'metadata':registry.merge_process_metadata(stored['metadata'],snap,'300')}
    with runtime.regular_io():
        runtime.upsert_changed('https://db.invalid','fake','legislative_prints',[deepcopy(update)])
        runtime.upsert_changed('https://db.invalid','fake','legislative_prints',[deepcopy(update)])
    assert len(writes)==1 and stored['metadata']['keep']=='value'


def test_previous_source_failure_cache_is_only_advisory(monkeypatch):
    cache();monkeypatch.setattr(runtime,'source_get',Mock(side_effect=requests.ConnectTimeout()))
    # The daily path never attempts the failed fetch and never promotes cache
    # to verified current status; independent HTML still owns discovery.
    value=registry.cached_process_snapshot()
    assert value['state']=='CACHED_SNAPSHOT_ONLY'
    assert all(not f['current_state_verified']and not f['complete']for f in value['process_metadata'].values())


@pytest.mark.parametrize('change',['missing','changed'])
def test_newer_file_timestamp_cannot_replace_confirmed_history_with_regression(change):
    snap=snapshot();first=registry.merge_process_metadata({'html_status':'newer verified HTML'},snap,'48')
    candidate=deepcopy(snap);candidate['snapshot_modified']='2100-01-01T00:00:00+00:00'
    facts=candidate['process_metadata']['48'];facts['row_hash']='different'
    if change=='missing':facts['history'].pop()
    else:facts['history'][0]['date']='2000-01-01 00:00'
    assert registry.merge_process_metadata(first,candidate,'48')is first


def test_daily_refresh_uses_existing_cache_without_foundation(monkeypatch):
    monkeypatch.setenv('PSP_FOUNDATION_ENABLED','false')
    body=packed();response=requests.Response();response.status_code=200;response._content=body
    response.headers['Last-Modified']=format_datetime(datetime.now(timezone.utc),usegmt=True)
    wire=Mock(return_value=response);monkeypatch.setattr(runtime,'source_request',wire)
    first=registry.cached_process_snapshot(refresh=True)
    second=registry.cached_process_snapshot(refresh=True)
    assert first['snapshot_hash']==second['snapshot_hash']==hashlib.sha256(body).hexdigest()
    assert first['process_metadata']['300']['history'] and wire.call_count==1


@pytest.mark.parametrize('zip_available',[True,False])
def test_process_projection_does_not_wait_for_history_and_reaches_monitoring(monkeypatch,zip_available):
    import legislative_enrich as enrich,pn_inventory,sync_changes
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    if zip_available:cache()
    monkeypatch.setattr(runtime,'source_get',Mock(side_effect=requests.ConnectTimeout('offline ZIP')))
    protected={'content_analysis':{'preserve':True},'outcomes':['unchanged'],'page_text_excerpt':'newer HTML'}
    stored={'id':'PSP:300','institution':'PSP','period':10,'print_no':'300',
            'title':'known print','status':'newer confirmed HTML','source_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=300',
            'metadata':deepcopy(protected)}
    writes=[];calls=[]
    def read(_a,_k,path):
        if path.startswith('psp_cases?'):return registry.shared_registry(packed())['cases']
        if path.startswith('psp_documents?'):return registry.shared_registry(packed())['documents']
        if path.startswith('legislative_prints'):return [deepcopy(stored)]
        return []
    def write(_a,_k,table,rows):
        assert table=='legislative_prints'
        writes.extend(deepcopy(rows));stored.update(deepcopy(rows[0]))
    def parse(no,*args,**kw):
        calls.append(bool(kw.get('amendment_only')))
        if kw.get('amendment_only'):return None,[]
        raise requests.ConnectTimeout('offline history')
    monkeypatch.setattr(enrich,'get',read);monkeypatch.setattr(enrich,'upsert',write)
    monkeypatch.setattr(enrich,'parse_print',parse);monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{'300'})
    monkeypatch.setattr(pn_inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'hydrate_pending',lambda *args:(2,0))
    progress={'discovery_first':True}
    with runtime.regular_io():enrich._enrich_main(progress)
    assert calls==[True] and len(writes)==int(zip_available)
    assert stored['status']=='newer confirmed HTML'
    assert all(stored['metadata'][k]==v for k,v in protected.items())
    alerts=sync_changes.events_from_text(stored,8,'high')
    assert len(alerts)==int(zip_available)
    if alerts:
        alert=alerts[0]
        assert alert['entity_id']==stored['id'] and alert['metadata']['source_complete']is False
        assert alert['metadata']['snapshot_hash']==progress['registry_process']['snapshot_hash']
        assert '5' in alert['summary'] and '2' in alert['summary']
        later=deepcopy(stored);later['metadata']['registry_process']['facts']['row_hash']='new revision'
        assert sync_changes.events_from_text(later,8,'high')[0]['id']==alert['id']
    progress['continuation']=True;enrich._enrich_main(progress)
    assert calls==[True,False] and len(writes)==int(zip_available)
    assert progress['resume_pending']==['history','hydration'] # Failed HTML is not completed history.


def test_uncertain_process_write_aborts_before_html_and_never_marks_applied(monkeypatch):
    import legislative_enrich as enrich
    snap=snapshot();monkeypatch.setattr(registry,'cached_process_snapshot',lambda **_:snap)
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setattr(enrich,'get',lambda _a,_k,q:[{'id':'PSP:300','print_no':'300','metadata':{}}]if q.startswith('legislative_prints')else[])
    error=runtime.DatabaseUnavailable('uncertain write');error.uncertain_write=True
    monkeypatch.setattr(enrich,'upsert',Mock(side_effect=error));html=Mock();monkeypatch.setattr(enrich,'discover_central_amendment_prints',html)
    progress={}
    with pytest.raises(runtime.DatabaseUnavailable):enrich._enrich_main(progress)
    assert not progress['registry_process'].get('applied') and progress['registry_process']['updated_prints']==[]
    html.assert_not_called()


def test_process_output_uses_existing_change_writer_idempotently(monkeypatch):
    import sync_changes
    from urllib.parse import parse_qs
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    print_row={'id':'PSP:300','print_no':'300','source_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=300',
               'metadata':registry.merge_process_metadata({},snapshot(),'300')}
    alerts={};writes=[]
    def read(_a,_k,path):
        table=path.partition('?')[0]
        rows=[print_row]if table=='legislative_prints'else list(alerts.values())if table=='monitor_alerts'else[]
        cols=parse_qs(path.partition('?')[2]).get('select',['*'])[0].split(',')
        if table=='legislative_prints':
            return [{**print_row,**{k:deepcopy(print_row['metadata'].get(k))for k in ('page_text_excerpt','committee_positions','plenary_votes','registry_process')}}]
        return deepcopy(rows)if cols==['*']else[{k:deepcopy(r.get(k))for k in cols}for r in rows]
    def post(url,**kw):
        assert url.endswith('/monitor_alerts')
        writes.extend(deepcopy(kw['json']))
        for row in kw['json']:alerts[row['id']]={**alerts.get(row['id'],{}),**deepcopy(row)}
        r=requests.Response();r.status_code=201;r._content=b'null';return r
    monkeypatch.setattr(sync_changes,'get',read);monkeypatch.setattr(runtime,'get_all',read)
    monkeypatch.setattr(requests,'post',post)
    with runtime.regular_io():
        sync_changes.main();first=deepcopy(next(iter(alerts.values())))
        sync_changes.main();assert len(writes)==1
        print_row['metadata']['registry_process']['facts']['row_hash']='newer facts'
        sync_changes.main();assert len(writes)==2 and len(alerts)==1
    after=next(iter(alerts.values()))
    assert after['id']==first['id']and after['first_detected_at']==first['first_detected_at']
    assert after['metadata']['row_hash']=='newer facts'and not after['metadata']['source_complete']


@pytest.mark.parametrize('zip_failure',['http500','invalid_zip','connect_timeout'])
def test_zip_failure_does_not_suppress_real_html_parser(monkeypatch,zip_failure):
    import legislative_enrich as enrich,pn_inventory
    from test_pn_recovery import html,response
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    monkeypatch.setenv('SOURCE_TRANSPORT','requests');monkeypatch.setenv('SOURCE_REQUEST_INTERVAL','0')
    monkeypatch.setattr(runtime.time,'sleep',lambda _:None)
    calls=[];writes=[];errors=[]
    monkeypatch.setattr(enrich,'record_failure',lambda exc:errors.append(str(exc)))
    def transport(_session,url,**kw):
        calls.append(url)
        if url==registry.REGISTRY_URL:
            if zip_failure=='connect_timeout':raise requests.ConnectTimeout('offline ZIP')
            return response(b'invalid ZIP',500 if zip_failure=='http500'else 200)
        assert url=='https://www.psp.cz/sqw/ppn.sqw?o=10&ct=300'
        r=response(html('300').encode('utf8'));r.headers['Content-Type']='text/html; charset=utf-8';return r
    monkeypatch.setattr(requests.sessions.Session,'get',transport)
    monkeypatch.setattr(enrich,'get',lambda *_:[])
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{'300'})
    monkeypatch.setattr(pn_inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'upsert',lambda _a,_k,_t,rows:writes.extend(deepcopy(rows)))
    with runtime.regular_io():result=enrich._enrich_main({'discovery_first':True})
    assert result['registry_process']['state']=='UNAVAILABLE'
    assert result['pn_register_coverage']['complete'] and len(writes)==1,(calls,errors)
    assert writes[0]['print_no']=='300' and writes[0]['document_url']
    assert calls[-1].endswith('ct=300')


def closed_history_baseline():
    """ST67 regression: published 215/2026, not merely signed by President."""
    text='Sněmovní tisk 67. Zákon byl vyhlášen 18. 11. 2026 jako 215/2026 Sb.'
    case={'id':'psp:10:print:67','print_no':'67','lifecycle':'closed','period':10,
          'source_metadata':{'registry_row':['43174','1','62','67'],
              'latest_history_row':['212387','43174','2026-10-19 00:00','','151','','','','','','','18.11.2026','215','215',''],
              'registry_history':[{'id':'212387','date':'2026-10-19 00:00','action':'odeslán','to_state':'KONEC'}]}}
    case['metadata_hash']=registry.metadata_hash(case)
    document={'id':'psp:10:print:67:0','case_id':case['id'],'metadata_hash':'full-document-hash'}
    snap={'state':'CACHED_SNAPSHOT_ONLY','refresh_error':None,'process_metadata':{'67':{'issues':[]}},
          'registry':{'cases':[case],'documents':[document]}}
    row={'id':'PSP:67','print_no':'67','title':'Existing print','status':'Sbírka zákonů',
         'metadata':{'page_text_excerpt':text,'content_hash':hashlib.sha256(text.encode()).hexdigest()}}
    return row,snap,[deepcopy(case)],[deepcopy(document)]


def test_closed_aligned_history_skipped_but_st373_and_pending_document_survive(monkeypatch):
    import legislative_enrich as enrich
    row,snap,cases,docs=closed_history_baseline()
    known,skip=enrich.history_inputs([row,{'print_no':'373','title':'New HTML print'}],snap,cases,docs)
    assert skip=={'67'} and '373' in known
    # History selection does not remove amendments or their independent hydration.
    pending={'id':'pn:67','print_no':'67','document_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','metadata':{}}
    monkeypatch.setattr(enrich,'extract_document_text',lambda _: 'Official pending amendment text long enough for extraction.')
    monkeypatch.setattr(enrich,'document_info',lambda _: {})
    write=Mock();monkeypatch.setattr(enrich,'upsert',write)
    assert enrich.hydrate_pending('https://db.invalid','offline',[pending],1)==(1,1)
    assert write.call_args.args[3][0]['metadata']['document_status']=='read'


@pytest.mark.parametrize('reason',['stale_html','new_case_revision','new_document_revision','missing_document',
                                  'newer_saved_document','zip_unavailable','refresh_failed','current_agenda'])
def test_closed_st67_is_not_skipped_when_evidence_is_not_reconciled(reason):
    import legislative_enrich as enrich
    row,snap,cases,docs=closed_history_baseline();current=[]
    if reason=='stale_html':row['status']='Podepsán prezidentem'
    if reason=='new_case_revision':snap['registry']['cases'][0]['metadata_hash']='changed-full-case-hash'
    if reason=='new_document_revision':snap['registry']['documents'][0]['metadata_hash']='changed-full-document-hash'
    if reason=='missing_document':docs=[]
    if reason=='newer_saved_document':docs.append({'id':'new','case_id':cases[0]['id'],'metadata_hash':'newer'})
    if reason=='zip_unavailable':snap['state']='UNAVAILABLE'
    if reason=='refresh_failed':snap['refresh_error']='ConnectTimeout'
    if reason=='current_agenda':current=['67']
    _,skip=enrich.history_inputs([row],snap,cases,docs,current)
    assert '67'not in skip


def test_history_priority_puts_changed_before_older_active_title_repair(monkeypatch):
    import legislative_enrich as enrich
    monkeypatch.setattr(enrich,'source_checked',lambda url:100 if 't=373'in url else 0)
    known={'373':{'title':'New changed print','_history_priority':0},
           '300':{'title':'Stav projednávání','_history_priority':1}}
    assert enrich.print_priority('373',known)<enrich.print_priority('300',known)


def test_existing_publication_parser_keeps_html_only_new_print(monkeypatch):
    import legislative_enrich as enrich
    page=(Path(__file__).parent/'fixtures/foundation/publications-current-20261101.html').read_text(encoding='utf8')
    page=page.replace('355','373')
    monkeypatch.setattr(enrich,'source_get',lambda _:SimpleNamespace(text=page))
    hints=enrich.publication_history_hints()
    assert hints['373']['history_url']=='https://www.psp.cz/sqw/historie.sqw?o=10&t=373'


def test_real_enrichment_keeps_pn_scan_skips_aligned_history_and_extracts_closed_child(monkeypatch):
    import legislative_enrich as enrich,pn_inventory
    row,snap,cases,docs=closed_history_baseline()
    pending={'id':'pn:67','print_no':'67','document_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1',
             'metadata':{'preserved':'provenance'}}
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid');monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    def read(_a,_k,q):
        if q.startswith('psp_cases?'):return cases
        if q.startswith('psp_documents?'):return docs
        if q.startswith('legislative_prints?select=id,metadata'):return []
        if q.startswith('legislative_prints?'):return [deepcopy(row)]
        if q.startswith('amendments?'):return [deepcopy(pending)]
        return []
    monkeypatch.setattr(enrich,'get',read)
    monkeypatch.setattr(registry,'cached_process_snapshot',lambda **_:deepcopy(snap))
    monkeypatch.setattr(pn_inventory,'load',lambda:{'state':'UNAVAILABLE'})
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{'67'})
    monkeypatch.setattr(enrich,'publication_history_hints',lambda:{'373':{'history_url':'official'}})
    calls=[];writes=[]
    def parse(no,*args,**kw):
        calls.append((no,bool(kw.get('amendment_only'))))
        if kw.get('amendment_only'):return None,[]
        assert no=='373'
        return {'id':'PSP:373','print_no':'373','metadata':{}},[]
    monkeypatch.setattr(enrich,'parse_print',parse);monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    monkeypatch.setattr(enrich,'upsert',lambda _a,_k,t,rows:writes.extend((t,deepcopy(r))for r in rows))
    monkeypatch.setattr(enrich,'extract_document_text',lambda _: 'Official amendment content sufficiently long to extract.')
    monkeypatch.setattr(enrich,'document_info',lambda _: {})
    progress={'discovery_first':True,'continuation':True,'registry_process':{'applied':True}}
    with runtime.regular_io():result=enrich._enrich_main(progress)
    assert calls==[('67',True),('373',False)]
    assert result['history_ids']==['373'] and result['pn_register_coverage']['complete']
    assert result['resume_pending']==[]
    assert ('amendment','pn:67')in {(k,i)for k,ids in result['relevance_verified'].items()for i in ids}
    extracted=next(r for table,r in writes if table=='amendments')
    assert extracted['metadata']['preserved']=='provenance' and extracted['metadata']['document_status']=='read'
