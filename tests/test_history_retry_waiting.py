"""Targeted regression of the actual empty-cycle retry and bounded source admission."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
import json
import pytest
import foundation_history as h
import foundation_history_retry as r
from test_foundation_history import dispatch_environment

NOW=h.instant('2026-11-01T20:09:27Z')


def record(delay=10):
    spec=dict(job_id='job',input_version='v',job_type='revalidate_document')
    row=dict(id='job',input_version='v',job_type='revalidate_document',state='retry',
             available_at=(NOW+timedelta(seconds=delay)).isoformat())
    witness=r.retry_witness([row],{'job':spec},set(),NOW,h.instant)
    return dict(state='WAITING',approved_jobs={'job':spec},retry_wait=witness,
                deferred=[],input_holds={},retained_valid=[]),row


@pytest.mark.parametrize('delay',[-3600,0,10,120])
def test_near_or_expired_retry_has_one_bounded_successor(delay):
    rec,row=record(delay)
    assert r.valid_retry_witness(rec,h.instant)
    assert r.retry_witness([row],rec['approved_jobs'],set(),NOW,h.instant,1) is None
    assert h.continuation_ready(rec,{},dict(execution_addendum_path=r.ADDENDUM))
    assert not h.continuation_ready(rec,{},dict(execution_addendum_path=h.PAYMENT_ADDENDUM))


@pytest.mark.parametrize('state',['blocked','completed','running'])
def test_hold_blocked_terminal_or_far_future_never_wakes(state):
    rec,row=record();row['state']=state
    assert r.retry_witness([row],rec['approved_jobs'],set(),NOW,h.instant) is None
    row['state']='retry'
    assert r.retry_witness([row],rec['approved_jobs'],{'job'},NOW,h.instant) is None
    assert record(121)[0]['retry_wait'] is None
    rec['state']='STOP';assert not r.valid_retry_witness(rec,h.instant)


def test_actual_controller_accepts_retry_but_all_fresh_guards_still_run(monkeypatch,tmp_path):
    p,rec,dispatch=dispatch_environment(monkeypatch,tmp_path)
    m=h.load_manifest(p);funded=h.execution_contract(m,p)
    p['execution_addendum_path']=r.ADDENDUM
    monkeypatch.setattr(h,'validate',Mock())
    monkeypatch.setattr(h,'execution_contract',lambda *a:funded)
    monkeypatch.setattr(h,'resume_budget',lambda *a,**k:funded)
    identity=next(iter(rec['approved_jobs']))
    rec.update(state='WAITING',completed_this_cycle=[],deferred=[],input_holds={},retained_valid=[],
               retry_wait=dict(job_id=identity,input_version=rec['approved_jobs'][identity]['input_version'],
                   available_at='2026-10-22T10:02:10Z',observed_at='2026-10-22T10:02:00Z',empty_cycles=1))
    (tmp_path/'foundation-history.json').write_text(json.dumps(rec),encoding='utf8')
    assert h.continue_once(json.dumps(p))['state']=='DISPATCH_ACKNOWLEDGED'
    dispatch.assert_called_once();h.verified_backup.assert_called_once();h.check_dispatch_leases.assert_called_once()
    dispatch.reset_mock();rec['retry_wait']=None
    (tmp_path/'foundation-history.json').write_text(json.dumps(rec),encoding='utf8')
    assert h.continue_once(json.dumps(p))['state']=='FINISHED';dispatch.assert_not_called()


def test_worker_wait_keeps_absolute_and_processing_reserves():
    rec,row=record(10);clock=[0.0];sleeps=[]
    history=SimpleNamespace(parent_retry_wait=rec['retry_wait'],approved=rec['approved_jobs'],deferred=set(),work_deadline=180)
    worker=SimpleNamespace(store=SimpleNamespace(one=lambda *a:row),seconds=100)
    def sleep(n):sleeps.append(n);clock[0]+=n
    r.wait_in_existing_worker(history,worker,lambda:clock[0],sleep,lambda:NOW.isoformat())
    assert sleeps==[10] and worker.seconds==90 and history.work_deadline==180
    clock[0]=0;sleeps.clear();worker.seconds=60
    r.wait_in_existing_worker(history,worker,lambda:clock[0],sleep,lambda:NOW.isoformat())
    assert not sleeps and worker.seconds==60


@pytest.mark.parametrize('status,url,body',[(403,'same',b'blocked'),(200,'other',b'PKdata'),(200,'same',b'<html>Access denied</html>'),(200,'same',b'')])
def test_http_success_alone_is_not_source_evidence(status,url,body):
    row=dict(id='job',job_type='extract_document',payload={'url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'})
    fetch=lambda _:SimpleNamespace(status_code=status,url=row['payload']['url'] if url=='same' else 'https://example.com',content=body)
    with pytest.raises(ValueError):r.source_evidence(row,fetch,NOW.isoformat())


def test_real_bounded_selector_readmits_then_uses_existing_claim_and_commit(monkeypatch):
    from test_history_bounded_execution import fixture,NOW as native_now
    from foundation_worker import Worker
    store,m,p,fetch=fixture(2);roots=m['conditional_source_validation_jobs'];allowed,held=roots
    identity=allowed['job_id'];url=store.tables['psp_documents'][allowed['document_id']]['source_metadata']['source_url']
    monkeypatch.setattr(r,'addendum',lambda:dict(source_retry_candidates=[dict(job_id=identity,url=url),dict(job_id=held['job_id'],url=url)]))
    p['execution_addendum_path']=r.ADDENDUM
    store.tables['psp_processing_jobs'][identity].update(state='retry',last_error_code='Timeout')
    hist=h.History(m,p,{s['job_id']:s for s in roots},[identity,held['job_id']],40,None,'backup')
    hist.input_holds={held['job_id']:{'reason':'input_revision_changed_before_claim'}}
    def get(url):return SimpleNamespace(content=fetch(url).content,status_code=200,url=url,headers={})
    worker=Worker(store,get,seconds=180,max_jobs=1,follow_events=True,now=lambda:native_now)
    hist.wrap(worker);result=worker.run(selector=hist.bounded_selector(store,worker.now),stop_on_technical=True)
    assert not result['technical_errors'] and identity in hist.completed
    assert store.claims==[identity] and held['job_id'] in hist.deferred
    assert hist.source_retry_attempted=={identity}
    assert len(hist.source_retry_evidence)==1


def test_waiting_cross_cycle_proof_does_not_allow_policy_or_head_drift(monkeypatch):
    from test_history_cross_cycle_jobs import evidence
    runs,parent,p,rec=evidence()
    monkeypatch.setattr(r,'addendum',lambda: {'parent_run': None})
    p['execution_addendum_path']=r.ADDENDUM
    proof=rec['continuation_preflight_proof'];proof['policy_sha256']=h.digest(p)
    identity='waiting-job';rec['approved_jobs']={identity:dict(input_version='v')}
    rec.update(state='WAITING',retry_wait=dict(job_id=identity,input_version='v',empty_cycles=1,
        observed_at=NOW.isoformat(),available_at=(NOW+timedelta(seconds=10)).isoformat()),deferred=[],input_holds={},retained_valid=[])
    rec['continuation_preflight_sha256']=h.digest(proof)
    assert h.admission_job_witness(rec,parent,p,runs+[parent])
    changed={**p,'execution_commit':'another-head'}
    with pytest.raises(ValueError,match='policy drift'):h.admission_job_witness(rec,parent,changed,runs+[parent])


