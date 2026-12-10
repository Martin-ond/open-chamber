from copy import deepcopy
from pathlib import Path
import json
import pytest
from pn_coverage import disposition,search_inventory,search_url
from pn_coverage import retry_disposition
from processing_contract import case_completion,document_scope
from phase_review import future_phase_from_registry,result_inventory_complete
from procedural_mapping import transcript_definition_map
from conditional_reconstruction import candidate_rules,reconstruct_available
from amendment_interpretation import procedure_map
from foundation_events import transcript_votes

NOW='2026-09-28T00:00:00Z'
CASE=dict(id='psp:10:print:173',period=10,print_no='173',processing_scope='active',lifecycle='open',last_verified_at=NOW)


def test_missing_table_unknown_not_zero_and_interpellation_not_applicable():
    found=dict(complete=False,expected_ids=None,reason='missing_or_ambiguous_pn_table')
    c=disposition(found,CASE,NOW,'https://www.psp.cz/sqw/historie.sqw?t=173',b'html')
    assert c['classification']=='DENOMINATOR_UNKNOWN' and c['checked_at']==NOW
    assert disposition(found,{**CASE,'psp_type':'Písemná interpelace'},NOW,'url',b'html')['classification']=='PRINT_TYPE_NOT_APPLICABLE'
    assert not search_inventory('<div id="main-content"><div class="search-results"></div></div>',CASE,search_url(CASE))['complete']


def test_zero_only_from_complete_table():
    assert disposition(dict(complete=True,expected_ids=[]),CASE,NOW,'url',b'x')['classification']=='DENOMINATOR_VERIFIED_ZERO'
    assert disposition(dict(complete=False,expected_ids=None),CASE,NOW,'url',b'x',search_error='ReadTimeout')['independent_search']['classification']=='FETCH_FAILED'


def test_legacy_retry_closure_needs_committed_unknown_evidence():
    task=dict(job_type='discover_case',state='retry',last_error_code='ValueError',enqueued_at='2026-09-27T23:00:00Z',payload=dict(state_entered_at=NOW))
    coverage=dict(id='check',status='unverified',source_complete=False,expected_count=None,checked_at='2026-09-27T23:59:59Z')
    assert retry_disposition(task,CASE,coverage)['classification']=='DENOMINATOR_UNKNOWN'
    assert not retry_disposition(task,CASE,coverage,amendment_count=1)
    assert not retry_disposition(task,CASE,{**coverage,'status':'verified'})
    assert not retry_disposition({**task,'last_error_code':'ReadTimeout'},CASE,coverage)
    assert not retry_disposition(task,CASE,{**coverage,'checked_at':'2026-09-27T20:00:00Z'})


def test_scoped_search_rejects_other_print_and_ambiguous_empty_results():
    html='''<div id="main-content"><div class="search-results"><table><tr><td>Číslo</td><td>Název dokumentu</td><td>Navrhovatel</td><td>Popis</td></tr>
      <tr><td><a href="sd.sqw?cd=1843&amp;o=10">1843</a></td><td>Písemné pozměňovací návrhy k tisku <a href="historie.sqw?t=173&amp;o=10">173</a></td><td>A</td><td>B</td></tr></table></div></div>'''
    result=search_inventory(html,CASE,search_url(CASE))
    assert result['complete'] and len(result['expected_ids'])==1
    assert not search_inventory(html.replace('t=173','t=174'),CASE,search_url(CASE))['complete']
    assert not search_inventory(html,CASE,search_url(CASE)+'&je_on=1')['complete']


def test_pn_registry_cannot_certify_result_inventory():
    pn=dict(id='pn',case_id=CASE['id'])
    assert not result_inventory_complete(dict(status='verified',expected_count=18),pn,'committee',{},[])
    inventory=dict(state='complete',case_id=CASE['id'],amendment_id='pn',venue='committee',source_ids=['d'],case_event_ids=['e'],
        evidence=[dict(source_url='https://www.psp.cz/s',sha256='hash',checked_at=NOW,scope_reason='official result inventory')])
    assert not result_inventory_complete(inventory,pn,'committee',{'d':{}},['e'])  # legacy certificate has no category closure
    assert not result_inventory_complete(inventory,pn,'committee',{'d':{},'later':{}},['e'])


def test_st173_current_guarantor_stage_only_proves_plenary_waiting():
    c=deepcopy(CASE);c['source_metadata']=dict(lifecycle=dict(label='Garanční výbor',state_id='1109',source_url='https://www.psp.cz/eknih/cdrom/opendata/tisky.zip'),
        registry_history=[dict(from_state='2. čtení - podrobná rozprava',action='ukončena',to_state='Pozměňovací návrhy'),dict(to_state='Garanční výbor')])
    pn=dict(id='pn',case_id=c['id'],submitted_on='2026-09-23')
    assert future_phase_from_registry(c,pn,'plenary',NOW)
    assert not future_phase_from_registry(c,pn,'committee',NOW)
    c['last_verified_at']='2026-09-24T00:00:00Z'
    assert not future_phase_from_registry(c,pn,'plenary',NOW)


def test_case_contract_never_orphaned_pending_or_unknown_zero():
    pn=dict(id='pn',case_id=CASE['id'],source_metadata={})
    result=case_completion(CASE,[],[],[pn],[],[],NOW)
    assert result['evidence']=='UNKNOWN' and result['qa_readiness']=='NOT_READY'
    assert result['result_interpretation']=='REVIEW_REQUIRED'
    old=dict(id='d',case_id=CASE['id'],published_on='2026-01-01',category='other')
    assert document_scope(CASE,old)=='ON_DEMAND'
    assert document_scope(CASE,old,result_document_ids=['d'])=='REQUIRED_FOR_RESULT_RECONSTRUCTION'
    assert document_scope(CASE,{**old,'document_kind':'written_amendment'})=='REQUIRED_FOR_RELEVANCE/SUMMARY'
    checks=[dict(scope_id=CASE['id']+':documents',dimension='evidence',status='verified')]
    not_applicable=case_completion({**CASE,'psp_type':'Písemná interpelace'},[],[],[],[],checks,NOW)
    assert not_applicable['evidence']=='COMPLETE'
    assert case_completion(CASE,[],[],[],[],checks,NOW)['evidence']=='UNKNOWN'


def test_legacy_parentheses_require_exact_proceeding_like_new_variants():
    doc=dict(id='d',case_id=CASE['id'],full_reference='173/3')
    version=dict(id='v',document_id='d',content_sha256='hash',extraction_state='read',metadata=dict(source_url='https://www.psp.cz/d'),
        extracted_text='ve druhém čtení dne 23. 9. 2026 B1 (SD 1843)')
    pn=dict(id='pn',case_id=CASE['id'],sd_no='1843',submitted_on='2026-09-22')
    assert not transcript_definition_map(doc,version,[pn],'sněmovní tisk 173',CASE['id'],'2026-09-24')
    assert transcript_definition_map(doc,version,[pn],'sněmovní tisk 173/3',CASE['id'],'2026-09-24')
    assert not transcript_definition_map(doc,version,[pn],'sněmovní tisk 173/3',CASE['id'],'2026-09-20')


def test_regular_adapter_shares_targeted_conditional_results():
    base=Path(__file__).parent/'fixtures/interpretation'
    for x in json.loads((base/'conditional45-inputs.json').read_text(encoding='utf8')):
        definition=x['definition']; a=x['amendment']
        source={**a,'id':'source','sd_no':str(definition['source_sd'])}
        mapping=procedure_map(definition['text'],{a['sd_no'],source['sd_no']},definition['url'],definition['version_id'])
        assert list(candidate_rules(definition['text'],mapping))
        raw=(base/f"procedure{x['case']['print_no']}-transcript.html").read_bytes()
        from bs4 import BeautifulSoup
        events=transcript_votes(str(BeautifulSoup(raw,'html.parser')),x['case'],x['url'],NOW,x['on'],{a['sd_no'],source['sd_no']},mapping)
        for e in events:
            g=e['metadata']['official_id'].split(':')[-1]
            if g in x['proofs']:e['metadata']['vote_result']=x['proofs'][g]['result']
        version=dict(id=definition['version_id'],document_id=definition['document_id'],content_sha256=definition['sha256'],
            extracted_text=definition['text'],metadata=dict(source_url=definition['url']))
        results,gaps=reconstruct_available(x['case'],[a,source],[version],raw,x['proofs'],events,x['url'],x['on'],NOW)
        assert any(r['event']['id']==x['expected_event_id'] for r in results),gaps


def test_failed_fetch_preserves_checkpoint_and_never_zero():
    import requests
    from test_foundation_worker import Memory
    from foundation_worker import Worker
    s=Memory();c={**CASE,'source_metadata':dict(history_url='https://www.psp.cz/sqw/historie.sqw?t=173')}
    scope=c['id']+':amendments'
    s.tables={'psp_cases':{c['id']:c},'psp_coverage_scopes':{scope:dict(id=scope,checkpoint={'keep':'original'})}}
    def fail(url):raise requests.ReadTimeout('fixture')
    with pytest.raises(requests.ReadTimeout):Worker(s,fail,now=lambda:NOW).discover_case(dict(id='j',case_id=c['id'],lease_owner='owner'))
    assert s.tables['psp_coverage_scopes'][scope]['checkpoint']=={'keep':'original'}
    check=next(iter(s.tables['psp_coverage_checks'].values()))
    assert check['details']['classification']=='FETCH_FAILED' and check['expected_count'] is None
    assert s.commits[-1]['p_finish'] is False


def test_unrelated_history_change_does_not_generate_debate_revision():
    from test_foundation_worker import Memory
    from foundation_worker import Worker
    from types import SimpleNamespace
    s=Memory();c={**CASE,'source_metadata':dict(history_url='https://www.psp.cz/sqw/historie.sqw?t=173')}
    s.tables['psp_cases']={c['id']:c}
    text='<div id="main-content"><li class="document-log-item"><p><a href="/eknih/2025ps/stenprot/031schuz/31-4.html#x">23. 9. 2026</a></p></li></div>'
    def fetch(url):return SimpleNamespace(text=text,content=text.encode())
    w=Worker(s,fetch,now=lambda:NOW,follow_events=True)
    current=dict(id='j',case_id=c['id'],lease_owner='owner')
    w.discover_case(current);before=set(s.tables['psp_processing_jobs'])
    text=text.replace('</div>','<p>Stav ke dni 28. 9. 2026</p></div>')
    w.discover_case(current)
    assert set(s.tables['psp_processing_jobs'])==before
    text=text.replace('23. 9. 2026','Projednání')
    w.discover_case(current)
    assert len(s.tables['psp_processing_jobs'])==len(before)+1
    assert any(j['payload']['occurred_on'] is None for j in s.tables['psp_processing_jobs'].values())
