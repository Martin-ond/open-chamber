"""Bounded registry-evidence Pilot C. No IO by default; never writes legacy tables."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from urllib.parse import parse_qs, quote, urljoin, urlsplit
import uuid

from bs4 import BeautifulSoup
from coverage import compare_coverage, backlog_report
from foundation_identity import document_id, stable_key
from foundation_store import make_bundle, source_row
from psp_registry import discover_registry, metadata_hash, REGISTRY_URL

PRINTS = ('83', '145', '311')
SCOPE = 'psp:10:pilot-c:registry'
MAX_SECONDS = 180
TABLES = ('psp_cases', 'psp_documents', 'psp_source_references', 'psp_source_links',
          'psp_coverage_scopes', 'psp_coverage_checks', 'psp_processing_jobs')
CAPS = dict(zip(TABLES, (3, 20, 4, 46, 4, 6, 23)))
LEGACY = {'events':'id','allowed_users':'email','category_rules':'name','client_rules':'client_name',
    'agenda_items':'id','legislative_prints':'id','amendments':'id',
    'client_relevance':'entity_type,entity_id,client_name','committee_documents':'id',
    'event_watch_state':'event_id','monitor_alerts':'id','people':'id',
    'item_annotations':'item_id','item_people':'item_id,person_id,role','sync_runs':'id'}
FOUNDATION = json.loads((Path(__file__).resolve().parents[1]/'config/foundation-schema.json').read_text(encoding='utf8'))['tables']


def audit(read, payload=None):
    """Read all application tables; retain only counts/hashes in the report."""
    result = {}
    for table, order in {**LEGACY, **FOUNDATION}.items():
        rows = []
        for offset in range(0, 100000, 500):
            page = read(f'{table}?select=*&order={order}&limit=500&offset={offset}')
            rows.extend(page)
            if len(page) < 500:
                break
        else:
            raise ValueError('Pilot audit row limit exceeded')
        if table in FOUNDATION:
            expected = payload.get(table, []) if payload else []
            if len(rows) != len(expected) or {r['id'] for r in rows} != {r['id'] for r in expected}:
                raise ValueError('Unexpected foundation entity: ' + table)
            if table == 'psp_processing_jobs' and any(r['state'] != 'pending' for r in rows):
                raise ValueError('Pilot jobs must stay pending')
        result[table] = {'count': len(rows), 'sha256': digest(rows)}
    return result


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False).encode('utf8')).hexdigest()


def history_documents(content, number):
    """Only full print references; exclude committee-resolution and approved-text links."""
    result = set()
    for anchor in BeautifulSoup(content, 'html.parser').find_all('a', href=True):
        url = urlsplit(urljoin('https://www.psp.cz/sqw/', anchor['href']))
        params = {k.lower(): v for k, v in parse_qs(url.query).items()}
        if url.hostname != 'www.psp.cz' or url.path != '/sqw/text/tiskt.sqw':
            continue
        if params.get('o') != ['10'] or params.get('ct') != [number] or 'v' in params:
            continue
        if len(params.get('ct1', [])) != 1:
            continue
        suffix = params['ct1'][0]
        if ''.join(anchor.get_text('', strip=True).split()) != number + '/' + suffix:
            raise ValueError('History reference/link disagreement')
        result.add(document_id(10, number, suffix))
    if not result:
        raise ValueError('History does not provide a document inventory')
    return result


def prepare(fetch, now=None):
    now = now or datetime.now(timezone.utc).isoformat()
    registry = discover_registry(fetch)
    cases = sorted((c for c in registry['cases'] if c['print_no'] in PRINTS), key=lambda x: x['id'])
    if {c['print_no'] for c in cases} != set(PRINTS):
        raise ValueError('Pilot cases missing from registry')
    ids = {c['id'] for c in cases}
    docs = sorted((d for d in registry['documents'] if d['case_id'] in ids), key=lambda x: x['id'])
    if len(docs) > CAPS['psp_documents']:
        raise ValueError('Pilot document cap exceeded; do not truncate coverage')
    histories = []
    for case in cases:
        url = case['source_metadata']['history_url']
        response = fetch(url)
        observed = history_documents(response.content, case['print_no'])
        expected = {d['id'] for d in docs if d['case_id'] == case['id']}
        if observed != expected:
            raise ValueError('Registry/history document inventories disagree')
        histories.append({'case_id': case['id'], 'url': url, 'document_ids': sorted(observed),
                          'content_sha256': hashlib.sha256(response.content).hexdigest()})
    return {'format': 1, 'scope': SCOPE, 'prepared_at': now, 'prints': list(PRINTS),
            'cases': cases, 'documents': docs, 'histories': histories,
            'registry_snapshot_sha256': registry['snapshot_hash'], 'parser_version': registry['parser_version'],
            'caps': CAPS, 'max_seconds': MAX_SECONDS}


def signature(plan):
    # Ignore an unrelated registry row or page navigation changing since approval.
    return digest({'cases': plan['cases'], 'documents': plan['documents'],
                   'histories': [{k: h[k] for k in ('case_id', 'url', 'document_ids')} for h in plan['histories']]})


def bundle(plan, now=None):
    now = now or datetime.now(timezone.utc).isoformat()
    payload = make_bundle(deepcopy(plan['cases']), deepcopy(plan['documents']), scope_id=SCOPE,
        category='registry', checkpoint={'pilot': True, 'remaining_cases': 0, 'source_signature': signature(plan)},
        source_url=REGISTRY_URL, parser_version=plan['parser_version'],
        expected_case_ids=[c['id'] for c in plan['cases']], now=now)
    payload['psp_coverage_scopes'][0]['definition']['print_numbers'] = list(PRINTS)
    payload['psp_source_references'][0]['source_metadata']['content_sha256'] = plan['registry_snapshot_sha256']
    for history in plan['histories']:
        ref = source_row(history['url'], 'print_history', 'pilot-history-links-1', now)
        ref['source_metadata']['content_sha256'] = history['content_sha256']
        payload['psp_source_references'].append(ref)
        for kind, identity in [('case', history['case_id'])] + [('document', d) for d in history['document_ids']]:
            payload['psp_source_links'].append({'id': stable_key('psp:source-link', ref['id'], kind, identity),
                'source_id': ref['id'], kind + '_id': identity, 'relationship': 'lists', 'evidence': {}})
    for dimension in ('content', 'interpretation'):
        coverage = compare_coverage(None, [], source_complete=False, dimension=dimension)
        coverage['details'] = {'reason': 'Not processed by registry-evidence pilot'}
        payload['psp_coverage_checks'].append({'id': stable_key('psp:coverage', SCOPE, dimension),
            'scope_id': SCOPE, 'checked_at': now, 'parser_version': 'pilot-1',
            **coverage})
    for table, rows in payload.items():
        if table not in CAPS or len(rows) > CAPS[table] or len({r['id'] for r in rows}) != len(rows):
            raise ValueError('Pilot payload violates table/identity bounds')
    return payload


def verify(read, payload):
    saved = {}
    for table, expected in payload.items():
        ids = [r['id'] for r in expected]
        rows = read(table + '?select=*&id=in.(' + quote(','.join(ids), safe=':,') + ')') if ids else []
        if len(rows) != len(ids) or {r['id'] for r in rows} != set(ids):
            raise ValueError('Pilot persisted identity mismatch: ' + table)
        by_id = {r['id']: r for r in rows}
        for item in expected:
            for field, value in item.items():
                if field in {'first_detected_at', 'last_verified_at', 'checked_at', 'enqueued_at', 'available_at'}:
                    continue  # PostgreSQL timestamp spelling may differ; stable rows checked below.
                if field == 'published_at' and value:
                    if datetime.fromisoformat(by_id[item['id']][field].replace('Z', '+00:00')) != datetime.fromisoformat(value.replace('Z', '+00:00')):
                        raise ValueError('Pilot publication timestamp mismatch')
                    continue
                if field == 'scope_reasons':
                    if set(by_id[item['id']][field]) != set(value):
                        raise ValueError('Pilot scope reasons mismatch')
                    continue
                if by_id[item['id']].get(field) != value:
                    raise ValueError('Pilot persisted metadata mismatch: ' + table + '.' + field)
        saved[table] = sorted(rows, key=lambda x: x['id'])
    return saved


def execute(plan, approval, fetch, rpc, read, clock=time.monotonic, now=None):
    if approval != digest(plan):
        raise ValueError('Explicit approval digest required')
    current = datetime.now(timezone.utc) if now is None else now
    age = (current - datetime.fromisoformat(plan['prepared_at'])).total_seconds()
    if (not 0 <= age <= 86400 or plan['prints'] != list(PRINTS) or plan['caps'] != CAPS
            or plan['format'] != 1 or plan['scope'] != SCOPE):
        raise ValueError('Expired or incompatible pilot approval')
    started = clock()
    def budget():
        if clock() - started > MAX_SECONDS:
            raise TimeoutError('Pilot budget exceeded; preserve existing evidence')
    def bounded_fetch(url):
        budget()
        result = fetch(url)
        budget()
        return result
    def bounded_read(query):
        budget()
        result = read(query)
        budget()
        return result
    fresh = prepare(bounded_fetch, current.isoformat())
    if signature(fresh) != signature(plan):
        raise ValueError('Pilot source scope changed; approval must be reviewed')
    payload = bundle(fresh, current.isoformat())
    owner = str(uuid.uuid4())
    budget()
    if not rpc('acquire_sync_lease', {'p_owner': owner}):
        raise RuntimeError('Pilot lease busy')
    try:
        budget()
        before = audit(bounded_read)
        rpc('psp_apply_discovery', {'p_payload': payload})
        saved = verify(bounded_read, payload)
        first = audit(bounded_read, payload)
        if any(before[t] != first[t] for t in LEGACY):
            raise ValueError('Legacy data changed; no replay permitted')
        budget()
        # Identical replay is part of the approved bounded pilot, no new source fetch.
        rpc('psp_apply_discovery', {'p_payload': payload})
        replay = verify(bounded_read, payload)
        if saved != replay:
            raise ValueError('Pilot replay changed persisted data')
        second = audit(bounded_read, payload)
        if first != second:
            raise ValueError('Application data changed during replay')
        return {'status': 'passed', 'scope': SCOPE, 'counts': {t: len(r) for t, r in saved.items()},
                'before': before, 'after_first': first, 'after_replay': second,
                'source_requests': 4, 'discovery_transactions': 2, 'runtime_seconds': clock()-started,
                'idempotent': True, 'backlog': backlog_report(saved['psp_processing_jobs']),
                'content': 'unverified', 'interpretation': 'unverified', 'legacy_writes': False}
    finally:
        from rpc_response import cleanup
        cleanup('release_sync_lease',lambda:rpc('release_sync_lease', {'p_owner': owner}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', metavar='NEW_PLAN_FILE')
    parser.add_argument('--apply', metavar='APPROVED_PLAN_FILE')
    parser.add_argument('--approval-sha256')
    args = parser.parse_args(argv)
    if not args.prepare and not args.apply:
        print(json.dumps({'writes': False, 'network': False, 'prints': PRINTS, 'caps': CAPS}))
        return 0
    if args.prepare and args.apply:
        raise ValueError('Separate preparation from approved execution')
    if args.apply and (not args.approval_sha256 or os.getenv('PSP_FOUNDATION_ENABLED') == 'true'):
        raise ValueError('Pilot requires an explicit approval and global foundation OFF')
    # Separate process budget; no normal runner, legacy stage or sync_runs writer.
    os.environ['MAX_SOURCE_REQUESTS'] = '4'
    os.environ['MAX_SYNC_SECONDS'] = str(MAX_SECONDS)
    os.environ['SOURCE_CACHE_SECONDS'] = '0'
    import runtime
    fetch = runtime.source_get
    if args.prepare:
        plan = prepare(fetch)
        with Path(args.prepare).open('x', encoding='utf8') as output:
            json.dump(plan, output, ensure_ascii=False, indent=2)
        print(json.dumps({'approval_sha256': digest(plan), 'counts': {t: len(r) for t, r in bundle(plan).items()}}))
        return 0
    from foundation_store import FoundationStore
    import requests
    api = os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1', '')
    key = os.environ['SUPABASE_SERVICE_ROLE_KEY']
    def rpc(name, value):
        response = requests.post(api+'/rest/v1/rpc/'+name, headers=runtime.headers(key), json=value, timeout=10)
        from rpc_response import rpc_result
        return rpc_result(response)
    def read(query):
        response = requests.get(api+'/rest/v1/'+query, headers={**runtime.headers(key), 'Prefer':'count=exact'}, timeout=10)
        response.raise_for_status()
        rows = response.json()
        params = parse_qs(urlsplit('?'+query.split('?', 1)[1]).query)
        total = int(response.headers['Content-Range'].split('/')[-1])
        offset = int(params.get('offset', ['0'])[0])
        limit = int(params.get('limit', [str(total)])[0])
        if len(rows) != min(limit, max(0, total-offset)):
            raise ValueError('Truncated pilot database audit')
        return rows
    store = FoundationStore(rpc, read)
    plan = json.loads(Path(args.apply).read_text(encoding='utf8'))
    print(json.dumps(execute(plan, args.approval_sha256, fetch, store.rpc, store.read), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({'status': 'failed', 'error_type': type(error).__name__}))
        raise SystemExit(1)
