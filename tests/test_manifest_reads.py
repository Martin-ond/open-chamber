"""Lazy planning must preserve payloads, admission proofs and snapshot races."""
from copy import deepcopy
import pytest
from light_snapshot import DeferredTextRow, capture, processing_view
from result_work import manifest, RESULT_DOCUMENT
from result_local_work import metadata_only_document
from test_result_completion import snapshot, campaign, NOW
from test_light_snapshot import API


def deferred(s):
    result=deepcopy(s);reads=[]
    for index,row in enumerate(result['psp_document_versions']):
        text=row['extracted_text'];identity=row['id']
        def load(i=identity,t=text):reads.append(i);return {'extracted_text':t}
        result['psp_document_versions'][index]=DeferredTextRow({k:v for k,v in row.items() if k!='extracted_text'},load)
    return result,reads


def test_exact_full_plan_and_pending_admission_inputs():
    s=snapshot();expected=manifest(s,campaign(s),NOW)
    s['psp_processing_jobs']=deepcopy(expected['new_jobs'])
    expected=manifest(s,campaign(s),NOW)
    lazy,reads=deferred(s)
    actual=manifest(lazy,campaign(lazy),NOW)
    assert actual==expected
    for job in actual['runnable']:
        assert metadata_only_document(job,lazy)==metadata_only_document(job,s)
    assert reads


def test_irrelevant_completed_text_not_fetched_and_new_context_kept():
    s=snapshot()
    # A new document has no result consumer; it must remain in coverage while
    # its text is not needed for any emitted payload or positions diagnosis.
    doc=deepcopy(s['psp_documents'][0]);doc.update(id='unused',category='other',document_kind='print_document')
    row=deepcopy(s['psp_document_versions'][0]);row.update(id='unused-v',document_id='unused')
    row['metadata'].pop('result_reconstruction_deferred',None)
    s['psp_documents'].append(doc);s['psp_document_versions'].append(row)
    expected=manifest(s,campaign(s),NOW)
    lazy,reads=deferred(s);actual=manifest(lazy,campaign(lazy),NOW)
    assert actual==expected and 'unused-v' not in reads
    assert all('source_context' in j['payload'] for j in actual['new_jobs'] if j['job_type']==RESULT_DOCUMENT)
    assert any(d['id']=='unused' for d in lazy['psp_documents'])


def test_prefetch_does_not_load_other_document_categories():
    api=API();doc=deepcopy(api.tables['psp_documents'][0]);doc.update(id='other',category='unrelated')
    api.tables['psp_documents'][0]['category']='positions';api.tables['psp_documents'].append(doc)
    row=deepcopy(api.tables['psp_document_versions'][0]);row.update(id='other-version',document_id='other',extracted_text='large other text')
    api.tables['psp_document_versions'].append(row)
    s=capture(api);view=processing_view(s,api)
    version=next(v for v in view['psp_document_versions'] if v['document_id']!='other')
    version.get('extracted_text')
    assert not any(k[1]=='other-version' for k in s.content_cache)
    other=next(v for v in view['psp_document_versions'] if v['document_id']=='other')
    assert other.get('extracted_text')=='large other text'
    assert api.text_reads==2


def test_text_changed_between_snapshot_and_lazy_read_rejected():
    api=API();s=capture(api);view=processing_view(s,api)
    api.tables['psp_document_versions'][0]['extracted_text']='changed after snapshot'
    with pytest.raises(ValueError,match='changed after snapshot'):
        view['psp_document_versions'][0].get('extracted_text')


def test_changed_receipt_after_refresh_does_not_reuse_old_text():
    api=API();before=capture(api);processing_view(before,api)['psp_document_versions'][0].get('extracted_text')
    api.tables['psp_document_versions'][0]['extracted_text']='new official content'
    after=capture(api,before)
    assert processing_view(after,api)['psp_document_versions'][0].get('extracted_text')=='new official content'
    assert api.full # Final targeted heavy verification remains mandatory.
