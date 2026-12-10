"""Bounded Senate collection for the existing regular sync stage (no new runner).

No full historical RSS, PDF/vote export or automatic history pagination. Discovery
is explicitly partial; previously open cases remain watched across index pages.
"""
from datetime import date, timedelta
import runtime
from senate import (INDEX, EVENTS_RSS, PENDING_RSS, UNASSIGNED, CONTRACT, official, rss,
                    history_id, history_url, parse_index, parse_week, parse_history,
                    reconcile_event, merge_history, stale, psp_followup, dates, plain, committee_statement, digest,
                    parse_unassigned, index_coverage)


def local_deferral(exc):
    from runtime import SourceStageDeferred
    from daily_budget import DailyStageDeferred
    return isinstance(exc,(SourceStageDeferred,DailyStageDeferred))


def collect(fetch, old_events, old_prints, today, now, *, lookback=3, lookahead=21,
            max_cases=10, max_programmes=3, max_statements=2, programme=None,source_priority=None,pending_details=()):
    events, items, prints, errors = {}, {}, {}, []
    verified={'event':set(),'agenda_item':set(),'print':set()}
    old_by_url = {p['source_url']: p for p in old_prints if p.get('metadata', {}).get('contract') == CONTRACT}
    old_by_event = {p['id']: p for p in old_events}
    starts, ends = today - timedelta(days=lookback), today + timedelta(days=lookahead)
    calendar = {'from': starts.isoformat(), 'through': ends.isoformat(), 'checked_at': now,
                'scope': 'official_weekly_event_inventory_only',
                'status': 'PARTIAL', 'sources': [], 'last_successful_at': None}
    rss_items = []
    try:
        rss_items = rss(fetch(EVENTS_RSS))
    except Exception as exc:
        errors.append({'source_url': EVENTS_RSS, 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
    monday = starts - timedelta(days=starts.weekday())
    while monday <= ends:
        year, week, _ = monday.isocalendar()
        url = f'https://www.senat.cz/zpravodajstvi/akce.php?cinnost=rtyden&cislo_tydne={week}&rok={year}&lng=cz'
        try:
            body = fetch(url)
            parsed_week = parse_week(body, url, now, rss_items)
            calendar['sources'].append({'url': url, 'status': 'verified', 'source_hash': digest(body), 'rows': len(parsed_week)})
            for row in parsed_week:
                if starts.isoformat() <= row['event_date'] <= ends.isoformat():
                    events[row['id']] = reconcile_event(row, old_by_event.get(row['id']))
                    verified['event'].add(row['id'])
        except Exception as exc:
            calendar['sources'].append({'url': url, 'status': 'unavailable', 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
            errors.append({'source_url': url, 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
            for row in old_events:
                if (row.get('raw') or {}).get('source_url') == url:
                    events[row['id']] = stale(row, exc, now)
        monday += timedelta(days=7)
    calendar['status'] = 'COMPLETE' if calendar['sources'] and all(s['status'] == 'verified' for s in calendar['sources']) else 'PARTIAL'
    if calendar['status'] == 'COMPLETE':
        calendar['last_successful_at'] = now
    calendar['events'] = len(events)
    # Retire only an exactly proven legacy alias; never match by title similarity.
    import re
    for row in list(events.values()):
        if not row['raw'].get('official_id'):
            continue
        invitation_urls = {x['url'] for x in row['raw'].get('programme_sources', [])}
        meeting = re.search(r'(\d+)\.\s*schůze', row['title'], re.I)
        aliases = [old for old in old_events if old['id'] != row['id'] and
                   old.get('status') == 'active' and old.get('event_date') == row['event_date'] and
                   old.get('source_url') in invitation_urls and meeting and str(old.get('meeting_no')) == meeting[1] and
                   (old.get('raw') or {}).get('contract') != CONTRACT]
        if len(aliases) == 1:
            old = aliases[0]
            retired = dict(old, status='inactive', raw=dict(old.get('raw') or {}, superseded_by=row['id'], supersession_source=row['source_url']))
            events[old['id']] = retired
            row['raw']['legacy_ids'] = [old['id']]
    # Programmes are bounded; missing/unreadable programme never clears old items.
    def previous_programme(row):
        old=old_by_event.get(row['id']) or {}
        previous=old.get('raw') or {}
        current=row['raw'].get('programme_sources')
        same_date=old.get('event_date')==row['event_date']
        same_source=bool(current and previous.get('programme_sources') and
                         previous['programme_sources'][0]['url']==current[0]['url'])
        return previous if same_date and same_source else {}
    downloaded = 0
    for row in sorted(events.values(),key=lambda row:(previous_programme(row).get('programme_attempted_at') or '',
                                                       row['event_date']<today.isoformat(),row['event_date'],row['id'])):
        raw = row['raw']
        if raw.get('availability') != 'verified' or row.get('status') == 'inactive':
            continue
        urls = raw.get('programme_sources', [])
        previous = (old_by_event.get(row['id'], {}).get('raw') or {})
        if not urls or programme is None:
            continue
        retained=previous_programme(row)
        raw.update({field:retained[field] for field in ('programme_attempted_at','programme_hash','programme_versions')
                    if field in retained})
        if downloaded >= max_programmes:
            raw['coverage'] = 'Programme deferred by bounded document budget'
            continue
        downloaded += 1
        raw['programme_attempted_at']=now
        try:
            parsed = programme(urls[0]['url'], row)
            if not parsed:
                raise ValueError('Empty programme extraction is not proof of removal')
            items.update(parsed)
            verified['agenda_item'].update(k for k,v in parsed.items()if v.get('status')!='inactive')
            raw['programme_hash'] = digest({key: {k: v for k, v in item.items() if k not in ('last_seen_at', 'updated_at')}
                                            for key, item in parsed.items()})
            old_items = old_by_event.get(row['id'], {}).get('agenda_items', [])
            if previous.get('programme_hash') and previous['programme_hash'] != raw['programme_hash']:
                raw['programme_versions'] = previous.get('programme_versions', []) + [
                    {'source_url': urls[0]['url'], 'source_hash': previous['programme_hash'],
                     'items': old_items, 'superseded_at': now}]
                for old in old_items:
                    if old['id'] not in parsed and old.get('status') == 'active':
                        items[old['id']] = dict(old, status='inactive')
            raw['coverage'] = 'Programme extracted; this is a plan, not a result'
        except Exception as exc:
            raw['coverage'] = 'Programme unavailable; previously verified items retained'
            errors.append({'source_url': urls[0]['url'], 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
    candidates = [official(p['url']) for p in pending_details]
    carried={history_url(history_id(p['url'])):p for p in pending_details}
    stale_inventory=[]
    def inventory_body(url):
        try:return fetch(url)
        except Exception as exc:
            if local_deferral(exc):raise
            from runtime import cached_source_text, DatabaseUnavailable
            from foundation_source_failure import expected_source_failure
            if isinstance(exc,DatabaseUnavailable) or not (expected_source_failure(exc) or
                    type(exc) is ValueError and str(exc)=='Senate stage read budget exhausted; preserve last verified state'):raise
            try:body,proof=cached_source_text(url)
            except Exception as cache_error:
                # Keep the real failure visible, not just the fallback failure.
                raise ValueError(f'{exc}; cache fallback: {cache_error}') from exc
            proof={**proof,'fetch_error':str(exc)[:240]}
            stale_inventory.append(proof)
            return body
    # Round-robin oldest verified first, so a fixed budget cannot starve later cases.
    watched = sorted((p for p in old_by_url.values() if p['metadata'].get('open')),
                     key=lambda p: p['metadata'].get('attempted_at') or p['metadata'].get('verified_at', ''))
    candidates.extend(p['source_url'] for p in watched)
    inventory = {'complete': False, 'checked_at': now, 'sources': [],
                 'unassigned': {'ordinary': [], 'eu': []}, 'detail_deferred_ids': [],
                 'gaps': [
                     {'category': 'partially_heard_and_interrupted',
                      'source_url': 'https://www.senat.cz/xqw/xervlet/pssenat/tabulka?cid=pssenat_tabulka.pTabNavrhu&forEach.action=cast_projednane',
                      'reason': 'Not enumerated by this adapter: last local official-link probe returned session navigation; older initiatives/interrupted cases can be missing'},
                     {'category': 'other_periods',
                      'reason': 'Current public lists do not certify all carried open cases across periods; no historical enumeration'},
                 ]}
    try:
        body = inventory_body(UNASSIGNED)
        inventory['unassigned'] = parse_unassigned(body)
        inventory['sources'].append({'url': UNASSIGNED, 'source_hash': digest(body),
                                     'scope': 'unassigned_only', 'rows': inventory['unassigned']['rows']})
        candidates.extend(x['history_url'] for x in inventory['unassigned']['ordinary'])
        if inventory['unassigned']['eu']:
            inventory['gaps'].append({'category': 'eu_details',
                'reason': 'Explicit EU identities discovered; ordinary history parser cannot interpret their separate namespace',
                'identities': inventory['unassigned']['eu']})
    except Exception as exc:
        inventory['gaps'].append({'category': 'unassigned_source', 'reason': str(exc)[:240], 'source_url': UNASSIGNED})
        errors.append({'source_url': UNASSIGNED, 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
    try:
        body = inventory_body(INDEX)
        candidates.extend(parse_index(body))
        coverage = index_coverage(body)
        inventory['sources'].append({'url': INDEX, 'source_hash': digest(body), 'scope': 'index_page', **coverage})
        if not coverage['complete']:
            inventory['gaps'].append({'category': 'unread_index_pages',
                'reason': 'Rows outside the verified index page are not enumerated; GET paging was ignored and form POST rejected',
                'unseen_rows': coverage['unseen_rows'], 'source_url': INDEX})
    except Exception as exc:
        errors.append({'source_url': INDEX, 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
    try:
        body = inventory_body(PENDING_RSS)
        pending = rss(body)
        candidates.extend(history_url(history_id(x['url'])) for x in pending)
        inventory['sources'].append({'url': PENDING_RSS, 'source_hash': digest(body), 'scope': 'scheduled_unprocessed_only', 'rows': len(pending)})
    except Exception as exc:
        errors.append({'source_url': PENDING_RSS, 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
    # Canonicalize before dedup: the public index and RSS use different query forms.
    unique = list(dict.fromkeys(history_url(history_id(x)) for x in candidates))
    # Closed known prints are retained, but never become a historical polling list.
    unique = [u for u in unique if u not in old_by_url or old_by_url[u]['metadata'].get('open')]
    # A disappeared index row stays discoverable in the durable prior report.
    # Rotation uses attempts, not lexical IDs; a rejected prefix cannot monopolize slots.
    unique.sort(key=lambda u:(carried.get(u,{}).get('attempted_at') or old_by_url.get(u,{}).get('metadata',{}).get('attempted_at') or old_by_url.get(u,{}).get('metadata',{}).get('verified_at') or '',u))
    if source_priority:
        # Reuse the existing durable per-URL cooldown. A repeatedly failing new
        # identity must not consume every discovery slot ahead of healthy ones.
        fresh=sorted((u for u in unique if u not in old_by_url),key=lambda u:(source_priority(u)[:2],carried.get(u,{}).get('attempted_at') or '',u))
        unique=[u for u in unique if u in old_by_url]+fresh
    if watched and len(unique) > max_cases:
        # Reserve half the bounded batch for discovery, half for oldest watched work.
        prior = [u for u in unique if u in old_by_url]
        fresh = [u for u in unique if u not in old_by_url]
        cut = max(1, max_cases // 2)
        unique = prior[:cut] + fresh + prior[cut:]
    # Durable cooldown is not a processing attempt. Keep these identities in
    # pending_details, but spend the bounded batch on sources eligible now.
    ready=[u for u in unique if not source_priority or not source_priority(u)[0]]
    selected = ready[:max_cases]
    expected = {x['history_url']: x for x in inventory['unassigned']['ordinary']}
    resolved = set()
    statements = 0
    for url in selected:
        previous = old_by_url.get(url)
        try:
            row = parse_history(fetch(url), url, now)
            if url in expected:
                witness = expected[url]
                if row['metadata']['internal_id'] != witness['internal_id'] or row['print_no'] != witness['print_no']:
                    raise ValueError('Current inventory/history print identity conflict')
                row['metadata']['inventory_evidence'] = witness
                if not row['metadata']['open']:
                    row['metadata']['conflicts'].append({'kind': 'inventory_history_state_conflict',
                        'text': 'Current unassigned inventory and terminal history disagree; neither source is discarded',
                        'evidence': [witness, {'source_url': url, 'value': row['status']}]})
                    row['metadata'].update(open=True, availability='stale',
                        last_error='Inventory/history state conflict requires verification')
                resolved.add(witness['internal_id'])
            for event in row['metadata']['timeline']:
                if event['kind'] != 'committee' or event['outcome'] == 'no_resolution':
                    continue
                doc = next((l['url'] for l in event['links'] if '/htmlhled?' in l['url']), None)
                if not doc:
                    continue
                old_event = next((e for e in (previous or {}).get('metadata', {}).get('timeline', []) if e['id'] == event['id']), {})
                old_statement=old_event.get('statement') or {}
                if (old_statement.get('availability')=='verified' and old_statement.get('source_hash') and old_statement.get('text')
                        and old_statement.get('checked_at','')[:10]==now[:10]
                        and old_statement.get('source_url')==doc and
                        (previous or {}).get('metadata',{}).get('source_hash')==row['metadata']['source_hash']):
                    event['statement']=old_statement
                    continue
                if statements >= max_statements:
                    if old_event.get('statement'):
                        event['statement'] = old_event['statement']
                    event['statement_deferred']=True
                    continue
                statements += 1
                try:
                    from bs4 import BeautifulSoup
                    body = fetch(doc)
                    frame = BeautifulSoup(body, 'html.parser').select_one('iframe[src]')
                    if frame:
                        target = official(frame['src'], doc)
                        if '/doc2html/' not in target:
                            raise ValueError('Unexpected resolution preview frame')
                        body = fetch(target)
                    event['statement'] = committee_statement(body, row, doc)
                    event['statement']['checked_at']=now
                except Exception as exc:
                    if old_event.get('statement'):
                        event['statement'] = dict(old_event['statement'], availability='stale')
                    event['statement_error'] = str(exc)[:200]
                    errors.append({'source_url': doc, 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
            # A programme establishes only a planned hearing, with explicit period.
            from urllib.parse import parse_qs, urlparse
            for event in events.values():
                if event['event_type'] != 'plénum' or event['status'] == 'cancelled':
                    continue
                periods = {parse_qs(urlparse(x['url']).query).get('O', [''])[0] for x in event['raw'].get('programme_sources', [])}
                if str(row['period']) not in periods:
                    continue
                meeting = re.search(r'(\d+)\.\s*schůze', event['title'], re.I)
                actual = next((e for e in row['metadata']['timeline'] if e['kind'] == 'plenary_hearing' and
                               e['date'] == event['event_date'] and meeting and
                               re.search(r'\b' + re.escape(meeting[1]) + r'\.\s*schůzi', e['text'])), None)
                if actual:
                    event['raw'].update(occurrence='documented', occurrence_source=actual['source_url'])
                if any(x['event_id'] == event['id'] and str(x.get('print_no')) == row['print_no'] and x.get('print_institution') == 'Senát' for x in items.values()):
                    if not any(e['kind'] == 'plenary_hearing' and e['date'] == event['event_date'] for e in row['metadata']['timeline']):
                        row['metadata']['timeline'].append({'id': event['id'] + ':planned', 'kind': 'plenary_scheduled',
                            'date': event['event_date'], 'planned': True, 'text': 'Tisk uveden v oficiálním programu pléna; výsledek se z programu neodvozuje.',
                            'source_url': event['source_url'], 'links': event['raw']['programme_sources']})
            # A completed print may have just disappeared from the discovery page:
            # update watched records through the terminal transition, then stop polling.
            if row['metadata'].get('psp_link') and any(e['kind'] == 'returned_psp' for e in row['metadata']['timeline']):
                link = row['metadata']['psp_link']
                try:
                    body = fetch(link['url'])
                    row['metadata']['timeline'].extend(psp_followup(body, link, now))
                    # Different assignment dates are evidence conflict, not a choice.
                    from bs4 import BeautifulSoup
                    for li in BeautifulSoup(body, 'html.parser').select('li.document-log-item'):
                        text = li.get_text(' ', strip=True)
                        if 'organizacni vybor' in plain(text) and 'stanovil garancnim vyborem' in plain(text):
                            values = dates(text)
                            other = [e['date'] for e in row['metadata']['timeline'] if e['kind'] == 'assigned']
                            if values and other and values[0] not in other:
                                row['metadata']['conflicts'].append({'kind': 'assignment_date_conflict',
                                    'evidence': [{'value': other[0], 'source_url': url},
                                                 {'value': values[0], 'source_url': link['url']}], 'text': text})
                except Exception as exc:
                    row['metadata']['followup_availability'] = 'stale'
                    if previous:
                        row['metadata']['timeline'].extend(e for e in previous['metadata'].get('timeline', []) if e['kind'] == 'psp_followup')
                    errors.append({'source_url': link['url'], 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
            returned = any(e['kind'] == 'returned_psp' for e in row['metadata']['timeline'])
            followup = any(e['kind'] == 'psp_followup' for e in row['metadata']['timeline'])
            row['metadata']['awaiting_psp'] = returned and not followup
            if row['metadata']['awaiting_psp']:
                row['metadata']['open'] = True
            prints[row['id']] = merge_history(row, previous)
        except Exception as exc:
            errors.append({'source_url': url, 'error': str(exc)[:240], 'deferred':local_deferral(exc)})
            if previous:
                prints[previous['id']] = stale(previous, exc, now)
    for p in watched:
        if p['source_url'] not in selected:
            # Merely deferred is not a failed source attempt. Advancing its
            # timestamp here would repeatedly starve the same later identities.
            prints[p['id']] = p
    inventory['detail_deferred_ids'] = [x['internal_id'] for x in inventory['unassigned']['ordinary'] if x['internal_id'] not in resolved]
    refreshed=[p for p in prints.values() if p['source_url'] in selected and p['metadata'].get('availability')=='verified']
    statement_gaps=[e['id'] for p in prints.values() for e in p['metadata'].get('timeline',[])
                    if e.get('statement_deferred') or e.get('statement_error')]
    legislation={'scope':'bounded_selected_cases_not_full_inventory','status':
                 'COMPLETE' if selected and len(refreshed)==len(selected) and not statement_gaps else 'PARTIAL',
                 'selected':len(selected),'refreshed':len(refreshed),'deferred':max(0,len(unique)-len(selected)),
                 'selected_ids':[history_id(u) for u in selected],
                 'refreshed_ids':[p['id'] for p in refreshed],
                 'statement_gaps':statement_gaps,'statement_fetches':statements,
                 'inventory_status':'PARTIAL','checked_at':now}
    verified['print'].update(p['id']for p in refreshed)
    verified_urls={p['source_url'] for p in refreshed}
    legislation['pending_details']=[dict(carried.get(u,{}),url=u,
        first_detected_at=carried.get(u,{}).get('first_detected_at',now),
        attempted_at=now if u in selected else carried.get(u,{}).get('attempted_at'),
        reason='source_unverified' if u in selected else 'source_cooldown' if u not in ready else 'bounded_detail_budget',
        source_evidence=carried.get(u,{}).get('source_evidence') or inventory['sources'])
        for u in unique if u not in verified_urls]
    legislation['stale_inventory_sources']=stale_inventory
    if stale_inventory:legislation['status']='PARTIAL'
    if legislation['deferred']:legislation['status']='PARTIAL'
    operational_errors=sum(not e.get('deferred')for e in errors)
    local_deferrals=sum(bool(e.get('deferred'))for e in errors)
    return {'events': list(events.values()), 'agenda_items': list(items.values()),
            'legislative_prints': list(prints.values()),
            'report': {'contract': CONTRACT, 'status': 'PARTIAL'if errors or legislation['deferred'] or statement_gaps else 'SUCCESS',
                       'operational_status':'PARTIAL'if operational_errors else'SUCCESS',
                       'operational_errors':operational_errors,'local_deferrals':local_deferrals,
                       'coverage':{'status':'PARTIAL','scope':'current bounded inventory; cross-period/EU/interrupted not exhaustive'},
                       'entities_deferred_unverified':legislation['deferred']+len(statement_gaps)+sum(bool(e.get('deferred'))for e in errors),
                       'relevance_verified':{k:sorted(v)for k,v in verified.items()},
                       'calendar': calendar,'legislation':legislation,
                       'discovery': 'Current unassigned table + bounded index + pending feed + watched cases; interrupted/cross-period/EU coverage not complete',
                       'inventory': inventory,
                       'selected_cases': len(selected), 'deferred_cases': max(0, len(unique) - len(selected)),
                       'errors': errors}}



def run(api, key, fetch, now, today, programme, lookback=3, lookahead=21):
    import time
    from runtime import get_all, upsert_changed, record_failure
    # Existing authorization/lease/402 circuit breaker belongs to regular runner.
    old_events = get_all(api, key, 'events?select=*,agenda_items(*)&institution=eq.Sen%C3%A1t')
    old_prints = get_all(api, key, 'legislative_prints?select=*&institution=eq.Sen%C3%A1t&metadata->>open=eq.true')
    # A small identity-only closed index prevents rediscovered terminal prints
    # being treated as new, without transferring their full version histories.
    closed=get_all(api,key,'legislative_prints?select=id,source_url,contract:metadata->>contract&institution=eq.Sen%C3%A1t&metadata->>open=eq.false')
    old_prints.extend(dict(id=p['id'],source_url=p['source_url'],metadata={'contract':p['contract'],'open':False})
                      for p in closed if p.get('contract')==CONTRACT)
    prior=get_all(api,key,'sync_runs?select=pending:stats->senate_legislation->pending_details'
                  '&stats->senate_legislation->pending_details=not.is.null&order=started_at.desc,id.desc')
    pending=prior[0].get('pending') or [] if prior else []
    # Bound the already-existing Senate stage so PSP work retains the main budget.
    started = time.monotonic()
    seen = {}
    from runtime import cache_db
    with cache_db() as db:
        exists=db.execute("select 1 from sqlite_master where type='table' and name='source_failures'").fetchone()
        backoff=dict(db.execute('select url,retry_after from source_failures')) if exists else {}
    def source_priority(url):
        after=backoff.get(url,0)
        return (after>time.time(),after,url)
    def bounded_fetch(url):
        if url not in seen:
            if len(seen) >= 24 or time.monotonic()-started>=60:
                raise runtime.SourceStageDeferred('Senate stage read budget exhausted; preserve last verified state')
            seen[url] = None
            try:
                seen[url] = fetch(url)
            except Exception as exc:
                seen[url] = exc
        if isinstance(seen[url], Exception):
            raise seen[url]
        return seen[url]
    def bounded_programme(url, event):
        if time.monotonic()-started>=60:
            raise runtime.SourceStageDeferred('Senate programme budget exhausted')
        return programme(url, event)
    # Discover legislation before calendar/programme I/O can exhaust the shared
    # stage budget. collect() reuses these exact responses/exceptions via seen.
    # A rejected source is never bypassed; verified cache remains explicitly stale.
    for url in (INDEX,UNASSIGNED):
        try:bounded_fetch(url)
        except Exception:pass  # collect records the original failure/fallback.
    result = collect(bounded_fetch, old_events, old_prints, today, now, programme=bounded_programme if programme else None,
                     lookback=lookback, lookahead=lookahead,source_priority=source_priority,pending_details=pending)
    # Existing sync_runs.stats stores the bounded weekly-source evidence, even
    # when another stage or print-inventory coverage keeps the whole run PARTIAL.
    from runtime import STATS
    STATS['senate_calendar'] = result['report']['calendar']
    STATS['senate_legislation'] = result['report']['legislation']
    STATS['senate_legislation']['source_reads']=len(seen)
    STATS['senate_legislation']['collection_seconds']=round(time.monotonic()-started,3)
    for error in result['report']['errors']:
        if not error.get('deferred'):record_failure(ValueError(error['error']))
    # Coverage remains explicitly partial; it is not itself a transport failure.
    for table in ('events', 'agenda_items', 'legislative_prints'):
        rows = [{k: v for k, v in row.items() if k != 'agenda_items'} for row in result[table]]
        upsert_changed(api, key, table, rows)
        kind={'events':'event','agenda_items':'agenda_item','legislative_prints':'print'}[table]
        if runtime._regular_active:
            progress=runtime.stage_progress()
            progress.setdefault('relevance_verified',{})[kind]=result['report'].get('relevance_verified',{}).get(kind,[])
    from content_completeness import observe
    for event in result['events']:
        raw=event.get('raw') or {}
        if not raw.get('programme_sources'):
            observe(event['id'],'programme',raw.get('source_url') or event['source_url'],
                    verified=raw.get('availability')=='verified',
                    absence_verified=raw.get('coverage')=='no programme published in this row',
                    reason='Only the observed calendar row was checked, not an exhaustive document search',checked_at=now)
        for source in raw.get('programme_sources',[]):
            current=raw.get('coverage')=='Programme extracted; this is a plan, not a result'
            observe(event['id'],'programme',source['url'],verified=raw.get('availability')=='verified',
                    published=True,stored=current,extracted=current,partial=current and len(raw.get('programme_sources',[]))>1,
                    reason=raw.get('coverage'),repair=None if current else 'existing_senate_programme',checked_at=now)
    for row in result['legislative_prints']:
        meta=row.get('metadata') or {};link=meta.get('psp_link')
        observe(row['id'],'psp_senate_link',row['source_url'],verified=meta.get('availability')=='verified',
                published=bool(link),stored=bool(link),extracted=bool(link),partial=bool(meta.get('conflicts')),
                reason='Official link only; absence is not inferred from titles',checked_at=now)
    return result['report']
