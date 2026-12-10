from copy import deepcopy
from types import SimpleNamespace
import pytest
from bootstrap_execution import digest
from foundation_content import event
from foundation_store import source_row
from foundation_worker import link
from foundation_pilot import LEGACY, FOUNDATION
from processing_evidence_audit import EvidenceAudit
from run_bootstrap import verify_integrity

URL='https://www.psp.cz/eknih/2025ps/stenprot/024schuz/bqbs/b10202902.htm'
CASE='psp:10:print:153'
NOW='2026-09-28T23:53:52.583353+00:00'


def setup():
    before={t:[] for t in {**LEGACY,**FOUNDATION}}
    job=dict(id='approved-transcript-job',case_id=CASE,document_id=None,job_type='discover_debate',
             input_version='transcript-revision',payload={'url':URL},state='pending')
    before['psp_processing_jobs']=[job]
    campaign={'documents':[{'id':'doc','case_id':CASE}]}
    audit=EvidenceAudit(before,campaign);audit.admit(job,before)
    audit.fetched_source(URL,SimpleNamespace(content=b'official transcript',text='<p>Transcript</p>'))
    e=event(10,'vote:87902','vote',NOW,body_id='PSP',on='2026-06-24',evidence={
        'source_url':URL,'vote_url':'https://www.psp.cz/sqw/hlasy.sqw?g=87902',
        'quote':'Jedná se o hlasování číslo 61, ze 106 přihlášených pro 105, proti 0, zdržel 1.'})
    e['metadata'].update(vote_no=61,meeting_no=24,outcome='adopted',amendment_link_state='unverified',
        voting_suitability={'state':'PROCEDURAL_ONLY'},
        case_link={'state':'unverified','case_id':CASE,'basis':'formal_agenda_heading'})
    ref=source_row(URL,'plenary_transcript','parser-1',NOW)
    payload={'psp_parliamentary_events':[e],'psp_source_references':[ref],
             'psp_source_links':[{**link(ref,'event',e['id']),'evidence':deepcopy(e['metadata']['evidence'])}]}
    args={'p_job':job['id'],'p_payload':payload}
    return before,campaign,audit,args


def confirmed(before,audit,args):
    proofs=audit.prepare(args)
    after=deepcopy(before)
    for table,rows in args['p_payload'].items():after[table]=deepcopy(rows)
    after['psp_processing_jobs'][0]['state']='completed'
    audit.confirmed(proofs,{e['id']:e for e in after['psp_parliamentary_events']})
    return after


def test_87902_unlinked_procedural_event_has_exact_job_source_receipt():
    before,campaign,audit,args=setup()
    after=confirmed(before,audit,args)
    assert all(verify_integrity(before,after,campaign,event_receipts=audit.receipts).values())
    assert not after['psp_event_cases'] and not after['psp_amendments']
    e=after['psp_parliamentary_events'][0]
    assert e['id']=='psp:event:3ca715e3b85fc52da30b150f2482a93831ee4cd4c606efd9f68d0b2cce096559'
    assert e['metadata']['amendment_link_state']=='unverified'


@pytest.mark.parametrize('mutation',['no_receipt','different_row','missing_source','missing_link','wrong_job','wrong_case','wrong_input','injected_link'])
def test_invalid_persisted_chain_rejected(mutation):
    before,campaign,audit,args=setup();after=confirmed(before,audit,args)
    proof=next(iter(audit.receipts.values()))
    if mutation=='no_receipt':audit.receipts.clear()
    if mutation=='different_row':after['psp_parliamentary_events'][0]['metadata']['outcome']='rejected'
    if mutation=='missing_source':after['psp_source_references']=[]
    if mutation=='missing_link':after['psp_source_links']=[]
    if mutation=='wrong_job':proof['job_id']='other'
    if mutation=='wrong_case':after['psp_processing_jobs'][0]['case_id']='psp:10:print:144'
    if mutation=='wrong_input':after['psp_processing_jobs'][0]['payload']['url']='https://www.psp.cz/unrelated'
    if mutation=='injected_link':after['psp_event_cases']=[{'event_id':proof['event_id'],'case_id':CASE}]
    with pytest.raises(ValueError):verify_integrity(before,after,campaign,event_receipts=audit.receipts)


@pytest.mark.parametrize('mutation',['wrong_rpc_job','wrong_event_case','wrong_source','missing_link','wrong_type','fake_print_link'])
def test_bad_provenance_fails_before_rpc(mutation):
    _,_,audit,args=setup();p=args['p_payload'];e=p['psp_parliamentary_events'][0]
    if mutation=='wrong_rpc_job':args['p_job']='other'
    if mutation=='wrong_event_case':e['metadata']['case_link']['case_id']='psp:10:print:144'
    if mutation=='wrong_source':e['metadata']['evidence']['source_url']='https://www.psp.cz/unrelated'
    if mutation=='missing_link':p['psp_source_links']=[]
    if mutation=='wrong_type':e['change_type']='document_publication'
    if mutation=='fake_print_link':p['psp_event_cases']=[{'event_id':e['id'],'case_id':CASE}]
    with pytest.raises(ValueError):audit.prepare(args)


def test_verified_print_link_still_passes_with_job_source_chain():
    before,campaign,audit,args=setup();e=args['p_payload']['psp_parliamentary_events'][0]
    e['metadata']['case_link']['state']='verified'
    args['p_payload']['psp_event_cases']=[{'event_id':e['id'],'case_id':CASE}]
    after=confirmed(before,audit,args)
    assert verify_integrity(before,after,campaign,event_receipts=audit.receipts)['unrelated_foundation_unchanged']


def test_fake_link_cannot_bypass_empty_receipts():
    before,campaign,audit,args=setup();after=confirmed(before,audit,args)
    after['psp_event_cases']=[{'event_id':after['psp_parliamentary_events'][0]['id'],'case_id':CASE}]
    with pytest.raises(ValueError):verify_integrity(before,after,campaign,event_receipts={})


def test_scope_does_not_allow_admission_from_other_case():
    before,_,audit,args=setup()
    job=deepcopy(before['psp_processing_jobs'][0]);job['case_id']='psp:10:print:144'
    with pytest.raises(ValueError):audit.admit(job,before)


def test_only_confirmed_rpc_generates_receipt():
    from bootstrap_io import CachedStore
    before,_,audit,args=setup()
    class API:
        def rpc(self,*_):return False
    store=CachedStore(API());store.evidence_audit=audit
    with pytest.raises(RuntimeError,match='not confirmed'):store.call('psp_apply_processing_delta',args)
    assert not audit.receipts


def test_valid_receipt_is_checkpointed_after_confirmed_rpc():
    from bootstrap_io import CachedStore
    _,_,audit,args=setup()
    e=args['p_payload']['psp_parliamentary_events'][0]
    class API:
        def rpc(self,*_):return True
        def read(self,*_):return [deepcopy(e)]
    store=CachedStore(API());store.evidence_audit=audit
    checkpoints=[]
    store.checkpoint=lambda _:checkpoints.append(deepcopy(audit.receipts))
    store.call('psp_apply_processing_delta',args)
    assert checkpoints[0][e['id']]['row_sha256']==digest(e)


def test_changed_job_input_cannot_be_readmitted_as_evidence():
    before,_,audit,_=setup()
    job=deepcopy(before['psp_processing_jobs'][0]);job['payload']['url']='https://www.psp.cz/other'
    with pytest.raises(ValueError,match='durable job'):audit.admit(job,before)


def test_completed_job_cannot_be_readmitted():
    before,_,audit,_=setup()
    before['psp_processing_jobs'][0]['state']='completed'
    with pytest.raises(ValueError,match='runnable'):audit.admit(before['psp_processing_jobs'][0],before)
