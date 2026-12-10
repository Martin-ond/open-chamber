"""Read-only public-source benchmark; all worker commits go to local memory.

No production credentials, claims, leases, RPC or workflow dispatch. This is
measurement tooling, not a bootstrap executor. Snapshot query counts are not
live database timings. OCR unavailable is reported, never counted as success.
"""
import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scraper'))
from foundation_worker import Store, Worker


class SnapshotStore(Store):
    def __init__(self, tables):
        self.tables = deepcopy(tables)
        self.reads = []
        self.writes = []
        super().__init__(self.local_rpc, self.query)

    def query(self, query):
        table, _, filters = query.partition('?')
        filters = parse_qs(filters)
        rows = self.tables.get(table, [])
        for field, values in filters.items():
            if field == 'select': continue
            value = values[0]
            if value.startswith('eq.'):
                rows = [r for r in rows if str(r.get(field)) == value[3:]]
            elif value.startswith('in.('):
                ids = {v.strip('"') for v in value[4:-1].split(',')}
                rows = [r for r in rows if str(r.get(field)) in ids]
            else: raise ValueError('Unsupported snapshot filter: ' + field)
        self.reads.append(dict(table=table, query=query, rows=len(rows), estimated_http_pages=(len(rows)+499)//500+1))
        return deepcopy(rows)

    def local_rpc(self, name, args):
        if name != 'psp_apply_processing':
            raise AssertionError('Benchmark forbids claims, failures and remote RPC: ' + name)
        self.writes.append(dict(tables=list(args['p_payload']), bytes=len(json.dumps(args['p_payload']).encode())))
        for table, rows in args['p_payload'].items():
            old = self.tables.setdefault(table, [])
            for row in rows:
                key = lambda r: r.get('id') or tuple(sorted(r.items()))
                old[:] = [r for r in old if key(r) != key(row)]
                old.append(deepcopy(row))
        return True


def load_snapshot(folder):
    read = lambda name: json.loads((folder / name).read_text(encoding='utf8'))
    base = read('metadata-source-snapshot.json')
    tables = {'psp_cases': base['cases'], 'psp_coverage_checks': base['coverage']}
    for name, suffix in [('documents','documents'),('amendments','amendments'),
                         ('events','parliamentary_events'),('jobs','processing_jobs'),
                         ('versions','document_versions'),('relations','event_documents'),
                         ('event_cases','event_cases')]:
        tables['psp_' + suffix] = read('metadata-' + name + '.json')
    tables['psp_coverage_scopes'] = [{'id': k} for k in {c['scope_id'] for c in base['coverage']}]
    supplement = folder/'bootstrap-benchmark/text-supplement.json'
    if supplement.exists():
        text = {r['id']:r['extracted_text'] for r in json.loads(supplement.read_text(encoding='utf8'))}
        for row in tables['psp_document_versions']:
            if row['id'] in text: row['extracted_text'] = text[row['id']]
    return tables


def measure(tables, identities, fetch):
    results = []
    for identity in identities:
        store = SnapshotStore(tables)
        doc = store.one('psp_documents', identity)
        # An isolated cold extraction. Production versions remain untouched.
        store.tables['psp_document_versions'] = [v for v in store.tables.get('psp_document_versions', []) if v['document_id'] != identity]
        downloads = []
        def timed_fetch(url):
            started = time.perf_counter()
            try:
                response = fetch(url)
                downloads.append(dict(url=url, seconds=time.perf_counter()-started,
                                      bytes=len(response.content), sha256=hashlib.sha256(response.content).hexdigest()))
                return response
            except Exception as exc:
                downloads.append(dict(url=url, seconds=time.perf_counter()-started, error=type(exc).__name__))
                raise
        worker = Worker(store, timed_fetch, follow_events=True)
        commit_seconds = []
        original = worker.commit
        def timed_commit(*args, **kwargs):
            started = time.perf_counter()
            try: return original(*args, **kwargs)
            finally: commit_seconds.append(time.perf_counter()-started)
        worker.commit = timed_commit
        current = dict(id='local-benchmark', document_id=identity, input_version='benchmark',
                       scope_id=doc['case_id']+':documents', payload={}, lease_owner='local-only')
        store.reads.clear()
        started = time.perf_counter()
        error = None
        try: worker.extract_document(current)
        except Exception as exc: error = type(exc).__name__ + ': ' + str(exc)
        elapsed = time.perf_counter()-started
        row = dict(document_id=identity, case_id=doc['case_id'], category=doc['category'],
                   downloads=downloads, extraction_elapsed_seconds=elapsed,
                   local_commit_reconcile_seconds=sum(commit_seconds), error=error,
                   extraction_cpu_and_local_reads_seconds=max(0,elapsed-sum(d['seconds'] for d in downloads)-sum(commit_seconds)),
                   extraction_query_count=len(store.reads), extraction_estimated_http_reads=sum(r['estimated_http_pages'] for r in store.reads),
                   extraction_unique_queries=len({r['query'] for r in store.reads}),
                   extraction_local_rpc_calls=len(store.writes), extraction_payload_bytes=sum(w['bytes'] for w in store.writes))
        if not error:
            v = next(v for v in store.tables['psp_document_versions'] if v['document_id']==identity)
            row['text_characters'] = len(v['extracted_text'])
            current['payload'] = {'version_id':v['id']}
            store.reads.clear(); store.writes.clear(); commit_seconds.clear()
            started = time.perf_counter()
            try: worker.interpret_document(current)
            except Exception as exc: row['interpretation_error'] = type(exc).__name__ + ': ' + str(exc)
            row.update(interpretation_seconds=time.perf_counter()-started,
                       interpretation_query_count=len(store.reads),
                       interpretation_unique_queries=len({r['query'] for r in store.reads}),
                       interpretation_estimated_http_reads=sum(r['estimated_http_pages'] for r in store.reads),
                       interpretation_local_rpc_calls=len(store.writes),
                       interpretation_payload_bytes=sum(w['bytes'] for w in store.writes))
        results.append(row)
    return {'production_writes':0, 'rpc':'memory only', 'db_network_timing':'NOT MEASURED',
            'ocr':'not invoked', 'results':results}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--document', action='append', required=True)
    parser.add_argument('--public-downloads', action='store_true')
    args=parser.parse_args()
    if not args.public_downloads: raise SystemExit('Explicit --public-downloads required')
    if len(args.document)>8: raise SystemExit('At most eight benchmark documents')
    os.environ.update(MAX_SOURCE_REQUESTS='24', MAX_SYNC_SECONDS='240', SOURCE_REQUEST_INTERVAL='1',
                      SYNC_STATE_DIR=str(args.output.parent/'public-cache'))
    import runtime
    result=measure(load_snapshot(args.snapshot), args.document, runtime.source_get)
    result['source_metrics']=runtime.STATS
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__': main()
