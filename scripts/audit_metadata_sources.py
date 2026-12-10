"""Bounded read-only PSP metadata audit; never invokes workers or writes DB."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scraper'))
from foundation_content import discover_amendments
from pn_coverage import NOT_APPLICABLE, disposition, search_inventory, search_url
from psp_registry import REGISTRY_URL, parse_registry, registry_files


def unknown_cases(snapshot):
    latest = {}
    for check in sorted(snapshot['coverage'], key=lambda x: x['checked_at'], reverse=True):
        latest.setdefault((check['scope_id'], check['dimension']), check)
    return [c for c in snapshot['cases'] if c['processing_scope'] == 'active'
            and c.get('psp_type') not in NOT_APPLICABLE
            and latest.get((c['id'] + ':amendments', 'evidence'), {}).get('status') != 'verified']


def fetch(url, target):
    started = time.monotonic()
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        response = requests.get(url, timeout=(10, 25), headers={'User-Agent': 'PSP-Monitoring metadata reconciliation'})
        response.raise_for_status()
        target.write_bytes(response.content)
        return dict(source_url=url, response_url=response.url, checked_at=stamp,
                    status=response.status_code, sha256=hashlib.sha256(response.content).hexdigest(),
                    bytes=len(response.content), file=str(target), seconds=round(time.monotonic()-started, 3))
    except requests.RequestException as error:
        return dict(source_url=url, checked_at=stamp, error=type(error).__name__,
                    status=getattr(getattr(error, 'response', None), 'status_code', None),
                    seconds=round(time.monotonic()-started, 3))


def inspect(case, directory):
    history = fetch(case['source_metadata']['history_url'], directory / (case['print_no'] + '-history.html'))
    search = fetch(search_url(case), directory / (case['print_no'] + '-search.html'))
    result = dict(case_id=case['id'], print_no=case['print_no'], history=history, search=search)
    if history.get('error'):
        result['classification'] = 'FETCH_FAILED'
        result['reason'] = history['error']
        return result
    try:
        data = Path(history['file']).read_bytes()
        found = discover_amendments(data, case, history['checked_at'])
        independent = search_inventory(Path(search['file']).read_bytes(), case, search['response_url']) if not search.get('error') else None
        result['disposition'] = disposition(found, case, history['checked_at'], history['source_url'], data,
                                            search=independent, search_error=search.get('error'))
        result['classification'] = result['disposition']['classification']
        result['expected_ids'] = found['expected_ids']
    except (ValueError, KeyError, TypeError) as error:
        result.update(classification='DENOMINATOR_UNKNOWN', reason='parser_review_required', error=str(error))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    snapshot = json.loads(args.snapshot.read_text(encoding='utf8'))
    cases = unknown_cases(snapshot)
    if len(cases) > 176:
        raise ValueError('Scope changed: more than 176 unknown cases; review before fetching')
    args.output.mkdir(parents=True, exist_ok=True)
    registry = fetch(REGISTRY_URL, args.output / 'tisky.zip')
    (args.output / 'registry-fetch.json').write_text(json.dumps(registry, indent=2), encoding='utf8')
    if not registry.get('error'):
        parsed = parse_registry(registry_files((args.output / 'tisky.zip').read_bytes()))
        (args.output / 'registry.json').write_text(json.dumps(parsed, ensure_ascii=False), encoding='utf8')
    tasks = [c for c in cases if not (args.output / (c['print_no'] + '-audit.json')).exists()]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {pool.submit(inspect, c, args.output): c for c in tasks}
        for number, future in enumerate(as_completed(futures), 1):
            result = future.result()
            (args.output / (result['print_no'] + '-audit.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
            print(number, '/', len(tasks), result['print_no'], result['classification'], flush=True)


if __name__ == '__main__':
    main()
