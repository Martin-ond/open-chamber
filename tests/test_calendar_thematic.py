import json
from datetime import date
from pathlib import Path

import pytest

import calendar_thematic as calendar
from daily_budget import DailyStageDeferred


DAY = date(2026, 12, 10)
ROUND_TABLE = 'https://public.psp.cz/zprava/23188'
COMMITTEE = 'https://public.psp.cz/sqw/text/orig2.sqw?idd=292804'


def event(identity, title, *, institution='PSP', url=COMMITTEE, kind='výbor', day='2026-12-10', **data):
    return dict(id=identity, title=title, institution=institution, source_url=url, event_type=kind,
                source_type='senat_week' if institution=='Senát' else 'calendar', event_date=day,
                period=16 if institution=='Senát' else 10, last_seen_at=day+'T10:00:00Z', **data)


def item(parent, identity, title, **values):
    return dict(id=identity, event_id=parent['id'], events=parent, title=title,
                source_url=parent['source_url'], last_seen_at=parent['last_seen_at'], **values)


class FixtureStore:
    def __init__(self, events=(), items=(), prints=()):
        self.events=list(events)
        self.items=list(items)
        self.prints=list(prints)
        self.assessments={}
        self.pages=[]
        self.lookups=[]
        self.writes=[]

    def page(self, table, params):
        self.pages.append((table, params))
        lane=params.get('event_date') or params['events.event_date']
        op, cutoff=lane.split('.',1)
        records=self.events if table=='events' else self.items
        rows=[r for r in records if (((r if table=='events' else r['events'])['event_date']>=cutoff)==(op=='gte'))]
        if table=='agenda_items':
            rows=sorted((r for r in rows if r['id']>params.get('id','gt.')[3:]),key=lambda row:row['id'])
        else:
            rows=sorted(sorted(rows,key=lambda row:row['id']),key=lambda row:row['event_date'],reverse=op=='lt')
            if cursor:=params.get('or'):
                start=cursor.index('id.gt.')+len('id.gt.')
                identity=json.JSONDecoder().raw_decode(cursor[start:])[0]
                day=cursor.split('.',2)[2].split(',')[0]
                rows=[r for r in rows if (r['event_date']==day and r['id']>identity
                      or (r['event_date']>day if op=='gte' else r['event_date']<day))]
        return rows[:int(params['limit'])]

    def inventory(self, path):
        self.lookups.append(path)
        if path.startswith('legislative_prints?'):
            return self.prints
        return [dict(row,input_hash=row['metadata']['input_hash']) for row in self.assessments.values()]

    def publish(self, rows):
        self.writes.append(rows)
        self.assessments.update({r['entity_id']:r for r in rows})

    def run(self, previous=None):
        return calendar.run('api','fixture',DAY,previous,reader=self.page,inventory=self.inventory,publish=self.publish)

    def topics(self, identity):
        return {area['topic']:area for area in self.assessments[identity]['metadata']['thematic_relevance']['areas']}


def test_official_calendar_context_and_changed_programme(monkeypatch):
    roundtable=event('psp:public:a13979496f9f00c1','Kulatý stůl Zodpovědné hraní: Ochrana hráčů, prevence a efektivní regulace',
                     kind='kulatý stůl',url=ROUND_TABLE,day='2026-12-08')
    committee=event('psp:invite:292804','Výbor pro sociální politiku – schůze č. 15',day='2026-12-01')
    platform=item(committee,'psp:invite:292804:item:aa5fd31bb6a6ff1b0fe1','Vládní návrh zákona o platformové práci /ST 301/')
    legislative=item(committee,'fixture-linked','Projednání novely',print_no='301',print_institution='PSP')
    routine=item(committee,'fixture-routine','Schválení pořadu schůze')
    committee['agenda_items']=[platform,legislative,routine]
    seminar=event('psp:public:dbf680a038b9f8eb','Seminář Současné výzvy ochrany spotřebitele a prevence předlužení',
                  kind='seminář',url='https://public.psp.cz/zprava/23175',day='2026-12-08')
    generic=event('generic','Seminář o marketingu',kind='seminář')
    wrong_source=event('not-official','Seminář o platformové práci',kind='seminář',url='https://example.test/psp.cz')
    senate=event('senat:event:45294','Realita neformální péče v praxi a práva neformálních pečujících',
                 institution='Senát',kind='kulatý stůl',url='https://www.senat.cz/zpravodajstvi/akce.php?cinnost=jedna&id=45294',
                 day='2026-11-04',verified_at='2026-11-04T10:00:00Z',source_hash='a'*64)
    from sync_senate import event_programme
    import documents
    lines=json.loads((Path(__file__).parent/'fixtures/content-completeness/senate-45294-lines.json').read_text(encoding='utf8'))
    url='https://www.senat.cz/xqw/webdav/pssenat/original/121605/102179'
    monkeypatch.setattr(documents,'document_lines',lambda *args,**kwargs:lines)
    senate_items=list(event_programme(url,{**senate,'raw':{'programme_sources':[{'url':url}]}},senate['last_seen_at']).values())
    senate['agenda_items']=senate_items
    senate_empty=event('senat:event:45942','Schůze Výboru pro územní rozvoj',institution='Senát',
                       url='https://www.senat.cz/zpravodajstvi/akce.php?cinnost=jedna&id=45942',
                       day='2026-11-19',verified_at='2026-11-19T10:00:00Z',source_hash='b'*64)
    linked=dict(id='PSP:301',institution='PSP',period=10,print_no='301',title='Zákon o platformové práci',source_url=COMMITTEE)
    store=FixtureStore([roundtable,committee,seminar,generic,wrong_source,senate,senate_empty],
                       [platform,legislative,routine,*[{**i,'events':senate} for i in senate_items]],[linked])
    first=store.run()
    assert first['state']=='ASSESSED' and len(store.pages)==4
    assert store.topics(roundtable['id'])['Hazard a ochrana hráčů']['basis']=='event_title'
    assert store.topics(platform['id'])['Platformová práce']['basis']=='item_source'
    assert {a['basis'] for a in store.assessments[committee['id']]['metadata']['thematic_relevance']['areas']
            if a['topic']=='Platformová práce'}=={'programme','related_print'}
    assert store.topics(legislative['id'])['Platformová práce']['basis']=='related_print'
    assert store.topics(generic['id'])=={}
    assert 'Ochrana spotřebitele a odpovědnost platforem' in store.topics(seminar['id'])
    assert senate_items[1]['id'] in store.assessments and senate_empty['id'] not in store.assessments
    assert not {routine['id'],wrong_source['id']}&set(store.assessments)
    assert len(store.writes)==1
    monkeypatch.setattr(calendar,'evaluate_context',lambda *a,**k:pytest.fail('Unchanged evidence reclassified'))
    second=store.run(first)
    monkeypatch.undo()
    assert second['state']=='NO_WORK' and second['unchanged']==first['assessed'] and len(store.writes)==1
    platform['title']='Změněný program: platební služby'
    third=store.run(second)
    assert third['assessed']==2
    assert 'Platby a finanční infrastruktura' in store.topics(platform['id'])
    assert 'Platformová práce' not in store.topics(platform['id'])


def test_budget_and_cursor_do_not_acknowledge_unconfirmed_work(monkeypatch):
    old=[event('old:'+str(i),'Seminář o platebních službách',kind='seminář',day='2026-12-01') for i in range(5)]
    current=[event('new:'+str(i),'Seminář o platebních službách',kind='seminář') for i in range(15)]
    store=FixtureStore(old+current)
    first=store.run()
    assert first['assessed']==13 and set(first['cursors'])=={'current_event','older_event'}
    write=store.publish
    def defer(rows):
        raise DailyStageDeferred('No writes began')
    monkeypatch.setattr(store,'publish',defer)
    waiting=store.run(first)
    assert waiting['state']=='DEFERRED' and waiting['assessed']==0 and waiting['cursors']==first['cursors']
    monkeypatch.setattr(store,'publish',write)
    last=store.run(waiting)
    assert last['assessed']==7 and last['cursors']=={} and len(store.assessments)==20
    assert all(int(params['limit'])<=71 for _,params in store.pages)


def test_database_failure_remains_blocking():
    store=FixtureStore([event('event','Seminář o platebních službách',kind='seminář')])
    def fail(_):
        raise calendar.runtime.DatabaseUnavailable('Write status could not be verified')
    store.publish=fail
    with pytest.raises(calendar.runtime.DatabaseUnavailable):
        store.run()


def test_regular_thematic_stage_resumes_calendar_even_without_fresh_print_ids(monkeypatch):
    import sync_thematic_relevance
    expected={'cursors':{'older_event':['2026-12-01','stored-cursor']}}
    def calendar_stage(api,key,today,prior):
        assert prior==expected
        return {'state':'NO_WORK','assessed':0,'unchanged':5}
    monkeypatch.setattr(calendar,'run',calendar_stage)
    report=sync_thematic_relevance.main(only_entities=set(),calendar_checkpoint=expected,api='fixture',key='fixture')
    assert report['pn_assessed']==0 and report['calendar_relevance']['unchanged']==5
