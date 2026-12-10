"""Real ST14/3 index fixture; producer -> unchanged guard -> confirmed RPC."""
from copy import deepcopy
import hashlib
from pathlib import Path
from types import SimpleNamespace
import pytest
from foundation_worker import Worker
from foundation_pilot import LEGACY,FOUNDATION
from processing_evidence_audit import EvidenceAudit
from bootstrap_io import CachedStore

URL='https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct=14&ct1=3'
CASE='psp:10:print:14'
DOC=CASE+':document:3'
NOW='2026-10-03T07:00:00+00:00'


def produce(direct=False):
    url='https://www.psp.cz/sqw/text/orig2.sqw?idd=280803' if direct else URL
    body=(Path(__file__).parent/'fixtures/foundation/st14-3-publication.html').read_bytes()
    response=SimpleNamespace(content=body,text=body.decode('utf-8'))
    doc=dict(id=DOC,case_id=CASE,document_kind='print_document',full_reference='14/3',title='Usneseni',
             published_on='2026-10-01',published_at=None,source_metadata={'document_url':url})
    current=dict(id='approved-document-job',document_id=DOC,case_id=None,job_type='discover_document',
                 input_version='registry-revision',scope_id='registry',payload={},state='pending')
    before={t:[] for t in {**LEGACY,**FOUNDATION}}
    before['psp_documents']=[doc];before['psp_cases']=[dict(id=CASE,period=10)]
    before['psp_processing_jobs']=[current]
    audit=EvidenceAudit(before,{'documents':[{'id':DOC,'case_id':CASE}]});audit.admit(current,before)
    requests=[]
    def fetch(target):
        assert target==url;requests.append(target);audit.fetched_source(target,response);return response
    store=SimpleNamespace(one=lambda table,identity:next(r for r in before[table] if r['id']==identity),
                          rows=lambda table,field,value:[r for r in before[table] if r.get(field)==value])
    worker=Worker(store,fetch,now=lambda:NOW)
    payloads=[];worker.commit=lambda job,payload:payloads.append(deepcopy(payload))
    worker.discover_document(current)
    return audit,dict(p_job=current['id'],p_payload=payloads[0]),body,requests


@pytest.mark.parametrize('direct',[False,True])
def test_publication_producer_exact_chain_guard_pass_and_stable_identity(direct):
    audit,args,body,requests=produce(direct)
    payload=args['p_payload'];e=payload['psp_parliamentary_events'][0]
    assert e['id']=='psp:event:8e5c249d324fffcab0aaee842be59d30d6756247d9468ccf8882e1230f961775'
    ref=payload['psp_source_references'][0]
    assert ref['source_metadata']['content_sha256']==hashlib.sha256(body).hexdigest()
    event_link=next(l for l in payload['psp_source_links'] if l.get('event_id'))
    assert event_link['evidence']==e['metadata']['evidence'] and event_link['evidence']
    assert payload['psp_event_cases']==[dict(event_id=e['id'],case_id=CASE)]
    assert len(requests)==1 and not payload.get('psp_amendments')
    calls=[];persisted={}
    class API:
        def rpc(self,name,value):
            calls.append(name)
            for table,rows in value['p_payload'].items():
                for row in rows:
                    key=row.get('id') or repr(sorted(row.items()));persisted[(table,key)]=deepcopy(row)
            return True
        def read(self,*_):return [deepcopy(e)]
    store=CachedStore(API());store.evidence_audit=audit;store.checkpoint=lambda _:None
    store.call('psp_apply_processing_v2',args)
    cardinality=len(persisted)
    store.call('psp_apply_processing_v2',args)
    assert len(persisted)==cardinality and len(audit.receipts)==1
    assert calls==['psp_apply_processing_v2']*2
    _,again,_,_=produce(direct)
    assert again==args


@pytest.mark.parametrize('mutation',['empty_evidence','wrong_source','wrong_job','wrong_hash'])
def test_invalid_publication_chain_fails_before_rpc(mutation):
    audit,args,_,_=produce();p=args['p_payload']
    if mutation=='empty_evidence':next(l for l in p['psp_source_links'] if l.get('event_id'))['evidence']={}
    if mutation=='wrong_source':p['psp_parliamentary_events'][0]['metadata']['evidence']['source_url']='https://www.psp.cz/unrelated'
    if mutation=='wrong_job':args['p_job']='unapproved'
    if mutation=='wrong_hash':p['psp_source_references'][0]['source_metadata']['content_sha256']='0'*64
    class API:
        def rpc(self,*_):raise AssertionError('RPC must not be called')
    store=CachedStore(API());store.evidence_audit=audit
    with pytest.raises(ValueError):store.call('psp_apply_processing_v2',args)
    assert not audit.receipts
