from copy import deepcopy
from pathlib import Path
import json
from unittest.mock import Mock
import pytest

import sync_foundation as sync
from foundation_store import FoundationStore,make_bundle,REGISTRY_SCOPE
from psp_registry import parse_registry,REGISTRY_URL


BASE=Path(__file__).parent/'fixtures/foundation'


def registry():
    data=parse_registry({n:(BASE/n).read_text(encoding='utf8') for n in ['tisky.unl','tisky_za.unl','druh_tisku.unl','stavy.unl','hist.unl']})
    data['snapshot_hash']='fixture'
    return data


def test_publication_enrichment_repairs_nine_stubs_idempotently_without_extra_fetch_or_job_reset(monkeypatch):
    from psp_publications import parse_page
    page=parse_page((BASE/'publications-current-20261101.html').read_text(encoding='utf8'))
    docs=[d for d in page['documents'] if 347<=int(d['case_id'].rsplit(':',1)[1])<=355]
    pubs={'documents':docs,'case_hints':page['case_hints'],'checkpoint':{},'source_complete':False,
          'observed_ids':[d['id'] for d in docs],'parser_version':'publications-2','error':None}
    monkeypatch.setattr(sync,'discover_registry',lambda _:registry())
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:deepcopy(pubs))
    store=Store();store.tables['psp_cases']={}
    for d in docs:
        no=d['case_id'].rsplit(':',1)[1]
        store.tables['psp_cases'][d['case_id']]={'id':d['case_id'],'period':10,'print_no':no,
            'title':'ST '+no,'psp_type':'unknown','lifecycle':'unknown','processing_scope':'active',
            'scope_reasons':['new_publication'],'source_metadata':{'source_url':'official','keep':'verified'},'metadata_hash':'stub'}
    old_job={'id':'old-pending-job','state':'pending','attempts':0,'input_version':'stub','case_id':docs[0]['case_id'],'job_type':'discover_case'}
    store.tables['psp_processing_jobs']={old_job['id']:deepcopy(old_job)}
    fetch=Mock(side_effect=AssertionError('No extra page or document request'))
    first=sync.synchronize(store,fetch)
    assert not first['publication_case_deferrals']
    cases={d['case_id']:deepcopy(store.tables['psp_cases'][d['case_id']]) for d in docs}
    jobs=deepcopy(store.tables['psp_processing_jobs'])
    for identity,c in cases.items():
        assert c['psp_type']!='unknown' and c['lifecycle']=='unknown'
        assert c['source_metadata']['keep']=='verified'
        assert c['source_metadata']['publication_case_evidence']['document_id']==identity+':document:0'
    sync.synchronize(store,fetch)
    assert store.tables['psp_processing_jobs']==jobs
    assert store.tables['psp_processing_jobs']['old-pending-job']==old_job
    assert all(store.tables['psp_cases'][k]['metadata_hash']==v['metadata_hash'] for k,v in cases.items())
    pubs['case_hints']={}
    assert not sync.synchronize(store,fetch)['publication_case_deferrals']
    assert all(store.tables['psp_cases'][k]['source_metadata']==v['source_metadata'] for k,v in cases.items())
    pubs['case_hints']=deepcopy(page['case_hints'])
    pubs['case_hints'][docs[0]['case_id']]['psp_type']='Conflicting official type'
    before_conflict=deepcopy(store.tables['psp_cases'][docs[0]['case_id']])
    result=sync.synchronize(store,fetch)
    assert result['publication_error']=='case_metadata_incomplete'
    assert result['publication_case_deferrals'][0]['reason']=='publication_case_metadata_conflict'
    assert store.tables['psp_cases'][docs[0]['case_id']]['psp_type']==cases[docs[0]['case_id']]['psp_type']
    assert store.tables['psp_cases'][docs[0]['case_id']]==before_conflict
    fetch.assert_not_called()


def test_missing_official_history_hint_keeps_existing_stub_partial_without_inventing_url(monkeypatch):
    from psp_publications import parse_page
    page=parse_page((BASE/'publications-current-20261101.html').read_text(encoding='utf8'))
    doc=next(d for d in page['documents'] if d['full_reference']=='347/0')
    monkeypatch.setattr(sync,'discover_registry',lambda _:registry())
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[deepcopy(doc)],
        'case_hints':{},'checkpoint':{'keep':'cursor'},'source_complete':False,
        'observed_ids':[doc['id']],'parser_version':'publications-2','error':None})
    store=Store();result=sync.synchronize(store,Mock(side_effect=AssertionError('No guessed URL request')))
    case=store.tables['psp_cases'][doc['case_id']]
    assert case['psp_type']=='unknown' and 'history_url' not in case['source_metadata']
    assert result['publication_error']=='case_metadata_incomplete'
    assert result['publication_case_deferrals']==[{'case_id':doc['case_id'],'reason':'publication_case_metadata_missing'}]
    assert store.checkpoint(sync.PUBLICATIONS_SCOPE)=={'keep':'cursor'}


def test_head_timeout_preserves_existing_publication_evidence_and_checkpoint(monkeypatch):
    import requests
    monkeypatch.setattr(sync,'discover_registry',lambda _:registry())
    store=Store()
    scope={'id':sync.PUBLICATIONS_SCOPE,'checkpoint':{'next_url':'tail','seen_ids':['known']},
           'last_verified_at':'2026-09-24T12:00:00Z'}
    store.tables['psp_coverage_scopes']={scope['id']:deepcopy(scope)}
    store.tables['psp_documents']={'known':{'id':'known','case_id':'old','document_kind':'print_document','metadata_hash':'rich'}}
    def fetch(_):raise requests.Timeout('Public source transfer timeout')
    result=sync.synchronize(store,fetch)
    assert result['publication_error']=='Timeout'
    assert store.tables['psp_coverage_scopes'][scope['id']]==scope
    assert store.tables['psp_documents']['known']['metadata_hash']=='rich'
    assert all(not any(s['id']==scope['id'] for s in p.get('psp_coverage_scopes',[])) for p in store.calls)


def test_registry_outage_does_not_write_empty_registry(monkeypatch):
    import requests
    def fetch(_):raise requests.ConnectionError('unavailable')
    store=Store()
    result=sync.synchronize(store,fetch)
    assert result['registry_error']=='ConnectionError'
    assert result['registry_cases_expected'] is None and not store.calls


def test_positive_missing_pn_hint_never_copies_legacy_evidence(monkeypatch):
    data=registry();case=data['cases'][0];no=case['print_no']
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(data))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[], 'parser_version':'test','error':None})
    store=Store()
    row={'id':'psp:amend:'+no+':1965','print_no':no,'period':10,'submitted_at':'2026-10-05T09:14:34Z'}
    store.tables['amendments']={row['id']:row}
    result=sync.synchronize(store,None)
    assert result['pn_discovery_cases']==[case['id']]
    assert all('psp_amendments' not in p for p in store.calls)
    store.tables['psp_amendments']={'pn':{'case_id':case['id'],'sd_no':'1965'}}
    assert sync.synchronize(store,None)['pn_discovery_cases']==[]
    store.tables['psp_amendments']={};row['period']=9
    assert sync.synchronize(store,None)['pn_discovery_cases']==[]
    row['period']=10
    store.tables['psp_coverage_checks']['pn']={'scope_id':case['id']+':amendments',
        'checked_at':'2026-10-06T00:00:00Z'}
    assert sync.synchronize(store,None)['pn_discovery_cases']==[]


def test_db_failure_is_not_misclassified_as_source_failure(monkeypatch):
    import requests
    monkeypatch.setattr(sync,'discover_registry',lambda _:registry())
    store=Store()
    def fail(_):raise requests.Timeout('database timeout')
    store.read=fail
    with pytest.raises(requests.Timeout,match='database'):sync.synchronize(store,None)


def test_missing_registry_links_repair_without_claiming_pn_discovery(monkeypatch):
    data=registry();data['snapshot_hash']='a'*64
    data['cases'][0]['processing_scope']='active'
    data['cases'][0]['source_metadata']['registry_history']=[{
        'id':'known-step','date':'2026-10-15 00:00','vote_id':None,'transition_id':'1',
        'from_state':'First reading','to_state':'Second reading','action':'assigned'}]
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(data))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[], 'parser_version':'test','error':None})
    store=Store()
    for _ in range(4):sync.synchronize(store,None)
    original_jobs=deepcopy(store.tables['psp_processing_jobs'])
    links=store.tables['psp_event_cases'];removed=links.pop(next(iter(links)))
    store.calls=[]
    sync.synchronize(store,None)
    repairs=[p for p in store.calls if p.get('psp_event_cases')]
    assert any(removed in p['psp_event_cases'] for p in repairs)
    assert all(p['psp_registry_case_guards'] for p in repairs)
    assert all(not p['psp_processing_jobs'] for p in repairs)
    assert store.tables['psp_processing_jobs']==original_jobs
    assert all(e['metadata']['amendment_link_state']=='unverified' and 'outcome' not in e['metadata']
               for p in repairs for e in p['psp_parliamentary_events'])
    store.calls=[];sync.synchronize(store,None)
    assert not any(p.get('psp_event_cases') for p in store.calls)


def test_registry_enrichment_repairs_missing_current_job_without_resetting_history(monkeypatch):
    data=registry();data['cases'][0]['processing_scope']='active'
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(data))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[], 'parser_version':'test','error':None})
    store=Store();sync.synchronize(store,None)
    case=data['cases'][0]['id'];jobs=store.tables['psp_processing_jobs']
    current=next(j for j in jobs.values() if j.get('case_id')==case)
    del jobs[current['id']]
    old={**current,'id':'historical-job','input_version':'old-stub','state':'retry','attempts':2}
    jobs[old['id']]=deepcopy(old)
    sync.synchronize(store,None)
    assert store.tables['psp_processing_jobs'][old['id']]==old
    assert current['id'] in store.tables['psp_processing_jobs']


class Store:
    def __init__(self):self.tables={};self.calls=[]
    def read(self,query):return list(self.tables.get(query.split('?')[0],{}).values())
    def checkpoint(self,scope):return self.tables.get('psp_coverage_scopes',{}).get(scope,{}).get('checkpoint',{})
    def apply(self,payload):
        self.calls.append(deepcopy(payload))
        for table,rows in payload.items():
            target=self.tables.setdefault(table,{})
            for row in rows:
                if table=='psp_processing_jobs' and row['id'] in target:continue
                identity=row.get('id') or row.get('event_id')+':'+row['case_id']
                target[identity]=deepcopy(row)


def test_bounded_registry_resumes_and_jobs_survive_repeated_discovery(monkeypatch):
    monkeypatch.setattr(sync,'discover_registry',lambda _:registry())
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[], 'parser_version':'test','error':None})
    store=Store()
    for _ in range(4):sync.synchronize(store,None,max_batches=1,batch_size=2)
    assert len(store.tables['psp_cases'])==8
    assert len(store.tables['psp_documents'])==18
    assert store.checkpoint(REGISTRY_SCOPE)['remaining_cases']==0
    jobs=deepcopy(store.tables['psp_processing_jobs'])
    for _ in range(4):sync.synchronize(store,None,max_batches=1,batch_size=2)
    assert store.tables['psp_processing_jobs']==jobs
    assert all(t.startswith('psp_') for t in store.tables)


def test_store_sends_jobs_and_checkpoint_in_same_rpc_and_propagates_failure():
    r=registry();case=r['cases'][0]
    docs=[d for d in r['documents'] if d['case_id']==case['id']]
    payload=make_bundle([case],docs,scope_id=REGISTRY_SCOPE,category='registry',checkpoint={'last_case_id':case['id']},source_url=REGISTRY_URL,parser_version='test')
    rpc=Mock(side_effect=RuntimeError('synthetic DB rejection'))
    with pytest.raises(RuntimeError):FoundationStore(rpc,Mock()).apply(payload)
    assert rpc.call_count==1
    sent=rpc.call_args.args[1]['p_payload']
    assert sent['psp_coverage_scopes'][0]['checkpoint']=={'last_case_id':case['id']}
    assert 'psp_processing_jobs' in sent and 'psp_documents' in sent


def test_registry_document_coverage_excludes_individual_pn_but_keeps_extra_prints():
    sample=registry();case=sample['cases'][0]
    docs=[d for d in sample['documents'] if d['case_id']==case['id']]
    pn={'id':'pn:1056:document','case_id':case['id'],'document_kind':'written_amendment'}
    def check(known):
        payload=make_bundle([case],docs,scope_id=REGISTRY_SCOPE,category='registry',
            checkpoint={},source_url=REGISTRY_URL,parser_version='test',known_document_ids=known)
        return next(c for c in payload['psp_coverage_checks'] if c['scope_id']==case['id']+':documents')
    result=check(docs+[pn])
    assert result['status']=='verified'
    assert result['actual_count']==result['expected_count']==len(docs)
    extra={'id':'unexpected:print','case_id':case['id'],'document_kind':'print_document'}
    result=check(docs+[pn,extra])
    assert result['status']=='partial'
    assert result['actual_count']==len(docs)+1


def test_default_entry_point_does_no_network_or_db(monkeypatch,capsys):
    discover=Mock(side_effect=AssertionError('No network allowed'))
    monkeypatch.setattr(sync,'discover_registry',discover)
    assert sync.main([])==0
    assert json.loads(capsys.readouterr().out)['network'] is False
    discover.assert_not_called()
    with pytest.raises(RuntimeError,match='shared runner'):sync.main(['--apply'])


def test_agenda_alone_activates_old_closed_case_without_relevance(monkeypatch):
    sample=registry();case=sample['cases'][0]
    case['processing_scope']='metadata_only';case['lifecycle']='closed'
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(sample))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[], 'parser_version':'test','error':None})
    store=Store()
    store.tables['agenda_items']={'a':{'id':'a','print_no':case['print_no'],'events':{'event_date':'2026-09-24'}}}
    sync.synchronize(store,None,max_batches=1,batch_size=10)
    saved=store.tables['psp_cases'][case['id']]
    assert saved['processing_scope']=='active'
    assert saved['lifecycle']=='closed'  # Monitoring activation is not legal reopening.
    assert any(j.get('case_id')==case['id'] for j in store.tables['psp_processing_jobs'].values())


def test_unchanged_registry_does_not_rewrite_entities_but_document_change_is_seen(monkeypatch):
    sample=registry()
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(sample))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[], 'parser_version':'test','error':None})
    store=Store()
    sync.synchronize(store,None,batch_size=100)
    before=deepcopy(store.tables['psp_processing_jobs'])
    store.calls.clear()
    result=sync.synchronize(store,None,batch_size=100)
    assert result['registry_cases_processed']==0
    assert not any(p['psp_cases'] or p['psp_documents'] for p in store.calls)
    assert store.tables['psp_processing_jobs']==before
    changed=sample['documents'][0]
    changed['metadata_hash']='new-document-version'
    result=sync.synchronize(store,None,batch_size=100)
    assert result['registry_cases_processed']==1
    assert store.tables['psp_documents'][changed['id']]['metadata_hash']=='new-document-version'


def test_changing_head_cannot_starve_inventory_tail(monkeypatch):
    sample=registry()
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(sample))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[], 'parser_version':'test','error':None})
    store=Store()
    head=min(sample['cases'],key=lambda c:c['id'])
    for n in range(len(sample['cases'])):
        head['metadata_hash']=str(n)
        sync.synchronize(store,None,max_batches=1,batch_size=1)
    assert set(store.tables['psp_cases'])=={c['id'] for c in sample['cases']}


def test_missing_document_check_repaired_without_requeue_or_source_rewrite(monkeypatch):
    sample=registry()
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(sample))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:{'documents':[],'checkpoint':{},'source_complete':False,'observed_ids':[], 'parser_version':'test','error':None})
    store=Store();sync.synchronize(store,None,batch_size=100)
    scope=sample['cases'][0]['id']+':documents'
    store.tables['psp_coverage_checks']={k:v for k,v in store.tables['psp_coverage_checks'].items() if v['scope_id']!=scope}
    before=deepcopy(store.tables['psp_processing_jobs']);store.calls.clear()
    result=sync.synchronize(store,None,batch_size=100)
    assert result['registry_cases_processed']==1
    assert any(c['scope_id']==scope and c['status']=='verified' for c in store.tables['psp_coverage_checks'].values())
    assert store.tables['psp_processing_jobs']==before
    assert all(not p['psp_cases'] and not p['psp_documents'] and not p['psp_processing_jobs'] for p in store.calls)
