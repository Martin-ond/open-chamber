"""Focused offline transitions using actual Senate print histories."""
import copy
from datetime import date
from pathlib import Path
from unittest.mock import Mock
import pytest

import senate_sync
from senate import (INDEX,UNASSIGNED,PENDING_RSS,parse_history,parse_unassigned,
                    history_url,merge_history,CONTRACT)

FIX=Path(__file__).parent/'fixtures/senate'
NOW='2026-11-03T22:00:00+00:00'


def body(name):return (FIX/name).read_text(encoding='utf8')


def current(number='300',identity='5655'):
    return parse_history(body('history-'+number+'.html'),history_url(identity),NOW)


def collect_case(row,old=(),fail=False,statements=0):
    def fetch(url):
        if url==UNASSIGNED:raise ValueError('Fixture deliberately omits unrelated inventory')
        if url==INDEX:return '<select name="filter.value.id_obdobi"></select>'
        if url==PENDING_RSS:return '<rss><channel><item><title>Official print</title><link>'+row['source_url'].replace('&','&amp;')+'</link></item></channel></rss>'
        if url==row['source_url']:
            if fail:raise ValueError('Source unavailable fixture')
            return body('history-300.html') if row['print_no']=='300' else body('history-289.html')
        if 'rtyden' in url:return body('week-45.html')
        if 'akce_rss' in url:return body('events.xml')
        if statements and url=='https://www.senat.cz/xqw/xervlet/pssenat/htmlhled?action=doc&value=121568':
            return body('resolution-242.html')
        if statements and url=='https://www.senat.cz/doc2html/264766296/index.html':
            return body('resolution-242-content.html')
        raise ValueError('No unrelated document download permitted in this test')
    return senate_sync.collect(fetch,[],list(old),date(2026,11,3),NOW,lookback=0,lookahead=0,max_cases=1,max_programmes=0,max_statements=statements)


def test_live_empty_eu_section_retains_all_six_ordinary_identities():
    html=body('inventory-unassigned-20261103.html')
    result=parse_unassigned(html)
    assert result['rows']==6 and not result['eu']
    assert [r['print_no'] for r in result['ordinary']]==['227','282','286','293','299','301']
    assert result['complete'] is False
    with pytest.raises(ValueError,match='identity'):
        parse_unassigned(html.replace('Pro vybraný výbor nebo komisi neexistují projednávané EU tisky','Neznámý řádek'))


def test_actual_new_print_303_links_to_psp58_with_both_periods():
    from senate import parse_index
    url=history_url('5758');row=parse_history(body('history-5758-20261103.html'),url,NOW)
    assert url in parse_index(body('index-20261103.html'))
    assert row['id']=='senat:15:print:303'
    assert row['metadata']['psp_link']['id']=='psp:10:print:58'
    assert {e['kind'] for e in row['metadata']['timeline']} >= {'received','assigned','committee'}
    assert not any(e['kind']=='senate_decision' for e in row['metadata']['timeline'])


def test_current_scheduled_294_keeps_committee_phase_without_invented_result():
    row=parse_history(body('history-5649-20261103.html'),history_url('5649'),NOW)
    assert row['id']=='senat:15:print:294' and row['metadata']['open']
    assert row['metadata']['psp_link']['id']=='psp:10:print:246'
    assert any(e['kind']=='committee' for e in row['metadata']['timeline'])
    assert not any(e['kind']=='senate_decision' for e in row['metadata']['timeline'])


def test_new_committee_statement_flows_through_existing_html_preview():
    row=current('289','5644');row['metadata']['open']=True
    result=collect_case(row,[row],statements=1)
    verified=[e['statement'] for e in result['legislative_prints'][0]['metadata']['timeline'] if e.get('statement',{}).get('availability')=='verified']
    assert len(verified)==1
    assert verified[0]['scope']=='committee_recommendation_only'
    assert verified[0]['source_hash'] and verified[0]['checked_at']==NOW
    assert result['report']['legislation']['statement_fetches']==1


def test_new_source_in_cooldown_does_not_starve_healthy_discovery():
    def fetch(url):
        if url==UNASSIGNED:return body('inventory-unassigned-20261103.html')
        if url==INDEX:return '<select name="filter.value.id_obdobi"></select>'
        if url==PENDING_RSS:return '<rss><channel></channel></rss>'
        if 'rtyden' in url:return body('week-45.html')
        if 'akce_rss' in url:return body('events.xml')
        raise ValueError('History intentionally unavailable in selection test')
    result=senate_sync.collect(fetch,[],[],date(2026,11,3),NOW,max_cases=1,max_programmes=0,
                source_priority=lambda u:(u==history_url('5582'),u))
    assert result['report']['legislation']['selected_ids']!=['5582']


def test_equivalent_official_psp_url_is_not_a_new_pairing_conflict():
    row=current('289','5644');previous=copy.deepcopy(row)
    previous['metadata']['psp_link']['url']='https://www.psp.cz/sqw/historie.sqw?o=10&t=145'
    merged=merge_history(row,previous)
    assert not any(c['kind']=='changed_or_missing_official_psp_link' for c in merged['metadata']['conflicts'])


def test_new_print_discovery_and_repeated_sync_keep_exact_identity():
    row=current()
    first=collect_case(row)['legislative_prints'][0]
    second=collect_case(row,[first])['legislative_prints'][0]
    assert first['id']==second['id']=='senat:15:print:300'
    assert second['metadata']['origin']=='senate_initiative' and second['metadata']['psp_link'] is None
    assert len({e['id'] for e in second['metadata']['timeline']})==len(second['metadata']['timeline'])
    assert len(second['metadata'].get('versions',[]))==len(first['metadata'].get('versions',[]))


def test_actual_plenary_transition_is_not_inferred_from_scheduled_hearing():
    row=current('289','5644');old=copy.deepcopy(row)
    old['metadata']['open']=True;old['status']='Projednávání'
    old['metadata']['timeline']=[e for e in old['metadata']['timeline'] if e['kind']!='senate_decision']
    result=collect_case(row,[old])['legislative_prints'][0]
    assert result['status']=='schvaluje návrh zákona' and result['metadata']['open'] is False
    assert any(e['kind']=='senate_decision' and not e['planned'] and e['links'] for e in result['metadata']['timeline'])
    assert result['metadata']['versions']


def test_new_official_psp_link_is_updated_but_changed_pair_is_conflict():
    row=current('289','5644');old=copy.deepcopy(row)
    old['metadata']['psp_link']=None;old['related_psp_print_no']=None
    merged=merge_history(row,old)
    assert merged['metadata']['psp_link']['id']=='psp:10:print:145'
    changed=copy.deepcopy(row);changed['metadata']['psp_link']['print_no']='999'
    result=merge_history(changed,row)
    assert result['metadata']['psp_link']==row['metadata']['psp_link']
    assert result['metadata']['availability']=='stale'
    assert any(c['kind']=='changed_or_missing_official_psp_link' for c in result['metadata']['conflicts'])


def test_source_failure_preserves_verified_status_and_does_not_mark_complete():
    row=current();result=collect_case(row,[row],fail=True)
    kept=result['legislative_prints'][0]
    assert kept['metadata']['timeline']==row['metadata']['timeline']
    assert kept['status']==row['status'] and kept['metadata']['availability']=='stale'
    assert result['report']['legislation']['refreshed']==0
    assert result['report']['legislation']['status']=='PARTIAL'


def test_old_statement_is_reused_only_on_same_day_and_unchanged_history():
    row=current('289','5644');row['metadata']['open']=True
    event=next(e for e in row['metadata']['timeline'] if e['kind']=='committee' and any('/htmlhled?' in l['url'] for l in e['links']))
    doc=next(l['url'] for l in event['links'] if '/htmlhled?' in l['url'])
    event['statement']={'availability':'verified','source_url':doc,'checked_at':NOW,'text':'Prior verified recommendation','source_hash':'prior-source-hash'}
    result=collect_case(row,[row])
    updated=next(e for e in result['legislative_prints'][0]['metadata']['timeline'] if e['id']==event['id'])
    assert updated['statement']==event['statement']
    assert result['report']['legislation']['statement_fetches']==0


def test_budget_deferral_does_not_advance_attempt_or_fabricate_source_outage():
    older=current();older['metadata']['verified_at']='2026-11-01T10:00:00+00:00'
    other=current('289','5644');other['metadata']['open']=True;other['metadata']['verified_at']='2026-11-02T10:00:00+00:00'
    result=collect_case(older,[older,other])
    deferred=next(p for p in result['legislative_prints'] if p['id']==other['id'])
    assert deferred==other
    assert result['report']['legislation']['deferred']>=1


def test_existing_read_limit_and_dedup_remain_and_usage_is_reported(monkeypatch):
    import runtime,time
    monkeypatch.setattr(runtime,'get_all',lambda *a:[])
    monkeypatch.setattr(runtime,'upsert_changed',lambda *a:0)
    monkeypatch.setattr(runtime,'record_failure',lambda *a:None)
    monkeypatch.setattr(runtime,'STATS',{})
    def collect(fetch,*a,**kw):
        assert fetch(INDEX)=='fixture'
        assert fetch(INDEX)=='fixture'
        # Two inventory reads now precede calendar/collect work, within the
        # unchanged total 24-source ceiling.
        for i in range(22):fetch('https://www.senat.cz/test?fixture='+str(i))
        with pytest.raises(__import__('runtime').SourceStageDeferred,match='budget'):fetch('https://www.senat.cz/test?fixture=25')
        return dict(events=[],agenda_items=[],legislative_prints=[],report=dict(calendar={},legislation={'status':'PARTIAL'},errors=[],discovery='partial'))
    monkeypatch.setattr(senate_sync,'collect',collect)
    result=senate_sync.run('mock','key',lambda _: 'fixture',NOW,date(2026,11,3),None)
    assert result['legislation']['source_reads']==24
