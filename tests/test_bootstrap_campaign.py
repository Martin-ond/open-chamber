from copy import deepcopy
import json
from pathlib import Path
import pytest
from bootstrap_campaign import choose
from datetime import datetime,timezone


@pytest.fixture(autouse=True)
def fixed_campaign_clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return datetime(2026,9,29,12,tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setattr('bootstrap_campaign.datetime',Clock)


def fixture():
    campaign=json.loads(Path('config/bootstrap-approved-20260928.json').read_text())
    snapshot={'psp_cases':[dict(id=c,processing_scope='active') for c in {d['case_id'] for d in campaign['documents']}],
        'psp_documents':[dict(**d,published_on='2026-09-01',source_metadata={}) for d in campaign['documents']],
        'psp_amendments':[],'psp_document_versions':[],
        'psp_processing_jobs':[dict(id=d['id']+':job',document_id=d['id'],job_type='extract_document',state='pending',available_at='2026-01-01T00:00:00Z') for d in campaign['documents']]}
    return snapshot,campaign


def test_approved_scope_caps_blockers_and_no_expansion():
    s,c=fixture();m,summary=choose(s,c)
    assert summary['total']==675 and summary['blocked']==2
    assert 1<=len(m['documents'])<=30
    assert len({d['case_id'] for d in m['documents']})<=8
    assert not {d['id'] for d in m['documents']} & set(c['excluded_blockers'])
    s['psp_documents'].append(dict(id='unapproved',case_id=c['documents'][0]['case_id']))
    assert choose(s,c)[0]==m


def test_backoff_no_runnable_is_not_content_complete():
    s,c=fixture()
    for j in s['psp_processing_jobs']:j.update(state='retry',available_at='2099-01-01T00:00:00Z')
    m,a=choose(s,c)
    assert not m['documents'] and a['runnable']==0 and len(a['incomplete'])==675


def test_evidence_or_policy_change_fails_closed():
    s,c=fixture();s['psp_documents'][0]['metadata_hash']='changed'
    with pytest.raises(ValueError,match='evidence changed'):choose(s,c)
    s,c=fixture();s['psp_cases'][0]['processing_scope']='metadata_only'
    with pytest.raises(ValueError,match='policy changed'):choose(s,c)


def test_new_blocker_stays_excluded_and_expiry_checked():
    s,c=fixture();m,_=choose(s,c);first=m['documents'][0]['id']
    next(j for j in s['psp_processing_jobs'] if j['document_id']==first)['state']='blocked'
    assert first not in {d['id'] for d in choose(s,c)[0]['documents']}
    c['expires_at']='2020-01-01T00:00:00+00:00'
    with pytest.raises(ValueError,match='expired'):choose(s,c)
