"""Production g=87507: exact confirmed row, source hash and five-field diff."""
from copy import deepcopy
import json
from pathlib import Path
import pytest
from bootstrap_execution import digest
from foundation_pilot import LEGACY, FOUNDATION
from processing_evidence_audit import EvidenceAudit
from run_bootstrap import verify_integrity


def setup():
    fixture=json.loads((Path(__file__).parent/'fixtures/g87507-revalidation.json').read_text(encoding='utf8'))
    before={t:[] for t in {**LEGACY,**FOUNDATION}}
    before['psp_parliamentary_events']=[fixture['before']]
    before['psp_source_references']=[fixture['source']]
    before['psp_source_links']=[fixture['link']]
    job={**fixture['job'],'state':'pending'}
    before['psp_processing_jobs']=[job]
    campaign={'documents':[{'id':'doc','case_id':job['case_id']}]}
    audit=EvidenceAudit(before,campaign);audit.admit(job,before)
    source=deepcopy(fixture['source']);source['last_verified_at']=fixture['after']['last_verified_at']
    audit.fetched[source['canonical_url']]=source['source_metadata']['content_sha256']
    args={'p_job':job['id'],'p_payload':{'psp_parliamentary_events':[deepcopy(fixture['after'])],
          'psp_source_references':[source],'psp_source_links':[deepcopy(fixture['link'])]}}
    return before,campaign,audit,args


def confirm(before,audit,args):
    proofs=audit.prepare(args)
    after=deepcopy(before)
    after.update(deepcopy(args['p_payload']))
    after['psp_processing_jobs'][0]['state']='completed'
    audit.confirmed(proofs,{e['id']:e for e in after['psp_parliamentary_events']})
    return after


def test_actual_87507_revalidation_hash_chain_passes_without_print_link():
    before,campaign,audit,args=setup()
    assert digest(before['psp_parliamentary_events'][0])=='f1ac51093f1c0f339cb05a3802cd8f578c95d80bb395e9e9ec038898f3a97327'
    after=confirm(before,audit,args)
    assert all(verify_integrity(before,after,campaign,event_receipts=audit.receipts).values())
    proof=next(iter(audit.receipts.values()))['revalidations'][0]
    assert proof['before_sha256']!=proof['row_sha256'] and proof['rpc_confirmed']
    assert not after['psp_event_cases'] and not after['psp_amendments']


@pytest.mark.parametrize('mutation',['date','identity','type','outcome','suitability','citation','vote_id',
    'case','pn','value_to_null','source_hash','source_url','wrong_job','backward_time','first_detected',
    'unapproved_null','case_link'])
def test_semantic_or_unproven_update_fails_before_rpc(mutation):
    before,_,audit,args=setup();e=args['p_payload']['psp_parliamentary_events'][0];m=e['metadata']
    if mutation=='date':e['occurred_on']='2026-06-04'
    if mutation=='identity':e['id']='wrong'
    if mutation=='type':e['change_type']='lifecycle'
    if mutation=='outcome':m['outcome']='adopted'
    if mutation=='suitability':m['voting_suitability']['state']='VALID_FOR_PN_RESULT'
    if mutation=='citation':m['evidence']['quote']='different citation'
    if mutation=='vote_id':m['official_id']='vote:123'
    if mutation=='case':m['case_link']['state']='verified'
    if mutation=='pn':m['amendment_links']=[{'sd_no':1435}]
    if mutation=='value_to_null':audit.rows[e['id']]['metadata']['yes']=42
    if mutation=='source_hash':audit.fetched[next(iter(audit.fetched))]='0'*64
    if mutation=='source_url':m['evidence']['source_url']='https://www.psp.cz/other'
    if mutation=='wrong_job':args['p_job']='other'
    if mutation=='backward_time':e['last_verified_at']='2026-09-28T00:00:00+00:00'
    if mutation=='first_detected':
        # RPC preserves this field; a changed confirmed value still fails.
        proofs=audit.prepare(args);e['first_detected_at']='2026-09-28T00:00:00+00:00'
        with pytest.raises(ValueError):audit.confirmed(proofs,{e['id']:e})
        return
    if mutation=='unapproved_null':m['amendment_links']=None
    if mutation=='case_link':args['p_payload']['psp_event_cases']=[{'event_id':e['id'],'case_id':audit.case_id}]
    with pytest.raises(ValueError):audit.prepare(args)


@pytest.mark.parametrize('mutation',['missing_before','tampered_before','missing_receipt','wrong_job','source_hash',
    'source_link','case_link','event_document','final_row','parser','source_time'])
def test_revalidation_receipt_cannot_bypass_final_scope_guard(mutation):
    before,campaign,audit,args=setup();after=confirm(before,audit,args)
    envelope=next(iter(audit.receipts.values()));proof=envelope['revalidations'][0]
    if mutation=='missing_before':proof.pop('before_row')
    if mutation=='tampered_before':proof['before_sha256']='wrong'
    if mutation=='missing_receipt':audit.receipts.clear()
    if mutation=='wrong_job':proof['job_id']='wrong'
    if mutation=='source_hash':after['psp_source_references'][0]['source_metadata']['content_sha256']='wrong'
    if mutation=='source_link':after['psp_source_links']=[]
    if mutation=='case_link':after['psp_event_cases']=[{'event_id':proof['event_id'],'case_id':proof['case_id']}]
    if mutation=='event_document':after['psp_event_documents']=[{'event_id':proof['event_id'],'document_id':'other'}]
    if mutation=='final_row':after['psp_parliamentary_events'][0]['metadata']['outcome']='adopted'
    if mutation=='parser':after['psp_source_references'][0]['parser_version']='other'
    if mutation=='source_time':after['psp_source_references'][0]['last_verified_at']='2026-09-28T00:00:00+00:00'
    with pytest.raises(ValueError):verify_integrity(before,after,campaign,event_receipts=audit.receipts)


def test_repeated_revalidation_preserves_all_confirmed_steps():
    before,campaign,audit,args=setup();after=confirm(before,audit,args)
    args['p_payload']['psp_parliamentary_events'][0]['last_verified_at']='2026-09-29T05:37:00+00:00'
    after=confirm(after,audit,args)
    assert len(next(iter(audit.receipts.values()))['revalidations'])==2
    assert verify_integrity(before,after,campaign,event_receipts=audit.receipts)['unrelated_foundation_unchanged']


def test_null_handling_future_option_preserves_values_and_is_idempotent():
    # Proposed future RPC change: strip nulls from incoming metadata before
    # merging on UPDATE too. No migration or historical rewrite is performed.
    prior={'yes':42,'nested':{'known':True}}
    incoming={'yes':None,'vote_no':None}
    merge=lambda old,new:{**old,**{k:v for k,v in new.items() if v is not None}}
    result=merge(prior,incoming)
    assert result==prior and merge(result,incoming)==result
