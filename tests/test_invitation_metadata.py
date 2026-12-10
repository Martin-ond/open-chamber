from copy import deepcopy
from pathlib import Path
import json
from types import SimpleNamespace

import pytest

import public_agenda
import runtime
from invitation_metadata import apply_invitation, invitation_details, invitation_times


NEWS='https://public.psp.cz/zprava/23188'
PDF='https://public.psp.cz/sqw/text/orig2.sqw?idd=283705'
TITLE='Zodpovědné hraní: Ochrana hráčů, prevence a efektivní regulace'
EVENT={'id':'psp:public:a13979496f9f00c1','institution':'PSP','event_type':'kulatý stůl',
       'event_date':'2026-12-08','event_time':None,'title':TITLE,'source_url':NEWS,'raw':{}}
# Representative lines from official PDF 283705, including the registration window.
LINES=[
    'ZODPOVĚDNÉ HRANÍ: OCHRANA HRÁČŮ,',
    'PREVENCE A EFEKTIVNÍ REGULACE',
    'Pozvánka na kulatý stůl – 8. prosince 2026 od 10.00 hodin',
    'Sněmovní 4, Praha 1, místnost A 22',
    'Zodpovědné hraní a ochrana hráčů se staly nedílnou součástí bezpečného a udržitelného regulovaného trhu s hazardními hrami.',
    'Pořádají: Jiří Havránek (ODS)',
    'PROGRAM',
    '9.30 – 10.00 REGISTRACE',
    '10.00 – 10.10 ÚVODNÍ SLOVO',
    'Jiří Havránek, místopředseda Podvýboru pro ICT, AI, digitální ekonomiku a kryptoaktiva',
    '10.10 – 10.55 PANEL I: PREVENCE A OCHRANA HRÁČŮ',
    '10.55 – 11.40 PANEL II: ZODPOVĚDNÁ A BEZPEČNÁ REGULACE TRHU Z POHLEDU PROVOZOVATELŮ',
    '11.40 – 12.00 ZÁVĚREČNÉ SLOVO A NEFORMÁLNÍ DISKUZE',
]


def test_official_roundtable_metadata_and_explicit_start():
    proof=invitation_details(EVENT,LINES,PDF,attachment=True)
    assert proof['date']=='2026-12-08' and proof['start']=='10:00'
    assert 'end' not in proof # Last programme block is not an explicit event end.
    assert proof['address']=='Sněmovní 4, Praha 1' and proof['room']=='A 22'
    assert proof['organisers']==['Jiří Havránek (ODS)']
    assert proof['speakers'][0]['name']=='Jiří Havránek'
    assert 'místopředseda' in proof['speakers'][0]['role']
    assert 'ochrana hráčů' in proof['context'] and len(public_agenda.public_programme(LINES))==5
    assert not invitation_details({**EVENT,'event_date':'2026-12-09'},LINES,PDF,attachment=True)
    assert not invitation_times(['Registrace od 9:30 hodin','PROGRAM','10:00 Úvod'])


def test_landing_page_facts_survive_attachment_failure(monkeypatch):
    news=f'''<main><h1>{TITLE}</h1><p>8. 12. 2026</p>
        <p>{TITLE} se uskuteční 8. prosince 2026 od 10:00 hodin na adrese Sněmovní 176/4, Praha 1, místnost A 22.</p>
        <a href="/sqw/text/orig2.sqw?idd=283705">Pozvánka PDF</a></main>'''
    saved=[]
    monkeypatch.setattr(public_agenda,'source_get',lambda url:SimpleNamespace(text=news))
    def rejected(url):
        assert url==PDF
        raise runtime.SourceUnavailable('fixture source unavailable')
    monkeypatch.setattr(public_agenda,'programme_lines',rejected)
    monkeypatch.setattr(public_agenda,'upsert_changed',lambda *args:saved.extend(deepcopy(args[-1])))
    public_agenda.enrich_public_events('fixture','key',[deepcopy(EVENT)],[])
    assert saved[-1]['event_time']=='10:00'
    assert saved[-1]['raw']['invitation_details']['room']=='A 22'
    assert saved[-1]['raw']['invitation_status']=='retry'
    assert saved[-1]['raw']['invitation_sources']==[PDF]
    assert not saved[-1]['raw']['invitation_documents']


def test_conflicting_versions_keep_calendar_start_and_never_adopt_an_end():
    first=invitation_details(EVENT,LINES,PDF,attachment=True)
    alternate=invitation_details(EVENT,[line.replace('od 10.00 hodin','od 11:00 do 12:00 hodin') for line in LINES],NEWS,attachment=False)
    state={}
    assert apply_invitation({**EVENT,'event_time':'10:00'},state,[first])=={'event_time':'10:00'}
    assert apply_invitation({**EVENT,'event_time':'10:00'},state,[alternate])=={}
    assert state['invitation_time_conflict'] is True
    assert 'end' not in state['invitation_details']


@pytest.mark.parametrize('kind',['seminář','konference','podvýbor','komise','výbor','plénum'])
def test_shared_senate_invitation_metadata_does_not_depend_on_event_type(kind):
    event={**EVENT,'institution':'Senát','event_type':kind,'title':'Energetická náročnost budov',
           'source_url':'https://www.senat.cz/zpravodajstvi/akce.php?cinnost=jedna&id=1'}
    proof=invitation_details(event,['Energetická náročnost budov','Dne 8. 12. 2026 od 14:15 do 16:00',
        'Místo konání: Jednací sál','Adresa: Valdštejnská 1, Praha 1','PROGRAM','14:15 Úvod'],
        event['source_url'],attachment=True)
    assert (proof['start'],proof['end'],proof['venue'])==('14:15','16:00','Jednací sál')


def test_senate_roundtable_masthead_precedes_actual_invitation_details():
    lines=json.loads((Path(__file__).parent/'fixtures/content-completeness/senate-45294-lines.json').read_text(encoding='utf-8'))
    event={**EVENT,'institution':'Senát','event_date':'2026-11-04',
           'title':'Realita neformální péče v praxi a práva neformálních pečujících'}
    url='https://www.senat.cz/xqw/webdav/pssenat/original/121605/102179'
    proof=invitation_details(event,lines,url,attachment=True)
    assert (proof['start'],proof['end'])==('10:00','14:00')
    assert proof['venue']=='Frýdlantský salonek Valdštejnského paláce „A“'
    assert len(public_agenda.public_programme(lines))==12
