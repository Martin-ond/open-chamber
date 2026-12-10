from pathlib import Path
from datetime import date
import copy
import pytest
from senate import (parse_history, history_url, rss, parse_week, parse_index,
                    reconcile_event, merge_history, stale, official, committee_statement, psp_followup,
                    parse_unassigned, index_coverage, UNASSIGNED)
from senate_sync import collect

FIX = Path(__file__).parent / 'fixtures' / 'senate'
NOW = '2026-11-01T12:00:00+00:00'
WEEK = 'https://www.senat.cz/zpravodajstvi/akce.php?cinnost=rtyden&cislo_tydne=43&rok=2026&lng=cz'


def fixture(name):
    return (FIX / name).read_text(encoding='utf8')


def record(number='289', identity='5644', now=NOW):
    return parse_history(fixture('history-' + number + '.html'), history_url(identity), now)


@pytest.mark.parametrize('number,identity,psp', [('289', '5644', '145'), ('246', '5601', '90')])
def test_pair_uses_explicit_official_period_and_link(number, identity, psp):
    row = record(number, identity)
    assert row['id'] == f'senat:15:print:{number}'
    assert row['metadata']['psp_link']['id'] == f'psp:10:print:{psp}'
    assert row['metadata']['psp_link']['source_url'] == history_url(identity)


def test_initiative_never_gets_fuzzy_psp_link():
    row = record('300', '5655')
    assert row['related_psp_print_no'] is None
    assert row['metadata']['origin'] == 'senate_initiative'
    assert row['metadata']['open'] is True


def test_actual_decision_and_accompanying_resolution_remain_distinct():
    row = record()
    decisions = [e for e in row['metadata']['timeline'] if e['kind'] == 'senate_decision']
    assert len(decisions) == 2
    assert row['status'] == 'schvaluje návrh zákona'
    assert decisions[1]['outcome'] == 'doprovodné usnesení'
    assert all(not e['planned'] for e in decisions)
    assert any(e['outcome'] == 'no_resolution' for e in row['metadata']['timeline'])


def test_source_conflict_is_not_silently_fixed():
    row = record('246', '5601')
    bad = next(e for e in row['metadata']['timeline'] if e.get('date_conflict'))
    assert bad['date'] == '2029-06-10'
    assert row['metadata']['conflicts'][0]['value'] == '2029-06-10'


def test_title_similarity_cannot_create_link():
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(fixture('history-289.html'), 'html.parser')
    for a in soup.select('a[href]'):
        if '/sqw/historie.sqw?' in a['href']:
            a['href'] = a['href'].replace('www.psp.cz', 'untrusted.example')
    body = str(soup)
    row = parse_history(body, history_url('5644'), NOW)
    assert row['metadata']['psp_link'] is None


@pytest.mark.parametrize('body', ['', '<html>Request Rejected</html>', '<html><h1>Maintenance</h1></html>'])
def test_unavailable_or_wrong_structure_cannot_overwrite(body):
    old = record()
    with pytest.raises(ValueError):
        parse_history(body, old['source_url'], NOW)
    retained = stale(old, 'source rejected', NOW)
    assert retained['metadata']['timeline'] == old['metadata']['timeline']
    assert retained['status'] == old['status']
    assert retained['metadata']['availability'] == 'stale'
    assert old['metadata']['availability'] == 'verified'


def test_week_includes_all_kinds_and_past_date_is_still_plan():
    events = parse_week(fixture('week-43.html'), WEEK, NOW, rss(fixture('events.xml')))
    assert len(events) > 10
    roundtable = next(e for e in events if e['id'] == 'senat:event:45517')
    assert roundtable['event_type'] == 'kulatý stůl'
    assert roundtable['raw']['occurrence'] == 'planned'
    assert 'Zelený' in roundtable['raw']['place']
    assert roundtable['event_time'] == '10:00'
    assert roundtable['raw']['end_time'] == '14:00'
    assert any(e['event_type'] == 'plénum' for e in events)
    assert len({e['id'] for e in events}) == len(events)


def test_same_official_id_survives_move_and_records_source():
    old = next(e for e in parse_week(fixture('week-43.html'), WEEK, NOW) if e['id'] == 'senat:event:45517')
    row = copy.deepcopy(old)
    row['event_date'] = '2026-10-21'
    row['raw']['source_hash'] = 'changed-source'
    merged = reconcile_event(row, old)
    assert merged['id'] == old['id']
    assert merged['raw']['changes'][0]['previous']['event_date'] == '2026-10-20'
    assert merged['raw']['changes'][0]['source_url'] == WEEK


def test_unchanged_history_does_not_trigger_metadata_write():
    old = merge_history(record(), None)
    new = merge_history(record(now='2026-11-01T13:00:00+00:00'), old)
    assert new == old
    changed = record()
    changed['metadata']['source_hash'] = 'new'
    merged = merge_history(changed, old)
    assert len(merged['metadata']['versions']) == 1
    assert merged['metadata']['versions'][0]['timeline'] == old['metadata']['timeline']
    with pytest.raises(ValueError):
        merge_history(record('246', '5601'), old)


def test_index_skips_explicitly_closed_without_historical_feed():
    urls = parse_index(fixture('index.html'))
    assert history_url('5657') not in urls
    assert history_url('5655') in urls
    assert len(urls) == len(set(urls))


@pytest.mark.parametrize('url', ['https://senat.cz.evil.example/a', 'file:///etc/passwd', 'https://user@senat.cz/a', 'javascript:alert(1)', 'https://senat.cz:9999/a'])
def test_only_official_sources(url):
    with pytest.raises(ValueError):
        official(url)


def test_recommendation_requires_identity_and_does_not_become_plenary_decision():
    statement = committee_statement(fixture('resolution-242-content.html'), record(), 'https://www.senat.cz/doc2html/264766296/index.html')
    assert 'doporučuje' in statement['text']
    assert statement['scope'] == 'committee_recommendation_only'
    with pytest.raises(ValueError):
        committee_statement(fixture('resolution-242-content.html'), record('246', '5601'), history_url('5601'))


def test_psp_followup_is_actual_psp_evidence():
    row = record('246', '5601')
    events = psp_followup(fixture('psp-90.html'), row['metadata']['psp_link'], NOW)
    assert len(events) == 1
    assert events[0]['date'] == '2026-07-07'
    assert 'setrvala na původním' in events[0]['text']


def test_bounded_collect_deduplicates_and_preserves_on_failure():
    old = record('300', '5655')
    calls = []
    def fetch(url):
        calls.append(url)
        if url.endswith('/historie'):
            return fixture('index.html')
        if 'akce_rss' in url:
            return fixture('events.xml')
        if 'neprojednavane' in url:
            return fixture('pending.xml')
        if 'cinnost=rtyden' in url:
            return fixture('week-43.html')
        raise ValueError('Request Rejected')
    result = collect(fetch, [], [old], date(2026,10,20), NOW, lookback=0, lookahead=1, max_cases=1)
    retained = result['legislative_prints'][0]
    assert retained['metadata']['timeline'] == old['metadata']['timeline']
    assert retained['metadata']['availability'] == 'stale'
    assert calls.count(old['source_url']) == 1
    assert not any('posledni_projednavane' in url or 'hlasovani_senatu_xml' in url for url in calls)
    assert result['report']['status'] == 'PARTIAL'
    assert result['report']['deferred_cases'] > 0


def test_quota_failure_before_collection_does_not_fetch_or_write(monkeypatch):
    import runtime
    import senate_sync
    calls = []
    def blocked(*args):
        calls.append('read')
        raise RuntimeError('HTTP 402')
    monkeypatch.setattr(runtime, 'get_all', blocked)
    monkeypatch.setattr(runtime, 'upsert_changed', lambda *a: pytest.fail('No writes after quota failure'))
    with pytest.raises(RuntimeError, match='402'):
        senate_sync.run('http://mock.invalid', 'fixture', lambda u: pytest.fail('No source downloads after quota failure'), NOW, date(2026,11,1), None)
    assert calls == ['read']


def test_removed_calendar_row_is_not_a_cancellation():
    old = parse_week(fixture('week-43.html'), WEEK, NOW)[0]
    old_copy = copy.deepcopy(old)
    def unavailable(url):
        raise TimeoutError('slow official source')
    result = collect(unavailable, [old], [], date(2026,10,20), NOW, lookback=1, lookahead=7)
    assert old == old_copy
    for row in result['events']:
        assert row['status'] == old['status']
        assert row['raw']['availability'] == 'stale'


def test_senate_programme_budget_rotates_actual_linked_sources():
    def fetch(url):
        if 'cinnost=rtyden' in url:return fixture('week-43.html')
        raise ValueError('Unavailable')
    attempted=[]
    def programme(url,event):
        attempted.append(event['id'])
        raise ValueError('Unavailable programme')
    opts={'lookback':0,'lookahead':8,'max_cases':0,'max_programmes':1,'programme':programme}
    first=collect(fetch,[],[],date(2026,10,19),NOW,**opts)
    second=collect(fetch,first['events'],[],date(2026,10,19),'2026-11-02T12:00:00+00:00',**opts)
    assert len(attempted)==2 and len(set(attempted))==2
    states={row['id']:row['raw'] for row in second['events']}
    assert states[attempted[0]]['programme_attempted_at']==NOW
    assert states[attempted[1]]['coverage']=='Programme unavailable; previously verified items retained'


def test_multiple_actual_outcomes_require_review_not_last_value_wins():
    body = fixture('history-289.html').replace('doprovodné usnesení', 'zamítá návrh zákona')
    row = parse_history(body, history_url('5644'), NOW)
    assert row['status'] == 'Rozpor výsledků — vyžaduje ověření'
    assert any(c['kind'] == 'conflicting_senate_decisions' for c in row['metadata']['conflicts'])


def test_explicit_cancellation_is_source_bound_and_not_inferred_from_absence():
    body = '<table class="calendarTable"><tr><td class="vat">20.10.2026 10:00</td><td><p>Zelený salonek</p><p><strong>Kulatý stůl</strong></p><p>Akce je zrušena</p><a href="/cinnost/galerie.php?aid=45517">Zdroj</a></td></tr></table>'
    row = parse_week(body, WEEK, NOW)[0]
    assert row['status'] == 'cancelled'
    assert row['raw']['occurrence'] == 'cancelled'
    assert row['raw']['source_url'] == WEEK


def test_collector_records_only_proven_legacy_alias():
    events = parse_week(fixture('week-43.html'), WEEK, NOW)
    plenary = next(e for e in events if e['event_type'] == 'plénum')
    old = dict(plenary, id='senat:event:old-hash', meeting_no='31', raw={},
               source_url=plenary['raw']['programme_sources'][0]['url'])
    def fetch(url):
        if 'cinnost=rtyden' in url:
            return fixture('week-43.html')
        raise ValueError('Unavailable')
    result = collect(fetch, [old], [], date(2026,10,21), NOW, lookback=0, lookahead=0)
    retired = next(e for e in result['events'] if e['id'] == old['id'])
    assert retired['status'] == 'inactive'
    assert retired['raw']['superseded_by'] == plenary['id']


def test_changed_valid_html_cannot_silently_erase_confirmed_decision():
    old = record()
    new = record()
    new['metadata']['timeline'] = [e for e in new['metadata']['timeline'] if e['kind'] != 'senate_decision']
    new['metadata']['source_hash'] = 'changed-history'
    new['status'] = 'Unknown'
    merged = merge_history(new, old)
    assert merged['status'] == old['status']
    assert merged['metadata']['availability'] == 'stale'
    assert any(e['kind'] == 'senate_decision' for e in merged['metadata']['timeline'])
    assert merged['metadata']['conflicts'][-1]['kind'] == 'previously_verified_evidence_missing'


def test_current_unassigned_inventory_includes_older_treaties_and_reports():
    inventory = parse_unassigned(fixture('inventory-unassigned.html'))
    ordinary = {x['print_no']: x for x in inventory['ordinary']}
    assert set(ordinary) == {'227', '277', '278', '280', '282', '286', '293', '299', '301'}
    assert ordinary['227']['history_url'] == history_url('5582')
    # The list does not explicitly identify the period of ordinary rows.
    assert ordinary['227']['period'] is None
    assert ordinary['227']['source_url'] == UNASSIGNED
    assert len(ordinary['227']['source_hash']) == 64
    first_page = set(parse_index(fixture('index.html')))
    assert history_url('5582') not in first_page
    assert history_url('5632') not in first_page
    assert inventory['complete'] is False


def test_eu_inventory_keeps_separate_explicit_namespace_without_false_pairing():
    inventory = parse_unassigned(fixture('inventory-unassigned.html'))
    assert {(e['print_no'], e['period'], e['internal_id']) for e in inventory['eu']} == {
        ('N 196', 15, 'eu:2975'), ('N 197', 15, 'eu:2976'), ('K 208', 15, 'eu:2991')}
    assert all('/prezentace/historieHandler.do?' in e['history_url'] for e in inventory['eu'])
    assert not any('psp_link' in e for e in inventory['eu'])
    assert inventory['rows'] == 12


@pytest.mark.parametrize('body', ['<html>Request Rejected</html>', '<html>Maintenance</html>', None])
def test_unassigned_wrong_or_rejected_body_is_not_an_empty_complete_inventory(body):
    with pytest.raises(ValueError):
        parse_unassigned(body)


def test_official_partial_link_session_navigation_is_not_inventory_proof():
    with pytest.raises(ValueError, match='Expected current unassigned'):
        parse_unassigned(fixture('inventory-partial-wrong.html'))


def test_inventory_conflicting_row_and_history_identity_fails_closed():
    body = fixture('inventory-unassigned.html').replace('value=5582', 'value=9999')
    with pytest.raises(ValueError, match='Conflicting inventory'):
        parse_unassigned(body)


def test_index_proves_only_20_of_522_rows_not_full_inventory():
    proof = index_coverage(fixture('index.html'))
    assert proof == {'first': 1, 'last': 20, 'total': 522, 'unseen_rows': 502, 'complete': False}
    # An ignored GET page=2 still serving page one cannot be counted twice.
    assert index_coverage(fixture('index.html'))['first'] == 1


def test_missing_or_inconsistent_index_counts_never_prove_complete():
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(fixture('index.html'), 'html.parser')
    soup.select_one('span.listFootLimiterPosition').decompose()
    with pytest.raises(ValueError, match='Missing official index'):
        index_coverage(str(soup))
    soup = BeautifulSoup(fixture('index.html'), 'html.parser')
    soup.select_one('tr.body').decompose()
    with pytest.raises(ValueError, match='Inconsistent official index'):
        index_coverage(str(soup))


def test_new_discovery_preserves_identified_but_deferred_cases_and_explicit_gaps():
    calls = []
    def fetch(url):
        calls.append(url)
        if url == UNASSIGNED:
            return fixture('inventory-unassigned.html')
        if url.endswith('/historie'):
            return fixture('index.html')
        if 'neprojednavane' in url:
            return fixture('pending.xml')
        if 'cinnost=rtyden' in url:
            return fixture('week-43.html')
        if 'akce_rss' in url:
            return fixture('events.xml')
        raise ValueError('History temporarily unavailable')
    result = collect(fetch, [], [], date(2026,10,20), NOW, lookback=0, lookahead=0, max_cases=1)
    proof = result['report']['inventory']
    assert calls.count(UNASSIGNED) == 1
    assert calls.count(history_url('5582')) == 1
    assert proof['complete'] is False
    assert len(proof['detail_deferred_ids']) == 9
    assert {x['category'] for x in proof['gaps']} >= {'partially_heard_and_interrupted', 'other_periods', 'eu_details', 'unread_index_pages'}
    assert next(s for s in proof['sources'] if s['scope'] == 'index_page')['unseen_rows'] == 502
    assert result['report']['status'] == 'PARTIAL'
    assert not any('posledni_projednavane' in url or 'navigator.' in url for url in calls)


def test_inventory_and_detail_mismatch_preserves_previous_confirmed_state():
    old = record('300', '5655')
    def fetch(url):
        if url == UNASSIGNED:
            # This source claims a different number for the same immutable history ID.
            return fixture('inventory-unassigned.html').replace('5582', '5655')
        if url == old['source_url']:
            return fixture('history-300.html')
        raise ValueError('Unavailable')
    result = collect(fetch, [], [old], date(2026,10,20), NOW, lookback=0, lookahead=0, max_cases=1)
    retained = result['legislative_prints'][0]
    assert retained['metadata']['availability'] == 'stale'
    assert retained['metadata']['timeline'] == old['metadata']['timeline']
    assert any('identity conflict' in e['error'] for e in result['report']['errors'])


def test_current_inventory_cannot_silently_override_terminal_history():
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(fixture('inventory-unassigned.html'), 'html.parser')
    tr = soup.find('tr', id='5582')
    tr['id'] = '5644'
    tr.select_one('td strong a').string = '289'
    tr.select_one('a.history')['href'] = 'historie?action=detail&value=5644'
    # This test isolates the conflict guard, not the order of unrelated rows.
    # Bounded rotation across the complete inventory is verified separately below.
    for other in list(soup.select('tr[id]')):
        if other is not tr:
            other.decompose()
    def fetch(url):
        if url == UNASSIGNED:
            return str(soup)
        if url == history_url('5644'):
            return fixture('history-289.html')
        raise ValueError('Unavailable')
    result = collect(fetch, [], [], date(2026,10,20), NOW, lookback=0, lookahead=0, max_cases=1, max_statements=0)
    row = result['legislative_prints'][0]
    assert row['status'] == 'schvaluje návrh zákona'
    assert row['metadata']['open'] is True
    assert row['metadata']['availability'] == 'stale'
    assert row['metadata']['conflicts'][0]['kind'] == 'inventory_history_state_conflict'
    assert result['report']['status'] == 'PARTIAL'


def test_one_case_limit_retains_conflict_and_rotates_independently_of_inventory_order():
    from bs4 import BeautifulSoup
    target=history_url('5644')
    expected=record()
    assert expected['metadata']['open'] is False
    sequences=[]
    for reverse in (False,True):
        soup=BeautifulSoup(fixture('inventory-unassigned.html'),'html.parser')
        tr=soup.find('tr',id='5582');tr['id']='5644'
        tr.select_one('td strong a').string='289'
        tr.select_one('a.history')['href']='historie?action=detail&value=5644'
        if reverse:
            for table in soup.select('table'):
                rows=list(table.select('tr[id]'))
                if rows:
                    parent=rows[0].parent
                    for row in reversed(rows):parent.append(row.extract())
        count=len(parse_unassigned(str(soup))['ordinary'])
        pending=[];saved=[];selected=[];found=None
        def fetch(url):
            if url==UNASSIGNED:return str(soup)
            if url==target:return fixture('history-289.html')
            raise ValueError('Unavailable fixture source')
        for turn in range(count+1):
            now=f'2026-11-01T12:{turn:02d}:00+00:00'
            result=collect(fetch,[],saved,date(2026,11,1),now,lookback=0,lookahead=0,
                           max_cases=1,max_statements=0,pending_details=pending)
            report=result['report']['legislation']
            assert report['selected']==1 and len(report['selected_ids'])==1
            selected.extend(report['selected_ids'])
            pending=report['pending_details'];saved=result['legislative_prints']
            # Even after parsing terminal history the unresolved inventory conflict
            # must remain in the durable retry list, never as verified completion.
            assert any(p['url']==target for p in pending)
            if '5644' in report['selected_ids']:
                found=next(p for p in saved if p['source_url']==target)
                break
        assert found is not None and len(selected)<=count
        assert found['status']==expected['status']
        assert found['metadata']['source_hash']==expected['metadata']['source_hash']
        assert found['metadata']['availability']=='stale' and found['metadata']['open'] is True
        conflict=next(c for c in found['metadata']['conflicts'] if c['kind']=='inventory_history_state_conflict')
        assert len(conflict['evidence'])==2 and conflict['evidence'][1]['source_url']==target
        assert conflict['evidence'][1]['value']==expected['status']
        actual={e['id']:e for e in found['metadata']['timeline']}
        assert set(actual)>={e['id'] for e in expected['metadata']['timeline']}
        for event in expected['metadata']['timeline']:
            if event['kind']=='senate_decision':assert actual[event['id']]==event
        assert report['status']=='PARTIAL' and not report['refreshed_ids']
        again=collect(fetch,[],saved,date(2026,11,1),'2026-11-01T13:00:00+00:00',
                      lookback=0,lookahead=0,max_cases=1,max_statements=0,pending_details=pending)
        assert '5644' in again['report']['legislation']['selected_ids']
        kept=next(p for p in again['legislative_prints'] if p['source_url']==target)
        assert kept['status']==expected['status'] and kept['metadata']['availability']=='stale'
        assert any(p['url']==target for p in again['report']['legislation']['pending_details'])
        sequences.append(selected)
    assert sequences[0]==sequences[1]


def test_changed_inventory_provenance_keeps_previous_verified_witness():
    old = record()
    old['metadata']['inventory_evidence'] = {'source_url': UNASSIGNED, 'source_hash': 'old-proof'}
    new = record()
    new['metadata']['inventory_evidence'] = {'source_url': UNASSIGNED, 'source_hash': 'new-proof'}
    merged = merge_history(new, old)
    assert merged['metadata']['versions'][-1]['inventory_evidence']['source_hash'] == 'old-proof'
    assert merged['metadata']['inventory_evidence']['source_hash'] == 'new-proof'


def test_current_weekly_sources_include_events_outside_old_meeting_search():
    feed=rss(fixture('events-current.xml'))
    counts=[];allrows=[]
    for week in (45,46):
        url=f'https://www.senat.cz/zpravodajstvi/akce.php?cinnost=rtyden&cislo_tydne={week}&rok=2026&lng=cz'
        rows=parse_week(fixture(f'week-{week}.html'),url,'2026-11-02T01:00:00Z',feed)
        counts.append(len(rows));allrows+=rows
    assert counts==[17,1]
    assert len({r['id'] for r in allrows})==18
    assert any(r['event_type']=='kulatý stůl' for r in allrows)
    assert any(r['event_type']=='konference' for r in allrows)
    assert any('veřejné slyšení' in r['title'] for r in allrows)
    assert all(r['raw']['occurrence']=='planned' for r in allrows)


def test_weekly_coverage_is_separate_from_partial_print_inventory_and_preserves_failed_week():
    def fetch(url):
        if 'akce_rss' in url:return fixture('events-current.xml')
        if 'cislo_tydne=45' in url:return fixture('week-45.html')
        if 'cislo_tydne=46' in url:return fixture('week-46.html')
        raise ValueError('Other source intentionally unavailable')
    result=collect(fetch,[],[],date(2026,11,2),NOW,lookback=0,lookahead=13,max_cases=0)
    assert result['report']['status']=='PARTIAL'
    assert result['report']['calendar']['status']=='COMPLETE'
    assert len(result['events'])==18
    old=result['events'][0]
    def failed_week(url):
        if 'cislo_tydne=45' in url:raise TimeoutError('Source unavailable')
        return fetch(url)
    broken=collect(failed_week,[old],[],date(2026,11,2),NOW,lookback=0,lookahead=13,max_cases=0)
    assert broken['report']['calendar']['status']=='PARTIAL'
    assert broken['report']['calendar']['last_successful_at'] is None
    assert any(r['id']==old['id'] and r['raw']['availability']=='stale' for r in broken['events'])


def test_regular_stage_exposes_calendar_evidence_in_existing_sync_stats(monkeypatch):
    import runtime,senate_sync
    evidence={'status':'COMPLETE','scope':'official_weekly_event_inventory_only','from':'2026-11-02','through':'2026-11-15','checked_at':NOW,'sources':[]}
    monkeypatch.setattr(runtime,'STATS',{})
    monkeypatch.setattr(runtime,'get_all',lambda *a:[])
    monkeypatch.setattr(runtime,'upsert_changed',lambda *a:0)
    monkeypatch.setattr(runtime,'record_failure',lambda *a:None)
    legislation={'status':'PARTIAL','selected':0,'refreshed':0,'inventory_status':'PARTIAL'}
    monkeypatch.setattr(senate_sync,'collect',lambda *a,**kw:{'events':[],'agenda_items':[],'legislative_prints':[],'report':{'status':'PARTIAL','calendar':evidence,'legislation':legislation,'errors':[],'discovery':'Partial print inventory'}})
    result=senate_sync.run('https://mock.invalid','fixture',lambda *a:None,NOW,date(2026,11,2),None)
    assert runtime.STATS['senate_legislation']['inventory_status']=='PARTIAL'
    assert result['status']=='PARTIAL'
    assert runtime.STATS['senate_calendar']==evidence


def test_event_type_does_not_turn_mentions_of_committee_into_committee_meetings():
    from senate import kind
    assert kind('Předseda Senátu se za účasti předsedy Výboru oficiálně setká s delegací')=='další akce'
    assert kind('Pietní akt za účasti člena Výboru pro zdravotnictví')=='další akce'
    assert kind('34. schůze Výboru pro zahraniční věci')=='výbor'
    assert kind('Jednání členů Výboru s delegací')=='výbor'
    assert kind('2. schůze Podvýboru')=='podvýbor'
    assert kind('Seminář Výboru pro dopravu')=='seminář'
    assert kind('34. veřejné slyšení Senátu')=='veřejné slyšení'


@pytest.mark.parametrize('number,identity,psp', [('301','5656','331'),('277','5632',None)])
def test_current_official_history_without_plenary_heading(number,identity,psp):
    row = parse_history(fixture('history-'+number+'-open.html'),history_url(identity),'2026-11-02T00:00:00Z')
    assert row['id'] == f'senat:15:print:{number}'
    assert row['metadata']['open'] is True
    assert row['related_psp_print_no'] == psp
    assert any(e['kind']=='received' and e['date'] for e in row['metadata']['timeline'])
    assert not any(e['kind']=='senate_decision' for e in row['metadata']['timeline'])
    assert row['metadata']['committees']


def test_missing_history_requires_exact_container_and_dated_receipt():
    from bs4 import BeautifulSoup
    for change in ['container','receipt']:
        soup=BeautifulSoup(fixture('history-301-open.html'),'html.parser')
        if change=='container':soup.select_one('p.openingText').parent['class']=['unknown']
        else:
            for p in soup.select('p'):
                if 'Tento tisk byl předložen Senátu' in p.get_text(' '):p.decompose()
        with pytest.raises(ValueError,match='Missing Senate history'):
            parse_history(str(soup),history_url('5656'),'2026-11-02T00:00:00Z')


