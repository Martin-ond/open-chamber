from copy import deepcopy
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs,urlsplit
from docx import Document
import pytest
from foundation_worker import Store,Worker,Blocked
from test_foundation_content import NOW


def test_publication_stub_waits_for_registry_without_fetch_or_false_pn_inventory():
    store=Memory()
    store.tables['psp_cases']={'psp:10:print:334':{
        'id':'psp:10:print:334','period':10,'print_no':'334','psp_type':'unknown',
        'source_metadata':{'source_url':'https://www.psp.cz/sqw/tisky.sqw?tx=1'}}}
    def forbidden(_):raise AssertionError('A stub must not fetch an inferred PN source')
    worker=Worker(store,forbidden,now=lambda:NOW)
    with pytest.raises(Blocked,match='registry_metadata_not_ready'):
        worker.discover_case({'id':'j','case_id':'psp:10:print:334'})
    assert store.commits==[] and worker.requests==0 and worker.technical_errors==[]
    store.tables['psp_cases']['psp:10:print:334'].update(metadata_hash='registry-version',
        source_metadata={'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=334'})
    with pytest.raises(Blocked,match='stale_case_input'):
        worker.discover_case({'id':'old-job','case_id':'psp:10:print:334','input_version':'publication-stub'})
    assert store.commits==[] and worker.requests==0


def test_case_watchdog_uses_guarded_registry_revision_not_queue_epoch():
    from foundation_watchdog import plan
    from datetime import datetime,timezone
    store=Memory();case={'id':'psp:10:print:145','print_no':'145','period':10,'metadata_hash':'registry-v1','processing_scope':'active','source_metadata':{'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=145'}}
    store.tables['psp_cases']={case['id']:case}
    html=(Path(__file__).parent/'fixtures/foundation/pilot-history145.html').read_text(encoding='utf8')
    task=plan([case],[],now=datetime(2026,10,19,tzinfo=timezone.utc))['jobs'][0]
    worker=Worker(store,lambda _:SimpleNamespace(content=html.encode(),text=html),now=lambda:NOW)
    worker.discover_case(task)
    assert len(store.tables['psp_amendments'])==18
    legacy={**task,'payload':{'reason':'bounded_active_case_watchdog'}}
    worker.discover_case(legacy)
    case['metadata_hash']='registry-v2';store.tables['psp_cases'][case['id']]=case
    with pytest.raises(Blocked,match='stale_case_input'):worker.discover_case(task)
    with pytest.raises(Blocked,match='stale_case_input'):worker.discover_case(legacy)


class Memory(Store):
    def __init__(self):
        self.tables={};self.commits=[];self.finishes=[]
        super().__init__(self.call,self.query)
    def query(self,q):
        table=q.split('?')[0];filters=parse_qs(urlsplit('?'+q.split('?')[1]).query)
        def matches(row,key,value):
            if value.startswith('in.('):return str(row.get(key)) in [x.strip(chr(34)) for x in value[4:-1].split(',')]
            return str(row.get(key))==value[3:]
        return [deepcopy(r) for r in self.tables.get(table,{}).values() if all(matches(r,k,v[0]) for k,v in filters.items() if k!='select')]
    def call(self,name,args):
        if name=='psp_apply_processing':
            self.commits.append(deepcopy(args))
            for table,rows in args['p_payload'].items():
                for row in rows:self.tables.setdefault(table,{})[row.get('id') or str(sorted(row.items()))]=deepcopy(row)
            return True
        if name=='psp_claim_jobs':
            for row in self.tables.get('psp_processing_jobs',{}).values():
                if row['state'] in ('pending','retry') and row['job_type'] in args['p_types']:
                    row.update(state='running',lease_owner=args['p_owner']);return [deepcopy(row)]
            return []
        if name in ('psp_finish_job','psp_fail_processing'):self.finishes.append(args);return True
        raise AssertionError(name)


def setup_doc():
    store=Memory();doc={'id':'d','case_id':'c','title':'PN','document_kind':'written_amendment','source_metadata':{'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'}}
    store.tables['psp_documents']={'d':doc}
    task={'id':'j','document_id':'d','job_type':'extract_document','input_version':'v1','scope_id':'s','lease_owner':'owner','payload':{}}
    return store,task


def test_extraction_is_hash_versioned_and_completed_version_skips_network():
    store,task=setup_doc();buf=BytesIO();doc=Document();doc.add_paragraph('Úplný oficiální text dokumentu s dostatečně dlouhým obsahem pro ověření extrakce.');doc.save(buf)
    calls=[]
    def fetch(url):calls.append(url);return SimpleNamespace(content=buf.getvalue())
    worker=Worker(store,fetch,now=lambda:NOW)
    worker.extract_document(task);worker.extract_document(task)
    assert len(calls)==1
    assert len(store.tables['psp_document_versions'])==1
    assert len(store.tables['psp_processing_jobs'])==1
    value=next(iter(store.tables['psp_document_versions'].values()))
    assert value['extraction_state']=='read' and value['metadata']['interpretation_state']=='pending'


@pytest.mark.parametrize('legacy_metadata',[
    {'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=269851'},
    {'source_urls':['https://www.psp.cz/sqw/text/orig2.sqw?idd=269851'],'input_versions':['older-bound-input']},
    {},
])
def test_existing_procedural_bytes_without_singular_queue_binding_preserve_text_and_audit(legacy_metadata):
    from foundation_content import version
    store,task=setup_doc();blob=b'PK existing procedural bytes; must not parse again'
    old=version('d',blob,'application/vnd.openxmlformats-officedocument.wordprocessingml.document',NOW)
    old.update(extracted_text='Previously verified full procedural text.',extraction_state='read')
    old['metadata']={**legacy_metadata,'audit':{'original':'preserved'},'interpreter_version':'prior-valid'}
    store.tables['psp_document_versions']={old['id']:deepcopy(old)}
    calls=[]
    worker=Worker(store,lambda url:(calls.append(url) or SimpleNamespace(content=blob)),now=lambda:NOW)
    worker.extract_document(task)
    saved=store.tables['psp_document_versions'][old['id']]
    assert saved['extracted_text']==old['extracted_text'] and saved['content_sha256']==old['content_sha256']
    assert saved['metadata']['audit']==old['metadata']['audit']
    assert saved['metadata']['interpreter_version']=='prior-valid'
    assert 'input_version' not in saved['metadata'] # do not fabricate the old queue revision
    assert set(saved['metadata']['input_versions'])==set(legacy_metadata.get('input_versions',[]))|{'v1'}
    assert len(store.tables['psp_document_versions'])==1
    assert 'psp_processing_jobs' not in store.tables # no interpretation upgrade
    assert len(store.tables['psp_source_links'])==2
    worker.extract_document(task)
    assert len(calls)==1 # confirmed binding is now idempotent


def test_real_pn_inventory_queues_all_18_independently_of_relevance():
    store=Memory();case={'id':'psp:10:print:145','print_no':'145','period':10,'source_metadata':{'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=145'}}
    store.tables['psp_cases']={case['id']:case}
    html=(Path(__file__).parent/'fixtures/foundation/pilot-history145.html').read_text(encoding='utf8')
    worker=Worker(store,lambda u:SimpleNamespace(content=html.encode(),text=html),now=lambda:NOW)
    worker.discover_case({'id':'j','case_id':case['id'],'lease_owner':'owner'})
    assert len(store.tables['psp_amendments'])==18
    assert len(store.tables['psp_processing_jobs'])==18
    assert next(iter(store.tables['psp_coverage_checks'].values()))['expected_count']==18


def test_ocr_reservation_survives_failure_and_prevents_second_attempt(monkeypatch):
    store,task=setup_doc();calls=[]
    monkeypatch.setattr('pypdf.PdfReader',lambda _:SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:'')]))
    def ocr(data):calls.append(1);raise RuntimeError('crash after reservation')
    worker=Worker(store,lambda _:SimpleNamespace(content=b'%PDF scan'),ocr=ocr,now=lambda:NOW)
    with pytest.raises(RuntimeError):worker.extract_document(task)
    with pytest.raises(Blocked,match='already_attempted'):worker.extract_document(task)
    assert calls==[1]
    assert next(iter(store.tables['psp_document_versions'].values()))['metadata']['ocr_attempted']


def test_failure_keeps_evidence_and_retries_no_deletion():
    store,task=setup_doc();task['state']='pending';store.tables['psp_processing_jobs']={'j':task}
    worker=Worker(store,lambda _:(_ for _ in ()).throw(ConnectionError()),max_jobs=1)
    result=worker.run()
    assert result['processed']==1 and store.finishes[0]['p_state']=='retry'
    assert 'd' in store.tables['psp_documents'] and not store.commits


def test_zero_budget_does_not_claim_or_drop_work():
    store,task=setup_doc();task['state']='pending';store.tables['psp_processing_jobs']={'j':task}
    assert Worker(store,lambda _:None,seconds=0).run()['processed']==0
    assert store.tables['psp_processing_jobs']['j']['state']=='pending'


@pytest.mark.parametrize('error,technical',[
    (ValueError('missing_or_ambiguous_pn_table'),False),
    (RuntimeError('Source request/time budget exhausted; resume next run'),False),
    (TimeoutError('OCR page budget exhausted before reservation'),False),
    (ValueError('Duplicate PN identity in source'),True),(KeyError('bad field'),True)])
def test_reporting_classification_never_changes_retry_behavior(error,technical,monkeypatch):
    store,task=setup_doc();task['state']='pending';store.tables['psp_processing_jobs']={'j':task}
    worker=Worker(store,lambda _:None,max_jobs=1)
    def fail(_):raise error
    monkeypatch.setattr(worker,'extract_document',fail)
    result=worker.run()
    assert bool(result['technical_errors'])==technical
    assert store.finishes[0]['p_state']=='retry'
    assert store.tables['psp_documents']['d'] and not store.commits


def test_source_timeout_is_warning_but_database_timeout_is_technical(monkeypatch):
    import requests
    def timeout(*a,**k):raise requests.Timeout('synthetic timeout')
    store,task=setup_doc();task['state']='pending';store.tables['psp_processing_jobs']={'j':task}
    result=Worker(store,timeout,max_jobs=1).run()
    assert not result['technical_errors'] and store.finishes[0]['p_state']=='retry'
    store,task=setup_doc();task['state']='pending';store.tables['psp_processing_jobs']={'j':task}
    monkeypatch.setattr(store,'one',timeout)
    result=Worker(store,lambda _:None,max_jobs=1).run()
    assert result['technical_errors'][0]['error_type']=='Timeout'
    assert store.finishes[0]['p_state']=='retry'


def test_unknown_pn_denominator_does_not_discard_known_history():
    store=Memory();case={'id':'psp:10:print:311','print_no':'311','period':10,
                        'source_metadata':{'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=311'}}
    store.tables['psp_cases']={case['id']:case}
    html='<div id="main-content"><li class="document-log-item"><p><a href="/eknih/2025ps/stenprot/029schuz/29-4.html#x">11. 9. 2026</a></p></li></div>'
    worker=Worker(store,lambda _:SimpleNamespace(content=html.encode(),text=html),now=lambda:NOW,follow_events=True)
    worker.discover_case({'id':'j','case_id':case['id'],'lease_owner':'owner'})
    assert len(store.tables['psp_parliamentary_events'])==1
    assert all(c['status']=='unverified' for c in store.tables['psp_coverage_checks'].values())
    evidence=next(c for c in store.tables['psp_coverage_checks'].values() if c['dimension']=='evidence')
    assert evidence['details']['reason']=='missing_or_ambiguous_pn_table'
    assert evidence['details']['source_url']==case['source_metadata']['history_url']
    assert len(evidence['details']['source_sha256'])==64
    assert store.commits[-1]['p_finish'] is True
    assert any(j['job_type']=='discover_debate' for j in store.tables['psp_processing_jobs'].values())


def test_real_transcript_persists_all_votes_with_provenance():
    from foundation_content import discover_amendments
    base=Path(__file__).parent/'fixtures'
    store=Memory();case={'id':'psp:10:print:145','print_no':'145','period':10,'source_metadata':{}}
    store.tables['psp_cases']={case['id']:case}
    pn=discover_amendments((base/'foundation/pilot-history145.html').read_text(encoding='utf8'),case,NOW)
    store.tables['psp_amendments']={a['id']:a for a in pn['amendments']}
    html=(base/'steno145.html').read_text(encoding='utf8')
    worker=Worker(store,lambda _:SimpleNamespace(content=html.encode(),text=html),now=lambda:NOW,follow_events=True)
    task={'id':'j','case_id':case['id'],'lease_owner':'owner','payload':{
        'url':'https://www.psp.cz/eknih/2025ps/stenprot/029schuz/s029123.htm','occurred_on':'2026-09-11'}}
    worker.discover_debate(task)
    rows=deepcopy(store.tables)
    worker.discover_debate(task)
    assert store.tables==rows
    assert len(rows['psp_parliamentary_events'])>10
    assert len(rows['psp_source_links'])==len(rows['psp_parliamentary_events'])
    assert all(e['body_id']=='PSP' for e in rows['psp_parliamentary_events'].values())


def test_page_ocr_resumes_after_budget_without_repeating_completed_pages(monkeypatch):
    store,task=setup_doc();calls=[]
    monkeypatch.setattr('pypdf.PdfReader',lambda _:SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:'')]*2))
    times=iter([0,0,90])
    def ocr(data,page):calls.append(page);return ('Verified page content '+str(page)+' ')*5
    worker=Worker(store,lambda _:SimpleNamespace(content=b'%PDF scan'),page_ocr=ocr,seconds=120,
                  clock=lambda:next(times),now=lambda:NOW)
    worker.started=0
    with pytest.raises(TimeoutError):worker.extract_document(task)
    stored=next(iter(store.tables['psp_document_versions'].values()))
    assert stored['metadata']['ocr_pages']['1']['state']=='read'
    assert '2' not in stored['metadata']['ocr_pages']
    Worker(store,lambda _:SimpleNamespace(content=b'%PDF scan'),page_ocr=ocr,now=lambda:NOW).extract_document(task)
    assert calls==[1,2]
    assert next(iter(store.tables['psp_document_versions'].values()))['extraction_state']=='read'


def test_reserved_ocr_page_is_not_repeated_after_crash(monkeypatch):
    store,task=setup_doc();calls=[]
    monkeypatch.setattr('pypdf.PdfReader',lambda _:SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:'')]))
    def crash(data,page):calls.append(page);raise RuntimeError('converter terminated')
    worker=Worker(store,lambda _:SimpleNamespace(content=b'%PDF scan'),page_ocr=crash,now=lambda:NOW)
    with pytest.raises(RuntimeError):worker.extract_document(task)
    with pytest.raises(Blocked,match='reserved'):worker.extract_document(task)
    assert calls==[1]


def test_retry_age_cannot_starve_new_pending_work():
    rows=[{'id':'retry','job_type':'discover_case','state':'retry','enqueued_at':'2026-09-01T00:00:00Z','available_at':'2026-09-24T11:00:00Z'},
          {'id':'pending','job_type':'discover_case','state':'pending','enqueued_at':'2026-09-24T10:00:00Z','available_at':'2026-09-24T10:00:00Z'}]
    paths=[]
    def read(query):paths.append(query);return rows
    store=Store(None,read)
    assert store.eligible(['discover_case'],NOW)==['pending','retry']
    assert 'extracted_text' not in paths[0] and 'select=*' not in paths[0]


def test_latest_unknown_evidence_cannot_reuse_historical_complete_denominator():
    store,task=setup_doc();doc=store.tables['psp_documents']['d']
    store.tables['psp_coverage_scopes']={'c:amendments':{'id':'c:amendments'}}
    store.tables['psp_coverage_checks']={
        'old':{'scope_id':'c:amendments','dimension':'evidence','status':'verified','checked_at':'2026-09-01'},
        'new':{'scope_id':'c:amendments','dimension':'evidence','status':'unverified','checked_at':'2026-09-24'}}
    result=Worker(store,None).content_coverage(doc,{'id':'v','extraction_state':'read'},NOW)
    check=result['psp_coverage_checks'][0]
    assert check['expected_count'] is None and check['actual_count']==1
    assert check['status']=='unverified'


def test_rediscovery_refreshes_content_denominator_without_resetting_known_text():
    from content_scenario import scenario
    sample=scenario();store=Memory()
    for payload in [sample['initial']]+[s['p_payload'] for s in sample['steps']]:
        for table,rows in payload.items():
            for row in rows:store.tables.setdefault(table,{})[row.get('id') or str(sorted(row.items()))]=deepcopy(row)
    scope='psp:10:print:145:amendments'
    for check in store.tables['psp_coverage_checks'].values():
        if check['scope_id']==scope and check['dimension']=='content':check['expected_count']=17
    html=(Path(__file__).parent/'fixtures/foundation/pilot-history145.html').read_text(encoding='utf8')
    Worker(store,lambda _:SimpleNamespace(content=html.encode(),text=html),now=lambda:NOW).discover_case(
        {'id':'j','case_id':'psp:10:print:145','lease_owner':'owner'})
    check=next(c for c in store.tables['psp_coverage_checks'].values() if c['scope_id']==scope and c['dimension']=='content')
    assert (check['actual_count'],check['expected_count'],check['status'])==(2,18,'partial')
    assert len(store.tables['psp_document_versions'])==2


def test_day_index_without_aggregate_never_parses_other_print_votes():
    from foundation_worker import DebateTranscriptUnavailable
    store=Memory();case={'id':'psp:10:print:113','print_no':'113','period':10,'source_metadata':{}}
    store.tables['psp_cases']={case['id']:case}
    store.prepare_transcript=lambda _:pytest.fail('Unavailable transcript must not preload case data')
    html='''<main><a id="q220"></a><div class="media-links"></div>
      <b>12. /snemovni tisk <a href="/sqw/historie.sqw?T=113&amp;O=10">113</a>/</b>
      <a href="s013083.htm#r1">Speaker</a>
      <a id="q230"></a><div class="media-links"><a class="bqbs" href="bqbs/other.htm">Other debate</a></div>
      <b>Another point</b></main>'''
    worker=Worker(store,lambda _:SimpleNamespace(content=html.encode(),text=html),now=lambda:NOW,follow_events=True)
    task={'id':'j','case_id':case['id'],'lease_owner':'owner','payload':{
        'url':'https://www.psp.cz/eknih/2025ps/stenprot/013schuz/13-2.html#q220','occurred_on':'2026-03-25'}}
    before=deepcopy(store.tables)
    with pytest.raises(DebateTranscriptUnavailable) as error:worker.discover_debate(task)
    assert error.value.foundation_source_failure is True
    assert store.tables==before


def test_transport_size_guard_is_same_blocked_state_as_worker_size_guard():
    def fetch(_):raise ValueError('Source exceeds 20 MB budget')
    worker=Worker(Memory(),fetch)
    from foundation_worker import Blocked
    with pytest.raises(Blocked,match='document_size_limit'):
        worker.get('https://www.psp.cz/sqw/text/orig2.sqw?idd=268877')
    def broken(_):raise ValueError('unknown transport configuration bug')
    worker.fetch=broken
    with pytest.raises(ValueError,match='unknown transport'):worker.get('https://www.psp.cz/sqw/text/orig2.sqw?idd=1')


def test_multipart_discovery_and_extraction_are_complete_only_after_all_parts():
    from foundation_content import content_complete
    store=Memory();case={'id':'psp:10:print:48','print_no':'48','period':10,'source_metadata':{'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=48'}}
    store.tables['psp_cases']={case['id']:case}
    html=(Path(__file__).parent/'fixtures/foundation/pn48-multipart.html').read_text(encoding='utf8')
    worker=Worker(store,lambda _:SimpleNamespace(content=html.encode(),text=html),now=lambda:NOW)
    worker.discover_case({'id':'discovery','case_id':case['id'],'lease_owner':'owner'})
    pn=next(a for a in store.tables['psp_amendments'].values() if a['sd_no']=='824')
    doc=store.tables['psp_documents'][pn['document_id']]
    jobs=[j for j in store.tables['psp_processing_jobs'].values() if j['document_id']==doc['id']]
    assert len(jobs)==6 and len({j['id'] for j in jobs})==6
    b=BytesIO();word=Document();word.add_paragraph('Representative official text long enough for extraction verification.');word.save(b)
    calls=[]
    def fetch(url):calls.append(url);return SimpleNamespace(content=b.getvalue())
    worker.fetch=fetch
    for i,j in enumerate(jobs):
        j['lease_owner']='owner';worker.extract_document(j)
        versions=list(store.tables['psp_document_versions'].values())
        assert content_complete(doc,versions)==(i==5)
    # Identical fixture bytes deduplicate by hash, while all six URLs retain provenance.
    assert len(versions)==1
    assert len(versions[0]['metadata']['source_urls'])==6
    for j in jobs:worker.extract_document(j)
    assert len(calls)==6
    assert len(store.tables['psp_document_versions'])==1
    check=next(c for c in store.tables['psp_coverage_checks'].values() if c['dimension']=='content')
    assert check['actual_count']==1


@pytest.mark.parametrize('number',[340,341])
def test_interpellation_discovery_queues_each_pdf_and_keeps_parts_separate(number,monkeypatch):
    from foundation_content import content_complete
    store,task=setup_doc();doc=store.tables['psp_documents']['d']
    doc.update(document_kind='print_document',full_reference=f'{number}/0',title='Interpelace',metadata_hash='v1')
    wrapper=f'https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct={number}&ct1=0'
    doc['source_metadata']={'document_url':wrapper}
    store.tables['psp_cases']={'c':{'id':'c','period':10,'psp_type':'Písemná interpelace'}}
    html='<main>'+''.join(f'<a href="/sqw/text/orig2.sqw?idd={i}">t{number:04}{suffix}0.pdf</a>' for i,suffix in enumerate(('0','a','b'),1))+'</main>'
    worker=Worker(store,lambda _:SimpleNamespace(text=html,content=html.encode()),now=lambda:NOW)
    worker.discover_document(task)
    tasks=list(store.tables['psp_processing_jobs'].values());updated=store.tables['psp_documents']['d']
    assert len(tasks)==3 and len({j['id'] for j in tasks})==3
    assert len(updated['source_metadata']['required_parts'])==3
    assert len({j['input_version'] for j in tasks})==3
    calls=[]
    monkeypatch.setattr('pypdf.PdfReader',lambda _:SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:'Explicit question or answer text, sufficiently long for the existing extraction guard.')]))
    worker.fetch=lambda url:(calls.append(url) or SimpleNamespace(content=b'%PDF '+url.encode()))
    for index,j in enumerate(tasks):
        worker.extract_document(j)
        assert content_complete(updated,list(store.tables['psp_document_versions'].values()))==(index==2)
    for j in tasks:worker.extract_document(j)
    assert len(calls)==3
    refs=store.tables['psp_source_references'].values()
    assert sum(r['source_type']=='document_content' for r in refs)==3


def test_interpellation_scanned_annex_keeps_existing_ocr_stop(monkeypatch):
    store,task=setup_doc()
    monkeypatch.setattr('pypdf.PdfReader',lambda _:SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:'')]))
    worker=Worker(store,lambda _:SimpleNamespace(content=b'%PDF scanned annex'),now=lambda:NOW)
    with pytest.raises(Blocked,match='ocr_not_available'):worker.extract_document(task)
    assert not store.commits


@pytest.mark.parametrize('kind',['Písemná interpelace','Návrh zákona','Zpráva a jiné'])
def test_later_attachment_is_published_before_ocr_and_blocked_source_is_not_requeued(kind,monkeypatch):
    store,task=setup_doc();doc=store.tables['psp_documents']['d']
    urls=[f'https://www.psp.cz/sqw/text/orig2.sqw?idd={i}' for i in (1,2,3)]
    old=[{'url':u,'label':f'file{i}.pdf','format':'pdf'} for i,u in enumerate(urls[:2])]
    doc.update(full_reference='341/0',metadata_hash='v1',source_metadata={'document_url':'https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct=341&ct1=0','formats':old})
    store.tables['psp_cases']={'c':{'id':'c','period':10,'psp_type':kind}}
    store.tables['psp_processing_jobs']={'blocked':{'id':'blocked','document_id':'d','job_type':'extract_document','state':'blocked','payload':{'url':urls[1]}}}
    html='<main>'+''.join(f'<a href="{u}">file{i}.pdf</a>' for i,u in enumerate(urls))+'</main>'
    task.update(job_type='discover_document',payload={'reason':'bounded_content_hash_watchdog'})
    worker=Worker(store,lambda _:SimpleNamespace(text=html,content=html.encode()),now=lambda:NOW)
    worker.discover_document(task)
    tasks=list(store.tables['psp_processing_jobs'].values())
    assert [j for j in tasks if j.get('payload',{}).get('url')==urls[1]]==[store.tables['psp_processing_jobs']['blocked']]
    answer=next(j for j in tasks if j.get('payload',{}).get('url')==urls[2])
    assert answer['job_type']=='extract_document'
    events=store.tables['psp_parliamentary_events']
    assert len(events)==2 and any(e['metadata']['summary'].startswith('Nová obsahová skupina') for e in events.values())
    assert all(e['occurred_on'] is None for e in events.values())
    worker.discover_document(task)
    assert len(store.tables['psp_parliamentary_events'])==2
    assert len(store.tables['psp_processing_jobs'])==len(tasks)
    monkeypatch.setattr('pypdf.PdfReader',lambda _:SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:'')]))
    worker.fetch=lambda _:SimpleNamespace(content=b'%PDF scanned answer')
    with pytest.raises(Blocked,match='ocr_not_available'):worker.extract_document(answer)
    assert len(store.tables['psp_parliamentary_events'])==2


def test_changed_bytes_are_published_even_if_new_revision_requires_ocr(monkeypatch):
    store,task=setup_doc();doc=store.tables['psp_documents']['d'];doc['full_reference']='1/0'
    store.tables['psp_cases']={'c':{'id':'c','period':10}}
    store.tables['psp_document_versions']={'old':{'id':'old','document_id':'d','extraction_state':'read','metadata':{'source_url':doc['source_metadata']['source_url'],'input_version':'old-input'}}}
    monkeypatch.setattr('pypdf.PdfReader',lambda _:SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:'')]))
    worker=Worker(store,lambda _:SimpleNamespace(content=b'%PDF changed scan'),now=lambda:NOW)
    with pytest.raises(Blocked,match='ocr_not_available'):worker.extract_document(task)
    assert store.tables['psp_document_versions']['old']['extraction_state']=='read'
    assert len(store.tables['psp_document_versions'])==2
    assert len(store.tables['psp_parliamentary_events'])==1
    assert any(l.get('event_id') and l['evidence'].get('content_sha256') for l in store.tables['psp_source_links'].values())
    with pytest.raises(Blocked,match='ocr_not_available'):worker.extract_document(task)
    assert len(store.tables['psp_parliamentary_events'])==1


def test_coverage_versions_batches_and_excludes_text():
    from urllib.parse import unquote
    paths=[]
    def read(query):
        paths.append(query)
        values=unquote(query.split('&document_id=in.')[1])[1:-1]
        return [{'id':'v'+x.strip('"'),'document_id':x.strip('"'),
                 'extraction_state':'read','metadata':{}} for x in values.split(',')]
    versions=Store(None,read).content_versions('doc:'+str(i) for i in range(121))
    assert len(paths)==3 and len(versions)==121
    assert all(len(values)==1 for values in versions.values())
    assert all('extracted_text' not in path and 'select=*' not in path for path in paths)


def test_job_types_rotate_without_starving_ready_interpretation():
    kinds=['extract_document']*30+['interpret_document','discover_debate','discover_case','discover_document']
    rows=[{'id':str(i),'job_type':kind,'state':'pending','available_at':str(i).zfill(3),
           'enqueued_at':str(i).zfill(3)} for i,kind in enumerate(kinds)]
    order=Store(None,lambda _:rows).eligible(set(kinds),NOW)
    assert order[:5]==['30','31','32','33','0']
    assert len(order)==len(set(order))==34
    assert order[5:]==[str(i) for i in range(1,30)]


def test_regular_missing_pn_promotion_preserves_lanes_and_entire_queue():
    rows=[{'id':identity,'case_id':case,'job_type':kind,'state':'pending',
           'available_at':str(i),'enqueued_at':str(i)} for i,(identity,case,kind) in enumerate([
        ('old','old','discover_case'),('interpret','old','interpret_document'),
        ('new','psp:10:print:300','discover_case'),('extract','old','extract_document')])]
    queries=[]
    store=Store(None,lambda query:queries.append(query) or rows)
    original=store.eligible(['discover_case','interpret_document','extract_document'],NOW)
    store.priority_discovery_cases={'psp:10:print:300'}
    promoted=store.eligible(['discover_case','interpret_document','extract_document'],NOW)
    assert original==['interpret','old','extract','new']
    assert promoted==['interpret','new','extract','old']
    assert set(promoted)==set(original)
    assert all('available_at.lte.' in q and 'lease_until.lte.' in q for q in queries)


def test_st316_content_controls_are_read_without_ocr():
    path=Path(__file__).parent/'fixtures/interpretation/st316a0.docx'
    store,task=setup_doc()
    worker=Worker(store,lambda _:SimpleNamespace(content=path.read_bytes()),now=lambda:NOW)
    worker.extract_document(task)
    version=next(iter(store.tables['psp_document_versions'].values()))
    assert version['extraction_state']=='read'
    assert len(version['extracted_text'])>4000
    assert 'ocr_attempted' not in version['metadata']


def test_text_pdf_is_read_without_ocr():
    path=Path(__file__).parent/'fixtures/content-completeness/psp-281687.pdf'
    store,task=setup_doc()
    worker=Worker(store,lambda _:SimpleNamespace(content=path.read_bytes()),now=lambda:NOW)
    worker.extract_document(task)
    version=next(iter(store.tables['psp_document_versions'].values()))
    assert version['extraction_state']=='read'
    assert len(version['extracted_text'])>4000
    assert 'ocr_attempted' not in version['metadata']


def test_current_work_precedes_history_but_retains_fair_turns_and_eligibility():
    rows=[dict(id=str(i),document_id='old' if i<5 else 'new',case_id='case',
               job_type='interpret_document',state='pending',available_at=str(i).zfill(2),
               enqueued_at=str(i).zfill(2)) for i in range(12)]
    queries=[]
    def read(q):
        queries.append(q)
        if q.startswith('psp_cases?'):return []
        if q.startswith('psp_documents?'):
            return [dict(id='old',published_on='2020-01-01',first_detected_at='2020-01-01T00:00:00Z'),
                    dict(id='new',published_on='2026-10-13',first_detected_at='2026-10-13T00:00:00Z')]
        return rows
    store=Store(None,read)
    assert store.eligible({'interpret_document'},'2026-10-13T12:00:00Z')==[str(i) for i in range(12)]
    store.current_work_priority=True
    ordered=store.eligible({'interpret_document'},'2026-10-13T12:00:00Z')
    assert ordered[:8]==['5','6','7','0','8','9','10','1']
    assert set(ordered)=={r['id'] for r in rows} and len(ordered)==12
    assert all('available_at.lte.' in q and 'lease_until.lte.' in q for q in queries if q.startswith('psp_processing_jobs?'))
