import json
from copy import deepcopy
from pathlib import Path
import pytest
from amendment_interpretation import procedure_map
from procedural_mapping import cross_document_map
from foundation_events import committee_recommendations
from foundation_worker import Worker
from test_foundation_worker import Memory,NOW

FIXTURE=Path(__file__).parent/'fixtures/interpretation/st246-cross-document.json'


@pytest.mark.parametrize('label',['B1 (SD 1731)','B1. SD 1731','B1 – SD 1731','B1: SD 1731','B 1. SD 1731'])
def test_exact_typographic_variants(label):
    m=procedure_map(label,{'1731'},'https://www.psp.cz/source','v')
    assert m['B1']['sd_no']=='1731' and m['B1']['identity_quote']==label.rstrip(')')


def inputs():
    f=json.loads(FIXTURE.read_text(encoding='utf8'))
    pn=[{'id':'pn'+sd,'sd_no':sd,'case_id':f['documents'][0]['case_id'],
         'submitted_on':'2026-09-10','source_metadata':{'result_checks':{'committee':{}}}} for sd in ('1731','1733')]
    return f,pn


def mapping(f,pn):
    return cross_document_map(f['documents'][1],f['versions'][1],f['event'],f['documents'][0],f['versions'][0],pn)


def test_official_st246_identity_to_committee_results():
    f,pn=inputs();m=mapping(f,pn)
    assert {k:v['sd_no'] for k,v in m.items()}=={'B1':'1731','B2':'1733'}
    results=committee_recommendations(f['versions'][1]['extracted_text'],{'1731','1733'},
         f['versions'][1]['metadata']['source_url'],f['event']['body_id'],m)
    assert len(results)==2 and {r['state'] for r in results}=={'committee_recommends_reject'}
    for r in results:
        chain=r['evidence']['procedure']
        assert chain['definition_sha256']==f['versions'][0]['content_sha256']
        assert chain['result_sha256']==f['versions'][1]['content_sha256']
        assert chain['reference_quote']=='podle sněmovního tisku 246/2'
        assert r['occurred_on']=='2026-09-17'


@pytest.mark.parametrize('fault',['case','body','phase','reference','future_definition','prior_to_pn','date_conflict'])
def test_cross_document_scope_fails_closed(fault):
    f,pn=inputs()
    if fault=='case':f['documents'][0]['case_id']='another-case'
    if fault=='body':f['event']['body_name']='Rozpočtový výbor'
    if fault=='phase':f['versions'][1]['extracted_text']=f['versions'][1]['extracted_text'].replace('po druhém čtení','po prvním čtení')
    if fault=='reference':f['versions'][1]['extracted_text']=f['versions'][1]['extracted_text'].replace('246/2','246/9')
    if fault=='future_definition':f['versions'][0]['extracted_text']=f['versions'][0]['extracted_text'].replace('11. září 2026','21. září 2026')
    if fault=='prior_to_pn':
        for p in pn:p['submitted_on']='2026-09-20'
    if fault=='date_conflict':f['event']['occurred_on']='2026-09-01'
    assert mapping(f,pn)=={}


def test_ambiguous_label_never_resolves_even_if_one_sd_unknown():
    assert procedure_map('B1. SD 1731\nB1: SD 9999',{'1731'},'url')=={}
    assert procedure_map('B1: SD 9999\nB1. SD 1731',{'1731'},'url')=={}
    external=procedure_map('B1. SD 1731',{'1731'},'url')
    assert committee_recommendations('B1. SD 9999\nB1 nedoporučující',{'1731'},'url','body',external)==[]


def test_definition_from_different_committee_is_not_joined():
    f,pn=inputs()
    assert cross_document_map(f['documents'][1],f['versions'][1],f['event'],
        f['documents'][0],f['versions'][0],pn,['another-body'])=={}


def test_worker_preserves_chain_and_phase_separation():
    f,pn=inputs();store=Memory();doc=f['documents'][1];v=f['versions'][1]
    store.tables={'psp_documents':{d['id']:d for d in f['documents']},
        'psp_document_versions':{v['id']:v for v in f['versions']},
        'psp_amendments':{p['id']:p for p in pn},
        'psp_parliamentary_events':{f['event']['id']:f['event']},
        'psp_event_documents':{'r':{'document_id':doc['id'],'event_id':f['event']['id'],'relationship':'output'}}}
    worker=Worker(store,lambda _:pytest.fail('no fetch'),now=lambda:NOW,follow_events=True)
    task={'id':'test','scope_id':'scope','document_id':doc['id'],'lease_owner':'owner','payload':{'version_id':v['id']}}
    worker.interpret_document(task)
    for p in store.tables['psp_amendments'].values():
        assert p['source_metadata']['result_checks']['committee']['state']=='VERIFIED RESULT'
        assert {o['venue'] for o in p['source_metadata']['outcomes']}=={'committee'}
    assert len(store.tables['psp_source_links'])==1
    prior=deepcopy(store.tables['psp_amendments'])
    worker.interpret_document(task)
    assert store.tables['psp_amendments']==prior
