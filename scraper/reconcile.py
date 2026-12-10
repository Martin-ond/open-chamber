"""Keep human-facing IDs across parser upgrades and agenda reordering."""
import hashlib
import re
from collections import Counter

from runtime import headers
import requests


def normalized(text):
    return re.sub(r'\s+', ' ', text or '').strip().casefold()


def plenary_reading(text):
    match = re.search(r'\b(první|prvé|druhé|třetí)\s+čtení\b', normalized(text))
    return {'první': '1', 'prvé': '1', 'druhé': '2', 'třetí': '3'}[match[1]] if match else None


def identify(event_id, rows, existing):
    used = set()
    result = []
    incoming_counts = Counter(str(r.get('print_no')) for r in rows if r.get('print_no'))
    for row in rows:
        candidates = [x for x in existing if x['id'] not in used and normalized(x['title']) == normalized(row['title'])]
        if not candidates and row.get('print_no') and incoming_counts[str(row['print_no'])] == 1:
            candidates = [x for x in existing if x['id'] not in used and str(x.get('print_no')) == str(row['print_no'])]
            if ':html:print:' in row.get('id', ''):
                candidates = [x for x in candidates if plenary_reading(x['title']) == plenary_reading(row['title'])]
        if len(candidates) == 1:
            identity = candidates[0]['id']
        else:
            identity = row.get('id') or event_id + ':item:' + hashlib.sha256(normalized(row['title']).encode()).hexdigest()[:20]
        if identity in used:
            raise ValueError('Ambiguous duplicate programme item; cannot reconcile safely')
        used.add(identity)
        result.append({**row, 'id': identity, 'event_id': event_id})
    return result


def complete_numbered(rows):
    positions = [x.get('position') for x in rows]
    return bool(rows) and positions == list(range(1, len(rows) + 1))


def save_agenda(api, key, event_id, rows, existing, complete=False):
    payload = identify(event_id, rows, existing)
    # RPC locks this event, writes items and soft-retires missing rows atomically.
    # It also refuses destructive legacy triggers; apply the migration first.
    response = requests.post(api.rstrip('/') + '/rest/v1/rpc/reconcile_agenda',
        headers=headers(key), json={'p_event_id': event_id, 'p_items': payload, 'p_complete': complete}, timeout=60)
    response.raise_for_status()
    return payload
