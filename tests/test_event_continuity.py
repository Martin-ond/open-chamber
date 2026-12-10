from copy import deepcopy
import hashlib
from types import SimpleNamespace
import pytest
from bootstrap_execution import digest
from foundation_content import event
from foundation_store import source_row
from foundation_worker import link, INTERPRETER
from foundation_pilot import LEGACY, FOUNDATION
from processing_evidence_audit import EvidenceAudit, verified_new_events
from event_continuity import expected_result

CASE='psp:10:print:58';DOC=CASE+':document:3'
HISTORY='https://www.psp.cz/sqw/historie.sqw?o=10&t=58'
URL='https://www.psp.cz/sqw/text/orig2.sqw?idd=280887'
NOW='2026-10-03T12:35:15+00:00'


class Store:
    def __init__(self,data):self.data=data
    def rows(self,t,k,v):return deepcopy([r for r in self.data[t] if r.get(k)==v])
    def one(self,t,i):
        rows=self.rows(t,'id',i)
        assert len(rows)==1
        return rows[0]


def setup():
    before={t:[] for t in {**LEGACY,**FOUNDATION}}
    before['psp_cases']=[dict(id=CASE,source_metadata={'history_url':HISTORY})]
    doc=dict(id=DOC,case_id=CASE,category='positions',document_kind='print_document')
    before['psp_documents']=[doc]
    text='24. USNESENÍ ze dne 30. 9. 2026. B1 (SD 1731) B1 doporučující'
    v=dict(id='canonical-version',document_id=DOC,content_sha256=hashlib.sha256(b'official PDF').hexdigest(),
           extraction_state='read',extracted_text=text,metadata={'source_url':URL})
    before['psp_document_versions']=[v]
    before['psp_amendments']=[dict(id='pn',case_id=CASE,sd_no='1731')]
    ref=source_row(URL,'document_content','foundation-content-1',NOW)
    ref['source_metadata']['content_sha256']=v['content_sha256']
    before['psp_source_references']=[ref];before['psp_source_links']=[link(ref,'version',v['id'])]
    create=dict(id='creator',case_id=CASE,document_id=None,job_type='discover_case',input_version='registry',payload={},state='pending')
    consumer=dict(id='consumer',case_id=None,document_id=DOC,job_type='reconstruct_result_document',
                  input_version='result-revision',payload={'version_id':v['id'],'result_only':True},state='pending')
    before['psp_processing_jobs']=[create,consumer]
    campaign={'documents':[doc]};data=deepcopy(before);store=Store(data)
    audit=EvidenceAudit(before,campaign);audit.admit(create,data,store)
    body=b'official history exact bytes'
    audit.fetched_source(HISTORY,SimpleNamespace(content=body,text='history'))
    e=event(10,DOC,'guarantor_position',NOW,body_id='psp:body-page:4600',body_name='Výbor pro životní prostředí',
            evidence={'source_url':HISTORY,'quote':'Výbor vydal usnesení jako sněmovní tisk 58/3.'})
    source=source_row(HISTORY,'case_history','foundation-content-1',NOW)
    source['source_metadata']['content_sha256']=hashlib.sha256(body).hexdigest()
    payload={'psp_parliamentary_events':[e],'psp_source_references':[source],
        'psp_source_links':[{**link(source,'event',e['id']),'evidence':deepcopy(e['metadata']['evidence'])}],
        'psp_event_cases':[dict(event_id=e['id'],case_id=CASE)],
        'psp_event_documents':[dict(event_id=e['id'],document_id=DOC,relationship='output')]}
    proof=audit.prepare({'p_job':create['id'],'p_payload':payload})
    for table,rows in payload.items():data[table].extend(deepcopy(rows))
    audit.confirmed(proof,{e['id']:e})
    return before,campaign,data,store,audit,consumer,e


def update(data,store,audit,job,e):
    from committee_document_evidence import parse
    audit.admit(job,data,store)
    v=store.one('psp_document_versions',job['payload']['version_id'])
    doc=store.one('psp_documents',job['document_id'])
    prior=store.one('psp_parliamentary_events',e['id'])
    _,_,outcomes=parse(store,doc,v,[prior])
    proposed=expected_result(prior,outcomes,INTERPRETER)
    return {'p_job':job['id'],'p_payload':{'psp_parliamentary_events':[proposed]}}


def apply(data,audit,args):
    proofs=audit.prepare(args)
    row=deepcopy(args['p_payload']['psp_parliamentary_events'][0])
    data['psp_parliamentary_events']=[row]
    audit.confirmed(proofs,{row['id']:row})


def test_st58_create_then_sequential_result_updates_and_idempotent_replay():
    before,campaign,data,store,audit,job,e=setup()
    root_hash=audit.receipts[e['id']]['row_sha256']
    args=update(data,store,audit,job,e);apply(data,audit,args)
    first=digest(data['psp_parliamentary_events'][0])
    apply(data,audit,update(data,store,audit,job,e))
    proof=audit.receipts[e['id']]
    assert proof['row_sha256']==root_hash
    assert proof['updates'][0]['before_sha256']==root_hash
    assert proof['updates'][1]['before_sha256']==proof['updates'][0]['row_sha256']==first
    assert proof['updates'][1]['row_sha256']==first
    assert verified_new_events(before,data,{CASE},audit.receipts)=={e['id']}
    assert len(data['psp_parliamentary_events'])==1
    assert len(data['psp_source_links'])==2


@pytest.mark.parametrize('fault',['stale','wrong_case','wrong_source','wrong_event','conflict','missing_version_link','wrong_job'])
def test_bad_continuation_fails_before_rpc(fault):
    _,_,data,store,audit,job,e=setup();args=update(data,store,audit,job,e)
    if fault=='stale':audit.receipts[e['id']]['row_sha256']='wrong'
    if fault=='wrong_case':data['psp_documents'][0]['case_id']='other'
    if fault=='wrong_source':data['psp_source_references'][0]['source_metadata']['content_sha256']='wrong'
    if fault=='wrong_event':args['p_payload']['psp_parliamentary_events'][0]['id']='other-event'
    if fault=='conflict':args['p_payload']['psp_parliamentary_events'][0]['metadata']['amendment_results'][0]['state']='committee_recommends_reject'
    if fault=='missing_version_link':data['psp_source_links']=[r for r in data['psp_source_links'] if not r.get('version_id')]
    if fault=='wrong_job':args['p_job']='not-admitted'
    with pytest.raises((ValueError,AssertionError)):audit.prepare(args)
    assert not audit.receipts[e['id']].get('updates')


@pytest.mark.parametrize('fault',['before_hash','after_hash','source','job','result','final_row'])
def test_final_guard_checks_each_confirmed_step(fault):
    before,_,data,store,audit,job,e=setup();apply(data,audit,update(data,store,audit,job,e))
    step=audit.receipts[e['id']]['updates'][0]
    if fault=='before_hash':step['before_sha256']='wrong'
    if fault=='after_hash':step['row_sha256']='wrong'
    if fault=='source':data['psp_source_references'][0]['source_metadata']['content_sha256']='wrong'
    if fault=='job':step['job_id']='other'
    if fault=='result':step['after_row']['metadata']['amendment_results']=[]
    if fault=='final_row':data['psp_parliamentary_events'][0]['occurred_on']='2000-01-01'
    with pytest.raises(ValueError):verified_new_events(before,data,{CASE},audit.receipts)


def test_interruption_before_confirmation_does_not_advance_baseline():
    before,campaign,data,store,audit,job,e=setup();args=update(data,store,audit,job,e)
    original=deepcopy(audit.receipts);audit.prepare(args)
    assert audit.receipts==original
    apply(data,audit,args)
    # A new window uses the durable canonical event and existing scoped contract,
    # never an unconfirmed in-memory receipt from the interrupted process.
    resumed=EvidenceAudit(data,campaign);resumed.admit(job,data,store)
    assert not resumed.receipts
    assert resumed.prepare(update(data,store,resumed,job,e))==[]


def test_confirmation_mismatch_cannot_advance_receipt():
    _,_,data,store,audit,job,e=setup();args=update(data,store,audit,job,e);proofs=audit.prepare(args)
    bad=deepcopy(args['p_payload']['psp_parliamentary_events'][0]);bad['body_id']='other'
    with pytest.raises(ValueError):audit.confirmed(proofs,{e['id']:bad})
    assert not audit.receipts[e['id']].get('updates')


@pytest.mark.parametrize('fault',['text','version_hash','case_link','version_link','stale_store'])
def test_exact_source_and_baseline_are_required(fault):
    before,_,data,store,audit,job,e=setup()
    args=update(data,store,audit,job,e)
    if fault=='stale_store':
        data['psp_parliamentary_events'][0]['metadata']['unexpected']='changed'
        with pytest.raises(ValueError):audit.prepare(args)
        return
    apply(data,audit,args)
    if fault=='text':data['psp_document_versions'][0]['extracted_text']+=' altered'
    if fault=='version_hash':data['psp_document_versions'][0]['content_sha256']='changed'
    if fault=='case_link':data['psp_event_cases'][0]['case_id']='other'
    if fault=='version_link':data['psp_source_links'][0]['version_id']='other'
    with pytest.raises(ValueError):verified_new_events(before,data,{CASE},audit.receipts)


def test_create_result_revalidation_result_preserves_entire_chain():
    before,_,data,store,audit,job,e=setup()
    apply(data,audit,update(data,store,audit,job,e))
    creator=data['psp_processing_jobs'][0]
    audit.admit(creator,data,store)
    audit.fetched_source(HISTORY,SimpleNamespace(content=b'official history exact bytes'))
    current=deepcopy(data['psp_parliamentary_events'][0])
    current['last_verified_at']='2026-10-03T12:36:00+00:00'
    source=data['psp_source_references'][1]
    args={'p_job':creator['id'],'p_payload':{'psp_parliamentary_events':[current],
        'psp_source_references':[source],'psp_source_links':[data['psp_source_links'][1]],
        'psp_event_cases':deepcopy(data['psp_event_cases'])}}
    apply(data,audit,args)
    apply(data,audit,update(data,store,audit,job,e))
    assert len(audit.receipts[e['id']]['updates'])==3
    assert verified_new_events(before,data,{CASE},audit.receipts)=={e['id']}
