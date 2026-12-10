from copy import deepcopy
import hashlib
import pytest
from dependency_assessment import assessed_role, preserve_assessed_sources, NON_BLOCKING
from phase_review import applicability, review, reconcile

PN={'id':'pn-y','sd_no':'Y','submitted_on':'2026-06-01','source_metadata':{}}
URL='https://www.psp.cz/eknih/2025ps/stenprot/source.htm'

def source(role, quote='Explicitly reviewed official subject'):
    return dict(venue='plenary',body_id='PSP',phase='plenary_vote',occurred_on='2026-09-01',
      covered_sd=[],scope_evidence=None,source_url=URL,
      dependency_assessment=dict(amendment_id='pn-y',venue='plenary',role=role,
        reason='Explicit applicability review',reviewed_at='2026-09-27',
        evidence=dict(source_url=URL,quote=quote,quote_sha256=hashlib.sha256(quote.encode()).hexdigest())))

@pytest.mark.parametrize('role',['DIRECT_RESULT_EVIDENCE','CONDITIONAL_DEPENDENCY','PROCEDURAL_REQUIRED',
                               'PRINT_ONLY','IRRELEVANT_TO_PN_CHECK','UNRESOLVED'])
def test_roles_are_not_outcomes_and_survive_reconciliation(role):
    s=source(role);pn=deepcopy(PN)
    pn['source_metadata']['result_checks']={'plenary':{'state':'PENDING PROCESSING','sources':{'event:x':s}}}
    rows=reconcile([pn],{}, {}, {},[],[],[],'2026-09-27')
    check=rows[0]['source_metadata']['result_checks']['plenary']
    assert check['sources']['event:x']==s
    assert ('event:x' not in check['required_sources'])==(role in NON_BLOCKING)
    assert check['state']=='BLOCKED'  # no work queued, but never pretend complete
    assert not rows[0]['source_metadata'].get('outcomes')

@pytest.mark.parametrize('quote',[
 'Nyní pozměňovací návrh D, sněmovní tisk 1436. Pokud tento návrh bude přijat, stane se nehlasovatným pozměňovací návrh pod písmenem B.',
 'Nejdříve pozměňovací návrh A, pokud bude schválen, je nehlasovatelný pozměňovací návrh B2.',
 'Pozměňovací návrh C5. Pokud bude tento pozměňovací návrh schválen, je nehlasovatelný pozměňovací návrh G2.'
])
def test_other_pn_conditional_dependency_is_retained(quote):
    s=source('CONDITIONAL_DEPENDENCY',quote)
    assert not s['covered_sd']  # directly voted amendment is not Y
    assert applicability(PN,'plenary',s)[0]!='excluded'
    assert preserve_assessed_sources(PN,'plenary',{}, {'event:x':s})['event:x']==s

def test_unproven_or_transferred_classification_cannot_exclude():
    s=source('PRINT_ONLY');s['dependency_assessment']['evidence']['quote']='tampered'
    assert assessed_role(PN,'plenary',s) is None
    assert applicability(PN,'plenary',s)[0]!='excluded'
    s=source('PRINT_ONLY');s['dependency_assessment']['amendment_id']='other-pn'
    assert assessed_role(PN,'plenary',s) is None

def test_removal_is_not_exhaustive_review_and_keeps_real_work():
    result=review(PN,'plenary',{'event:x':source('PRINT_ONLY')},{},inventory_complete=True,pending_jobs=['real-document-job'])
    assert result['required_sources']==[]
    assert result['state']=='PENDING PROCESSING'
    assert result['pending_jobs']==['real-document-job']
    assert not result['source_review_complete']
