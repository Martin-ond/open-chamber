"""Supplementary SD inventory. Advisory only: never authorizes entity writes.

The source cache and parsed cache are disposable; loss changes priority only.
HTML remains independently scheduled, including when this snapshot is unchanged.
"""
from datetime import datetime, timedelta, timezone
from contextlib import closing
from email.utils import parsedate_to_datetime
from io import BytesIO
from itertools import zip_longest
from zipfile import ZipFile, BadZipFile
import zlib
import hashlib
import json
import time
from unicodedata import normalize
from urllib.parse import urlsplit, parse_qs
from xml.etree import ElementTree

import requests

import runtime
from daily_budget import DailyStageDeferred
from psp_registry import PERIOD_ORG, PRAGUE, psp_date, unl_rows

URL = 'https://www.psp.cz/eknih/cdrom/opendata/sd.zip'
PRINT_RSS_URL = 'https://www.psp.cz/rss/tisky.rss'
VERSION = 'pn-inventory-1'


def rss_documents(content, now, period=10):
    """Print-document publications. RSS never identifies an individual SD."""
    if len(content)>256_000 or b'<!DOCTYPE' in content.upper():
        return None
    try:
        root = ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError, LookupError):
        return None
    channel=root.find('channel')
    if root.tag != 'rss' or channel is None:
        return None
    documents = []
    cutoff = now-timedelta(days=7)
    for item in root.findall('channel/item'):
        try:
            url = urlsplit(item.findtext('link', '').strip())
            params = parse_qs(url.query, keep_blank_values=True)
            numbers = params.get('t', [])
            if (url.scheme != 'https' or url.netloc not in ('www.psp.cz', 'public.psp.cz', 'psp.cz')
                    or url.path != '/sqw/historie.sqw' or params.get('o') != [str(period)]
                    or len(numbers) != 1):
                continue
            no = numbers[0]
            if not (no.isascii() and no.isdigit() and not no.startswith('0')):
                continue
            published = parsedate_to_datetime(item.findtext('pubDate', ''))
            if published.tzinfo is None or not cutoff <= published <= now:
                continue
        except (ValueError, OverflowError, TypeError):
            continue
        suffix=params.get('rss-cz',[])
        suffix=suffix[0] if len(suffix)==1 and suffix[0].isascii() and suffix[0].isdigit() else None
        title=item.findtext('title','').casefold()
        kind=('amendment_summary' if suffix is not None and
              'pozměňovací a jiné návrhy' in ' '.join(title.split()) else 'print_document')
        documents.append(dict(print_no=no, suffix=suffix, published_at=published.isoformat(),
                              kind=kind, source_url=url.geturl(),title=item.findtext('title','').strip()))
    return documents


def rss_publications(content, now, period=10):
    newest = {}
    for row in rss_documents(content,now,period) or ():
        no=row['print_no']
        published=datetime.fromisoformat(row['published_at']).timestamp()
        newest[no] = max(newest.get(no, 0), published)
    return newest


def load_rss_publications(now):
    """One optional read through the regular shared cache and source guards."""
    if not runtime.source_ready(PRINT_RSS_URL):
        return {}
    timeout = runtime.source_timeout(PRINT_RSS_URL, read=12)
    try:
        # Leave time for one ordinary register check as well as this signal.
        runtime.check_stage_source(2*sum(timeout))
        with runtime.bounded_source_attempts(1):
            response = runtime.source_get(PRINT_RSS_URL, timeout=timeout)
    except (runtime.SourceUnavailable, runtime.SourceRejected, requests.RequestException):
        return {}
    return rss_publications(response.content, now)


def parse(content, period=10):
    if period not in PERIOD_ORG:
        raise ValueError('Unverified period mapping')
    if len(content) > 6_000_000:
        raise ValueError('SD compressed size exceeds parser limit')
    with ZipFile(BytesIO(content)) as archive:
        if archive.namelist() != ['sd_dokument.unl']:
            raise ValueError('Unexpected SD archive members')
        if archive.getinfo('sd_dokument.unl').file_size > 12_000_000:
            raise ValueError('SD expanded size exceeds parser limit')
        rows = unl_rows(archive.read('sd_dokument.unl').decode('cp1250'), 9)
    result = {}
    official_ids = set()
    for row in rows:
        if len(row) != 9:
            raise ValueError('Unexpected SD schema')
        if row[1] != PERIOD_ORG[period] or row[3] != '13':
            continue
        for value in (row[0], row[2], row[6]):
            if not value.isascii() or not value.isdigit() or int(value) <= 0 or str(int(value)) != value:
                raise ValueError('Ambiguous SD identity')
        sd = row[2]
        if sd in result or row[0] in official_ids:
            raise ValueError('Duplicate SD identity')
        if row[8]:
            datetime.strptime(row[8], '%Y-%m-%d %H:%M:%S')
        official_ids.add(row[0])
        result[sd] = dict(sd_no=sd, print_no=row[6], official_sd_id=row[0],
                          row_sha256=hashlib.sha256(json.dumps(row, ensure_ascii=False,
                                                  separators=(',', ':')).encode()).hexdigest(),
                          source_timestamp=row[8] or None)
    if not result:
        raise ValueError('Empty current-period SD inventory is not absence evidence')
    return result


def _key(period):
    return VERSION + ':' + str(period)


def _state(period):
    with closing(runtime.cache_db()) as db, db:
        row = db.execute('select value from parsed where key=?', (_key(period),)).fetchone()
    try:
        state = json.loads(row[0]) if row else {}
        return state if isinstance(state, dict) else {}
    except (ValueError, TypeError):
        return {}


def _save(period, state):
    with closing(runtime.cache_db()) as db, db:
        db.execute('insert or replace into parsed values (?,?)', (_key(period), json.dumps(state)))


def load(period=10):
    """Shared bounded HTTP/cache transport; 304 always reuses the real ZIP body."""
    failure = None
    try:
        runtime.source_get(URL, timeout=runtime.source_timeout(URL, read=12))
    except (runtime.DatabaseUnavailable, runtime.SourceStageDeferred, DailyStageDeferred):
        raise
    except Exception as exc:
        failure = type(exc).__name__
    with closing(runtime.cache_db()) as db, db:
        cached = db.execute('select body,modified,checked,hash from sources where url=?', (URL,)).fetchone()
    if not cached:
        return dict(state='UNAVAILABLE', source_url=URL, failure=failure or 'NoCachedSnapshot')
    body, modified, checked, digest = cached
    if (not isinstance(body, bytes) or hashlib.sha256(body).hexdigest() != digest
            or not isinstance(checked, (int, float)) or not 0 <= time.time()-checked <= 7*86400):
        return dict(state='UNAVAILABLE', source_url=URL, failure='InvalidCachedSnapshot')
    try:
        rows = parse(body, period)
    except (ValueError, UnicodeError, BadZipFile, EOFError, RuntimeError, zlib.error) as exc:
        return dict(state='UNAVAILABLE', source_url=URL, failure=type(exc).__name__)
    return dict(state='CACHED_AFTER_FAILURE' if failure else 'OBSERVED', source_url=URL,
                sha256=digest, checked_at=checked, last_modified=modified,
                observed_at=datetime.now(timezone.utc).isoformat(), failure=failure,
                freshness='snapshot_only_not_live_completeness', period=period, rows=rows)


def local_inventory(local_rows, period=10):
    local = {}
    for row in local_rows:
        # Explicit official registry URL also binds legacy rows with no period.
        source = urlsplit(row.get('source_url') or '')
        query = parse_qs(source.query)
        bound_url = (source.scheme=='https' and source.netloc=='www.psp.cz'
                     and source.path=='/sqw/ppn.sqw' and query.get('o')==[str(period)]
                     and query.get('ct')==[str(row.get('print_no'))])
        explicit_period = row.get('period')
        if (row.get('institution') != 'PSP'
                or (explicit_period is not None and str(explicit_period) != str(period))
                or (explicit_period is None and not bound_url)):
            continue
        sd = str(row.get('sd_no') or row.get('amendment_no') or '')
        no = str(row.get('print_no') or '')
        if sd.isascii() and sd.isdigit() and no.isascii() and no.isdigit():
            local.setdefault(sd, set()).add(no)
    return local


def plan(snapshot, local_rows, period=10):
    """Explicit period/SD/print only. Never infer identity from titles or id_x."""
    if 'rows' not in snapshot:
        return dict(snapshot, priority_prints=[], pending={}, counts={})
    previous = _state(period)
    prior = previous.get('rows', {})
    pending = dict(previous.get('pending', {}))
    local = local_inventory(local_rows,period)
    counts = {}
    for sd, row in snapshot['rows'].items():
        reason = None
        if sd in prior and any(prior[sd][field] != row[field] for field in ('official_sd_id', 'print_no')):
            reason = 'identity_conflict'
        elif sd not in local:
            reason = 'not_in_verified_local_inventory'
        elif local[sd] != {row['print_no']}:
            reason = 'identity_conflict'
        elif sd in prior and prior[sd] != row:
            reason = 'snapshot_row_changed'
        if reason:
            pending[sd] = dict(print_no=row['print_no'], reason=reason)
            if reason == 'identity_conflict':
                related = set(local.get(sd, set()))
                if sd in prior:related.add(prior[sd]['print_no'])
                pending[sd]['related_prints'] = sorted(related, key=int)
    # Absence is diagnostic only. Never discard existing records or pending work.
    missing = sorted(set(local)-set(snapshot['rows']), key=int)
    previous_only = sorted(set(prior)-set(snapshot['rows']), key=int)
    # A shrinking/older snapshot is not a deletion signal. Retain its unresolved
    # identities and flag the loss of previously observed membership explicitly.
    for sd in previous_only:
        pending.setdefault(sd, dict(print_no=prior[sd]['print_no'], reason='not_in_latest_snapshot'))
    for value in pending.values():
        counts[value['reason']] = counts.get(value['reason'], 0)+1
    state = dict(previous, rows=snapshot['rows'], pending=pending)
    _save(period, state)
    return dict({k:v for k,v in snapshot.items() if k!='rows'},
                row_count=len(snapshot['rows']), counts=counts, pending=pending,
                local_only_sd=missing, previous_only_sd=previous_only, priority_prints=sorted(
                    {no for p in pending.values() for no in [p['print_no'], *p.get('related_prints', [])]}, key=int),
                complete=False, authority='advisory_only_no_canonical_writes')


def confirm_html(no, observed, period=10):
    """Called only after confirmed HTML writes. A mismatch stays pending."""
    state = _state(period)
    rows = state.get('rows', {})
    expected = {sd for sd,r in rows.items() if r['print_no']==str(no)}
    actual = {str(r['amendment_no']) for r in observed}
    # Cross-print conflicts cannot be cleared merely by reading one registry.
    for sd in expected & actual:
        item = state.get('pending', {}).get(sd, {})
        if item.get('reason') != 'identity_conflict':
            state.get('pending', {}).pop(sd, None)
    _save(period, state)
    return dict(zip_only=sorted(expected-actual, key=int), html_only=sorted(actual-expected, key=int),
                identity_conflicts=sorted(sd for sd,p in state.get('pending', {}).items()
                                          if p['print_no']==str(no) and p['reason']=='identity_conflict'))


def pending_registers(period=10):
    return {k:v for k,v in _state(period).get('register_pending',{}).items()
            if isinstance(k,str) and k.isascii() and k.isdigit() and int(k)>0 and isinstance(v,dict)}


def defer_register(no, reason, period=10):
    if not str(no).isascii() or not str(no).isdigit() or int(no)<=0:
        raise ValueError('Invalid register identity')
    state=_state(period);pending=state.setdefault('register_pending',{})
    now=time.time();prior=pending.get(str(no),{})
    pending[str(no)]=dict(reason=reason,first_deferred_at=prior.get('first_deferred_at',now),
                          last_deferred_at=now)
    _save(period,state)


def confirm_register(no, period=10):
    state=_state(period);state.setdefault('register_pending',{}).pop(str(no),None)
    _save(period,state)


def restore_registers(previous, period=10):
    """Recover advisory pending work from existing sync_runs reports after cache loss."""
    state=_state(period);pending=state.setdefault('register_pending',{})
    for no,value in previous.items():
        if (isinstance(no,str) and no.isascii() and no.isdigit() and str(int(no))==no
                and int(no)>0 and isinstance(value,dict)):
            pending.setdefault(no,dict(value))
    _save(period,state)


def ordered_prints(central, priorities, checked, *, pending=None, current=(), canonical_pending=()):
    """Fair merge: alternating urgent and oldest HTML, no print is filtered out."""
    pending=pending or {}
    canonical_pending=set(canonical_pending)
    all_prints = set(central) | set(priorities) | set(pending) | canonical_pending
    key = lambda n:(checked(n), int(n))
    urgent_ids=set(priorities)|set(pending)|canonical_pending
    current_pending=set(current)&set(pending)
    urgent = sorted(urgent_ids,key=lambda n:(n not in canonical_pending,n not in current_pending,
                    pending.get(n,{}).get('first_deferred_at',float('inf')),*key(n)))
    routine = sorted(all_prints-urgent_ids, key=key)
    result = []
    while urgent or routine:
        if urgent:result.append(urgent.pop(0))
        if routine:result.append(routine.pop(0))
    return result


def process_priorities(snapshot, now, period=10):
    """Use recent official lifecycle facts for scheduling, not PN legal status."""
    if snapshot.get('state') != 'CACHED_SNAPSHOT_ONLY' or snapshot.get('refresh_error'):
        return set(), set(), set()
    try:
        age = now - datetime.fromisoformat(snapshot['snapshot_modified'])
    except (KeyError, TypeError, ValueError):
        return set(), set(), set()
    if not timedelta(0) <= age <= timedelta(days=2):
        return set(), set(), set()

    active, closed, recently_closed = set(), set(), set()
    for case in snapshot.get('registry', {}).get('cases', []):
        no = case.get('print_no')
        if case.get('period') != period or not isinstance(no,str) or not no.isascii() or not no.isdigit() or int(no)<=0:
            continue
        metadata = case.get('source_metadata') or {}
        phase = (metadata.get('lifecycle') or {}).get('label') or ''
        phase = normalize('NFKD',phase.casefold()).encode('ascii','ignore').decode('ascii')
        row = metadata.get('latest_history_row') or []
        try:
            recorded, _ = psp_date(row[2]) if len(row)>2 else (None,None)
        except ValueError:
            recorded = None
        days = (now.astimezone(PRAGUE).date()-datetime.fromisoformat(recorded).date()).days if recorded else None
        if case.get('lifecycle')=='closed' and phase=='konec':
            closed.add(no)
            if days is not None and 0<=days<=1:recently_closed.add(no)
        elif case.get('lifecycle')=='open' and (
            phase.startswith(('2. cteni','druhe cteni','pozmenovaci navrhy','garancni vybor','vecne prislusny vybor'))
            or days is not None and 0<=days<=7
        ):
            active.add(no)
    return active, closed, recently_closed


def scheduled_prints(central, priorities, checked, *, pending=None, current=(),
                     canonical_pending=(), routine_limit=4, publications=None):
    """Prioritize source changes and reserve a turn for quiet HTML registers."""
    current = set(current)
    pending = {no:item for no,item in (pending or {}).items() if no not in current}
    priority = set(priorities) - current
    canonical_pending = set(canonical_pending) - current
    urgent = priority | set(pending) | canonical_pending
    routine = sorted(set(central) - current - urgent, key=lambda n: (checked(n), int(n)))
    other = ordered_prints(urgent | set(routine[:routine_limit]), priority, checked,
                           pending=pending, canonical_pending=canonical_pending)
    # Agenda prints need an early opportunity even when old discovery work
    # fills the run. Interleave so agenda volume cannot starve the audit.
    last_checked = {no:checked(no) for no in current}
    agenda = sorted(current, key=lambda n: (last_checked[n], int(n)))
    # Keep the oldest active check first. Move at most one already planned
    # active print ahead, preserving the independent backlog and SD turns.
    publications = publications or {}
    updated = (n for n in agenda[1:] if publications.get(n, 0)>last_checked[n])
    recent = max(updated, key=publications.__getitem__, default=None)
    if recent is not None:
        agenda.remove(recent)
        agenda.insert(1, recent)
    return [no for pair in zip_longest(agenda,other) for no in pair if no is not None]


def unresolved_prints(period=10):
    return {no for item in _state(period).get('pending', {}).values()
            for no in (item['print_no'], *item.get('related_prints', []))}
