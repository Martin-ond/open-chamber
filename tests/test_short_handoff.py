"""Offline replay of selected December 9 official source snippets."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import json

import pytest
import requests

import plenary_live as live
import short_collect as short
from foundation_store import PUBLICATIONS_SCOPE
from short_handoff import admit_publications
from runtime import DatabaseUnavailable

FIXTURE=json.loads((Path(__file__).parent/'fixtures'/'short-handoff-dec9.json').read_text(encoding='utf-8'))
NOW=datetime(2026,12,10,6,15,tzinfo=timezone.utc)

def response(url,html):
    value=requests.Response()
    value.url=url;value.status_code=200;value.encoding='utf-8';value._content=html.encode()
    return value


class PublicationStore:
    def __init__(self, no, ack=True):
        self.case={'id':'psp:10:print:'+no,'processing_scope':'active'} if no not in {'383','384'} else None
        self.docs=[]
        self.receipts=[]
        self.ack=ack

    def read(self,query):
        if query.startswith('psp_cases?'):
            return [self.case] if self.case else []
        if query.startswith('psp_documents?'):
            return self.docs
        assert query.startswith('psp_coverage_scopes?')
        return [{'id':PUBLICATIONS_SCOPE}]

    def apply(self,payload):
        self.receipts.append(deepcopy(payload))
        if not self.ack:
            return None
        for row in payload['psp_documents']:
            old=next((d for d in self.docs if d['id']==row['id']),None)
            if old is None:self.docs.append(row)
            else:old.update(row)
        if payload['psp_cases']:
            self.case=payload['psp_cases'][0]
        return sum(map(len,payload.values()))


@pytest.mark.parametrize('row',FIXTURE['publications'],ids=lambda row:row['reference'])
def test_exact_rss_publication_is_admitted_once(row):
    no,ref=row['print_no'],row['reference']
    store=PublicationStore(no)
    pending={ref:{'published_at':'2026-12-09T10:00:00+00:00'},no+'/99':{'published_at':'2026-12-09T10:00:00+00:00'}}
    history=response('',row['history'])
    assert admit_publications(store,no,history,pending,NOW.isoformat())=={ref}
    batch,=store.receipts
    assert 'psp_coverage_scopes' not in batch
    assert len(batch['psp_cases'])==(no in {'383','384'})
    assert batch['psp_documents'][0]['full_reference']==ref
    assert batch['psp_documents'][0]['published_at']==pending[ref]['published_at']
    assert batch['psp_processing_jobs'][0]['job_type']=='discover_document'
    assert admit_publications(store,no,history,pending,NOW.isoformat())=={ref}
    assert len(store.receipts)==1
    store.docs[0]['published_at']=None
    assert admit_publications(store,no,history,pending,NOW.isoformat())=={ref}
    assert set(store.receipts[-1]['psp_documents'][0])=={'id','published_precision','published_at','last_verified_at'}
    assert not store.receipts[-1]['psp_processing_jobs']


def test_pending_rss_survives_timeout_and_unknown_ack(monkeypatch):
    item=FIXTURE['publications'][0]
    no,ref=item['print_no'],item['reference']
    key='psp:10:print:'+ref
    state={'archive_pending':{},'publication_pending':{key:{'published_at':'2026-12-09T10:00:00+00:00'}},
           'history_due':{no:'2026-12-09T10:00:00+00:00'}}
    report={'checkpoint':state,'unverified':{}}
    def timeout(*_args,**_kwargs):
        raise requests.ConnectTimeout()
    monkeypatch.setattr(short.runtime,'source_get',timeout)
    short.perform_handoff('offline','fixture',short.choose_handoff(state,{no}),NOW,report,{})
    assert key in state['publication_pending']
    store=PublicationStore(no,ack=False)
    monkeypatch.setattr('short_handoff.publication_store',lambda *_:store)
    monkeypatch.setattr(short.runtime,'source_get',lambda url,**_:response(url,item['history']))
    with pytest.raises(DatabaseUnavailable) as stopped:
        short.perform_handoff('offline','fixture',short.choose_handoff(state,{no}),NOW,report,{})
    assert stopped.value.uncertain_write and key in state['publication_pending']
    store.ack=True
    short.perform_handoff('offline','fixture',short.choose_handoff(state,{no}),NOW,report,{})
    assert not state['publication_pending'] and not state['history_due']
    assert report['canonical_handoff']==[key]


@pytest.mark.parametrize('item',FIXTURE['registers'],ids=lambda row:row['sd_no'])
def test_registry_observation_requires_confirmed_foundation_handoff(monkeypatch,item):
    from foundation_content import discover_amendments
    no,sd=item['print_no'],item['sd_no']
    case={'id':'psp:10:print:'+no,'period':10}
    parsed=discover_amendments(item['html'],case,NOW.isoformat())
    assert parsed['complete'] and parsed['expected_ids']==['psp:10:sd:'+sd]
    state={'archive_pending':{sd:short.pn_observation(no,sd,'sd_zip',NOW)},'publication_pending':{},
           'registers':{}}
    report={'checkpoint':state,'unverified':{},'pn_observations':[],'registers_verified':[]}
    monkeypatch.setattr(short,'read_register',lambda _:item['html'])
    monkeypatch.setattr(short,'print_preimages',lambda *_:{})
    monkeypatch.setattr(short.pn,'upsert',lambda *_:None)
    monkeypatch.setattr(short.inventory,'confirm_html',lambda *_:None)
    monkeypatch.setattr(short.inventory,'confirm_register',lambda *_:None)
    confirmed=[]
    def admission(_api,_key,records,_deadline,*,admission_only,targets):
        assert admission_only and targets==set(parsed['expected_ids'])
        assert records['confirmed_registers']==[no]
        return {'confirmed_amendments':confirmed}
    monkeypatch.setattr('sync_foundation.continue_pn',admission)
    short.perform_handoff('offline','fixture',short.choose_handoff(state,{no}),NOW,report,{})
    assert state['archive_pending'][sd]['verification']=='registry_observed'
    assert report['registers_verified']==[no] and 'canonical_handoff' not in report
    resumed=deepcopy(state)
    report={'checkpoint':resumed,'unverified':{},'pn_observations':[],'registers_verified':[]}
    confirmed.extend(parsed['expected_ids'])
    short.perform_handoff('offline','fixture',short.choose_handoff(resumed,{no}),NOW,report,{})
    assert not resumed['archive_pending'] and report['canonical_handoff']==confirmed


def test_regular_oldest_turn_and_identity_protections():
    pending={'2682':short.pn_observation('199','2682','sd_zip',NOW),
             '2675':short.pn_observation('301','2675','sd_zip',NOW,attempted_at=NOW.timestamp()),
             '1776':short.pn_observation('300','1776','sd_zip',NOW)}
    old='psp:10:print:98/4'
    state={'archive_pending':pending,'publication_pending':{old:{'published_at':'2026-12-09T10:00:00+00:00'}},'handoff_turn':1}
    assert short.choose_handoff(state,{'199','301','300'})[1]=='2682'
    assert short.choose_handoff(state,{'199','301','300'})[1]==old
    assert '1776' in state['archive_pending']


@pytest.mark.parametrize('row,transcript_yes,official_yes,no',[
    (FIXTURE['votes'][0],83,83,64),(FIXTURE['votes'][1],130,131,0)])
def test_whole_bill_votes_use_official_tally(row,transcript_yes,official_yes,no):
    _,votes=live.decisions(row['transcript'],row,row['transcript_url'],NOW.isoformat())
    candidate,=votes
    meta=candidate['metadata']
    assert meta['yes']==transcript_yes and meta['outcome']=='adopted'
    assert live.is_final_bill_vote(meta)
    catalog={**meta,'occurred_on':row['day'],'list_url':row['vote_url']}
    assert live.corroborate_vote(candidate,catalog,'sha') is None
    official=response(row['vote_url'],row['vote'])
    result=live.verified_vote(candidate,official)['metadata']
    assert result['summary']=='Sněmovna návrh zákona schválila'
    assert (result['yes'],result['no'])==(official_yes,no)
    assert result['evidence'].get('transcript_tally')==(
        {'yes':transcript_yes,'no':no} if transcript_yes!=official_yes else None)
    conflict=deepcopy(candidate)
    conflict['metadata']['outcome']='rejected'
    with pytest.raises(ValueError,match='conflict'):
        live.verified_vote(conflict,official)
