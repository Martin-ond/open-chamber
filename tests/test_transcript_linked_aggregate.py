from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy
import hashlib
import pytest
import requests
from legislative_evidence import linked_transcript_aggregate
from foundation_events import transcript_votes
from foundation_worker import Worker,DebateTranscriptUnavailable
from test_foundation_worker import Memory,NOW

BASE='https://www.psp.cz/eknih/2025ps/stenprot/013schuz/'
INDEX=BASE+'13-1.html#q70';SPEECH=BASE+'s013042.htm';AGG=BASE+'bqbs/b04200401.htm'
CASE={'id':'psp:10:print:46','period':10,'print_no':'46','source_metadata':{}}
def fixture(name):
    raw=(Path(__file__).parent/'fixtures'/f'transcript-march-{name}.html').read_bytes()
    return SimpleNamespace(content=raw,text=raw.decode('cp1250'))
def resolve(overrides=None):
    data={INDEX:fixture('index'),SPEECH:fixture('speech'),AGG:fixture('aggregate')}
    data.update(overrides or {})
    calls=[]
    def fetch(url):calls.append(url);return data[url]
    result=linked_transcript_aggregate(data[INDEX].text,INDEX,CASE,'2026-03-24',fetch)
    return result,calls

def test_real_canonical_chain_and_original_parser_equivalence():
    (target,proof,body),calls=resolve()
    assert calls==[SPEECH,AGG] and target==AGG
    assert proof['part_identity']=='nbx=13-42-4-1'
    assert proof['speech_anchors']==['r1','r3','r5']
    assert proof['aggregate_content_sha256']==hashlib.sha256(body.content).hexdigest()
    before=transcript_votes(fixture('aggregate').text,CASE,AGG,NOW,'2026-03-24',known_sd={'1153','1491'})
    after=transcript_votes(body.text,CASE,target,NOW,'2026-03-24',known_sd={'1153','1491'})
    assert before==after and len(after)==1
    assert not any(e['metadata'].get('amendment_links') for e in after)

@pytest.mark.parametrize('file,old,new',[
    ('speech','T=46','T=47'),('speech','bqbs/b04200401.htm','../014schuz/bqbs/b04200401.htm'),
    ('speech','class="bqbs"','class="other"'),('speech','id="r3"','id="other"'),
    ('aggregate','nbx=13-42-4-1','nbx=14-42-4-1'),('aggregate','nbx=13-42-4-1','nbx=13-42-5-1'),
    ('aggregate','tisk 46','tisk 47'),('aggregate','../13-1.html','../13-2.html'),
    ('index','T=46','T=47'),('index','O=10','O=9'),
])
def test_wrong_identity_or_missing_chain_denied(file,old,new):
    r=fixture(file);assert old in r.text
    r.text=r.text.replace(old,new);r.content=r.text.encode()
    with pytest.raises(ValueError):resolve({{'index':INDEX,'speech':SPEECH,'aggregate':AGG}[file]:r})

def test_ambiguous_link_denied():
    r=fixture('speech');r.text=r.text.replace('class="bqbs"','class="bqbs"')+'<a class="bqbs" href="bqbs/b04200401.htm"></a>'
    # Put duplicate inside the canonical content root.
    r.text=fixture('speech').text.replace('<div class="media-links">','<div class="media-links"><a class="bqbs" href="bqbs/b04200401.htm"></a>')
    with pytest.raises(ValueError):resolve({SPEECH:r})

VERSIONS=[
 ('12902eda090810f04dcf9b69ffbaefee83b477887593b8290466e2c63e817e1e','debate-input-v2:6c22c76930c12f7e37f546613eee86dbc2be4422847858b3e38240486dfcaf5b'),
 ('525da41de7ddb02284f0f9c8f81850445665aa93199ab55b185d41fc882ee7dc','debate-input:39385e976f6b55491d07318e20c7ecabe6f0531a624998d02e6d97ea52dadc24'),
 ('bf32ddd120996442e1d680aa60b2b9958d713a121b2eb279ea0a477dca5b516c','debate-input:ecf4a8d1ac50fd00d68dae901b188739e01e29f95a6e8bb73de126f6f6a18ac6')]

@pytest.mark.parametrize('identity,revision',VERSIONS)
def test_each_revision_timeout_resume_and_receipt_input_preserved(identity,revision):
    store=Memory();store.tables['psp_cases']={CASE['id']:deepcopy(CASE)}
    task={'id':'psp:job:'+identity,'job_type':'discover_debate','case_id':CASE['id'],'input_version':revision,'attempts':9,
          'payload':{'url':INDEX,'occurred_on':'2026-03-24','state_entered_at':'unchanged'}}
    initial=deepcopy(task);writes=[];calls=[]
    def fetch(url):
        calls.append(url)
        if url==SPEECH:raise requests.Timeout('source timeout')
        return fixture('index')
    worker=Worker(store,fetch,now=lambda:NOW)
    worker.commit=lambda j,p:writes.append(deepcopy(p))
    with pytest.raises(requests.Timeout):worker.discover_debate(task)
    assert not writes and task==initial
    data={INDEX:fixture('index'),SPEECH:fixture('speech'),AGG:fixture('aggregate')}
    # Voting proof fetch is kept offline; actual parser/guard remains authoritative.
    def ready(url):
        calls.append(url)
        if url in data:return data[url]
        raise requests.Timeout('unavailable voting record')
    worker.fetch=ready
    # Worker.get delegates through fetch; fixture has one procedural vote.
    worker.get=ready
    worker.phase_checks=lambda *args:[];worker.interpretation_coverage=lambda *args:{}
    worker.discover_debate(task);worker.discover_debate(task)
    assert writes[0]==writes[1] and task==initial
    proof=next(r['source_metadata']['transcript_resolution'] for r in writes[0]['psp_source_references'] if 'transcript_resolution' in r['source_metadata'])
    assert proof['job_id']==task['id'] and proof['input_version']==revision
    assert proof['index_content_sha256']==hashlib.sha256(data[INDEX].content).hexdigest()
    from processing_input import source_inputs,processing_input
    sources=source_inputs(writes[0]['psp_source_references'])
    assert {s['canonical_url'] for s in sources}=={INDEX,SPEECH,AGG}
    assert processing_input(task,sources,CASE['id'])['input_version']==revision

def test_changed_source_hash_not_reused():
    (_,a,_),_=resolve();r=fixture('aggregate');r.content+=b'\n';r.text+='\n'
    (_,b,_),_=resolve({AGG:r})
    assert a['aggregate_content_sha256']!=b['aggregate_content_sha256']
