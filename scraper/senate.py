"""Small Senate projections. Pure parsers; no database or network side effects.

Only explicit official links establish cross-chamber identity. Calendar entries are
plans, never proof of attendance or a legislative result.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from datetime import date, timedelta
from urllib.parse import parse_qs, urljoin, urlparse
from xml.etree import ElementTree as ET
from bs4 import BeautifulSoup

BASE = 'https://www.senat.cz'
INDEX = BASE + '/xqw/xervlet/pssenat/historie'
EVENTS_RSS = BASE + '/zpravodajstvi/akce_rss.php'
PENDING_RSS = BASE + '/dokumenty/zarazene_neprojednavane_tisky_rss.php'
UNASSIGNED = BASE + '/xqw/xervlet/pssenat/tabulka?action=neprojednane'
CONTRACT = 'senate-light-v1'


def clean(value):
    return re.sub(r'\s+', ' ', value or '').strip()


def plain(value):
    return ''.join(c for c in unicodedata.normalize('NFD', clean(value).lower())
                   if unicodedata.category(c) != 'Mn')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def official(url, base=BASE, chamber='senat.cz'):
    url = urljoin(base, url)
    p = urlparse(url)
    if p.scheme not in ('http', 'https') or p.hostname not in (chamber, 'www.' + chamber) or p.username or p.port not in (None, 80, 443):
        raise ValueError('Not an official source URL')
    return url.replace('http://', 'https://', 1)


def html_page(body):
    if not body or any(x in body.lower() for x in ('request rejected', '<title>access denied')):
        raise ValueError('Official source unavailable/rejected')
    return BeautifulSoup(body, 'html.parser')


def dates(text):
    result = []
    for d, m, y in re.findall(r'\b(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})\b', text):
        try:
            result.append(date(int(y), int(m), int(d)).isoformat())
        except ValueError:
            continue
    return result


def history_id(url):
    p = urlparse(official(url))
    if p.path != '/xqw/xervlet/pssenat/historie':
        raise ValueError('Not a Senate history URL')
    q = parse_qs(p.query)
    value = q.get('value', q.get('forEach.value', ['']))[0]
    if not re.fullmatch(r's?\d+', value):
        raise ValueError('Missing official history ID')
    return value.lstrip('s')


def history_url(identity):
    if not str(identity).isdigit():
        raise ValueError('Invalid history ID')
    return INDEX + '?action=detail&value=' + str(identity)


def rss(body):
    if '<!ENTITY' in body or '<!DOCTYPE' in body:
        raise ValueError('Unexpected RSS declarations')
    root = ET.fromstring(body.lstrip())
    if root.tag != 'rss' or root.find('channel') is None:
        raise ValueError('Expected official RSS')
    return [{'title': clean(i.findtext('title')), 'url': official(i.findtext('link') or ''),
             'description': clean(BeautifulSoup('<div>' + (i.findtext('description') or '') + '</div>', 'html.parser').get_text(' '))}
            for i in root.findall('./channel/item')]


def kind(title):
    text = plain(title)
    for needle, value in [('schuze senatu', 'plénum'), ('verejne slyseni', 'veřejné slyšení'), ('seminar', 'seminář'),
                          ('konferenc', 'konference'), ('kulaty stul', 'kulatý stůl'),
                          ('podvybor', 'podvýbor'), ('vybor', 'výbor'), ('komis', 'komise')]:
        if needle in text and (value not in ('podvýbor', 'výbor', 'komise') or re.search(r'\b(schuze|jednani|zasedani)\b', text)):
            return value
    return 'další akce'


def event_key(url):
    p = urlparse(official(url))
    q = parse_qs(p.query)
    if p.path.endswith('/akce.php') and q.get('cinnost') == ['jedna'] and q.get('id', [''])[0].isdigit():
        return q['id'][0]
    if p.path.endswith('/galerie.php') and q.get('aid', [''])[0].isdigit():
        return q['aid'][0]
    return None


def parse_week(body, url, now, rss_items=()):
    soup = html_page(body)
    rows, seen = [], set()
    for tr in soup.select('tr'):
        cells = tr.find_all('td', recursive=False)
        if len(cells) < 2 or not cells[0].select_one('.vat') and 'vat' not in cells[0].get('class', []):
            continue
        day = dates(cells[0].get_text(' ', strip=True))
        title_node = cells[1].find('strong')
        if not day or not title_node:
            continue
        title = clean(title_node.get_text(' '))
        links = []
        for a in cells[1].select('a[href]'):
            try:
                links.append({'title': clean(a.get_text(' ')), 'url': official(a['href'], url)})
            except ValueError:
                continue
        ids = {event_key(x['url']) for x in links} - {None}
        # RSS carries the official event ID even when the weekly row has no link.
        for item in rss_items:
            if plain(item['title']) == plain(title) and day[0] in dates(item['description']):
                key = event_key(item['url'])
                if key:
                    ids.add(key)
        if len(ids) > 1:
            raise ValueError('Conflicting official event IDs')
        official_id = next(iter(ids), None)
        # Unidentified rows deliberately retain a weaker, explicitly labelled ID.
        identity = 'senat:event:' + (official_id or 'unidentified:' + digest([title, day[0]])[:18])
        if identity in seen:
            continue
        seen.add(identity)
        times = re.findall(r'\b\d{1,2}:\d{2}\b', cells[0].get_text(' '))
        paragraphs = cells[1].find_all('p', recursive=False)
        place = clean(paragraphs[0].get_text(' ')) if paragraphs and not paragraphs[0].find('strong') else None
        cancelled = bool(re.search(r'^(?:zruseno|zrusena)\b|[-–]\s*zruseno\s*$', plain(title)))
        cancelled = cancelled or any(plain(p.get_text(' ')).strip(' .!') in
                                     ('zruseno', 'akce zrusena', 'akce je zrusena', 'akce se nekona')
                                     for p in cells[1].find_all('p'))
        programme = [x for x in links if re.search('pozvank|program', plain(x['title']))]
        raw = {'contract': CONTRACT, 'official_id': official_id, 'place': place,
               'end_time': times[1] if len(times) > 1 else None, 'programme_sources': programme,
               'occurrence': 'cancelled' if cancelled else 'planned',
               'source_url': url, 'source_hash': digest([title, day[0], times, place, links]),
               'availability': 'verified', 'verified_at': now,
               'coverage': 'programme document not extracted' if programme else 'no programme published in this row'}
        explicit_periods = {parse_qs(urlparse(x['url']).query).get('O', [''])[0] for x in programme} - {''}
        period = int(next(iter(explicit_periods))) if len(explicit_periods) == 1 and next(iter(explicit_periods)).isdigit() else None
        rows.append({'id': identity, 'institution': 'Senát', 'period': period, 'source_type': 'senat_week',
                     'event_type': kind(title), 'title': title, 'organ_name': title,
                     'event_date': day[0], 'event_time': times[0] if times else None,
                     'source_url': BASE + '/zpravodajstvi/akce.php?cinnost=jedna&id=' + official_id if official_id else url,
                     'status': 'cancelled' if cancelled else 'active', 'raw': raw,
                     'last_seen_at': now, 'source_updated_at': now})
    if not rows and not soup.select('table.calendarTable'):
        raise ValueError('Missing weekly calendar structure')
    return rows


def reconcile_event(row, previous):
    """Only same official ID proves a move. Missing rows never imply cancellation."""
    row = copy.deepcopy(row)
    if not previous:
        return row
    old, new = previous.get('raw', {}), row['raw']
    changes = list(old.get('changes', []))
    if old.get('official_id') and old['official_id'] == new.get('official_id') and old.get('source_hash') != new['source_hash']:
        changes.append({'observed_at': new['verified_at'], 'source_url': new['source_url'],
                        'previous': {k: previous.get(k) for k in ('event_date', 'event_time', 'title', 'status')},
                        'previous_source_hash': old.get('source_hash'), 'source_hash': new['source_hash']})
    new['changes'] = changes
    if old.get('source_hash') == new['source_hash'] and old.get('availability') == 'verified' and old.get('verified_at', '')[:10] == new['verified_at'][:10]:
        row['raw'] = copy.deepcopy(old)
    return row


def parse_index(body):
    soup = html_page(body)
    candidates = []
    for tr in soup.select('tr.body'):
        cells = tr.find_all('td', recursive=False)
        if len(cells) < 6:
            continue
        status = plain(cells[3].get_text(' '))
        if status == 'uzavren':
            continue
        a = next((a for a in cells[-1].select('a[href]') if 'forEach.action=detail' in a['href']), None)
        if a:
            candidates.append(history_url(history_id(urljoin(INDEX, a['href']))))
    if not soup.select('select[name="filter.value.id_obdobi"]'):
        raise ValueError('Missing Senate index structure')
    # One bounded index page is discovery, not a claim of exhaustive coverage.
    return sorted(set(candidates))


def index_coverage(body):
    """Read the publisher's actual range; HTTP 200 is not pagination proof."""
    soup = html_page(body)
    node = soup.select_one('span.listFootLimiterPosition')
    match = re.search(r'Záznam\s+(\d+)\.\s*-\s*(\d+)\.\s*\[(\d+)\]', clean(node.get_text(' ')) if node else '')
    if not match:
        raise ValueError('Missing official index range/total')
    first, last, total = map(int, match.groups())
    count = len(soup.select('tr.body'))
    if first < 1 or last < first or last > total or last - first + 1 != count:
        raise ValueError('Inconsistent official index range/rows')
    return {'first': first, 'last': last, 'total': total,
            'unseen_rows': total - count, 'complete': first == 1 and last == total}


def parse_unassigned(body, url=UNASSIGNED):
    """Current, unpaginated Senate table; do not turn its programme into results.

    Ordinary rows expose an immutable history ID, but not always the period:
    period must still be obtained from the history, never guessed from today.
    EU identities have their own official namespace and are reported separately.
    """
    soup = html_page(body)
    marker = soup.select_one('form input[name="action"][value="neprojednane"]')
    heading = plain(soup.get_text(' '))
    tables = soup.select('table.PE_tableHeading')
    if not marker or 'neprojednane tisky na schuzi senatu' not in heading or not tables:
        raise ValueError('Expected current unassigned print table, not session navigation')
    ordinary, eu = {}, {}
    count = 0
    for table in tables:
        for tr in table.select('tbody > tr'):
            cells = tr.find_all('td', recursive=False)
            if not cells:
                continue
            # Official empty EU section is a single spanning cell, not a print.
            # Unknown identity-less rows remain a hard contract failure.
            if (len(cells)==1 and cells[0].get('colspan','').isdigit()
                    and int(cells[0]['colspan'])>1 and
                    plain(cells[0].get_text(' '))=='pro vybrany vybor nebo komisi neexistuji projednavane eu tisky'):
                continue
            count += 1
            first = cells[0]
            a = first.select_one('a.history')
            if not a:
                raise ValueError('Inventory row has no official history identity')
            source = official(a['href'].strip(), url)
            if urlparse(source).path == '/xqw/xervlet/pssenat/historie':
                identity = history_id(source)
                number = first.select_one('strong')
                if not number or not clean(number.get_text(' ')).isdigit():
                    raise ValueError('Missing ordinary inventory print number')
                if tr.get('id') != identity:
                    raise ValueError('Conflicting inventory row/history ID')
                item = {'internal_id': identity, 'print_no': clean(number.get_text(' ')),
                        'period': None, 'history_url': history_url(identity),
                        'source_url': url, 'source_hash': digest(str(tr))}
                target, key = ordinary, identity
            elif urlparse(source).path == '/prezentace/historieHandler.do':
                q = parse_qs(urlparse(source).query)
                identity = q.get('id', [''])[0]
                label = next((clean(x.get_text(' ')) for x in first.select('a[href]')
                              if re.fullmatch(r'[A-Z]+\s+\d+/\d+', clean(x.get_text(' ')))), '')
                m = re.fullmatch(r'([A-Z]+)\s+(\d+)/(\d+)', label)
                if not identity.isdigit() or not m:
                    raise ValueError('Missing explicit EU print identity/period')
                item = {'internal_id': 'eu:' + identity, 'print_no': m[1] + ' ' + m[2],
                        'period': int(m[3]), 'history_url': source, 'source_url': url,
                        'source_hash': digest(str(tr))}
                target, key = eu, item['internal_id']
            else:
                raise ValueError('Unexpected inventory history namespace')
            if key in target and target[key] != item:
                raise ValueError('Conflicting duplicate inventory identity')
            target[key] = item
    if count != len(ordinary) + len(eu):
        raise ValueError('Duplicate/missing inventory rows; completeness cannot be asserted')
    return {'ordinary': list(ordinary.values()), 'eu': list(eu.values()),
            'rows': count, 'source_url': url, 'source_hash': digest(body),
            'scope': 'unassigned_only', 'complete': False}


def parse_history(body, url, now):
    url = history_url(history_id(url))
    soup = html_page(body)
    opening = soup.select_one('p.openingText')
    if not opening:
        raise ValueError('Missing print identity')
    header = clean(opening.get_text(' '))
    number = re.search(r'Senátní tisk č\.\s*(\d+)', header)
    # Official document links carry O; the ordinal text is a fallback for 15/16.
    periods = {parse_qs(urlparse(a['href']).query)['O'][0] for a in soup.select('a[href]')
               if 'senat.cz' in urljoin(url, a['href']) and 'O' in parse_qs(urlparse(a['href']).query)}
    ordinal = {'patnacte': 15, 'sestnacte': 16, 'ctrnacte': 14}
    fallback = next((v for k, v in ordinal.items() if k in plain(header)), None)
    if not number or len(periods) > 1 or (not periods and not fallback):
        raise ValueError('Ambiguous Senate print identity/period')
    period = int(next(iter(periods))) if periods else fallback
    if fallback and fallback != period:
        raise ValueError('Conflicting Senate period')
    pn = number.group(1)
    title_parts = [clean(t) for t in opening.stripped_strings]
    title = next((t for t in title_parts if t.startswith('Návrh') or t.startswith('Dohoda')), title_parts[-2] if len(title_parts) > 1 else header)
    psp_links = {}
    for a in soup.select('a[href]'):
        p = urlparse(urljoin(url, a['href']))
        if p.hostname not in ('psp.cz', 'www.psp.cz') or p.path != '/sqw/historie.sqw':
            continue
        q = {k.lower(): v[0] for k, v in parse_qs(p.query).items()}
        if q.get('o', '').isdigit() and q.get('t', '').isdigit():
            key = (int(q['o']), q['t'])
            psp_links[key] = {'institution': 'PSP', 'period': key[0], 'print_no': key[1],
                             'id': f'psp:{key[0]}:print:{key[1]}',
                             'url': official(a['href'], url, 'psp.cz'), 'source_url': url}
    conflicts = []
    if len(psp_links) > 1:
        conflicts.append({'kind': 'multiple_psp_links', 'evidence': list(psp_links.values())})
    linked = next(iter(psp_links.values())) if len(psp_links) == 1 else None
    heading = soup.find('h3', string=lambda x: x and 'Informace o jednání v Senátu' in x)
    if heading:
        section = heading.parent
    else:
        # Current reports/treaties can publish receipt and committee actions
        # without a plenary-history heading. Accept only their official local
        # history container with an explicit dated receipt, never page chrome.
        block = opening.parent
        section = block.select_one(':scope > div.tableModule') if 'contentBlock' in block.get('class', []) else None
        receipts = [p for p in section.select('p') if 'tento tisk byl predlozen senatu dne' in plain(p.get_text(' ')) and dates(p.get_text(' '))] if section else []
        if len(receipts) != 1:
            raise ValueError('Missing Senate history section or explicit dated receipt')
    timeline, committees, documents = [], [], []
    last_plenary_date = None
    for node in section.select('p, li'):
        if node.find(['p', 'li']):
            continue
        text = clean(node.get_text(' ')); low = plain(text); ds = dates(text)
        links = []
        for a in node.select('a[href]'):
            try:
                links.append({'title': clean(a.get_text(' ')), 'url': official(a['href'], url)})
            except ValueError:
                continue
        documents.extend(x for x in links if '/webdav/' in x['url'] or '/htmlhled?' in x['url'])
        typ = None; outcome = None; planned = False
        if 'postoupila' in low and 'senatu' in low or 'tento tisk byl predlozen senatu' in low:
            typ = 'received'
        elif 'organizacni vybor prikazal' in low:
            typ = 'assigned'
        elif node.select_one('a.committee'):
            typ = 'committee'
            organ = node.select_one('a.committee')
            committees.append({'name': clean(organ.get_text(' ')), 'url': official(organ['href'], url),
                               'guarantor': 'garancnim vyborem' in low})
            outcome = 'no_resolution' if 'neprijal' in low and 'usneseni' in low else 'resolution_published'
        elif 'senat zaradil tisk' in low:
            typ = 'plenary_hearing' if 'projednal' in low else 'plenary_scheduled'
            planned = typ == 'plenary_scheduled'
            last_plenary_date = ds[0] if ds else None
        elif low.startswith('svym usnesenim'):
            typ = 'senate_decision'
            m = re.search(r'výsledkem jednání\s*[-–]\s*(.+)', text, re.I)
            if not m:
                raise ValueError('Decision without explicit result')
            outcome = m.group(1).strip(' .')
            ds = ds or ([last_plenary_date] if last_plenary_date else [])
        elif 'vratil senat tisk' in low:
            typ = 'returned_psp'
        if typ:
            event = {'kind': typ, 'date': ds[0] if ds else None, 'planned': planned,
                     'text': text, 'outcome': outcome, 'source_url': url, 'links': links}
            event['id'] = digest([typ, text, links])[:20]
            if event['date'] and event['date'] > now[:10] and not planned:
                conflicts.append({'kind': 'future_actual_date', 'event_id': event['id'],
                                  'value': event['date'], 'source_url': url, 'text': text})
                event['date_conflict'] = True
            timeline.append(event)
    decisions = [e for e in timeline if e['kind'] == 'senate_decision' and 'doprovodn' not in plain(e['outcome'])]
    outcome = decisions[-1]['outcome'] if decisions else None
    if decisions:
        latest_date = decisions[-1]['date']
        conflicting = [e for e in decisions if e['date'] == latest_date]
        if len({plain(e['outcome']) for e in conflicting}) > 1:
            conflicts.append({'kind': 'conflicting_senate_decisions', 'evidence': conflicting,
                              'text': 'Different main outcomes on the same date; manual verification required'})
            outcome = 'Rozpor výsledků — vyžaduje ověření'
    terminal = outcome and any(x in plain(outcome) for x in ('schvaluje navrh zakona', 'zamita', 'nezabyvat', 'pozmenovaci navrhy', 'souhlas k ratifikaci'))
    metadata = {'contract': CONTRACT, 'internal_id': history_id(url), 'psp_link': linked,
                'psp_link_evidence': list(psp_links.values()), 'origin': 'senate_initiative' if 'navrh senatniho navrhu' in plain(header) else 'other',
                'timeline': timeline, 'committees': list({x['url']: x for x in committees}.values()),
                'documents': list({x['url']: x for x in documents}.values()),
                'conflicts': conflicts, 'open': not bool(terminal), 'availability': 'verified',
                'verified_at': now, 'source_hash': digest(str(opening.parent)),
                'coverage': 'Official history metadata; document contents/individual amendments not interpreted'}
    return {'id': f'senat:{period}:print:{pn}', 'institution': 'Senát', 'period': period,
            'print_no': pn, 'title': title, 'status': outcome or 'Projednávání / výsledek nedoložen',
            'source_url': url, 'related_psp_print_no': linked['print_no'] if linked else None,
            'metadata': metadata}


def merge_history(row, previous):
    row = copy.deepcopy(row)
    if previous:
        if row['id'] != previous['id'] or row['metadata']['internal_id'] != previous['metadata'].get('internal_id'):
            raise ValueError('Changed immutable print identity')
        old = previous['metadata']; meta = row['metadata']
        def pair(link):
            return (link.get('institution'),link.get('period'),str(link.get('print_no'))) if link else None
        if old.get('psp_link') and pair(old['psp_link'])!=pair(meta.get('psp_link')):
            meta['conflicts'].append({'kind':'changed_or_missing_official_psp_link',
                'evidence':[old['psp_link'],meta.get('psp_link')],
                'text':'Previous verified pairing retained; changed official evidence requires review'})
            meta['psp_link']=copy.deepcopy(old['psp_link'])
            row['related_psp_print_no']=previous.get('related_psp_print_no')
            meta.update(availability='stale',open=True,last_error='Cross-chamber link conflict')
        current_ids = {e['id'] for e in meta.get('timeline', [])}
        missing = [e for e in old.get('timeline', []) if not e.get('planned') and e['id'] not in current_ids]
        if missing:
            meta['timeline'].extend(copy.deepcopy(missing))
            meta['conflicts'].append({'kind': 'previously_verified_evidence_missing',
                                      'text': 'Earlier verified actions disappeared or changed; retained for review',
                                      'evidence': missing})
            meta['availability'] = 'stale'
            meta['last_error'] = 'Changed/missing verified actions require review; last verified status retained'
            row['status'] = previous['status']
            meta['open'] = True
        versions = list(old.get('versions', []))
        evidence_fields = ('timeline', 'documents', 'committees', 'psp_link', 'conflicts', 'inventory_evidence')
        evidence_changed = digest({k: old.get(k) for k in evidence_fields}) != digest({k: meta.get(k) for k in evidence_fields})
        if old.get('source_hash') != meta['source_hash'] or evidence_changed:
            # Keep prior verified evidence, including removals/corrections, not just a hash.
            versions.append({k: copy.deepcopy(v) for k, v in old.items() if k not in ('versions', 'last_error')})
        meta['versions'] = versions
        volatile = {'versions', 'verified_at', 'attempted_at', 'last_error'}
        if (digest({k: v for k, v in old.items() if k not in volatile}) ==
                digest({k: v for k, v in meta.items() if k not in volatile}) and
                old.get('verified_at', '')[:10] == meta['verified_at'][:10]):
            row['metadata'] = copy.deepcopy(old)
    return row


def stale(previous, message, now):
    row = copy.deepcopy(previous)
    field = 'metadata' if 'metadata' in row else 'raw'
    row[field].update(availability='stale', last_error=str(message)[:240], attempted_at=now)
    return row


def psp_followup(body, link, now):
    """Read only the PSP's post-Senate stage; never infer it from a Senate vote."""
    soup = html_page(body)
    title = clean(soup.title.get_text(' ')) if soup.title else ''
    if not re.search(r'\b' + re.escape(str(link['print_no'])) + r'\b', title):
        raise ValueError('Wrong PSP print')
    if not re.search(r'\b' + str(int(link['period'])) + r'\.\s*(?:volebni\s+)?obdobi\b', plain(soup.get_text(' '))):
        raise ValueError('Wrong or missing PSP period')
    result = []
    for li in soup.select('li.document-log-item'):
        text = clean(li.get_text(' ')); low = plain(text)
        if 'o navrhu zakona vracenem senatem hlasovano' not in low:
            continue
        decision_text = re.split(r'O návrhu zákona vráceném Senátem hlasováno', text, flags=re.I)[-1]
        ds = dates(decision_text)
        result.append({'id': digest(text)[:20], 'kind': 'psp_followup', 'date': ds[0] if ds else None,
                       'planned': False, 'text': text, 'source_url': link['url'], 'links': []})
    return result


def committee_statement(body, row, url):
    soup = html_page(body)
    for tag in soup.select('script, style'):
        tag.decompose()
    text = clean(soup.get_text(' '))
    # Office-to-HTML conversion splits digits across spans ("2 89", "1 5").
    compact = re.sub(r'(?<=\d)\s+(?=\d)', '', text)
    pn = re.search(r'Senátní tisk\s*č\.\s*(\d+)\b', compact, re.I)
    term = re.search(r'(\d+)\s*\.\s*FUNKČNÍ OBDOBÍ', compact, re.I)
    if not pn or pn[1] != str(row['print_no']) or not term or int(term[1]) != row['period']:
        raise ValueError('Resolution does not identify expected Senate print and period')
    # Preserve the recommendation verbatim; do not interpret individual PN votes.
    m = re.search(r'\bdoporučuje\b.{0,400}?(?:;|II\.)', text, re.I)
    if not m:
        raise ValueError('Committee recommendation not unambiguously extracted')
    return {'text': m[0].rstrip(';').strip(), 'source_url': url,
            'source_hash': digest(body), 'availability': 'verified',
            'scope': 'committee_recommendation_only'}
