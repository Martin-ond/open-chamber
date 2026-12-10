from __future__ import annotations
import os, json, re, hashlib
from datetime import date, timedelta, datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, parse_qs, urljoin
from io import BytesIO

import requests
from bs4 import BeautifulSoup
from docx import Document
from pypdf import PdfReader

import scrape
import policy
from agenda_structure import metadata_kind, HEADING
from runtime import get_all, upsert_changed, source_get, today as prague_today

LOOKAHEAD = int(os.getenv('LOOKAHEAD_DAYS', '21'))
LOOKBACK = int(os.getenv('LOOKBACK_DAYS', '3'))
UA = 'PSP-Monitoring/1.0 (+internal monitoring; source PSP.cz)'
AGENDA_EVENT_TYPES = {'výbor','podvýbor','komise'}

def headers(key, prefer=None):
    h = {'apikey': key, 'Content-Type': 'application/json'}
    if not key.startswith('sb_secret_'):
        h['Authorization'] = f'Bearer {key}'
    if prefer:
        h['Prefer'] = prefer
    return h

def get_json(api, key, path):
    return get_all(api, key, path)

def upsert(api,key,rows):
    return upsert_changed(api,key,'agenda_items',rows)

def mark_removed(api, key, ids):
    raise RuntimeError('Removal requires validated complete agenda reconciliation')

def fetch(url, timeout=30):
    r = source_get(url, headers={'User-Agent': UA}, timeout=timeout)
    r.raise_for_status()
    return r

def print_from_node(node, text):
    for a in node.find_all('a', href=True):
        if 'historie.sqw' in a['href'].lower():
            q = parse_qs(urlparse(a['href']).query)
            for k in ('t', 'T'):
                if q.get(k) and str(q[k][0]).isdigit():
                    return str(q[k][0])
    return scrape.extract_print(text)

def make_item(event, pos, title, rules, source_url, print_no=None):
    clean = re.sub(r'\s+', ' ', title).strip()
    pn = print_no or scrape.extract_print(clean)
    cats = policy.cat_for(clean, rules)
    key = (pn or clean.lower())
    stable = f'print:{pn}' if pn else 'title:' + hashlib.sha1(key.encode()).hexdigest()[:16]
    return scrape.Item(
        f'{event.id}:{stable}', event.id, pos, clean, pn, cats,
        policy.relevance(cats), source_url
    )

NAV_BOILERPLATE = re.compile(
    r'navštivte nás|schůze poslanecké sněmovny|schůze orgánů|prohlídka s výkladem|'
    r'dny otevřených dveří|virtuální prohlídka|průvodce poslaneckou sněmovnou|'
    r'kultura a umění|infocentrum|návštěva poslanecké sněmovny|vzdělávací semináře|'
    r'informační materiály|parlamentní knihovna|archiv ps|data agend ps|média|'
    r'tiskové zprávy|kontakt pro novináře|akreditace|fotogalerie|'
    r'informace v českém znakovém jazyce|poskytování informací|registr komunálních symbolů|'
    r'notifikační systém|registr oznámení poslanců|výroční finanční zprávy politických stran|'
    r'ochrana osobních údajů|gdpr',
    re.I
)

def is_navigation_boilerplate(text):
    clean = re.sub(r'\\s+', ' ', text or '').strip()
    if not clean:
        return False
    hits = NAV_BOILERPLATE.findall(clean)
    # One navigation phrase in a short legitimate agenda item is not enough.
    # Multiple hits, or a long navigation dump, is conclusive boilerplate.
    return len(hits) >= 2 or (len(clean) > 220 and bool(hits))

def agenda_from_html(html, event, rules):
    soup = BeautifulSoup(html, 'html.parser')
    main = soup.find('main') or soup.body or soup
    candidates = []

    for node in main.find_all(['li','tr','p','div','pre']):
        text = re.sub(r'\s+', ' ', ' '.join(node.stripped_strings)).strip()
        if not (8 <= len(text) <= 1800):
            continue
        if metadata_kind(text) or is_navigation_boilerplate(text):
            continue
        child_blocks = [x for x in node.find_all(['li','tr','p','div','pre'], recursive=False)
                        if ' '.join(x.stripped_strings).strip()]
        if node.name == 'div' and len(child_blocks) > 2:
            continue
        has_print = any('historie.sqw' in a.get('href','').lower() for a in node.find_all('a', href=True))
        numbered = bool(re.match(r'^\s*(?:bod\s*)?\d+[.)]?\s+', text, re.I))
        agendaish = bool(re.search(
            r'sněmovní\s+tisk|návrh\s+zákona|vládní\s+návrh|projednání|informace\s+o|'
            r'zpráva\s+o|petic[eí]|různé|sdělení\s+předsedy|schválení\s+(?:programu|pořadu)|'
            r'návrh\s+termínu|kontrola\s+usnesení',
            text, re.I
        ))
        if has_print or numbered or agendaish:
            candidates.append((node, text))

    for a in main.find_all('a', href=True):
        if 'historie.sqw' not in a.get('href','').lower():
            continue
        node = a.find_parent(['li','tr','p','div']) or a
        text = re.sub(r'\s+', ' ', ' '.join(node.stripped_strings)).strip()
        if 8 <= len(text) <= 1800:
            candidates.append((node, text))

    out, seen = [], set()
    for node, text in candidates:
        clean = re.sub(r'^\s*(?:bod\s*)?\d+[.)]?\s*', '', text, flags=re.I).strip()
        low = clean.lower()
        if metadata_kind(clean) or is_navigation_boilerplate(clean):
            continue
        if not clean or low in {'úvod','o výboru','členové','podvýbory','dokumenty','semináře','kontakty','hledat','english','česky'}:
            continue
        if low.startswith(('hlavní menu','poslanecká sněmovna','jednání a dokumenty','veřejnost a média','pozvánka na schůzi')):
            continue
        pn = print_from_node(node, clean)
        key = ('p:' + pn) if pn else ('t:' + low)
        if key in seen:
            continue
        seen.add(key)
        # Avoid orphan numeric rows such as "83" when a meaningful print row is also present.
        if re.fullmatch(r'\d{1,4}', clean) and not pn:
            continue
        out.append(make_item(event, len(out)+1, clean, rules, event.source_url, pn))
    return out

def attachment_url_from_html(html, base_url):
    soup = BeautifulSoup(html, 'html.parser')
    for a in soup.find_all('a', href=True):
        href = a.get('href','')
        txt = ' '.join(a.stripped_strings).lower()
        if 'orig2.sqw' in href.lower() and ('originál' in txt or 'dokument' in txt or 'docx' in txt or 'pdf' in txt):
            return urljoin(base_url, href)
    # PSP commonly uses the same idd for text2.sqw and orig2.sqw.
    q = parse_qs(urlparse(base_url).query)
    if q.get('idd'):
        return re.sub(r'text2\.sqw', 'orig2.sqw', base_url, flags=re.I)
    return None

def docx_paragraphs(content):
    doc = Document(BytesIO(content))
    paras = [re.sub(r'\s+', ' ', p.text).strip() for p in doc.paragraphs]
    return [p for p in paras if p]

def pdf_lines(content):
    reader = PdfReader(BytesIO(content))
    text = '\n'.join((p.extract_text() or '') for p in reader.pages)
    return [re.sub(r'\s+', ' ', x).strip() for x in text.splitlines() if re.sub(r'\s+', ' ', x).strip()]

def programme_rows(lines):
    """Extract complete agenda section from DOCX/PDF text without relying on visible numbering."""
    start_rx = re.compile(r'^(?:návrh\s+)?(?:programu|pořadu|program|návrh programu|návrh pořadu)\s*:?$', re.I)
    start_contains = re.compile(r'návrh\s+(?:programu|pořadu)|pořad\s+jednání|návrh\s+programu', re.I)
    stop_rx = re.compile(
        r'^(?:v\s+praze\s+dne|předseda|místopředseda|ověřovatel|elektronicky\s+podepsáno|'
        r'předsedkyně|místopředsedkyně|další\s+pozvaní\s+hosté|za\s+správnost|vyřizuje|kontakt)|\bv\.\s*r\.$',
        re.I
    )
    boiler = re.compile(
        r'^(?:\d{1,2}[.:]\d{2}\s*hod\.?|uvede:|zpravodaj:|přizván:|přizvaní:|za\s+předkladatele:|hosté?:|'
        r'místo konání|která se koná|poslanecká sněmovna)',
        re.I
    )

    start = None
    for i, line in enumerate(lines):
        if HEADING.fullmatch(line.strip()):
            start = i + 1
            break

    if start is None:
        # Fallback: if no explicit heading exists, use substantive numbered/agenda-like lines.
        rows = []
        for line in lines:
            if stop_rx.search(line):
                break
            if metadata_kind(line) or boiler.search(line):
                continue
            if re.match(r'^\s*\d+[.)]\s+', line) or re.search(
                r'schválení|informace\s+o|zpráva\s+o|projednání|různé|sdělení\s+předsedy|'
                r'návrh\s+termínu|sněmovní\s+tisk|vládní\s+návrh|petic',
                line, re.I
            ):
                rows.append(re.sub(r'^\s*\d+[.)]\s*', '', line).strip())
        return rows

    rows = []; section_day=None
    for line in lines[start:]:
        if stop_rx.search(line):
            break
        if re.fullmatch(r'\d{1,2}\.\s*\d{1,2}\.\s*\d{4}',line):
            section_day=line;continue
        if re.match(r'^(?:pondělí|úterý|středa|čtvrtek|pátek|sobota|neděle)\s+\d{1,2}\.',line,re.I):
            from sync_calendar import pdate
            day=pdate(line)
            if day:section_day=f'{day.day}. {day.month}. {day.year}';continue
        if re.match(r'(?:(?:ve|v|od)\s+)?\d{1,2}[.:]\d{2}\b',line,re.I):
            # A time followed by a description is not a numbered item (14.30 != item 14).
            parts=re.split(r'\s+[–-]\s+',line,maxsplit=1)
            if len(parts)==1:continue
            line=parts[1]
        if re.fullmatch(r'(?:(?:ve|v|od)\s+)?\d{1,2}[.:]\d{2}.*(?:hodin|hod\.)',line,re.I):continue
        if metadata_kind(line) or boiler.search(line):
            continue
        clean = re.sub(r'^\s*\d+[.)]\s*', '', line).strip()
        if not clean:
            continue
        # Skip standalone time markers or headings.
        if re.fullmatch(r'\d{1,2}[.:]\d{2}\s*(?:hod\.)?', clean, re.I):
            continue
        rows.append((section_day+' – ' if section_day else '')+clean)

    # Deduplicate while preserving order.
    seen, out = set(), []
    for row in rows:
        key = row.lower()
        if key not in seen:
            seen.add(key)
            out.append(row)
    return out

def agenda_from_attachment(url, event, rules):
    r = fetch(url, timeout=40)
    content = r.content
    ctype = (r.headers.get('content-type') or '').lower()
    lines = []
    try:
        if content.startswith(b'PK') or 'wordprocessingml' in ctype or 'officedocument' in ctype:
            lines = docx_paragraphs(content)
        elif content.startswith(b'%PDF') or 'pdf' in ctype:
            lines = pdf_lines(content)
        else:
            return []
    except Exception as ex:
        print('WARN attachment parse', url, ex)
        return []

    rows = programme_rows(lines)
    return [make_item(event, i+1, title, rules, url) for i, title in enumerate(rows)]

def one_event(e, rules):
    event = scrape.Event(
        e['id'], 'calendar', e['event_type'], e.get('title') or '',
        e.get('organ_name'), e.get('meeting_no'), e['event_date'], None, e['source_url']
    )
    html = None
    html_error = None
    try:
        rr = fetch(e['source_url'], timeout=30)
        html = rr.text
    except Exception as ex:
        html_error = ex

    items = agenda_from_html(html, event, rules) if html else []

    # Public events are not committee agendas. Store exactly one clean content item
    # and use the whole detail page only as relevance corpus, never as multiple agenda rows.
    if e.get('event_type') in {'seminář','kulatý stůl','konference','veřejné slyšení','slyšení','akce','mezinárodní akce'}:
        title = e.get('title') or 'Parlamentní akce'
        raw = e.get('raw') or {}
        context = ''
        if isinstance(raw, dict):
            context = raw.get('public_context') or raw.get('calendar_text') or ''
        corpus = (title + ' ' + context[:1600]).strip()
        cats = policy.cat_for(corpus, rules)
        pn = scrape.extract_print(corpus)
        item = scrape.Item(
            f"{e['id']}:public-event", e['id'], 1, title, pn, cats,
            policy.relevance(cats), e['source_url']
        )
        return [item], None, e['source_url']

    # For committees, prefer complete original DOCX/PDF if HTML is absent or incomplete.
    attachment = attachment_url_from_html(html or '', e['source_url'])
    attachment_items = []
    if attachment:
        try:
            attachment_items = agenda_from_attachment(attachment, event, rules)
        except Exception as ex:
            print('WARN attachment agenda', attachment, ex)

    # Use attachment if it provides more substantive rows than generated HTML.
    if len(attachment_items) > len(items):
        items = attachment_items

    if not items and html_error:
        return [], html_error, e['source_url']
    return items, None, e['source_url']

def main():
    api = os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key = os.environ['SUPABASE_SERVICE_ROLE_KEY']
    today = prague_today()
    start = today - timedelta(days=LOOKBACK)
    end = today + timedelta(days=LOOKAHEAD)
    rules = get_json(api, key, 'category_rules?select=name,keywords,enabled&enabled=eq.true')
    evs = get_json(
        api, key,
        f'events?select=id,event_type,title,organ_name,meeting_no,source_url,event_date,raw'
        f'&event_date=gte.{start.isoformat()}&event_date=lte.{end.isoformat()}'
        f'&institution=eq.PSP&event_type=neq.pl%C3%A9num&status=eq.active'
    )
    evs = [e for e in evs if e.get('event_type') in AGENDA_EVENT_TYPES and e.get('source_url')]

    now = datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
    rows = {}

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(one_event, e, rules) for e in evs]
        for fut in as_completed(futures):
            items, err, url = fut.result()
            if err:
                print('WARN agenda', url, err)
                continue
            for item in items:
                d = scrape.asdict(item)
                d['last_seen_at'] = now
                d['status'] = 'active'
                rows[d['id']] = d

    upsert(api, key, list(rows.values()))
    # Heuristic HTML extraction is not evidence of a complete programme.
    # Only the validated original-document reconciler may retire missing rows.
    print(json.dumps({'agenda_items': len(rows), 'events_checked': len(evs), 'stale_removed': 0}, ensure_ascii=False))

if __name__ == '__main__':
    raise SystemExit('Use run_sync.py; standalone heuristic agenda writes are disabled.')
