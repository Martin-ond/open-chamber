import sys, pathlib
from datetime import date
sys.path.insert(0,str(pathlib.Path(__file__).parents[1]/'scraper'))
from scrape import parse_week,extract_print,cat_for
from sync_agenda import programme_rows, agenda_from_html
from sync_calendar import parse as parse_calendar, parse_daily_page
from sync_committee_originals import programme as original_programme
import scrape

def test_extract_print(): assert extract_print('novela zákona – sněmovní tisk 218')=='218'
def test_categories(): assert cat_for('Novela zákona o DPH',[{'name':'Daně','keywords':['daň','dph'],'enabled':True}])==['Daně']
def test_week_fixture():
 html='<main><h2>Středa 2. září 2026</h2><p><a>Rozpočtový výbor</a> <a href="/sqw/text/text2.sqw?idd=290350">č. 22</a> (2. září 2026, od 09:00)</p></main>';ev,_=parse_week(html,'x',[]);assert ev[0].meeting_no=='22' and ev[0].event_time=='09:00'
def test_programme_rows_keeps_complete_unumbered_docx_programme():
 lines=['POZVÁNKA','NÁVRH PROGRAMU:','Schválení programu schůze','Informace Ministerstva spravedlnosti o vyhodnocení dopadů legislativních změn','Různé','V Praze dne 26. června 2026','předseda podvýboru'];assert programme_rows(lines)==lines[2:5]
def test_original_numbered_programme():
 lines=['POZVÁNKA','NÁVRH POŘADU','1. Schválení pořadu schůze','2. Sněmovní tisk 246 - informace zpravodaje','3. Různé','V Praze dne 1. září 2026'];out=original_programme(lines);assert [x['position'] for x in out]==[1,2,3] and '246' in out[1]['title']
def test_calendar_committee_time_uses_two_capture_groups():
 html='<main><h2>Úterý 15. září 2026</h2><p><a>Petiční výbor</a> <a href="/sqw/text/text2.sqw?idd=290493">č. 9</a> (15. září 2026, od 14:00)</p></main>';out=parse_calendar(html,'x',date(2026,9,15),date(2026,9,15));assert out[0]['event_time']=='14:00'
def test_html_agenda_drops_orphan_numeric_rows():
 event=scrape.Event('e1','calendar','výbor','Test',None,None,'2026-09-15',None,'x');items=agenda_from_html('<main><p>83 Novela z. o silničním provozu</p><p>83</p><p>Různé</p></main>',event,[]);assert all(i.title!='83' for i in items)
def test_daily_reads_public_sections_committee_and_generic_attachment():
 html='''<main><h3>Schůze výborů, komisí a podvýborů</h3><p>Kontrolní výbor <a href="/text/text2.sqw?idd=290940">č. 11</a></p><h3>Semináře, konference, kulaté stoly</h3><p>Odborná konference Od podezření ke konkrétním krokům <a href="/text/orig2.sqw?idd=279989">Pozvánka</a></p><p><a href="/zprava/21659">Veřejné slyšení kandidátů na ochránce práv dětí</a></p><h3>Vernisáže a výstavy</h3><p><a href="/zprava/999">Výstava</a></p></main>''';out=parse_daily_page(html,date(2026,9,29),'x');assert 'psp:invite:290940' in {x['id'] for x in out};assert any('Od podezření' in x['title'] for x in out);assert any(x['event_type']=='slyšení' for x in out);assert not any('Výstava' in x['title'] for x in out)
def test_daily_time_parsing():
 html='<main><h3>Další akce</h3><p>od 10:30 <a href="/zprava/22741">Odborná konference AML</a></p></main>';out=parse_daily_page(html,date(2026,9,29),'x');assert out[0]['event_time']=='10:30'
def test_html_agenda_rejects_psp_navigation_dump():
 event=scrape.Event('e2','calendar','podvýbor','Test',None,None,'2026-09-15',None,'x');html='<main><div>Navštivte nás schůze Poslanecké sněmovny Poskytování informací GDPR</div><p>1. Schválení programu schůze</p><p>2. Informace Ministerstva spravedlnosti o exekucích</p><p>3. Různé</p></main>';titles=[i.title for i in agenda_from_html(html,event,[])];assert not any('Navštivte nás' in x for x in titles);assert 'Schválení programu schůze' in titles
