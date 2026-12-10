"""Offline byte accounting; never connects to a database or changes a snapshot.

Reverse deltas reconstruct every historical `previous` object exactly. Shared
evidence estimates use content-addressed references with a separate dictionary;
neither representation is installed or proposed as an immediate migration.
"""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import zlib


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def delta(newer, older):
    if newer == older:
        return {'same': True}
    if not isinstance(newer, dict) or not isinstance(older, dict):
        return {'replace': older}
    return {'remove': sorted(set(newer)-set(older)),
            'set': {k: older[k] for k in older.keys()-newer.keys()},
            'change': {k: delta(newer[k], older[k]) for k in older.keys() & newer.keys()
                       if newer[k] != older[k]}}


def restore(newer, patch):
    if 'same' in patch:
        return deepcopy(newer)
    if 'replace' in patch:
        return deepcopy(patch['replace'])
    result = deepcopy(newer)
    for key in patch['remove']:
        del result[key]
    result.update(deepcopy(patch['set']))
    for key, value in patch['change'].items():
        result[key] = restore(result[key], value)
    return result


def audit(rows):
    totals = Counter(); previous_keys = Counter(); meta_keys = Counter()
    source_hashes = Counter(); hash_pns = defaultdict(set)
    evidence_pool = {}; occurrences = Counter(); owners = defaultdict(set)
    evidence_keys = {'sources', 'inspections', 'required_sources', 'completion_evidence',
                     'source_validity', 'result_source_inventory', 'provenance'}
    def share(value, pn):
        if isinstance(value, list):
            return [share(v, pn) for v in value]
        if not isinstance(value, dict):
            return value
        out = {}
        for key, item in value.items():
            if key in evidence_keys and isinstance(item, (dict, list)) and len(encoded(item)) > 128:
                content = encoded(item); identity = hashlib.sha256(content).hexdigest()
                evidence_pool[identity] = item
                occurrences[identity] += 1; owners[identity].add(pn)
                out[key] = {'evidence_sha256': identity}
            else:
                out[key] = share(item, pn)
        return out
    def hashes(value, pn):
        if isinstance(value, dict):
            for key, item in value.items():
                if ('hash' in key or 'sha256' in key) and isinstance(item, str) and len(item) == 64:
                    source_hashes[item] += 1; hash_pns[item].add(pn)
                else:
                    hashes(item, pn)
        elif isinstance(value, list):
            for item in value: hashes(item, pn)
    delta_rows = []; shared_rows = []
    for row in rows:
        meta = row.get('source_metadata', {}); history = meta.get('result_check_audit', {})
        totals['metadata_bytes'] += len(encoded(meta))
        totals['audit_bytes'] += len(encoded(history))
        totals['current_metadata_without_audit_bytes'] += len(encoded({k:v for k,v in meta.items() if k != 'result_check_audit'}))
        for key, value in meta.items(): meta_keys[key] += len(encoded(value))
        updated = deepcopy(row); by_venue = defaultdict(list)
        for identity, entry in history.items():
            totals['audit_entries'] += 1
            if isinstance(entry, dict) and isinstance(entry.get('previous'), dict):
                totals['historical_previous_bytes'] += len(encoded(entry['previous']))
                for key, value in entry['previous'].items(): previous_keys[key] += len(encoded(value))
                by_venue[entry.get('venue')].append((identity, entry))
            else: totals['non_snapshot_entries'] += 1
        for venue, entries in by_venue.items():
            # A modeled chain, not a claim that timestamps prove causal order.
            # Explicit base IDs and exact reconstruction make the representation lossless.
            base = meta.get('result_checks', {}).get(venue, {})
            base_id = 'current:' + str(venue)
            for identity, entry in sorted(entries, key=lambda x:(x[1].get('changed_at',''),x[0]), reverse=True):
                patch = delta(base, entry['previous'])
                assert restore(base, patch) == entry['previous']
                converted = {k:v for k,v in entry.items() if k != 'previous'}
                converted['previous_delta'] = patch; converted['base'] = base_id
                # Full snapshot retained whenever delta would be larger.
                if len(encoded(converted)) < len(encoded(entry)):
                    updated['source_metadata']['result_check_audit'][identity] = converted
                    totals['beneficial_delta_entries'] += 1
                base = entry['previous']; base_id = identity
        delta_rows.append(updated)
        hashes(meta, row['id']); shared_rows.append(share(row, row['id']))
    raw = encoded(rows); delta_raw = encoded(delta_rows)
    shared_raw = encoded({'rows':shared_rows,'evidence':evidence_pool})
    repeated = sum(len(encoded(evidence_pool[k]))*(n-1) for k,n in occurrences.items())
    occurrence_bytes = sum(len(encoded(evidence_pool[k]))*n for k,n in occurrences.items())
    return dict(rows=len(rows), accounting='compact UTF-8 JSON; field subtotals exclude parent keys/separators',
        compact_rows_bytes=len(raw), totals=dict(totals), metadata_fields=dict(meta_keys),
        historical_previous_fields=dict(previous_keys),
        delta_model=dict(bytes=len(delta_raw),saved_bytes=len(raw)-len(delta_raw),
                         exact_history_reconstruction=True,compressed_bytes=len(zlib.compress(delta_raw))),
        shared_evidence_model=dict(bytes=len(shared_raw),saved_bytes=len(raw)-len(shared_raw),
            unique_containers=len(evidence_pool),occurrences=sum(occurrences.values()),
            occurrence_bytes=occurrence_bytes,unique_evidence_bytes=sum(len(encoded(v)) for v in evidence_pool.values()),
            repeated_bytes=repeated,repeated_ratio=repeated/occurrence_bytes if occurrence_bytes else 0,
            shared_across_pn=sum(len(p)>1 for p in owners.values()),compressed_bytes=len(zlib.compress(shared_raw))),
        current_compressed_bytes=len(zlib.compress(raw)),
        source_hash_occurrences=sum(source_hashes.values()),unique_source_hashes=len(source_hashes),
        source_hashes_across_multiple_pn=sum(len(v)>1 for v in hash_pns.values()))


def main():
    p = argparse.ArgumentParser(); p.add_argument('snapshot',type=Path); p.add_argument('output',type=Path)
    args=p.parse_args(); data=json.loads(args.snapshot.read_text(encoding='utf8'))
    result=audit(data.get('tables',data)['psp_amendments'])
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')


if __name__ == '__main__': main()
