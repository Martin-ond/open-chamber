import json
from copy import deepcopy
from types import SimpleNamespace
import hashlib
from pathlib import Path
import pytest
import requests
from legislative_evidence import resolve_transcript_link,transcript_link
from foundation_worker import Worker,DebateTranscriptUnavailable
from test_foundation_worker import Memory,NOW

URL='https://www.psp.cz/eknih/2025ps/stenprot/031schuz/31-3.html#q355'
CASE={'id':'psp:10:print:216','period':10,'print_no':'216','source_metadata':{}}
HTML='''<main><h1>Stenografický zápis 31. schůze, 24. září 2026</h1>
<a id="q358" name="q358"></a><div class="media-links"><a class="bqbs" href="bqbs/b16501001.htm"></a></div>
<b>10. Sněmovní tisk <a href="/sqw/historie.sqw?T=216&amp;O=10">216</a> – prvé čtení</b>
<a href="s031165.htm#r2">Speaker</a></main>'''


def test_exact_source_reanchor_is_deterministic_and_legacy_target_equal():
    before=deepcopy(CASE)
    target,proof=resolve_transcript_link(HTML,URL,CASE,'2026-09-24')
    assert target==transcript_link(HTML,URL.replace('q355','q358'))
    assert proof['resolved_index_url'].endswith('#q358') and proof['original_url']==URL
    assert proof['case_id']==CASE['id'] and CASE==before
    assert resolve_transcript_link(HTML,URL,CASE,'2026-09-24')==(target,proof)
    assert resolve_transcript_link(HTML,URL.replace('q355','q358'),CASE,'2026-09-24')==(target,None)


@pytest.mark.parametrize('fault',['date','period','print','duplicate_print','duplicate_anchor','missing_attachment','foreign_attachment','other_day_attachment','missing_year','foreign_index','existing_anchor'])
def test_uncertain_source_never_resolves(fault):
    h=HTML;c=deepcopy(CASE);url=URL;day='2026-09-24'
    if fault=='date':day='2026-09-23'
    if fault=='period':c['period']=9
    if fault=='print':c['print_no']='46'
    if fault=='duplicate_print':h=h.replace('</main>',h+'</main>')
    if fault=='duplicate_anchor':h=h.replace('</main>','<a id="q358"></a></main>')
    if fault=='missing_attachment':h=h.replace('class="bqbs"','class="speech"')
    if fault=='foreign_attachment':h=h.replace('bqbs/b16501001.htm','https://example.com/x.htm')
    if fault=='other_day_attachment':h=h.replace('bqbs/b16501001.htm','../032schuz/bqbs/b16501001.htm')
    if fault=='missing_year':h=h.replace('2026','')
    if fault=='foreign_index':url=url.replace('www.psp.cz','example.com')
    if fault=='existing_anchor':h=h.replace('<h1>','<a id="q355"></a><b>Other point</b><h1>')
    with pytest.raises(ValueError):resolve_transcript_link(h,url,c,day)


def test_unavailable_does_not_read_case_or_write_or_parse_day():
    store=Memory();store.tables['psp_cases']={CASE['id']:deepcopy(CASE)}
    store.prepare_transcript=lambda _:pytest.fail('No heavy preparation before source resolution')
    html=HTML.replace('class="bqbs"','class="speech"');before=deepcopy(store.tables)
    task=dict(id='j',case_id=CASE['id'],lease_owner='owner',payload=dict(url=URL,occurred_on='2026-09-24'))
    with pytest.raises(DebateTranscriptUnavailable):
        Worker(store,lambda _:SimpleNamespace(content=html.encode(),text=html),now=lambda:NOW).discover_debate(task)
    assert store.tables==before


def test_timeout_then_resume_preserves_job_and_records_exact_provenance():
    store=Memory();store.tables['psp_cases']={CASE['id']:deepcopy(CASE)}
    task=dict(id='j',case_id=CASE['id'],lease_owner='owner',payload=dict(url=URL,occurred_on='2026-09-24'))
    original=deepcopy(task);before=deepcopy(store.tables)
    def timeout(_):raise requests.Timeout('transport timeout')
    with pytest.raises(requests.Timeout):Worker(store,timeout,now=lambda:NOW).discover_debate(task)
    assert store.tables==before and task==original
    target,_=resolve_transcript_link(HTML,URL,CASE,'2026-09-24')
    body='<main><p>Sněmovní tisk 216 bez doloženého hlasování.</p></main>'
    calls=[];writes=[]
    def fetch(url):
        calls.append(url);s=HTML if url==URL else body
        assert url in (URL,target)
        return SimpleNamespace(content=s.encode(),text=s)
    worker=Worker(store,fetch,now=lambda:NOW)
    worker.phase_checks=lambda *args:[];worker.interpretation_coverage=lambda *args:{}
    worker.commit=lambda current,payload:writes.append(deepcopy(payload))
    worker.discover_debate(task);worker.discover_debate(task)
    assert writes[0]==writes[1] and task==original
    assert calls==[URL,target,URL,target]
    refs=writes[0]['psp_source_references'];assert len(refs)==1
    proof=refs[0]['source_metadata']['transcript_resolution']
    assert proof['job_id']=='j' and proof['index_content_sha256']==hashlib.sha256(HTML.encode()).hexdigest()
    assert refs[0]['source_metadata']['content_sha256']==hashlib.sha256(body.encode()).hexdigest()
    assert writes[0]['psp_amendments']==[] and writes[0]['psp_parliamentary_events']==[]
@pytest.mark.parametrize('print_no,old,new,file',[(216,355,358,'b16501001'),(279,362,365,'b16701101'),(285,320,323,'b14500901')])
def test_official_day_missing_anchor_preserves_exact_aggregate_identity(print_no,old,new,file):
    raw=(Path(__file__).parent/'fixtures/transcript-day-20260924.html').read_bytes()
    provenance=json.loads((Path(__file__).parents[1]/'data/fixture-provenance.json').read_text(encoding='utf-8'))
    assert hashlib.sha256(raw).hexdigest()==provenance['tests/fixtures/transcript-day-20260924.html']['fixture_sha256']
    html=raw.decode('cp1250');case={**CASE,'id':f'psp:10:print:{print_no}','print_no':str(print_no)}
    url=URL.replace('q355',f'q{old}')
    target,proof=resolve_transcript_link(html,url,case,'2026-09-24')
    assert target==transcript_link(html,url.replace(f'q{old}',f'q{new}'))
    assert target.endswith(f'/bqbs/{file}.htm') and proof['case_id']==case['id']
