import json
import os
import shutil
import pytest
from pathlib import Path
from unittest.mock import Mock

from public_agenda import invitation_times, public_programme
from source_html import document_links
from legislative_evidence import debate_links, parse_votes, statement_links, transcript_link
from sync_committee_watch import amendment_catalog, recommendation_changes
from thematic_relevance import evaluate_context

FIXTURES=Path(__file__).parent/'fixtures'
def lines(name):return json.loads((FIXTURES/(name+'-lines.json')).read_text(encoding='utf8'))
def html(name):return (FIXTURES/(name+'.html')).read_text(encoding='utf8')


def test_lex_invitation_preserves_all_five_items_and_source_times():
    assert invitation_times(lines('lex'))=={'start':'09:00','end':'10:15'}
    rows=public_programme(lines('lex'))
    assert len(rows)==5
    assert '9:30 – 10:15' in rows[-1]['title']
    assert not any('přihlaste' in r['title'] for r in rows)


def test_cyber_invitation_has_programme_and_substantive_relevance():
    rows=public_programme(lines('cyber-invite'))
    assert len(rows)==6
    assert any('Dopady na povinné subjekty' in r['title'] for r in rows)
    assert invitation_times(lines('cyber-invite'))=={'start':'14:00','end':'15:50'}
    text=' '.join(lines('cyber-invite'))
    def level(value):
        return evaluate_context([{'id':'invitation','text':value,'url':'https://www.psp.cz/'}],complete=True)['regulatory_level']
    assert level(text)=='potential'
    assert level('Jednání komise NÚKIB')=='none'
    assert level('Nabídka zaměstnání')=='none'


def test_navigation_is_never_a_document_even_if_current_url_is_document():
    page='<a href="#left-column">Přejít na navigaci sekce</a><a href="?idd=123">Česky</a><div id="main-content"><a href="orig2.sqw?idd=123">Pozvánka.pdf</a></div>'
    found=document_links(page,'https://www.psp.cz/sqw/text/text2.sqw?idd=123')
    assert len(found)==1 and found[0][0]=='Pozvánka.pdf'


def test_committee_position_maps_labels_to_sd_without_guessing_proposer():
    catalog=amendment_catalog(html('print83'),'https://www.psp.cz/')
    rows=recommendation_changes(' '.join(lines('statement83-doc')),catalog)
    by_sd={r['sd']:r for r in rows}
    assert len(rows)==5
    assert by_sd['1436']['position']=='doporučující'
    assert by_sd['1437']['position']=='nedoporučující'
    assert by_sd['1167']['position']=='nedoporučující'


def test_debate_discovery_stops_before_next_print():
    base='https://public.psp.cz/eknih/2025ps/stenprot/031schuz/index.htm'
    links=debate_links(html('steno31'),base,'83')
    assert links==[base.replace('index.htm','31-2.html#q170')]
    assert transcript_link(html('steno31day2'),links[0]).endswith('/bqbs/b08801301.htm')
    assert statement_links(html('print83'),'83')[0][0]==5


def test_votes_distinguish_pn_and_final_bill_and_do_not_read_next_item():
    catalog=amendment_catalog(html('print83'),'https://www.psp.cz/')
    votes=parse_votes(html('steno83'),'83','https://public.psp.cz/eknih/2025ps/stenprot/031schuz/bqbs/b08801301.htm','2026-09-23T12:00:00+02:00',catalog)
    by_number={v['vote_no']:v for v in votes}
    assert set(by_number)=={14,15,16,17,18}
    assert (by_number[16]['sd'],by_number[16]['yes'],by_number[16]['no'],by_number[16]['result'])==('1436',92,50,'přijat')
    assert by_number[18]['kind']=='bill'
    assert by_number[14]['result']=='zamítnut'
    assert all(v['sd']!='1437' for v in votes)  # unvotable is not approved


def test_global_hydration_prioritizes_incomplete_docs_and_rotates_failure(monkeypatch):
    import legislative_enrich as enrich
    extract=Mock(return_value='Navrhuje se změnit pravidla taxislužby a zavést zkoušky řidičů.')
    saved=[]
    monkeypatch.setattr(enrich,'extract_document_text',extract)
    monkeypatch.setattr(enrich,'upsert',lambda api,key,table,rows:saved.extend(rows))
    rows=[{'id':'complete','document_url':'old','raw_text':'Existing text'}, {'id':'retry','document_url':'failed','metadata':{'document_attempt_at':'2026-09-23'}}, {'id':'new','document_url':'new'}]
    enrich.hydrate_pending('unused','unused',rows,1)
    extract.assert_called_once_with('new')
    assert saved[0]['metadata']['document_status']=='read'


def test_changed_document_is_switched_only_after_successful_read(monkeypatch):
    import legislative_enrich as enrich
    saved=[]
    row={'id':'pn','document_url':'old','raw_text':'Previously read text',
         'metadata':{'pending_document_url':'new'}}
    extract=Mock(side_effect=ValueError('Unavailable source'))
    monkeypatch.setattr(enrich,'extract_document_text',extract)
    monkeypatch.setattr(enrich,'upsert',lambda api,key,table,rows:saved.extend(rows))
    enrich.hydrate_pending('unused','unused',[row],1)
    assert saved[0]['document_url']=='old'
    assert saved[0]['raw_text']==row['raw_text']
    assert saved[0]['metadata']['pending_document_url']=='new'
    extract.side_effect=None
    extract.return_value='Navrhuje se zavést nové požadavky na řidiče taxislužby.'
    enrich.hydrate_pending('unused','unused',saved[:],1)
    assert saved[-1]['document_url']=='new'
    assert 'pending_document_url' not in saved[-1]['metadata']


def test_committee_change_contains_only_matching_statement_recommendations():
    from source_html import content_root
    from sync_changes import events_from_text
    catalog=amendment_catalog(html('print83'),'https://www.psp.cz/')
    recommendations=recommendation_changes(' '.join(lines('statement83-doc')),catalog)
    row={'print_no':'83','source_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=83',
         'metadata':{'page_text_excerpt':' '.join(content_root(html('print83')).stripped_strings),
          'committee_positions':[{'source_url':'https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct=83&ct1=5',
                                 'recommendations':recommendations}]}}
    alerts=events_from_text(row,9,'high')
    matched=[a for a in alerts if a['metadata'].get('committee_positions')]
    assert len(matched)==1
    assert 'PN 1436 (D): doporučující' in matched[0]['summary']
    assert all('PN 1436' not in a['summary'] for a in alerts if '83/3' in a['summary'])


def test_calendar_refresh_preserves_pdf_time_and_invitation_evidence(monkeypatch):
    import runtime
    old={'id':'public-event','institution':'PSP','event_type':'seminář','title':'Seminář',
         'event_date':'2026-09-22','event_time':'09:00:00','source_url':'https://public.psp.cz/zprava/1',
         'raw':{'invitation_time_date':'2026-09-22','invitation_documents':[{'url':'pdf'}]}}
    saved=[]
    monkeypatch.setattr(runtime,'get_all',lambda *args:[old])
    response=Mock();response.raise_for_status.return_value=None
    monkeypatch.setattr(runtime.requests,'post',lambda *args,**kwargs:(saved.extend(kwargs['json']) or response))
    incoming={**old,'event_time':None,'raw':{'daily_context':'Updated calendar text'}}
    runtime.upsert_changed('unused','unused','events',[incoming])
    assert saved[-1]['event_time']=='09:00:00'
    assert saved[-1]['raw']['invitation_documents']==[{'url':'pdf'}]
    assert saved[-1]['raw']['daily_context']=='Updated calendar text'


def test_scanned_official_invitation_uses_local_ocr(monkeypatch):
    import documents
    if not shutil.which('tesseract') or not shutil.which('pdftoppm'):
        if os.getenv('CI'):pytest.fail('OCR tools must be installed in CI')
        pytest.skip('Local OCR tools unavailable; exercised in Linux CI')
    data=(FIXTURES/'scanned-invitation-279770.pdf').read_bytes()
    response=Mock(content=data,headers={'Content-Type':'application/pdf'})
    monkeypatch.setattr(documents,'source_get',lambda url:response)
    monkeypatch.setattr(documents,'_ocr_pages',0)
    lines=documents.document_lines('https://public.psp.cz/sqw/text/orig2.sqw?idd=279770')
    text=' '.join(lines).lower()
    assert 'odolnost' in text and 'obyvatelstva' in text
    assert documents.document_info('https://public.psp.cz/sqw/text/orig2.sqw?idd=279770')['method']=='ocr'
    assert documents._ocr_pages>0


def test_ocr_budget_cannot_publish_partial_document(monkeypatch):
    import documents
    monkeypatch.setattr(documents,'_ocr_pages',12)
    with pytest.raises(ValueError,match='OCR page budget'):
        documents.ocr_page(b'uncached-scan',1)


@pytest.mark.parametrize('idd,count',[('291189',6),('291137',6),('291314',5)])
def test_word_numbering_preserves_complete_committee_items(monkeypatch,idd,count):
    import documents
    from sync_committee_originals import programme
    from reconcile import complete_numbered
    response=Mock(content=(FIXTURES/('psp_'+idd+'.docx')).read_bytes(),headers={})
    monkeypatch.setattr(documents,'source_get',lambda url:response)
    rows=programme(documents.document_lines('https://public.psp.cz/sqw/text/orig2.sqw?idd='+idd))
    assert len(rows)==count and complete_numbered(rows)
    assert all(not any(x in r['title'] for x in ('Uvede:','Přizváni:','Zpravodaj:','HELEBRANT','FOLTÝN')) for r in rows)
    if idd=='291189':assert 'vč. stanoviska' in rows[1]['title']
    if idd=='291314':assert rows[-1]['title']=='Různé'


def test_roman_timed_programme_keeps_panels_not_duplicate_speakers():
    lines=json.loads((FIXTURES/'psp_280565_lines.json').read_text(encoding='utf8'))
    rows=public_programme(lines)
    assert len(rows)==4
    assert rows[1]['title'].startswith('II. 08:45')
    assert all('email' not in r['title'] for r in rows)
    assert [r['position'] for r in rows]==[1,2,3,4]
    assert 'Shrnutí hlavních závěrů' in rows[-1]['title']
    assert not any(r['title'].startswith('Shrnutí hlavních závěrů') for r in rows)


@pytest.mark.parametrize('body,count,summary_position',[
    (['I. 09:00 Odborný panel','II. 10:00 Závěr',
      'Shrnutí hlavních závěrů odborné diskuse','Navazující popis závěru.'],2,2),
    (['09:00 Odborný panel','Popis panelu.',
      '10:00 Shrnutí hlavních závěrů','Popis závěru.'],2,2),
    (['1. Odborný panel','2. Shrnutí hlavních závěrů'],2,2),
    (['09:00 Odborný panel','Hlavní témata:',
      '• Financování obcí','• Pravidla veřejných zakázek',
      'Shrnutí hlavních závěrů a diskuse'],4,4),
    (['Odborný panel','09:00','Shrnutí hlavních závěrů','10:00'],2,2),
])
def test_summary_boundary_uses_programme_structure_not_subject(body,count,summary_position):
    rows=public_programme(['Jiný odborný seminář','PROGRAM',*body])
    assert len(rows)==count
    assert [r['position'] for r in rows]==list(range(1,count+1))
    assert 'Shrnutí hlavních závěrů' in rows[summary_position-1]['title']
    if 'Navazující popis závěru.' in body:
        assert 'Navazující popis závěru.' in rows[-1]['title']


def test_plain_docx_without_numbering_part_is_readable():
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx_text import lines
    doc=Document();doc.add_paragraph('Pozměňovací návrh bez číslovaného seznamu.')
    for relation in list(doc.part.rels.values()):
        if relation.reltype==RT.NUMBERING:doc.part.drop_rel(relation.rId)
    assert lines(doc)==['Pozměňovací návrh bez číslovaného seznamu.']


def test_docx_footnotes_preserve_reference_text_and_ignore_separators():
    from docx import Document
    from docx.opc.part import Part
    from docx.opc.packuri import PackURI
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx_text import lines
    doc=Document();p=doc.add_paragraph('Před odkazem ')
    ref=OxmlElement('w:footnoteReference');ref.set(qn('w:id'),'4');p.add_run()._r.append(ref)
    p.add_run(' po odkazu.');doc.add_paragraph('Další hlavní text.')
    xml=b'''<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:t>separator</w:t></w:r></w:p></w:footnote><w:footnote w:id="4"><w:p><w:r><w:footnoteRef/><w:t>Legal citation.</w:t></w:r></w:p><w:tbl><w:tblPr/><w:tblGrid><w:gridCol w:w="4000"/></w:tblGrid><w:tr><w:tc><w:p><w:r><w:t>Table note.</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:footnote></w:footnotes>'''
    part=Part(PackURI('/word/footnotes.xml'),'application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml',xml,doc.part.package)
    doc.part.relate_to(part,RT.FOOTNOTES)
    result=lines(doc)
    assert result[0]=='Před odkazem [poznámka pod čarou 4] po odkazu.'
    assert result[1]=='Další hlavní text.'
    assert result.count('[poznámka pod čarou 4]')==1
    assert 'Legal citation.' in result and 'Table note.' in result
    assert 'separator' not in '\n'.join(result)


def test_docx_missing_referenced_footnote_cannot_become_complete():
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx_text import lines
    doc=Document();p=doc.add_paragraph('Odkaz');ref=OxmlElement('w:footnoteReference');ref.set(qn('w:id'),'9');p.add_run()._r.append(ref)
    with pytest.raises(ValueError,match='Missing DOCX footnote 9'):lines(doc)
