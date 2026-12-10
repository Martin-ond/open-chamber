"""Shared bounded I/O. Cache contains public source content, never API credentials."""
from __future__ import annotations

import hashlib
import json
import os
from review_target import check_database_environment

check_database_environment()
import re
import codecs
import sqlite3
import subprocess
import tempfile
import threading
import time
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse
from zoneinfo import ZoneInfo

import requests
from daily_budget import DEFAULT_SYNC_SECONDS, SYNC_CLEANUP_SECONDS
from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from contextvars import ContextVar

PRAGUE = ZoneInfo('Europe/Prague')
VOLATILE = {'last_seen_at', 'source_updated_at', 'updated_at'}
_lock = threading.Lock()
_source_lock = threading.Lock()
_source_session = None
_last_source_request = 0
_fetch_failures = {}
_failure_reports = 0
_host_failures = {}
_host_opened = {}
_host_probed = set()
_requests = 0
_daily_budget = None
_started = time.monotonic()
_snapshots = {}
STATS = {'requests': 0, 'cache_hits': 0, 'inserted': 0, 'changed': 0, 'unchanged': 0, 'failed': 0, 'request_errors': 0}
DB_STATS={'requests':0,'response_bytes':0,'read_cache_hits':0,'rows':0,'seconds':0.0}
DB_OPERATIONS={}
_read_cache={}
_regular_columns={}
_upsert_active=ContextVar('psp_upsert_active',default=False)
_stage_deadline=None
_stage_deferrals=0
_active_stage=None
_stage_results={}
_source_io={}
_source_attempt_allowance=ContextVar('bounded_public_source_attempts', default=None)


def stage_progress():
    """Invocation-local confirmed prefixes; never authority to replay a write."""
    return _stage_results.setdefault(_active_stage or '_standalone',{})


# Optional handoff into the SAME runner, only at acknowledged item boundaries.
_item_handoff=ContextVar('daily_item_handoff',default=None)


@contextmanager
def item_handoffs(callback):
    token=_item_handoff.set(callback)
    try:yield
    finally:_item_handoff.reset(token)


def handoff():
    callback=_item_handoff.get()
    if callback is not None:
        # Continuation itself must not recursively interrupt its caller.
        with item_handoffs(None):callback()


def source_diagnostics():
    return deepcopy(_source_io)


def source_event(kind,url=None,**detail):
    if not _regular_active:return
    counts=_source_io.setdefault('counts',{})
    counts[kind]=counts.get(kind,0)+1
    parsed=urlparse(url or '')
    event={'kind':kind,'stage':_active_stage,'hostname':parsed.hostname,
           'path':parsed.path[:160] if parsed.path else None,
           'observed_at':datetime.now(timezone.utc).isoformat(),
           'elapsed_seconds':round(time.monotonic()-_started,6)}
    query=dict(parse_qsl(parsed.query))
    if parsed.path=='/sqw/ppn.sqw' and all(re.fullmatch(r'[1-9][0-9]*',query.get(k,'')) for k in ('o','ct')):
        event['register_identity']='ppn:'+query['o']+':'+query['ct']
    fields={'phase','error_type','seconds','headers_elapsed_seconds','session_created',
            'session_reused','session_reset','transport','connect_timeout','read_timeout',
            'half_open_probe','cooldown_seconds','status','trust_env','attempt',
            'proxy_selected','pool_connections','pool_maxsize','adapter_retries','circuit_scope'}
    event.update({k:v for k,v in detail.items()if k in fields and isinstance(v,(str,int,float,bool,type(None)))})
    if 'error_classes' in detail:event['error_classes']=detail['error_classes']
    # DNS/TCP/TLS are not measured by Response.elapsed or exception type.
    event.update(dns_seconds=None,tcp_seconds=None,tls_seconds=None,connection_reused=None)
    events=_source_io.setdefault('events',[])
    if len(events)<512:events.append(event)
    else:_source_io['events_truncated']=True


class SourceUnavailable(RuntimeError):
    """Stop spending the current run's budget on a repeatedly unreachable host."""


class SourceStageDeferred(SourceUnavailable):
    """No new source request admitted; durable work remains for the next run."""


class SourceRecoveryDeferred(SourceStageDeferred):
    """The optional invocation-local recovery allowance is exhausted."""


@contextmanager
def bounded_source_attempts(limit):
    if not isinstance(limit,int) or not 0<limit<=6 or _source_attempt_allowance.get() is not None:
        raise ValueError('Invalid/nested public source recovery allowance')
    ledger={'limit':limit,'attempts':0}
    token=_source_attempt_allowance.set(ledger)
    try:yield ledger
    finally:_source_attempt_allowance.reset(token)


_priority_source_probes = {}


def reserve_source_probe(url):
    """Give the existing half-open attempt to a known deferred public URL."""
    circuit = source_circuit_key(url)
    if _host_failures.get(circuit,0) < 3 or circuit in _host_probed:
        return False
    _priority_source_probes.setdefault(circuit,url)
    return _priority_source_probes[circuit] == url


def release_source_probe(url):
    circuit = source_circuit_key(url)
    if _priority_source_probes.get(circuit) == url:
        del _priority_source_probes[circuit]


def source_ready(url):
    """Read-only admission hint; never probe, sleep or renew a cooldown."""
    retry=source_retry_at(url)
    if retry and datetime.fromisoformat(retry).timestamp()>time.time():return False
    circuit=source_circuit_key(url)
    circuits=[circuit]+([urlparse(url).hostname+':attachment-network']
                        if _regular_active and ':attachment:' in circuit else [])
    return not any(_host_failures.get(c,0)>=3 and
                   (c in _host_probed or time.monotonic()-_host_opened.get(c,time.monotonic())<30)
                   for c in circuits)


def source_client_diagnostic(session,url):
    """Configuration only: no resolution/connection and no proxy URLs/credentials."""
    if session is None:return {}
    trust_env=getattr(session,'trust_env',None)
    result={'trust_env':trust_env if isinstance(trust_env,bool) else None,
            'proxy_selected':None}
    try:
        adapter=session.get_adapter(url)
        settings=session.merge_environment_settings(url,{},None,True,None)
        proxies=settings.get('proxies') if isinstance(settings,Mapping) else None
        if isinstance(proxies,Mapping):
            result['proxy_selected']=bool(requests.utils.select_proxy(url,proxies))
        for name,value in (
            ('pool_connections',getattr(adapter,'_pool_connections',None)),
            ('pool_maxsize',getattr(adapter,'_pool_maxsize',None)),
            ('adapter_retries',getattr(getattr(adapter,'max_retries',None),'total',None))):
            result[name]=value if type(value) is int else None
    except (AttributeError,ValueError,TypeError):
        # Optional configuration diagnostics must not prevent transport admission.
        pass
    return result


def source_error_classes(exc):
    found=[];todo=[exc];seen=set()
    while todo and len(found)<8:
        error=todo.pop(0)
        if not isinstance(error,BaseException) or id(error) in seen:continue
        seen.add(id(error))
        module=type(error).__module__
        found.append(type(error).__name__ if module in ('builtins','requests.exceptions','urllib3.exceptions') else 'ExternalError')
        todo.extend([error.__cause__,error.__context__])
        if module=='urllib3.exceptions':todo.append(getattr(error,'reason',None))
        todo.extend(a for a in error.args if isinstance(a,BaseException))
    return found


def check_stage_source(cost=0):
    global _stage_deferrals
    if _regular_active and _stage_deadline is not None and time.monotonic()+cost>=_stage_deadline:
        _stage_deferrals+=1
        source_event('stage_deferred')
        raise SourceStageDeferred('Source stage time reserve exhausted; resume next run')


class SourceRejected(ValueError):
    """The official server returned an access rejection page, not source data."""


def record_failure(exc):
    """One source failure must not be counted again by its stage wrapper."""
    global _failure_reports
    if not getattr(exc, '_sync_stage_reported', False):
        _failure_reports += 1
        exc._sync_stage_reported = True
    if not getattr(exc, '_sync_failure_counted', False):
        STATS['failed'] += 1
        exc._sync_failure_counted = True


def rejected_source(data):
    return b'the requested url was rejected' in data[:8192].lower()


def today():
    return datetime.now(PRAGUE).date()


def headers(key, prefer=None):
    result = {'apikey': key, 'Content-Type': 'application/json'}
    if not key.startswith('sb_secret_'):
        result['Authorization'] = f'Bearer {key}'
    if prefer:
        result['Prefer'] = prefer
    return result


class SelectionReadBudgetExhausted(TimeoutError):
    """A bounded read was not started/completed within its local budget."""


def get_all(api, key, path, *, page_size=500, deadline=None, count_scoped=False):
    """Deterministic pagination, including projects configured below 1000 rows."""
    base, _, query = path.partition('?')
    cache_key=(api,key,path,page_size)
    if _regular_active and cache_key in _read_cache:
        regular_check()
        DB_STATS['read_cache_hits']+=1
        return deepcopy(_read_cache[cache_key])
    if not isinstance(page_size,int) or not 1 <= page_size <= 500:
        raise ValueError('Invalid database read page size')
    if _regular_active and base=='legislative_prints':
        pairs=parse_qsl(query);columns=dict(pairs).get('select','*').split(',')
        filters=sorted((k,v)for k,v in pairs if k not in ('select','order'))
        order=dict(pairs).get('order','id')
        if columns and all(re.fullmatch(r'[a-z_]+',c)for c in columns):
            for previous,rows in list(_read_cache.items()):
                if previous[:2]!=(api,key)or previous[2].partition('?')[0]!=base:continue
                old=parse_qsl(previous[2].partition('?')[2])
                if (sorted((k,v)for k,v in old if k not in ('select','order'))==filters
                        and dict(old).get('order','id')==order
                        and set(columns)<=set(dict(old).get('select','').split(','))):
                    regular_check();DB_STATS['read_cache_hits']+=1
                    result=[{c:deepcopy(r[c])for c in columns}for r in rows]
                    _read_cache[cache_key]=deepcopy(result);return result
    # Follow-up PN relevance often requests a subset of the already read
    # outcomes batch. Reuse only an identical projection with proven IN coverage.
    # The existing transport invalidates this cache on table writes / any RPC.
    projection='id,case_id,document_id,outcomes:source_metadata->outcomes'
    def outcomes_ids(candidate):
        table,_,q=candidate.partition('?');pairs=parse_qsl(q)
        if table!='psp_amendments' or len(pairs)!=2:return None
        values=dict(pairs)
        if values.get('select')!=projection:return None
        clause=values.get('id','')
        if not re.fullmatch(r'in\.\(psp:\d+:sd:\d+(?:,psp:\d+:sd:\d+)*\)',clause):return None
        return set(clause[4:-1].split(','))
    wanted=outcomes_ids(path)if _regular_active else None
    if wanted:
        for previous,rows in list(_read_cache.items()):
            if previous[:2]!=(api,key):continue
            covered=outcomes_ids(previous[2])
            if covered is not None and wanted<=covered:
                regular_check();DB_STATS['read_cache_hits']+=1
                result=sorted((deepcopy(r)for r in rows if r['id']in wanted),key=lambda r:r['id'])
                _read_cache[cache_key]=deepcopy(result)
                return result
    # Repeated PostgREST filters (e.g. gte + lte on event_date) must both survive.
    params = [(k,v) for k,v in parse_qsl(query) if k not in ('offset','limit')]
    if not any(k=='order' for k,v in params):
        params.append(('order', {'category_rules': 'name',
            'event_watch_state': 'event_id',
            'psp_event_documents': 'event_id,document_id,relationship',
            'psp_event_cases': 'event_id,case_id'}.get(base, 'id')))
    out = []
    offset = 0
    # This PK-filtered projection needs every outcome, but not a final empty
    # page. Exact cardinality is cheap compared with rereading large JSONB.
    # A server row cap smaller than page_size must never truncate the result.
    # Use exact counts only for scoped indexed lookups in the daily worker.
    # Keep ordinary pagination for queue scans, whole tables and other clients.
    scoped = count_scoped and any(
        field in ('id','case_id','document_id','scope_id','entity_id')
        and value.startswith(('eq.','in.')) for field,value in params)
    exact_count=bool(outcomes_ids(path)) or scoped
    total_expected=None
    while True:
        timeout=40 if deadline is None else min(40,deadline-time.monotonic())
        if deadline is not None and timeout<2:
            raise SelectionReadBudgetExhausted('Historical selection read reserve exhausted')
        try:
            response = requests.get(api.rstrip('/') + '/rest/v1/' + base,
                headers=headers(key,'count=exact' if exact_count else None),
                params=params+[('offset',offset),('limit',page_size)], timeout=timeout)
        except requests.Timeout as exc:
            if deadline is not None and time.monotonic()>=deadline:
                raise SelectionReadBudgetExhausted('Historical selection read deadline exhausted') from exc
            raise # Ordinary network/DB failures are not local-budget yields.
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows,list):raise ValueError('Invalid database page')
        if not rows:
            if total_expected is not None and offset!=total_expected:
                raise ValueError('Incomplete scoped database page')
            if _regular_active:_read_cache[cache_key]=deepcopy(out)
            return out
        out.extend(rows)
        if _regular_active:DB_STATS['rows']+=len(rows)
        offset += len(rows)
        if exact_count and any(p.strip()=='count=exact' for p in response.headers.get('Preference-Applied','').split(',')):
            extent=re.fullmatch(r'(\d+)-(\d+)/(\d+)',response.headers.get('Content-Range',''))
            if extent:
                first,last,total=map(int,extent.groups())
                if first!=offset-len(rows) or last!=offset-1 or offset>total:
                    # An inconsistent header cannot prove EOF. Use explicit
                    # offset/empty-page pagination for the rest of the read.
                    exact_count=False
                    total_expected=None
                    continue
                if scoped and total_expected is not None and total!=total_expected:
                    raise ValueError('Scoped database inventory changed during pagination')
                if scoped:total_expected=total
                if offset==total:
                    if _regular_active:_read_cache[cache_key]=deepcopy(out)
                    return out


def content(row):
    result = {k: v for k, v in row.items() if k not in VOLATILE}
    if result.get('event_time'):
        result['event_time'] = str(result['event_time'])[:8].ljust(8, '0') if len(str(result['event_time'])) > 5 else str(result['event_time']) + ':00'
    for key in ('occurred_at','detected_at','first_detected_at','submitted_at','first_seen_at','outcome_seen_at','watch_until','last_checked_at'):
        if result.get(key):
            result[key] = datetime.fromisoformat(result[key].replace('Z','+00:00')).timestamp()
    return result


def get_entity_rows(api,key,table,projection,identities,*,reader=None):
    """Read only the referenced entity rows."""
    identities=set(identities);out=[]
    read=reader or (lambda path:get_all(api,key,path))
    ids=sorted(i for i in identities if i is not None)
    for start in range(0,len(ids),100):
        values='('+','.join(json.dumps(i,ensure_ascii=False)for i in ids[start:start+100])+')'
        out.extend(read(table+'?select='+projection+'&entity_id=in.'+requests.utils.quote(values,safe='')))
    if None in identities:out.extend(read(table+'?select='+projection+'&entity_id=is.null'))
    return out


def _alert_cas_filter(column,value):
    if value is None:return 'is.null'
    if isinstance(value,str) and column!='metadata':return 'eq.'+value
    return 'eq.'+json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def update_print_reads(api,key,rows):
    """Roll acknowledged print patches into existing plain catalogue projections.

    Unsupported filters/expressions are invalidated, never guessed. This is the
    existing lease-local read cache, not a second baseline or write authority.
    """
    for cache_key,cached in list(_read_cache.items()):
        if cache_key[:2]!=(api,key) or cache_key[2].partition('?')[0]!='legislative_prints':continue
        pairs=parse_qsl(cache_key[2].partition('?')[2]);params=dict(pairs)
        columns=params.pop('select','*').split(',');order=params.pop('order','id')
        if (len(pairs)!=len(dict(pairs)) or 'id'not in columns or order!='id' or any(not re.fullmatch(r'[a-z_]+',c)for c in columns)
                or any(not v.startswith('eq.')or not re.fullmatch(r'[a-z_]+',k)for k,v in params.items())):
            _read_cache.pop(cache_key,None);continue
        current={r['id']:deepcopy(r)for r in cached};valid=True
        for patch in rows:
            old=current.get(patch['id']);merged={**(old or {}),**patch}
            # A present row already proves its unchanged equality filters.
            if old is not None:
                for k,v in params.items():merged.setdefault(k,v[3:])
            if any(k not in merged for k in params):valid=False;break
            if any(str(merged[k])!=v[3:]for k,v in params.items()):
                current.pop(patch['id'],None);continue
            if any(c not in merged for c in columns):valid=False;break
            current[patch['id']]={c:deepcopy(merged[c])for c in columns}
        if valid:_read_cache[cache_key]=[current[i]for i in sorted(current)]
        else:_read_cache.pop(cache_key,None)


def upsert_changed(api, key, table, rows, conflict='id'):
    global _regular_error
    if not rows:
        return 0
    keys = conflict.split(',')
    snapshot_key=(api,table,conflict)
    if _regular_active and table=='events':
        from identity import preserve_event_ids
        catalog=get_all(api,key,'events?select=id,institution,event_type,source_url,source_aliases:raw->source_aliases')
        # Identity matching needs aliases, not every event's full raw programme.
        catalog=[{**r,'raw':{'source_aliases':r.get('source_aliases') or (r.get('raw') or {}).get('source_aliases',[])}}for r in catalog]
        rows=preserve_event_ids(rows,catalog)
    if _regular_active and table!='agenda_items':
        existing=_snapshots.setdefault(snapshot_key,{})
        loaded=_regular_loaded.setdefault(snapshot_key,set())
        # Compare exactly the columns this writer supplies. Omitted fields are
        # not NULL and must never require downloading another worker's text or
        # audit history. A later wider writer must load its additional columns.
        required={tuple(row[k]for k in keys):set(keys)|set(content(row))for row in rows}
        if table=='events':
            for columns in required.values():columns.add('raw') # Merge and invitation time.
        prior_columns=_regular_columns.setdefault(snapshot_key,{})
        # Complete projections already read under this lease are valid preimages.
        # Seed PRESENT rows only: a filtered inventory cannot prove an absence.
        for cache_key,cached in list(_read_cache.items()):
            if cache_key[:2]!=(api,key) or cache_key[2].partition('?')[0]!=table:continue
            for r in cached:
                if not isinstance(r,dict) or not all(k in r for k in keys):continue
                identity=tuple(r[k]for k in keys)
                known=prior_columns.setdefault(identity,set())
                extra={k:v for k,v in r.items()if k not in known}
                existing[identity]={**existing.get(identity,{}),**deepcopy(extra)}
                known.update(r);loaded.add(identity)
        missing={}
        for identity,columns in required.items():
            extra=columns-prior_columns.get(identity,set())
            if extra:missing.setdefault(tuple(sorted(set(keys)|extra)),[]).append(identity)
        batches=[(columns,ids[start:start+50])for columns,ids in missing.items()for start in range(0,len(ids),50)]
        for needed,ids in batches:
            if keys==['id']:
                clause='&id=in.'+requests.utils.quote('('+','.join(json.dumps(i[0]) for i in ids)+')',safe='')
            else:
                if any(not re.fullmatch('[a-z_]+',k) for k in keys):raise ValueError('Invalid upsert conflict key')
                terms=['and('+','.join(k+'.eq.'+json.dumps(v,ensure_ascii=False) for k,v in zip(keys,identity))+')' for identity in ids]
                clause='&or='+requests.utils.quote('('+','.join(terms)+')',safe='')
            query=table+'?select='+','.join(sorted(needed))+clause
            found=set()
            for r in get_all(api,key,query):
                identity=tuple(r[k] for k in keys)
                existing[identity]={**existing.get(identity,{}),**r}
                found.add(identity)
            for identity in ids:
                if identity not in found:existing.pop(identity,None)
                prior_columns.setdefault(identity,set()).update(needed)
            loaded.update(ids)
    if snapshot_key not in _snapshots:
        _snapshots[snapshot_key]={tuple(r[k] for k in keys):r for r in get_all(api,key,table+'?select=*')}
    existing=_snapshots[snapshot_key]
    if table=='events':
        from identity import preserve_event_ids
        if not _regular_active:rows=preserve_event_ids(rows,list(existing.values()))
        for row in rows:
            old=existing.get((row['id'],),{})
            if 'raw' in row:
                row['raw']={**(old.get('raw') or {}),**(row.get('raw') or {})}
            if 'event_time' in row and row['event_time'] is None and (old.get('raw') or {}).get('invitation_time_date')==row.get('event_date'):
                row['event_time']=old.get('event_time')
    elif table=='agenda_items':
        from reconcile import identify
        groups={}
        for row in rows:groups.setdefault(row['event_id'],[]).append(row)
        rows=[row for eid,group in groups.items() for row in identify(eid,group,[x for x in existing.values() if x['event_id']==eid])]
    unique = {tuple(r[k] for k in keys): r for r in rows}
    changed = [];alert_updates=[]
    for identity, row in unique.items():
        old = existing.get(identity)
        if table=='monitor_alerts' and old is not None and not {'id','alert_type','title'}.issubset(row) and 'metadata' in row:
            if not isinstance(row['metadata'],dict) or not isinstance(old.get('metadata') or {},dict):
                raise ValueError('ALERT_METADATA_OBJECT_REQUIRED')
            row={**row,'metadata':{**(old.get('metadata') or {}),**row['metadata']}}
        previous=content(old) if old else {}
        if old is not None and all(previous.get(k) == v for k, v in content(row).items()):
            STATS['unchanged'] += 1
            continue
        if table=='monitor_alerts' and not {'id','alert_type','title'}.issubset(row):
            if old is None:raise ValueError('ALERT_PARTIAL_UPDATE_MISSING_IDENTITY')
            alert_updates.append((identity,row,dict(old)))
        else:changed.append(row)
    # An incomplete existing alert is UPDATE-only: INSERT/ON CONFLICT checks
    # NOT NULL before resolving its conflict. Compare owned fields atomically;
    # omitted content/provenance stays untouched, metadata replacement uses CAS.
    for identity,row,old in alert_updates:
        patch={k:v for k,v in row.items()if k!='id'}
        if any(not re.fullmatch(r'[a-z_]+',k)for k in patch):raise ValueError('Invalid alert update column')
        # PostgREST single-column eq consumes a text literal, not a JSON string.
        # requests owns URL escaping; JSON quoting would compare literal quotes.
        params={'id':_alert_cas_filter('id',row['id']),'select':'id'}
        for k in patch:
            value=old.get(k)
            params[k]=_alert_cas_filter(k,value)
        # Existing local run diagnostics identify a future interrupted CAS without
        # retaining source text, credentials or replaying the mutation.
        intent={'table':'monitor_alerts','method':'PATCH','id':row['id'],
                'columns':sorted(patch),
                'preimage_sha256':hashlib.sha256(json.dumps({k:old.get(k) for k in patch},sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
                'postimage_sha256':hashlib.sha256(json.dumps(patch,sort_keys=True,ensure_ascii=False).encode()).hexdigest()}
        token=_upsert_active.set(True)
        try:
            response=requests.patch(api.rstrip('/')+'/rest/v1/monitor_alerts',params=params,
                headers=headers(key,'return=representation'),json=patch,timeout=60)
        except Exception as exc:
            if getattr(exc,'uncertain_write',False):STATS['unconfirmed_alert_update']=intent
            raise
        finally:_upsert_active.reset(token)
        response.raise_for_status()
        try:ack=response.json()
        except ValueError:ack=None
        if ack==[]:raise ValueError('ALERT_UPDATE_CAS_CONFLICT')
        if ack!=[{'id':row['id']}]:
            STATS['unconfirmed_alert_update']=intent
            error=DatabaseUnavailable('Alert update acknowledgement unconfirmed');error.uncertain_write=True
            _read_cache.clear();_snapshots.clear();_regular_loaded.clear()
            if _regular_active:_regular_error=error
            raise error
        STATS['changed']+=1;existing[identity]={**old,**row}
    # PostgREST bulk JSON requires matching keys. Never fill omitted fields with
    # null: that would erase values owned by another stage or a human.
    batches={}
    for row in changed:batches.setdefault(tuple(sorted(row)),[]).append(row)
    for group in batches.values():
        for start in range(0, len(group), 200):
            batch=group[start:start+200]
            token=_upsert_active.set(True)
            try:
                r = requests.post(api.rstrip('/') + '/rest/v1/' + table,
                    params={'on_conflict': conflict}, headers=headers(key, 'resolution=merge-duplicates,return=minimal'),
                    json=batch, timeout=60)
            finally:_upsert_active.reset(token)
            r.raise_for_status()
            if _regular_active and table=='legislative_prints':update_print_reads(api,key,batch)
            for row in batch:
                identity=tuple(row[k] for k in keys)
                STATS['changed' if identity in existing else 'inserted'] += 1
                existing[identity]={**existing.get(identity,{}),**row}
                if _regular_active and table!='agenda_items':
                    _regular_columns[snapshot_key].setdefault(identity,set()).update(row)
    return len(changed)+len(alert_updates)


def cache_db():
    folder = Path(os.getenv('SYNC_STATE_DIR', '.sync-state'))
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / 'sources.sqlite', timeout=30)
    db.execute('create table if not exists sources (url text primary key, body blob, content_type text, etag text, modified text, checked real, hash text)')
    db.execute('create table if not exists parsed (key text primary key, value text)')
    return db


def prune_cache():
    """Cache is disposable; keep it under 100 MB and retain only 45 days of sources."""
    with cache_db() as db:
        db.execute('delete from sources where checked<?',(time.time()-45*86400,))
        size=db.execute('select coalesce(sum(length(body)),0) from sources').fetchone()[0]
        if size>100_000_000:
            db.execute('delete from sources where url in (select url from sources order by checked limit (select count(*)/2 from sources))')
        # Extracted texts are keyed by hash and safe to discard independently.
        parsed=db.execute('select coalesce(sum(length(value)),0) from parsed').fetchone()[0]
        if parsed>40_000_000:db.execute('delete from parsed')
    with cache_db() as db:
        db.execute('vacuum')


def memo(key, producer):
    with cache_db() as db:
        old = db.execute('select value from parsed where key=?', (key,)).fetchone()
    if old:
        return json.loads(old[0])
    value = producer()
    # Empty/failed parses are retried, never cached as proof of an empty source.
    if value:
        with cache_db() as db:
            db.execute('insert or replace into parsed values (?,?)', (key, json.dumps(value, ensure_ascii=False)))
    return value


def source_checked(url):
    with cache_db() as db:
        row = db.execute('select checked from sources where url=?', (url,)).fetchone()
    return row[0] if row else 0


def cached_source_text(url, max_age=7*86400):
    """Integrity-checked working evidence only; never refresh its verification time."""
    response,proof=cached_source_response(url,max_age)
    return response.text,proof


def cached_source_response(url, max_age=7*86400):
    """Reuse original bytes as well as text; a daily text projection is no origin."""
    with cache_db() as db:
        row=db.execute('select body,content_type,checked,hash from sources where url=?',(url,)).fetchone()
    if not row or not isinstance(row[0],bytes) or not 0<=time.time()-row[2]<=max_age:
        raise SourceUnavailable('No valid cached source evidence')
    body,content_type,checked,digest=row
    if hashlib.sha256(body).hexdigest()!=digest or rejected_source(body):
        raise SourceUnavailable('Invalid cached source evidence')
    response=requests.Response();response.status_code=200;response.url=url
    response._content=body;response.encoding=source_encoding(body,content_type or '')
    response.headers['Content-Type']=content_type or ''
    return response,dict(
        source_url=url,checked_at=checked,source_hash=digest,state='STALE')


def source_retry_at(url):
    with cache_db() as db:
        exists=db.execute("select 1 from sqlite_master where type='table' and name='source_failures'").fetchone()
        row=db.execute('select retry_after from source_failures where url=?',(url,)).fetchone() if exists else None
    return datetime.fromtimestamp(row[0],timezone.utc).isoformat() if row else None


def source_circuit_key(url):
    # Attachment transfers and HTML discovery are independently failing endpoints.
    # Keep the three-failure circuit, one probe and total request/deadline guards.
    parsed=urlparse(url)
    attachment=parsed.path.lower().endswith(('.pdf','.doc','.docx','/orig2.sqw','/text2.sqw'))
    # Different official originals fail independently. A broken attachment must
    # not suppress an unrelated known programme; the per-URL durable cooldown,
    # three-failure circuit, global request budget and deadline still apply.
    return parsed.hostname+(':attachment:'+parsed.path+'?'+urlencode(sorted(parse_qsl(parsed.query))) if attachment else '')


def source_encoding(data,content_type):
    """Honor declared encodings before heuristic detection (PSP uses Windows-1250)."""
    declared=re.search(r'charset\s*=\s*[\"\x27]?([\w.-]+)',content_type,re.I)
    if not declared:
        declared=re.search(r'charset\s*=\s*[\"\x27]?([\w.-]+)',data[:4096].decode('ascii','ignore'),re.I)
    if declared:
        try:return codecs.lookup(declared.group(1)).name
        except LookupError:pass
    if data.startswith(b'\xef\xbb\xbf'):return 'utf-8-sig'
    try:data.decode('utf-8');return 'utf-8'
    except UnicodeDecodeError:
        probe=requests.Response();probe._content=data
        return probe.apparent_encoding or 'utf-8'


def curl_request(url,headers=None,timeout=(5,15),allow_redirects=False):
    """Bounded public GET; redirects and HTTP errors are handled by source_get."""
    connect,read=timeout if isinstance(timeout,tuple) else (min(5,timeout),timeout)
    total=connect+read
    with tempfile.TemporaryDirectory(prefix='psp-source-') as folder:
        body=Path(folder)/'body';head=Path(folder)/'headers'
        # -q first prevents local curl configuration from changing verification or redirects.
        command=['curl','-q','--silent','--http1.1','--globoff','--proto','=http,https',
            '--connect-timeout',str(connect),'--max-time',str(total),'--max-filesize','20000000',
            '--dump-header',str(head),'--output',str(body),'--write-out','%{http_code}']
        for name,value in (headers or {}).items():
            if name.lower() not in {'user-agent','if-none-match','if-modified-since'} or any(x in str(value) for x in ('\r','\n')):
                raise ValueError('Unsupported public source header')
            command+=['--header',f'{name}: {value}']
        command+=['--url',url]
        try:result=subprocess.run(command,capture_output=True,text=True,timeout=total+3)
        except subprocess.TimeoutExpired:raise requests.Timeout('Public source process timeout') from None
        if result.returncode==28:raise requests.Timeout('Public source transfer timeout')
        if result.returncode==63:raise ValueError('Source exceeds 20 MB budget')
        if result.returncode:raise requests.ConnectionError(f'Public source transport failed (curl {result.returncode})')
        response=requests.Response();response.status_code=int(result.stdout.strip());response.url=url
        # curl may omit the output file for bodyless conditional responses.
        # source_get still requires an existing cached body for HTTP 304.
        if not body.exists() and response.status_code in (204,304):
            response._content=b''
        else:
            if body.stat().st_size>20_000_000:raise ValueError('Source exceeds 20 MB budget')
            response._content=body.read_bytes()
        for line in head.read_text(encoding='iso-8859-1').splitlines():
            if line.startswith('HTTP/'):response.headers.clear()
            elif ':' in line:
                name,value=line.split(':',1);response.headers[name.strip()]=value.strip()
        return response


def source_timeout(url, read=15):
    host=(urlparse(url).hostname or '').lower()
    if host=='psp.cz' or host.endswith('.psp.cz'):
        connect=float(os.getenv('PSP_CONNECT_TIMEOUT_SECONDS','10'))
        if not 0<connect<=10:raise ValueError('PSP connect timeout must be in (0,10]')
        return (connect,read)
    return (5,read)


def source_request(url,**kwargs):
    """Serialize public source I/O; database requests use a separate path."""
    global _source_session,_last_source_request
    kwargs.setdefault('timeout',source_timeout(url))
    with _source_lock:
        host=source_circuit_key(url)
        # Distinct attachments used to have distinct network circuits: #177
        # consequently waited for the same endpoint to time out on many URLs.
        # HTTP404/rejected documents do not trip this shared NETWORK circuit;
        # HTML discovery and other official hosts remain independent.
        network_family=(urlparse(url).hostname+':attachment-network'
                        if _regular_active and ':attachment:'in host else None)
        circuits=[host]+([network_family]if network_family else [])
        probes=[]
        for circuit in circuits:
            if _host_failures.get(circuit,0)<3:continue
            # No proactive traffic: one later caller may probe after cooldown.
            # The normal request/time budgets and serialized transport still apply.
            reserved = _priority_source_probes.get(circuit)
            if (circuit in _host_probed or time.monotonic()-_host_opened.get(circuit,time.monotonic())<30
                    or reserved not in (None,url)):
                source_event('circuit_deferred',url,half_open_probe=circuit in _host_probed,cooldown_seconds=max(0,30-(time.monotonic()-_host_opened.get(circuit,time.monotonic()))))
                error=SourceUnavailable('Source host unavailable after three consecutive network failures; retry next run')
                error.host_circuit_deferred=True
                raise error
            probes.append(circuit)
        interval=max(0,float(os.getenv('SOURCE_REQUEST_INTERVAL','1')))
        delay=interval-(time.monotonic()-_last_source_request)
        if delay>0:time.sleep(delay)
        if time.monotonic()-_started>int(os.getenv('MAX_SYNC_SECONDS',str(DEFAULT_SYNC_SECONDS))):
            raise RuntimeError('Source time budget exhausted; resume next run')
        timeout=kwargs.get('timeout',(5,15));check_stage_source(sum(timeout) if isinstance(timeout,tuple) else timeout)
        if _regular_active:
            timeout=kwargs.get('timeout',(5,15));cost=sum(timeout) if isinstance(timeout,tuple) else timeout
            if time.monotonic()-_started+cost>int(os.getenv('MAX_SYNC_SECONDS',str(DEFAULT_SYNC_SECONDS)))-SYNC_CLEANUP_SECONDS:
                raise SourceUnavailable('Source time reserve exhausted after serialized wait')
        allowance=_source_attempt_allowance.get()
        if allowance is not None:
            if allowance['limit'] is not None and allowance['attempts']>=allowance['limit']:
                raise SourceRecoveryDeferred('Bounded PN recovery attempts exhausted')
            allowance['attempts']+=1 # Includes retries/redirects, also after recovery uses global budgets.
        # A stage yield before transport must not consume the only half-open
        # opportunity. Failed network probes remain latched until next run.
        _host_probed.update(probes)
        _last_source_request=time.monotonic()
        created=False;session_reused=_source_session is not None
        client={}
        attempt=_source_io.get('transport_invocations',0)+1
        if _regular_active:_source_io['transport_invocations']=attempt
        timeout=kwargs['timeout'];connect,read=timeout if isinstance(timeout,tuple)else(timeout,timeout)
        http_before=_daily_budget.requests if _daily_budget is not None else None
        try:
            transport=os.getenv('SOURCE_TRANSPORT','curl')
            if transport=='curl':response=curl_request(url,**kwargs)
            elif transport=='requests':
                if _source_session is None:_source_session=requests.Session();created=True
                client=source_client_diagnostic(_source_session,url)
                response=_source_session.get(url,**kwargs)
            else:raise ValueError('Unknown source transport')
        except (requests.ConnectionError,requests.Timeout) as exc:
            # Failed pooled connections cannot improve the already bounded retry.
            # Rebuild only the public-source session, never replay DB mutations.
            if _regular_active and transport=='requests' and _source_session is not None:
                _source_session.close();_source_session=None
            source_event('network_error',url,attempt=attempt,error_type=type(exc).__name__,phase='connection_establishment'if isinstance(exc,requests.ConnectTimeout)else'response_read'if isinstance(exc,requests.ReadTimeout)else'tls'if isinstance(exc,requests.exceptions.SSLError)else'network_unresolved',seconds=round(time.monotonic()-_last_source_request,6),session_created=created,session_reused=session_reused,session_reset=_regular_active and transport=='requests',transport=transport,connect_timeout=connect,read_timeout=read,half_open_probe=any(c in _host_probed for c in circuits),error_classes=source_error_classes(exc),**client)
            for circuit in circuits:
                _host_failures[circuit]=_host_failures.get(circuit,0)+1
                if _host_failures[circuit]==3:
                    _host_opened[circuit]=time.monotonic()
                    source_event('circuit_opened',url,cooldown_seconds=30,
                        circuit_scope='attachment_network'if circuit.endswith(':attachment-network')else
                                      'attachment'if ':attachment:'in circuit else'host')
            exc.source_diagnostic={'transport':transport,'hostname':urlparse(url).hostname,
                'phase':'connection_establishment'if isinstance(exc,requests.ConnectTimeout)else
                        'read'if isinstance(exc,requests.ReadTimeout)else
                        'tls'if isinstance(exc,requests.exceptions.SSLError)else'network_unresolved',
                'elapsed_seconds':round(time.monotonic()-_last_source_request,3),
                'consecutive_failures':max(_host_failures[c]for c in circuits),
                'half_open_probe':any(c in _host_probed for c in circuits)}
            raise
        except Exception as exc:
            from daily_budget import DailyBudgetStop
            if isinstance(exc,DailyBudgetStop)and _daily_budget is not None and _daily_budget.requests==http_before:
                # The authoritative send guard refused admission, before I/O.
                _host_probed.difference_update(probes)
                source_event('budget_deferred',url,phase='admission')
            raise
        elapsed=getattr(response,'elapsed',None)
        measured=elapsed.total_seconds()if hasattr(elapsed,'total_seconds')else None
        source_event('response',url,attempt=attempt,phase='http_response',status=getattr(response,'status_code',None),seconds=round(time.monotonic()-_last_source_request,6),headers_elapsed_seconds=measured if isinstance(measured,(int,float))else None,session_created=created,session_reused=session_reused,transport=transport,connect_timeout=connect,read_timeout=read,half_open_probe=any(c in _host_probed for c in circuits),**client)
        for circuit in circuits:
            _host_failures.pop(circuit,None);_host_opened.pop(circuit,None);_host_probed.discard(circuit)
        return response


def source_get(url, **kwargs):
    if _regular_active:regular_check()
    global _requests
    depth=kwargs.pop('_redirect_depth',0)
    host = (urlparse(url).hostname or '').lower()
    if not any(host == domain or host.endswith('.' + domain) for domain in ('psp.cz', 'senat.cz')):
        raise ValueError('Only official parliamentary source hosts are allowed')
    with cache_db() as db:
        old = db.execute('select body,content_type,etag,modified,checked,hash from sources where url=?', (url,)).fetchone()
    if old and (hashlib.sha256(old[0]).hexdigest()!=old[5] or rejected_source(old[0])):old=None
    ttl = int(os.getenv('SOURCE_CACHE_SECONDS', '1800'))
    fresh = old and time.time() - old[4] < ttl
    if not fresh:
        with _lock:
            if _requests >= int(os.getenv('MAX_SOURCE_REQUESTS', '180')) or time.monotonic() - _started > int(os.getenv('MAX_SYNC_SECONDS', str(DEFAULT_SYNC_SECONDS))):
                exc=RuntimeError('Source request/time budget exhausted; resume next run')
                record_failure(exc)
                raise exc
            _requests += 1
            STATS['requests'] += 1
        h = dict(kwargs.pop('headers', {}))
        if old and old[2]: h['If-None-Match'] = old[2]
        if old and old[3]: h['If-Modified-Since'] = old[3]
        kwargs.setdefault('timeout', source_timeout(url))
        # Reject redirects explicitly; never let a parliamentary link fetch arbitrary hosts.
        kwargs['allow_redirects']=False
        try:
            response = regular_source_request(url, headers=h, **kwargs) if _regular_active else source_request(url, headers=h, **kwargs)
            response.raise_for_status()
            if rejected_source(response.content):
                raise SourceRejected('Official source rejected the request; preserve existing data')
            if 300 <= response.status_code < 400 and response.status_code != 304:
                from urllib.parse import urljoin
                target=urljoin(url,response.headers.get('Location',''))
                if target==url:raise ValueError('Invalid source redirect')
                if depth>=5:raise ValueError('Too many source redirects')
                h.pop('If-None-Match',None);h.pop('If-Modified-Since',None)
                # Host validation and budgets are applied again by the shared reader.
                redirected=source_get(target,headers=h,**{**kwargs,'_redirect_depth':depth+1})
                with cache_db() as db:
                    db.execute('insert or replace into sources values (?,?,?,?,?,?,?)',
                        (url,redirected.content,redirected.headers.get('Content-Type',''),None,None,time.time(),redirected.headers['X-Content-SHA256']))
                with _lock:STATS['failed']-= _fetch_failures.pop(url,0)
                return redirected
            if response.status_code != 304:
                if len(response.content) > 20_000_000:
                    raise ValueError('Source exceeds 20 MB budget')
                old = (response.content, response.headers.get('Content-Type', ''), response.headers.get('ETag'),
                    response.headers.get('Last-Modified'), time.time(), hashlib.sha256(response.content).hexdigest())
            elif not old:
                raise ValueError('304 without cached source')
            with cache_db() as db:
                db.execute('insert or replace into sources values (?,?,?,?,?,?,?)',
                    (url, old[0], old[1], old[2], old[3], time.time(), old[5]))
        except Exception as exc:
            with _lock:
                if url not in _fetch_failures:STATS['failed'] += 1
                exc._sync_failure_counted = True
                if isinstance(exc,SourceUnavailable):
                    _requests-=1
                    STATS['requests']-=1
                else:STATS['request_errors'] += 1
                _fetch_failures[url]=1
            raise  # Never disguise a failed fetch as a fresh success.
    else:
        STATS['cache_hits'] += 1
    with _lock:STATS['failed']-= _fetch_failures.pop(url,0)
    result = requests.Response()
    result.status_code = 200
    result.url = url
    result._content = old[0]
    result.headers['Content-Type'] = old[1]
    result.headers['X-Content-SHA256'] = old[5]
    result.encoding = source_encoding(result.content,result.headers['Content-Type'])
    return result


# Opt-in at the regular workflow boundary only. Historical execution never enters
# this scope; public caches contain no credentials and cannot authorize DB work.
_regular_active = False
_regular_loaded = {}
_regular_error = None


def regular_check():
    if _regular_error is not None:raise _regular_error
    if _daily_budget is not None:_daily_budget.check()


class DatabaseUnavailable(requests.HTTPError):
    """Latched for this regular invocation; no retry or alternative connection."""


@contextmanager
def regular_io():
    global _regular_active, _started, _regular_error
    original=requests.sessions.Session.request
    previous=(_regular_active,_started,_regular_error)
    _regular_active=True;_started=time.monotonic();_regular_error=None
    STATS.pop('unconfirmed_alert_update',None)
    _regular_loaded.clear();_regular_columns.clear();_snapshots.clear();_read_cache.clear()
    _stage_results.clear();_source_io.clear()
    for k in DB_STATS:DB_STATS[k]=0
    DB_OPERATIONS.clear()
    blocked=None
    api=os.environ.get('SUPABASE_URL','').rstrip('/').replace('/rest/v1','')+'/rest/v1/'
    def guarded(session,method,url,**kwargs):
        global _regular_error
        nonlocal blocked
        if not api.startswith('https://') or not url.startswith(api):
            return original(session,method,url,**kwargs)
        reconciling=_daily_budget is not None and _daily_budget.phase=='reconcile'
        if blocked is not None and not reconciling:raise blocked
        if method.upper()=='GET' and not reconciling:
            # A read can yield before starting. Never cancel/retry a POST or
            # confuse a local stage allocation with a failed SQL transaction.
            check_stage_source(5)
        table=url[len(api):].split('?',1)[0]
        readonly_rpc=table=='rpc/psp_snapshot_fingerprints'
        operation=method.upper()+':'+table
        metric=DB_OPERATIONS.setdefault(operation,{'requests':0,'response_bytes':0,'seconds':0.0})
        params=kwargs.get('params') or {}
        params=dict(params) if not isinstance(params,str) else dict(parse_qsl(params))
        projection=str(params.get('select',''))
        if not re.fullmatch(r'[\w*,:!>.()\-]*',projection):projection='custom'
        filters=','.join(sorted(k+':'+str(v).split('.',1)[0]
            for k,v in params.items() if re.fullmatch(r'[a-zA-Z_]+',k) and k not in ('select','offset','limit','order')
            and str(v).split('.',1)[0] in ('eq','neq','in','gte','lte','gt','lt','is','not')))
        shape='select='+projection+';filters='+filters
        detail=metric.setdefault('shapes',{}).setdefault(shape,{'requests':0,'response_bytes':0,'seconds':0.0,'rows':0,'interrupted':0})
        detail['requests']+=1
        import sys
        frame=sys._getframe(1)
        for _ in range(20):
            if frame is None:break
            module=frame.f_globals.get('__name__','')
            if module not in ('runtime','daily_budget') and not module.startswith('requests'):
                caller=module+'.'+frame.f_code.co_name
                if re.fullmatch(r'[\w.<>]+',caller):
                    callers=detail.setdefault('callers',{});callers[caller]=callers.get(caller,0)+1
                break
            frame=frame.f_back
        del frame
        budget_before=sum(_daily_budget.db.values()) if _daily_budget is not None else None
        response=None
        DB_STATS['requests']+=1;metric['requests']+=1;tick=time.monotonic()
        # Mutations/RPCs are never automatically replayed, even on timeout.
        try:response=original(session,method,url,**kwargs)
        except Exception as exc:
            from daily_budget import DailyBudgetStop,DailyStageDeferred
            if isinstance(exc,DailyStageDeferred):raise
            if not isinstance(exc,(requests.Timeout,requests.ConnectionError,DailyBudgetStop)):raise
            # A failed response to a mutation is never replayed, and cached
            # preimages must not be used as proof of its transaction outcome.
            if method.upper() not in ('GET','HEAD'):
                _read_cache.clear();_snapshots.clear();_regular_loaded.clear()
            if isinstance(exc,DailyBudgetStop):
                blocked=exc;_regular_error=exc
                raise
            blocked=DatabaseUnavailable('Database transport unavailable')
            blocked.uncertain_write=method.upper() not in ('GET','HEAD') and not readonly_rpc
            _regular_error=blocked
            raise blocked from exc
        finally:
            elapsed=time.monotonic()-tick;DB_STATS['seconds']+=elapsed;metric['seconds']+=elapsed
            detail['seconds']+=elapsed
            if response is None:
                detail['interrupted']+=1
                # Stream-consumed bytes on an interrupted GET were absent from
                # #177's complete-response counter. Preserve that evidence too.
                consumed=max(0,sum(_daily_budget.db.values())-budget_before) if budget_before is not None else 0
                DB_STATS['response_bytes']+=consumed;metric['response_bytes']+=consumed;detail['response_bytes']+=consumed
        size=len(response.content);DB_STATS['response_bytes']+=size;metric['response_bytes']+=size
        detail['response_bytes']+=size
        if method.upper()=='GET' and response.status_code<400:
            try:
                data=response.json()
                if isinstance(data,list):detail['rows']+=len(data)
            except ValueError:pass
        if method.upper() not in ('GET','HEAD'):
            table=url[len(api):].split('?',1)[0]
            # Unknown RPC write effects invalidate everything; no stale reads
            # survive a failed or unconfirmed write. Cache lifetime is one lease.
            # These existing RPCs only mutate their documented tables. Unknown
            # RPCs retain full invalidation, including failed/uncertain writes.
            affected=({'rpc/reconcile_agenda':{'agenda_items'},
                       'rpc/acquire_sync_lease':set(),'rpc/release_sync_lease':set(),
                       'rpc/sync_lease_owned':set(),'rpc/monitor_schema_version':set(),
                       'rpc/psp_snapshot_fingerprints':set()}.get(table)
                      if table.startswith('rpc/') and response.status_code<400 else {table}if not table.startswith('rpc/')else None)
            if response.status_code<400 and table in ('rpc/psp_apply_discovery','rpc/psp_apply_processing_v2','rpc/psp_apply_processing_delta'):
                payload=(kwargs.get('json')or{}).get('p_payload')
                if isinstance(payload,dict):
                    affected=set(payload)|{'psp_processing_jobs'}
                    if 'psp_amendment_metadata_deltas'in payload:affected.add('psp_amendments')
            for cache_key in list(_read_cache):
                cached_table=cache_key[2].partition('?')[0]
                if affected is None or (cached_table in affected and not (table=='legislative_prints' and _upsert_active.get())):
                    _read_cache.pop(cache_key,None)
            if not _upsert_active.get():
                for snapshot_key in list(_snapshots):
                    if affected is None or snapshot_key[1]in affected:
                        _snapshots.pop(snapshot_key,None);_regular_loaded.pop(snapshot_key,None);_regular_columns.pop(snapshot_key,None)
        if response.status_code in (402,429,502,503,504):
            blocked=DatabaseUnavailable('Database unavailable',response=response)
            blocked.uncertain_write=method.upper() not in ('GET','HEAD') and not readonly_rpc and response.status_code!=402
            _regular_error=blocked
            raise blocked
        return response
    requests.sessions.Session.request=guarded
    try:yield
    finally:
        requests.sessions.Session.request=original
        _regular_active,_started,_regular_error=previous
        _read_cache.clear()
        _priority_source_probes.clear()


def regular_source_request(url,**kwargs):
    """At most one retry, charged to existing budgets; durable per-URL cooldown."""
    global _requests
    kwargs.setdefault('timeout',source_timeout(url))
    now=time.time()
    with cache_db() as db:
        db.execute('create table if not exists source_failures (url text primary key, failures integer, retry_after real, reason text)')
        old=db.execute('select failures,retry_after,reason from source_failures where url=?',(url,)).fetchone()
        if old and old[2]=='SourceRejected' and old[1]>now+86400:
            # A past transient rejection must not suppress checks for a week.
            # Retain a full-day cooldown; no immediate probe or retry bypass.
            old=(old[0],now+86400,old[2])
            db.execute('update source_failures set retry_after=? where url=?',(old[1],url))
    if old and now<old[1]:
        source_event('cooldown_deferred',url,cooldown_seconds=round(old[1]-now,3))
        raise SourceUnavailable('Source cooldown: '+old[2])
    previous_failure=None
    for attempt in range(2):
        remaining=int(os.getenv('MAX_SYNC_SECONDS',str(DEFAULT_SYNC_SECONDS)))-SYNC_CLEANUP_SECONDS-(time.monotonic()-_started)
        timeout=kwargs.get('timeout',(5,15));cost=sum(timeout) if isinstance(timeout,tuple) else timeout
        check_stage_source(cost)
        if remaining<cost:raise SourceUnavailable('Source time reserve exhausted; preserve cleanup budget')
        try:
            response=source_request(url,**kwargs)
            response.raise_for_status()
            if rejected_source(response.content):raise SourceRejected('Official source rejected request')
            with cache_db() as db:db.execute('delete from source_failures where url=?',(url,))
            return response
        except SourceStageDeferred:raise
        except SourceUnavailable as exc:
            # A blocked retry is not proof that the first attempt was unsent.
            if previous_failure is not None:raise exc from previous_failure
            raise
        except (requests.RequestException,SourceRejected) as exc:
            status=getattr(getattr(exc,'response',None),'status_code',None)
            transient=isinstance(exc,(requests.Timeout,requests.ConnectionError)) or status in (408,429,500,502,503,504)
            remaining=int(os.getenv('MAX_SYNC_SECONDS',str(DEFAULT_SYNC_SECONDS)))-SYNC_CLEANUP_SECONDS-(time.monotonic()-_started)
            # A connect failure has no resource-specific response. Give a
            # different planned register/day the next connection opportunity
            # before the host circuit opens. Keep the retry for the index,
            # ZIPs, content and other transient response failures.
            stage = getattr(_daily_budget,'stage',None)
            target = urlparse(url)
            independent_reads = (
                stage=='legislative_enrich' and target.path=='/sqw/ppn.sqw'
                and 'ct' in dict(parse_qsl(target.query))
            ) or (stage=='sync_calendar' and target.path=='/sqw/hp.sqw')
            if independent_reads and isinstance(exc,requests.ConnectTimeout):
                transient=False
            # No retry if the current pass has spent its only allowed send.
            allowance=_source_attempt_allowance.get()
            retry_allowed=(allowance is None or allowance['limit'] is None or allowance['attempts']<allowance['limit'])
            if (retry_allowed and transient and attempt==0 and remaining>cost+31
                    and _requests<int(os.getenv('MAX_SOURCE_REQUESTS','180'))):
                with _lock:
                    retry=_requests<int(os.getenv('MAX_SOURCE_REQUESTS','180'))
                    if retry:_requests+=1;STATS['requests']+=1;STATS['request_errors']+=1
                if retry:
                    previous_failure=exc
                    time.sleep(1)
                    continue
            failures=(old[0] if old else 0)+1
            delay=(min(86400,21600*2**min(failures-1,2)) if isinstance(exc,SourceRejected) else
                   min(7*86400,(86400 if status in (403,404,410) else 900)*2**min(failures-1,5)))
            with cache_db() as db:
                db.execute('insert or replace into source_failures values (?,?,?,?)',(url,failures,now+delay,type(exc).__name__))
            error=SourceUnavailable('Official source unavailable; deferred with cooldown')
            error.response=getattr(exc,'response',None)
            raise error from exc
