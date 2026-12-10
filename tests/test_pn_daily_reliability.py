from copy import deepcopy
from datetime import datetime,timezone
from types import SimpleNamespace
import hashlib
import pytest
from foundation_identity import document_version_id
from foundation_worker import Worker,Blocked
from interpretation_refresh import content_identity,content_admission,CONTENT_HOLD_PN,content_plan
from amendment_interpretation import amendment_content_analysis,CONTENT_VERSION
from test_foundation_worker import Memory
from test_pn_content_analysis import TEXT


def fixture(number=90001):
    a=dict(id=f'psp:10:sd:{number}',sd_no=str(number),period=10,case_id='psp:10:print:90',
           document_id=f'psp:10:sd:{number}:document',source_metadata={'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','outcomes':['preserved']})
    d=dict(id=a['document_id'],case_id=a['case_id'],metadata_hash='document-revision',document_kind='written_amendment',source_metadata={'source_url':a['source_metadata']['source_url']})
    raw='a'*64;media='application/pdf'
    v=dict(id=document_version_id(d['id'],media,raw),document_id=d['id'],content_sha256=raw,media_type=media,
           extraction_state='read',extracted_text=TEXT,metadata={'source_url':d['source_metadata']['source_url'],'input_version':d['metadata_hash']})
    return a,d,v


def test_content_identity_independent_of_complete_and_case_scope():
    a,d,v=fixture();a['source_metadata']['result_checks']={'committee':{'state':'BLOCKED'}}
    assert content_identity(d,v,[a])['amendment_id']==a['id']
    assert len(CONTENT_HOLD_PN)==43


@pytest.mark.parametrize('change,code',[
    ('hold','ROW_HOLD'),('ambiguous','PN_IDENTITY'),('case','PN_IDENTITY'),
    ('source','SOURCE_IDENTITY'),('version','VERSION_IDENTITY')])
def test_content_identity_rejects_real_conflicts(change,code):
    a,d,v=fixture();rows=[a];held=set()
    if change=='hold':held={a['id']}
    if change=='ambiguous':rows.append(deepcopy(a))
    if change=='case':a['case_id']='other'
    if change=='source':v['metadata']['source_url']='https://www.psp.cz/sqw/text/orig2.sqw?idd=2'
    if change=='version':v['id']='invented'
    with pytest.raises(ValueError,match=code):content_identity(d,v,rows,held=held)


def test_daily_content_worker_has_no_process_writes_and_does_not_downgrade():
    a,d,v=fixture();s=Memory();s.tables={'psp_amendments':{a['id']:a},'psp_documents':{d['id']:d},'psp_document_versions':{v['id']:v}}
    original=deepcopy(a)
    w=Worker(s,lambda _:pytest.fail('No HTTP'),follow_events=True)
    j=dict(id='daily',job_type='interpret_document',lease_owner='local',payload={'version_id':v['id'],'reason':'content_analysis_refresh','content_analysis_version':CONTENT_VERSION})
    w.interpret_document(j)
    assert set(s.commits[0]['p_payload'])=={'psp_document_versions'}
    assert s.tables['psp_amendments'][a['id']]==original
    saved=deepcopy(s.tables['psp_document_versions'][v['id']])
    saved['metadata']['content_analysis']['version']='earlier-source-validated-import'
    s.tables['psp_document_versions'][v['id']]=saved
    w.interpret_document(j)
    assert s.commits[-1]['p_payload']=={} and s.tables['psp_document_versions'][v['id']]==saved


def test_daily_pn2091_hold_cannot_be_published():
    a,d,v=fixture(2091);s=Memory();s.tables={'psp_amendments':{a['id']:a},'psp_documents':{d['id']:d},'psp_document_versions':{v['id']:v}}
    w=Worker(s,lambda _:pytest.fail('No GET'))
    with pytest.raises(Blocked,match='ROW_HOLD'):
        w.interpret_document(dict(payload={'version_id':v['id'],'reason':'content_analysis_refresh','content_analysis_version':CONTENT_VERSION}))
    assert not s.commits


def test_owner_content_admission_rejects_changed_cas_without_scope_change():
    from foundation_store import source_row
    from foundation_worker import link
    a,d,v=fixture();analysis=amendment_content_analysis(TEXT,v['metadata']['source_url'],v['id'],v['content_sha256'])
    ref=source_row(v['metadata']['source_url'],'document_content','test-parser','2026-11-19T00:00:00Z')
    ref['source_metadata']['content_sha256']=v['content_sha256']
    e=dict(amendment_id=a['id'],case_id=a['case_id'],document_id=d['id'],new_version={**v,'metadata':{**v['metadata'],'content_analysis':analysis}},
           content_sha256=v['content_sha256'],text_sha256=hashlib.sha256(TEXT.encode()).hexdigest(),analysis=analysis,source_reference_rows=[ref],source_link_rows=[link(ref,'document',d['id']),link(ref,'version',v['id'])])
    o=dict(amendment_id=a['id'],case_id=a['case_id'],document_id=d['id'],document_source=d['source_metadata'],document_metadata_hash=d['metadata_hash'],source_metadata=a['source_metadata'],sd_no=a['sd_no'],scope='needs_verification',PN_sha256='a'*64,document_sha256='b'*64)
    expected={k:o[k]for k in ('PN_sha256','document_sha256')}
    assert content_admission(e,o,expected)['case_scope_unchanged']=='needs_verification'
    bad=deepcopy(e);bad['source_link_rows'][0]['document_id']='other-document'
    with pytest.raises(ValueError,match='SOURCE_LINK'):content_admission(bad,o,expected)
    bad=deepcopy(e);bad['new_version']['metadata']['content_analysis']=deepcopy(bad['analysis'])
    bad['new_version']['metadata']['content_analysis']['summary']['text']='forged'
    with pytest.raises(ValueError,match='BINDING'):content_admission(bad,o,expected)
    o['PN_sha256']='c'*64
    with pytest.raises(ValueError,match='CAS'):content_admission(e,o,expected)


def test_old_extraction_gets_fourth_turn_even_with_new_pn_every_reselection():
    from foundation_watchdog import prioritize_current
    rows=[dict(id='new'+str(n),job_type='extract_document',document_id='d'+str(n))for n in range(8)]+[dict(id='PN2091',job_type='extract_document',document_id='old')]
    def read(q):
        if q.startswith('psp_documents?'):return [dict(id='d'+str(n),case_id='c',published_on='2026-11-18',first_detected_at='2026-11-18')for n in range(8)]+[dict(id='old',case_id='c',first_detected_at='2026-11-06')]
        if q.startswith('psp_amendments?'):return [dict(document_id='d'+str(n),submitted_on='2026-11-18')for n in range(8)]
        return [dict(id='c',psp_type='bill')]
    s=SimpleNamespace(read=read,regular_input_priority=True,current_priority_turn=0)
    for turn in range(4):
        s.current_priority_turn=turn
        chosen=prioritize_current(s,rows,[r['id']for r in rows],'2026-11-19T00:00:00Z',set())[0]
        assert chosen==('PN2091'if turn==3 else 'new0')


def test_metrics_do_not_confuse_pending_old_revision_with_missing_text():
    from foundation_report import pn_metrics
    jobs=[dict(document_id='d',state='pending',attempts=0,job_type='extract_document',enqueued_at='2026-11-01T00:00:00Z')]
    r=pn_metrics([dict(id='psp:10:sd:2091',document_id='d')],[dict(id='d',first_detected_at='2026-11-01T00:00:00Z')],
                 [dict(document_id='d',extraction_state='read',has_analysis=True)],jobs,now=datetime(2026,11,19,tzinfo=timezone.utc))
    assert r['pn_waiting_without_attempt']==1 and r['pn_without_text_waiting_without_attempt']==0
    assert r['pn_with_content_analysis']==1 and r['validated_content_blocked_admission']is None


def test_completed_job_overlay_mirrors_actual_rpc_no_reopening():
    from processing_queue import effective_jobs,make_job
    j=make_job('scope','document','PN2091','extract_document','revision')
    completed={**j,'state':'completed','attempts':1}
    assert effective_jobs({j['id']:completed},[j])[j['id']]==completed
    changed={**j,'input_version':'different'}
    with pytest.raises(ValueError,match='IDENTITY_CONFLICT'):effective_jobs({j['id']:completed},[changed])
    assert effective_jobs({},[j])[j['id']]['state']=='pending'


def test_raw_hash_revision_requires_actual_source_and_both_links():
    a,d,v=fixture();v['metadata']['input_version']=v['content_sha256']
    with pytest.raises(ValueError,match='REVISION'):content_identity(d,v,[a])
    refs=[dict(id='r',canonical_url=v['metadata']['source_url'],source_metadata=dict(content_sha256=v['content_sha256']))]
    links=[dict(source_id='r',document_id=d['id']),dict(source_id='r',version_id=v['id'])]
    assert content_identity(d,v,[a],source_references=refs,source_links=links)['version_id']==v['id']
    refs[0]['source_metadata']['content_sha256']='b'*64
    with pytest.raises(ValueError,match='REVISION'):content_identity(d,v,[a],source_references=refs,source_links=links)


def test_daily_schedule_prepares_content_for_needs_verification_without_activating_it():
    from interpretation_refresh import schedule
    a,d,v=fixture();writes=[]
    def read(q):
        if q.startswith('psp_cases?'):return [dict(id=a['case_id'],processing_scope='needs_verification')]
        if q.startswith('psp_documents?'):return [d]
        if q.startswith('psp_document_versions?'):
            assert 'extracted_text'not in q and 'select=*'not in q and ',metadata,'not in q
            return [dict(id=v['id'],document_id=d['id'],content_sha256=v['content_sha256'],extraction_state='read',source_url=v['metadata']['source_url'])]
        return []
    tasks=schedule(SimpleNamespace(read=read,apply=writes.append))
    assert len(tasks)==1 and set(writes[0])=={'psp_processing_jobs'}
    j=writes[0]['psp_processing_jobs'][0]
    assert j['payload']['reason']=='content_analysis_refresh'
    assert j['payload']['origin']=='regular_sync'
    # An old PN remains eligible in the installed historical-policy fallback.
    from foundation_history import current_ids
    assert j['id']in current_ids(SimpleNamespace(read=lambda q:[],regular_input_priority=True),[j],'2026-12-01T00:00:00Z')


def test_daily_extraction_to_content_publication_does_not_invoke_phase_review():
    # Explicit synthetic document for orchestration regression, not PN evidence.
    from io import BytesIO
    from docx import Document
    a,d,v=fixture();d['category']='proposals'
    b=BytesIO();word=Document();word.add_paragraph(TEXT);word.save(b)
    s=Memory();s.regular_input_priority=True
    s.tables={'psp_documents':{d['id']:d},'psp_amendments':{a['id']:a}}
    before=deepcopy(a);w=Worker(s,lambda _:SimpleNamespace(content=b.getvalue()),follow_events=True)
    w.started=w.clock();w.commit=lambda *args,**kw:pytest.fail('No case-wide phase reconciliation for source/content writes')
    current=dict(id='extract',scope_id='scope',job_type='extract_document',document_id=d['id'],
                 input_version=d['metadata_hash'],lease_owner='local',payload={'origin':'regular_sync'})
    w.extract_document(current)
    payload=s.commits[-1]['p_payload'];assert 'psp_amendments'not in payload
    tasks=payload['psp_processing_jobs'];assert len(tasks)==2
    content=next(j for j in tasks if j['payload'].get('content_analysis_version'))
    content['lease_owner']='local';w.interpret_document(content)
    assert s.tables['psp_document_versions'][content['payload']['version_id']]['metadata']['content_analysis']
    assert s.tables['psp_amendments'][a['id']]==before
