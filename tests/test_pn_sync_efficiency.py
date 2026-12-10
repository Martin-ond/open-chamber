"""Offline replays of the two expensive paths in controls 195 and 196."""
from copy import deepcopy
import json
from time import perf_counter
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
import requests

import pn_inventory
import runtime
from bootstrap_io import CachedStore
from foundation_content import content_complete
from foundation_worker import Store


def test_register_replay_preserves_zip_and_html_only_changes():
    registers = {str(n) for n in range(1,38)}
    changed = {'2','7','11','17','22','29','35'}  # seven ZIP discrepancies by print
    html_only = '13'  # a revised attachment invisible in the old ZIP
    new_print = '38'  # central HTML sees it before export
    registers.add(new_print)
    rows = {n: (n.encode() * 2048) for n in registers}
    started = perf_counter()
    before = pn_inventory.ordered_prints(registers,changed,lambda _:0)
    before_bytes = sum(len(rows[n]) for n in before)
    before_ms = (perf_counter()-started)*1000
    checked = {n:0 for n in registers}
    captures = set()
    started = perf_counter()
    first = pn_inventory.scheduled_prints(registers,changed,checked.__getitem__,current={new_print})
    assert len(first)==12
    assert changed | {new_print} <= set(first)
    assert html_only not in first
    attempted = list(first)
    for n in first:
        checked[n]=1
    # Unchanged or delayed ZIP cannot suppress eventual HTML coverage.
    for turn in range(2,9):
        scheduled = pn_inventory.scheduled_prints(registers,[],checked.__getitem__)
        attempted.extend(scheduled)
        for n in scheduled:
            checked[n]=turn
    captures.update(n for n in attempted if n in changed | {html_only,new_print})
    assert captures==changed | {html_only,new_print}
    assert set(attempted)==registers
    after_ms = (perf_counter()-started)*1000
    print(dict(registers_old=len(before), registers_first_pass=len(first),
               rotating_requests_eight_passes=len(attempted), first_pass_bytes=sum(len(rows[n]) for n in first),
               old_pass_bytes=before_bytes, old_ms=round(before_ms,3), eight_passes_ms=round(after_ms,3),
               observed_changes=len(captures)))
    # An interrupted urgent read remains owed, alongside rotating coverage.
    assert '7' in pn_inventory.scheduled_prints(registers,[],checked.__getitem__,
                                               pending={'7':{'first_deferred_at':0}})


class VersionFixture:
    def __init__(self):
        self.rows = {f'doc:{i}':{'id':f'v:{i}','document_id':f'doc:{i}',
                                'extraction_state':'read' if i%2 else 'pending',
                                'metadata':{'source_urls':[f'https://www.psp.cz/part/{i}'],
                                            'historical_analysis':'x'*27500}}
                     for i in range(24)}
        self.http = 0
        self.bytes = 0
        self.fail = False

    def request(self,url,*,params,headers,**kwargs):
        self.http += 1
        query = dict(params)
        selected = query['document_id'][4:-1].replace('"','').split(',')
        records = [deepcopy(self.rows[doc]) for doc in selected]
        if 'source_urls:metadata->source_urls' in query['select']:
            for row in records:
                metadata = row.pop('metadata')
                row.update(source_urls=metadata.get('source_urls'),source_url=metadata.get('source_url'))
        # A project may cap responses below the requested page size.
        offset = query['offset']
        page = records[offset:offset+min(query['limit'],7)]
        body = json.dumps(page).encode()
        self.bytes += len(body)
        response = requests.Response()
        response.status_code = 200
        response._content = body
        if headers.get('Prefer')=='count=exact' and page:
            response.headers.update({'Content-Range':f'{offset}-{offset+len(page)-1}/{len(records)}',
                                     'Preference-Applied':'count=exact'})
        return response

    def rpc(self,name,args):
        if self.fail:raise requests.Timeout('unknown RPC outcome')
        self.http += 1
        for row in args['p_payload']['psp_document_versions']:
            self.rows[row['document_id']]=deepcopy(row)
        return True


def test_coverage_replay_preserves_evidence_and_reduces_requests(monkeypatch):
    def replay(compact):
        fixture = VersionFixture()
        monkeypatch.setattr(runtime.requests,'get',fixture.request)
        read = lambda q:runtime.get_all('https://db.invalid','offline',q,count_scoped=compact)
        store = CachedStore(SimpleNamespace(read=read,rpc=fixture.rpc)) if compact else Store(fixture.rpc,read)
        store.daily_version_reads=compact
        documents = {doc:{'source_metadata':{'required_parts':[{'url':row['metadata']['source_urls'][0]}]}}
                     for doc,row in fixture.rows.items()}
        checkpoints=[]
        started = perf_counter()
        for i in range(24):
            versions = store.content_versions(documents)
            doc = f'doc:{i}'
            updated = deepcopy(fixture.rows[doc])
            updated['extraction_state']='read'
            # Overlay the version in the same way as content_coverage().
            versions[doc].append(updated)
            checkpoints.append({d for d,doc_row in documents.items() if content_complete(doc_row,versions[d])})
            store.rpc('psp_apply_processing_v2',{'p_job':str(i),'p_owner':'local',
                      'p_payload':{'psp_document_versions':[updated]}})
        return checkpoints,(fixture.http,fixture.bytes,round((perf_counter()-started)*1000,3))

    before,old = replay(False)
    after,new = replay(True)
    assert after==before and len(after[-1])==24
    assert new[0] < old[0] and new[1] < old[1]*.03
    print(dict(coverage_rpc_and_get_before=old,coverage_rpc_and_get_after=new,
               identical_evidence_checkpoints=len(after),verified_documents=len(after[-1])))


def test_failed_rpc_discards_coverage_projection(monkeypatch):
    fixture=VersionFixture()
    monkeypatch.setattr(runtime.requests,'get',fixture.request)
    store=CachedStore(SimpleNamespace(read=lambda q:runtime.get_all('https://db.invalid','offline',q,count_scoped=True),
                                      rpc=fixture.rpc))
    store.daily_version_reads=True
    store.content_versions(['doc:0','doc:1'])
    fixture.fail=True
    with pytest.raises(requests.Timeout):
        store.rpc('psp_apply_processing_v2',{'p_payload':{'psp_document_versions':[fixture.rows['doc:0']]}})
    assert not store._coverage_versions
    fixture.rows['doc:0']['metadata']['source_urls']=[]
    fixture.rows['doc:0']['extraction_state']='read'
    assert not content_complete({'source_metadata':{'required_parts':[{'url':'https://www.psp.cz/part/0'}]}},
                                store.content_versions(['doc:0'])['doc:0'])


def test_collect_connect_failure_yields_without_immediate_retry(monkeypatch):
    monkeypatch.setattr(runtime,'_daily_budget',SimpleNamespace(stage='legislative_enrich'))
    monkeypatch.setattr(runtime,'_stage_deadline',None)
    monkeypatch.setattr(runtime,'_requests',0)
    attempts=[]
    def connection_failure(url,**kwargs):
        attempts.append(url)
        raise requests.ConnectTimeout()
    monkeypatch.setattr(runtime,'source_request',connection_failure)
    for n in ('21','22','23'):
        with pytest.raises(runtime.SourceUnavailable):
            runtime.regular_source_request(f'https://www.psp.cz/sqw/ppn.sqw?o=10&ct={n}')
    assert len(attempts)==len(set(attempts))==3


@pytest.mark.parametrize('expires',[False,True])
def test_document_publication_batches_only_confirmed_ready_inputs(monkeypatch,expires):
    import run_sync
    import sync_foundation
    import sync_thematic_relevance

    monkeypatch.setattr(runtime,'_regular_active',True)
    clock=[0]
    monkeypatch.setattr(run_sync,'time',SimpleNamespace(monotonic=lambda:clock[0]))
    monkeypatch.setattr(runtime,'_stage_deadline',120)
    monkeypatch.setattr(runtime,'regular_check',lambda:None)
    monkeypatch.setattr(runtime,'stage_progress',lambda:{})
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    batches=[]
    def advance(api,key,progress,deadline,*,on_ready):
        progress['foundation']={'ready_documents':[]}
        for i in [1,2,2,3,4,5,6]:
            on_ready(str(i))
        if expires:clock[0]=120
        return progress['foundation']
    def publish(api,key,documents):
        batches.append(tuple(documents))
        return {'pn_assessed':len(documents),'ready_entities':[('amendment',n) for n in documents]}
    monkeypatch.setattr(sync_foundation,'continue_pn',advance)
    monkeypatch.setattr(sync_thematic_relevance,'publish_ready_content',publish)
    result=run_sync.process_daily_documents(queued_only=True)
    if expires:
        assert batches==[('1','2','3','4')]
        assert result['foundation']['thematic']['pn_assessed']==4
        assert result['resume_pending']==['pn_documents']
    else:
        assert batches==[('1','2','3','4'),('5','6')]
        assert result['foundation']['thematic']['pn_assessed']==6
        assert result['resume_pending']==[]


def test_agenda_registers_get_time_before_backlog_and_quiet_audit_still_rotates():
    pending = {str(n):{'first_deferred_at':0} for n in range(1,21)}
    routine = {str(n) for n in range(21,27)}
    active = {'30','31'}
    central = set(pending) | routine | active
    plan = pn_inventory.scheduled_prints(central,[],lambda n:100 if n in active else 0,
        current=active,pending=pending,canonical_pending=pending)
    assert plan[:4]==['30','1','31','21']
    assert len(plan)==len(set(plan))==26
    assert set(pending) <= set(plan)
    assert len(set(plan) & routine)==4


def test_scoped_pagination_disables_early_exit_on_inconsistent_header(monkeypatch):
    fixture=VersionFixture()
    calls=[]
    def pages(url,**kwargs):
        response=fixture.request(url,**kwargs)
        calls.append(dict(kwargs['params'])['offset'])
        if len(calls)==1:response.headers['Content-Range']='0-999/1000'
        return response
    monkeypatch.setattr(runtime.requests,'get',pages)
    result=runtime.get_all('https://db.invalid','offline',
        'psp_document_versions?select=id,document_id&document_id=in.(doc:0,doc:1)',
        count_scoped=True)
    assert [row['document_id'] for row in result]==['doc:0','doc:1']
    assert calls==[0,2]
