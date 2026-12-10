from datetime import datetime,timezone,timedelta
from foundation_watchdog import plan,plan_documents

NOW=datetime(2026,9,24,12,tzinfo=timezone.utc)


def cases():
    return [{'id':str(n),'processing_scope':'active','metadata_hash':str(n)} for n in range(4)]+[
        {'id':'closed','processing_scope':'metadata_only','metadata_hash':'x'}]


def test_watchdog_is_bounded_idempotent_and_never_backfills_closed_cases():
    first=plan(cases(),[],now=NOW,limit=2)
    second=plan(cases(),[],now=NOW+timedelta(minutes=10),limit=2)
    assert [j['id'] for j in first['jobs']]==[j['id'] for j in second['jobs']]
    assert first['due_count']==4 and first['deferred_count']==2
    continuation=plan(cases(),first['jobs'],now=NOW,limit=2)
    assert {j['case_id'] for j in continuation['jobs']}=={'2','3'}


def test_pending_retry_and_blocked_work_is_not_duplicated_and_fresh_work_is_skipped():
    jobs=[{'job_type':'discover_case','case_id':str(n),'state':state}
          for n,state in enumerate(['pending','retry','blocked'])]
    jobs.append({'job_type':'discover_case','case_id':'3','state':'completed','completed_at':NOW.isoformat()})
    assert plan(cases(),jobs,now=NOW)['jobs']==[]
    later=plan(cases(),jobs,now=NOW+timedelta(hours=25))
    assert [j['case_id'] for j in later['jobs']]==['3']

def test_schedule_preserves_blocked_stale_jobs_but_ignores_obsolete_pending(monkeypatch):
    from foundation_watchdog import schedule
    from types import SimpleNamespace
    from copy import deepcopy
    monkeypatch.setattr('interpretation_refresh.schedule',lambda *a,**k:[])
    rows=[dict(id='old',job_type='discover_case',case_id='0',state='pending',input_version='old',payload={}),
          dict(id='stop',job_type='discover_case',case_id='1',state='blocked',input_version='old',payload={})]
    before=deepcopy(rows);writes=[]
    def read(q):
        if q.startswith('psp_cases?'):return cases()[:2]
        if q.startswith('psp_processing_jobs?'):return rows
        return []
    schedule(SimpleNamespace(read=read,apply=writes.append),now=NOW)
    assert [j['case_id'] for j in writes[0]['psp_processing_jobs']]==['0']
    assert rows==before


def test_document_watchdog_checks_only_old_extracted_active_documents():
    docs=[{'id':str(n),'case_id':'0','metadata_hash':str(n)} for n in range(6)]
    jobs=[{'document_id':d['id'],'job_type':'extract_document','state':'completed',
           'completed_at':(NOW-timedelta(days=8)).isoformat()} for d in docs]
    jobs.append({'document_id':'0','job_type':'interpret_document','state':'blocked'})
    result=plan_documents(cases(),docs,jobs,now=NOW,limit=2)
    assert result['due_count']==6 and result['deferred_count']==4
    assert [j['document_id'] for j in result['jobs']]==['0','1']
    assert result['jobs'][0]['payload']['document_metadata_hash']=='0'
    assert plan_documents(cases(),docs,[],now=NOW)['jobs']==[]


def test_wrapper_is_revisited_after_discovery_even_when_extraction_is_blocked():
    docs=[{'id':'d','case_id':'0','metadata_hash':'h','source_metadata':{'document_url':'https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct=341&ct1=0'}}]
    jobs=[{'document_id':'d','job_type':'discover_document','state':'completed','completed_at':(NOW-timedelta(days=8)).isoformat()},
          {'document_id':'d','job_type':'extract_document','state':'blocked'},
          {'document_id':'d','job_type':'revalidate_document','state':'blocked'}]
    result=plan_documents(cases(),docs,jobs,now=NOW)
    assert len(result['jobs'])==1 and result['jobs'][0]['job_type']=='discover_document'
    assert plan_documents(cases(),docs,jobs+result['jobs'],now=NOW)['jobs']==[]
