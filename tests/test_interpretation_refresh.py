from interpretation_refresh import schedule
import pytest


@pytest.mark.parametrize('heading',['DŮVODOVÁ ZPRÁVA','II. Odůvodnění navržených změn:','II. Odůvodnění navržené změny:','Odůvodnění návrhu','II. Zdůvodnění navržených změn:','II. Odůvodnění (Důvodová zpráva)'])
def test_review_rationale_heading_is_not_normative(heading):
    from amendment_interpretation import amendment_legal_interpretation
    text='V čl. 40 se slovo „jeden“ nahrazuje slovem „dva“.\n'+heading+'\nProvozovatel musí podle předkladatele získat povolení.'
    result=amendment_legal_interpretation(text,'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','v','a'*64)
    assert not result['review_reasons']
    assert all('povolení'not in q['quote']for q in result['proposed_instructions']+result['normative_statements'])
    assert result['limitations']['exhaustive_legal_opinion']is False


@pytest.mark.parametrize('instruction',['V čl. IV bodu 1 číslo „15“ nahradit číslem „6“.','1. Část třetí se vypouští.','V názvu návrhu zákona se za slovo „zákon“ vkládá slovo „nový“.','1. Výdaje kapitoly 317 se zvyšují o částku 100 Kč.','V kapitole 315 dochází ke snížení o částku 100 Kč.'])
def test_review_instruction_forms_keep_source_spans(instruction):
    from amendment_interpretation import amendment_legal_interpretation
    text=instruction+'\nOdůvodnění\nArgumentace předkladatele.'
    result=amendment_legal_interpretation(text,'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','v','a'*64)
    assert result['proposed_instructions']and not result['review_reasons']
    for q in result['proposed_instructions']:assert text[q['start']:q['end']]==q['quote']


def test_historical_attachment_needs_binary_and_both_existing_links():
    from interpretation_refresh import content_identity
    from foundation_identity import document_version_id
    primary='https://www.psp.cz/sqw/text/orig2.sqw?idd=100';attachment=primary+'1';aid='psp:10:sd:500';did=aid+':document';binary='a'*64
    doc={'id':did,'case_id':'psp:10:print:94','document_kind':'written_amendment','metadata_hash':'newer','source_metadata':{'source_url':primary}}
    v={'id':document_version_id(did,'application/pdf',binary),'document_id':did,'media_type':'application/pdf','content_sha256':binary,'extraction_state':'read','extracted_text':'Existing complete source','metadata':{'source_url':attachment,'input_version':'older'}}
    a={'id':aid,'case_id':doc['case_id'],'document_id':did,'period':10,'sd_no':500,'source_metadata':{'source_url':primary}}
    ref={'id':'ref','source_type':'document_content','canonical_url':attachment,'source_metadata':{'content_sha256':binary}}
    links=[{'source_id':'ref','version_id':v['id'],'relationship':'lists'},{'source_id':'ref','document_id':did,'relationship':'lists'}]
    with pytest.raises(ValueError,match='CONTENT_SOURCE_IDENTITY_STOP'):content_identity(doc,v,[a],historical_reading=True)
    with pytest.raises(ValueError,match='CONTENT_DOCUMENT_REVISION_STOP'):content_identity(doc,v,[a],source_references=[ref],source_links=links)
    assert content_identity(doc,v,[a],source_references=[ref],source_links=links,historical_reading=True)['source_url']==attachment
    assert v['metadata']['input_version']=='older'and doc['metadata_hash']=='newer'
    ref['source_metadata']['content_sha256']='b'*64
    with pytest.raises(ValueError,match='CONTENT_SOURCE_IDENTITY_STOP'):content_identity(doc,v,[a],source_references=[ref],source_links=links,historical_reading=True)

class Store:
    def __init__(self):self.jobs=[]
    def read(self,q):
        if q.startswith('psp_cases?'):return [{'id':'c'}]
        if q.startswith('psp_documents?'):return [{'id':'d','case_id':'c'}]
        if q.startswith('psp_document_versions?'):return [{'id':'v','document_id':'d','metadata':{},'extraction_state':'read'}]
        if q.startswith('psp_processing_jobs?'):return self.jobs
        raise AssertionError(q)
    def apply(self,p):self.jobs.extend(p['psp_processing_jobs'])

def test_refresh_is_existing_content_only_bounded_and_idempotent():
    store=Store();first=schedule(store,limit=1)
    assert len(first)==1 and len(store.jobs)==1
    assert store.jobs[0]['job_type']=='interpret_document'
    assert store.jobs[0]['payload']['version_id']=='v'
    assert schedule(store,limit=1)==[]
    store.jobs[0]['state']='completed';stamp=store.jobs[0]['enqueued_at']
    assert schedule(store,limit=1)==[] and store.jobs[0]['enqueued_at']==stamp


def test_mapping_upgrade_requires_explicit_case_and_does_not_reset_jobs():
    from amendment_interpretation import VERSION
    store=Store();original=store.read
    def read(q):
        rows=original(q)
        if q.startswith('psp_documents?'):rows[0]['category']='positions'
        if q.startswith('psp_document_versions?'):rows[0]['metadata']['interpreter_version']=VERSION
        return rows
    store.read=read
    assert schedule(store)==[]
    assert len(schedule(store,case_id='c'))==1
    assert store.jobs[0]['payload']['reason']=='procedure_mapping_upgrade'
    store.jobs[0]['state']='completed'
    assert schedule(store,case_id='c')==[]
