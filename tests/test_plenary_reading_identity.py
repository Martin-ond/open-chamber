from datetime import date
from unittest.mock import Mock

import pytest
import runtime
import sync_plenary as p
from reconcile import identify


def parse(monkeypatch, descriptions):
    html='<main><p>Od 13. 10. 2026, 14:00</p><ol class="boxed-list">'
    html+=''.join('<li><p class="desc">'+s+'</p></li>' for s in descriptions)
    monkeypatch.setattr(p,'fetch',lambda url:html+'</ol></main>')
    return p.detail('34',p.BASE+'/sqw/text/ischuze.sqw?o=10&s=34&pozvanka=1',[],date(2026,10,1),date(2026,10,31),'psp:plenary:10:34')[1]


SECOND='Vládní návrh zákona /sněmovní tisk 48/ – druhé čtení'
THIRD='Vládní návrh zákona /sněmovní tisk 48/ – třetí čtení'


def test_distinct_readings_replay_reordering_and_duplicate_representation(monkeypatch):
    rows=parse(monkeypatch,['1. '+SECOND,SECOND,THIRD])
    assert len(rows)==2
    assert [r['position'] for r in rows]==[1,2]
    assert [r['id'].split(':reading:')[-1] for r in rows]==['2','3']
    assert all(r['print_no']=='48' and 'pozvanka=1' in r['source_url'] for r in rows)
    assert identify(rows[0]['event_id'],rows,rows)==rows
    reordered=parse(monkeypatch,[THIRD,SECOND])
    assert [r['id'] for r in reordered]==[r['id'] for r in reversed(rows)]
    assert len(identify(rows[0]['event_id'],reordered,rows))==2


def test_preserve_legacy_id_but_never_reuse_it_for_a_different_reading(monkeypatch):
    second=parse(monkeypatch,[SECOND])[0]
    legacy={**second,'id':'psp:plenary:10:34:html:print:48'}
    both=parse(monkeypatch,[SECOND,THIRD])
    resolved=identify(second['event_id'],both,[legacy])
    assert resolved[0]['id']==legacy['id']
    assert resolved[1]['id'].endswith(':reading:3')
    third=identify(second['event_id'],[both[1]],[legacy])
    assert third[0]['id']==both[1]['id']


def test_ambiguous_same_reading_is_not_silently_deduplicated(monkeypatch):
    rows=parse(monkeypatch,[SECOND,SECOND+' – jiný procesní obsah'])
    with pytest.raises(ValueError,match='Ambiguous duplicate'):
        identify(rows[0]['event_id'],rows,[])


def test_official_numbered_non_print_items_are_preserved(monkeypatch):
    rows=parse(monkeypatch,['Výše odměn členů Rady České tiskové kanceláře /sněmovní dokument 313/',
                           'Výše a četnost přeplatků za elektřinu pana předsedy Pirátů Zdeňka Hřiba',
                           SECOND.replace('druhé','prvé')])
    assert len(rows)==3
    assert rows[0]['print_no'] is None and rows[1]['print_no'] is None
    assert rows[2]['id'].endswith(':reading:1')


def setup_main(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','test')
    monkeypatch.setattr(p,'get_json',lambda *args:[])
    monkeypatch.setattr(p,'active_meetings',lambda:[('34','official34'),('35','official35')])
    monkeypatch.setattr(runtime,'STATS',{**runtime.STATS,'failed':0})


def test_bad_meeting_does_not_block_independent_programme(monkeypatch):
    setup_main(monkeypatch)
    def detail(no,*args):
        row=dict(id=no+':item',event_id=no,title='Návrh zákona',print_no='48')
        return {'id':no},[row,row] if no=='34' else [row]
    monkeypatch.setattr(p,'detail',detail)
    save=Mock();monkeypatch.setattr(p,'upsert',save)
    p.main()
    assert runtime.STATS['failed']==1
    assert [c.args[2] for c in save.call_args_list]==['events','agenda_items']
    assert all(c.args[3][0]['id'].startswith('35') for c in save.call_args_list)


def test_database_failure_is_not_hidden_as_source_failure(monkeypatch):
    setup_main(monkeypatch)
    monkeypatch.setattr(p,'detail',lambda no,*args:({'id':no},[]))
    monkeypatch.setattr(p,'upsert',Mock(side_effect=RuntimeError('database failure')))
    with pytest.raises(RuntimeError,match='database failure'):p.main()
