from pathlib import Path
import pytest
from foundation_content import discover_amendments, formats, relevance, event, amendment_outcome, publication_date

ROOT=Path(__file__).parent/'fixtures/foundation'
NOW='2026-09-24T14:00:00+00:00'


@pytest.mark.parametrize('text,expected',[
    ('19. 10. 2026 22:07:05','2026-10-19T22:07:05+02:00'),
    ('19. 10. 2026 22:08:48','2026-10-19T22:08:48+02:00'),
    ('20. 10. 2026 19:34:38','2026-10-20T19:34:38+02:00'),
    ('19. 12. 2026 22:07:05','2026-12-19T22:07:05+01:00'),
])
def test_official_timestamp_with_and_without_separator(text,expected):
    assert publication_date(text)==('timestamp',None,expected)
    date,time=text.rsplit(' ',1)
    assert publication_date(date+' v '+time)==('timestamp',None,expected)


def test_date_only_stays_date_and_malformed_input_is_rejected():
    assert publication_date('19. 10. 2026')==('date','2026-10-19',None)
    for text in ['19. 10. 2026 25:07:05','31. 2. 2026','19. 10. 2026 22:07:05 trailing']:
        with pytest.raises(ValueError):publication_date(text)


@pytest.mark.parametrize('separator',[' v ',' '])
@pytest.mark.parametrize('header',['Datum','P\u0159edlo\u017eeno'])
@pytest.mark.parametrize('no,items',[('174',[('2043','22:07:05','19'),('2044','22:08:48','19')]),('114',[('2098','19:34:38','20')])])
def test_complete_pn_table_retains_ids_times_provenance_for_both_formats(separator,header,no,items):
    rows=[]
    for sd,time,day in items:
        rows.append(f'<tr><td>{sd}</td><td>Author</td><td><a href="/sqw/text/orig2.sqw?idd={sd}">PN.docx</a></td><td>Official description</td><td>{day}. 10. 2026{separator}{time}</td></tr>')
    html='<main><table><tr><th>\u010c\u00edslo</th><th>P\u0159edkladatel</th><th>Dokument</th><th>Popis</th><th>'+header+'</th></tr>'+''.join(rows)+'</table></main>'
    result=discover_amendments(html,{'id':'psp:10:print:'+no,'period':10},NOW)
    assert result['complete'] and len(result['amendments'])==len(items) and len(result['documents'])==len(items)
    assert {a['sd_no'] for a in result['amendments']}=={sd for sd,_,_ in items}
    assert all(a['case_id']=='psp:10:print:'+no for a in result['amendments'])
    assert all(a['submitted_at'].endswith('+02:00') and a['source_metadata']['source_url'].startswith('https://www.psp.cz/') for a in result['amendments'])


@pytest.mark.parametrize('number,expected',[('145',18),('83',6)])
def test_all_official_pn_are_discovered_without_relevance(number,expected):
    result=discover_amendments((ROOT/f'pilot-history{number}.html').read_text(encoding='utf8'),
        {'id':f'psp:10:print:{number}','period':10},NOW)
    assert result['complete']
    assert len(result['expected_ids'])==expected
    assert len(result['documents'])==len(result['amendments'])==expected
    assert all(a['source_metadata']['relevance']['state']=='unevaluated' for a in result['amendments'])
    assert all(a['proposer'] and a['submitted_at'] for a in result['amendments'])


def test_absent_inventory_is_unknown_not_zero():
    assert discover_amendments('<main>Unavailable</main>',{'id':'x','period':10},NOW)['expected_ids'] is None


def test_corrupt_pn_row_blocks_complete_discovery():
    html=(ROOT/'pilot-history145.html').read_text(encoding='utf8').replace('270058','invalid')
    # Source ID must be numeric, not an arbitrary broken document link.
    with pytest.raises(ValueError):discover_amendments(html,{'id':'x','period':10},NOW)


def test_wrapper_formats_do_not_include_navigation():
    rows=formats('<main><a href="/sqw/text/orig2.sqw?idd=123">file.pdf</a><a href="/sqw/hp.sqw">česky</a></main>','https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct=83&ct1=1')
    assert len(rows)==1 and rows[0]['format']=='pdf'


def test_relevance_is_separate_from_extraction_and_identity():
    assert relevance('',False)['regulatory_level']=='unverified'
    assert relevance('Text bez tematických signálů.',True)['regulatory_level']=='unverified' # No source binding supplied.
    a=event(10,'123','vote',NOW,body_id='PSP',evidence={'url':'a'})
    b=event(10,'123','vote','2026-09-25T00:00:00Z',body_id='PSP',evidence={'url':'b'})
    assert a['id']==b['id']


def test_outcomes_preserve_venue_and_uncertain_group_links():
    with pytest.raises(ValueError):amendment_outcome('adopted','committee',{'quote':'doporučuje'})
    row=amendment_outcome('group_vote','plenary',{'quote':'společně'},vote_id='v')
    assert row['link_state']=='unverified' and row['vote_id'] is None
    assert amendment_outcome('unvotable','plenary',{'quote':'nehlasovatelné'})['state']=='unvotable'


def test_multipart_pn_counts_once_and_retains_every_official_attachment():
    result=discover_amendments((ROOT/'pn48-multipart.html').read_text(encoding='utf8'),{'id':'psp:10:print:48','period':10},NOW)
    pn=next(a for a in result['amendments'] if a['sd_no']=='824')
    doc=next(d for d in result['documents'] if d['id']==pn['document_id'])
    assert len(result['amendments'])==len(result['documents'])==len(result['expected_ids'])
    assert [p['url'].split('idd=')[1] for p in doc['source_metadata']['required_parts']]==['269309','269311','269313','269315','269317','269319']
    assert len([a for a in result['amendments'] if a['sd_no']=='824'])==1


def test_wrapper_annexes_require_coverage_but_equivalent_formats_do_not():
    from foundation_content import content_complete
    doc={'source_metadata':{'formats':[
        {'label':'t032600.pdf','url':'main-pdf'},
        {'label':'t032600.doc','url':'main-doc'},
        {'label':'t0326a0.pdf','url':'annex-pdf'},
        {'label':'t0326a0.doc','url':'annex-doc'}]}}
    main={'extraction_state':'read','metadata':{'source_url':'main-pdf'}}
    assert not content_complete(doc,[main])
    annex={'extraction_state':'read','metadata':{'source_url':'annex-doc'}}
    assert content_complete(doc,[main,annex])
    annex['extraction_state']='pending'
    assert not content_complete(doc,[main,annex])
    doc['source_metadata']['formats']=doc['source_metadata']['formats'][:2]
    assert content_complete(doc,[main])


def test_declared_parts_never_pass_without_a_read_version():
    from foundation_content import content_complete
    assert not content_complete({'source_metadata':{'required_parts':[]}},[])
    assert not content_complete({'source_metadata':{'required_parts':[{'url':'a'}]}},[])
