from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs,urlsplit
import pytest
from foundation_worker import Worker,Store
from foundation_content import discover_amendments
from foundation_events import history_events
from test_foundation_worker import Memory
from test_foundation_events import case,NOW

BASE=Path(__file__).parent/'fixtures'

def test_relation_reads_supply_the_composite_key_for_http_pagination(monkeypatch):
    import runtime
    queries=[]
    def get(url,**kwargs):
        queries.append(dict(kwargs['params'])['order'])
        return SimpleNamespace(raise_for_status=lambda:None,json=lambda:[])
    monkeypatch.setattr(runtime.requests,'get',get)
    store=Store(None,lambda q:runtime.get_all('https://example.invalid','test',q))
    store.rows('psp_event_documents','document_id','doc')
    store.rows('psp_event_cases','case_id','case')
    assert queries==['event_id,document_id,relationship','event_id,case_id']


def test_dependency_commit_refreshes_existing_checks_atomically_without_new_jobs():
    store=Memory()
    amendment=dict(id='pn',sd_no='1',case_id='case',submitted_on='2026-09-01',source_metadata={
        'result_checks':{'committee':{'state':'PENDING PROCESSING','inspections':{}}}})
    store.tables={'psp_amendments':{'pn':amendment},'psp_documents':{'d':dict(id='d',case_id='case',category='positions')},
                  'psp_processing_jobs':{'j':dict(id='j',document_id='d',state='running',job_type='interpret_document')}}
    worker=Worker(store,lambda u:pytest.fail('Reconciliation must not fetch sources'),now=lambda:NOW,follow_events=True)
    current=dict(id='j',document_id='d',lease_owner='owner')
    worker.commit(current,{})
    check=store.tables['psp_amendments']['pn']['source_metadata']['result_checks']['committee']
    assert check['state']=='BLOCKED' and check['reason']=='phase_source_scope_unverified'
    assert check['pending_jobs']==[]
    assert len(store.commits)==1 and 'psp_processing_jobs' not in store.commits[0]['p_payload']
    before=deepcopy(store.tables)
    worker.commit(current,{})
    assert store.tables==before

def setup():
    store=Memory();c=case('145');history=(BASE/'foundation/pilot-history145.html').read_text(encoding='utf8')
    pn=discover_amendments(history,c,NOW);events,links=history_events(history,c,NOW)
    doc={'id':c['id']+':document:4','case_id':c['id'],'category':'positions','document_kind':'print_document','full_reference':'145/4'}
    version={'id':'procedure-version','document_id':doc['id'],'extraction_state':'read','content_sha256':'fixture-hash',
        'extracted_text':(BASE/'interpretation/statement145.txt').read_text(encoding='utf8'),
        'metadata':{'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=277852'}}
    store.tables={'psp_cases':{c['id']:c},'psp_amendments':{a['id']:a for a in pn['amendments']},
        'psp_documents':{doc['id']:doc},'psp_document_versions':{version['id']:version},
        'psp_parliamentary_events':{e['id']:e for e in events},'psp_event_documents':{str(i):r for i,r in enumerate(links)}}
    def fetch(url):
        name='vote'+parse_qs(urlsplit(url).query)['g'][0]+'.html' if 'hlasy.sqw' in url else 'transcript145.html'
        text=(BASE/'interpretation'/name).read_text(encoding='utf8');return SimpleNamespace(text=text,content=text.encode())
    worker=Worker(store,fetch,now=lambda:NOW,follow_events=True)
    task={'id':'j','lease_owner':'owner','scope_id':'scope','payload':{'version_id':version['id']}}
    return store,worker,task,c

def test_real_committee_and_plenary_results_coexist_and_are_idempotent():
    store,worker,task,c=setup();worker.interpret_document(task)
    debate={'id':'debate','case_id':c['id'],'lease_owner':'owner','payload':{'url':'https://www.psp.cz/eknih/2025ps/stenprot/029schuz/bqbs/b11000401.htm','occurred_on':'2026-09-11'}}
    worker.discover_debate(debate)
    a=next(a for a in store.tables['psp_amendments'].values() if a['sd_no']=='1149')
    assert {o['state'] for o in a['source_metadata']['outcomes']}=={'committee_recommends_adopt','adopted'}
    assert all(o['canonical_event_id'] and o['occurred_on'] and o['evidence'] for o in a['source_metadata']['outcomes'])
    before=deepcopy(store.tables);worker.discover_debate(debate)
    assert store.tables==before
    assert all(not(a['source_metadata'].get('outcome_state')=='complete') for a in store.tables['psp_amendments'].values())

def test_conflicting_vote_page_never_commits_a_candidate_result():
    store,worker,task,c=setup();before=deepcopy(store.tables)
    original=worker.fetch
    def wrong(url):
        r=original(url)
        if 'hlasy.sqw' in url:r.text=r.text.replace('NÁVRH BYL PŘIJAT','NÁVRH NEBYL PŘIJAT')
        return r
    worker.fetch=wrong
    with pytest.raises(ValueError,match='conflict'):
        worker.discover_debate({'id':'j','case_id':c['id'],'lease_owner':'owner','payload':{'url':'https://www.psp.cz/eknih/2025ps/stenprot/029schuz/bqbs/b11000401.htm','occurred_on':'2026-09-11'}})
    assert store.tables==before


def test_procedure_refresh_keeps_all_known_debate_sources():
    store,worker,task,c=setup()
    store.tables['psp_processing_jobs']={str(i):{'id':str(i),'case_id':c['id'],
        'job_type':'discover_debate','payload':{'url':f'https://www.psp.cz/eknih/2025ps/stenprot/029schuz/{i}.html'}} for i in range(7)}
    worker.interpret_document(task)
    queued=store.commits[-1]['p_payload']['psp_processing_jobs']
    assert len(queued)==7
    assert len({j['input_version'] for j in queued})==7
