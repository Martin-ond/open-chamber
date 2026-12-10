"""Auditable phase source inventories inside existing result-check metadata.

Discovery closure and processing completion are independent. A list of known
sources, a complete PN registry or a successful fetch is not closure evidence.
"""
from copy import deepcopy
from foundation_identity import stable_key

VERSION = 'result-source-inventory-1'
CATEGORIES = {
    'committee': ('committee_outputs', 'procedure'),
    'plenary': ('procedure', 'transcript', 'voting_records'),
}


def category(identity, source, documents):
    if identity in documents:
        document = documents[identity]
        if document.get('category') == 'positions' and source.get('venue') == 'committee':
            return 'committee_outputs'
        if document.get('category') in ('positions', 'proposals'):
            return 'procedure'
    url = source.get('source_url') or identity
    if '/stenprot/' in url:
        return 'transcript'
    if '/hlasy.sqw' in url or '/hlasy/' in url:
        return 'voting_records'
    return 'unclassified'


def closure_valid(closure, amendment, venue, source_type, identities, event_ids):
    """A scoped exhaustive enumeration, never a PN-denominator certificate."""
    return bool(amendment.get('case_id') and closure.get('state') == 'closed'
        and closure.get('case_id') == amendment.get('case_id')
        and closure.get('amendment_id') == amendment['id']
        and closure.get('venue') == venue and closure.get('source_type') == source_type
        and closure.get('source_ids') == sorted(identities)
        and closure.get('case_event_ids') == sorted(event_ids)
        and closure.get('source_fingerprint') == stable_key('inventory-category-input', identities)
        and closure.get('enumeration_method') in ('official_exhaustive_register', 'explicit_proceeding_source_inventory')
        and closure.get('scope_reason') and closure.get('closure_reason')
        and closure.get('evidence')
        and all(e.get('source_url', '').startswith('https://www.psp.cz/') and e.get('sha256')
                and e.get('checked_at') and e.get('scope_reason') for e in closure['evidence']))


def build_inventory(amendment, venue, sources, inspections, documents, jobs, event_ids,
                    *, previous=None):
    from phase_review import applicability
    previous = previous or {}
    grouped = {name: {} for name in CATEGORIES[venue]}
    excluded = {}
    for identity, source in sorted(sources.items()):
        validity, reason = applicability(amendment, venue, source)
        if validity == 'excluded':
            excluded[identity] = dict(reason=reason, source_url=source.get('source_url'),
                                      source_fingerprint=stable_key('inventory-source', source))
            continue
        kind = category(identity, source, documents)
        grouped.setdefault(kind, {})[identity] = dict(source_url=source.get('source_url'),
                                                     source_fingerprint=stable_key('inventory-source', source), applicability=validity,
                                                     scope_reason=reason)
    result = dict(version=VERSION, case_id=amendment.get('case_id'), amendment_id=amendment['id'],
                  venue=venue, source_ids=sorted(sources),
                  case_event_fingerprint=stable_key('inventory-case-events', sorted(event_ids)),
                  case_event_count=len(set(event_ids)),
                  categories={}, excluded_sources=excluded, evidence=[])
    for kind, entries in grouped.items():
        closure = deepcopy(previous.get('categories', {}).get(kind, {}).get('closure', {}))
        closed = closure_valid(closure, amendment, venue, kind, entries, event_ids)
        processed = []; unavailable = {}; unresolved = {}; reviewed = {}
        for identity, entry in entries.items():
            inspection = inspections.get(identity, {})
            if inspection.get('state') == 'checked' and inspection.get('sha256') and inspection.get('source_url'):
                processed.append(identity)
            if inspection.get('state')=='review_required' and inspection.get('sha256') and inspection.get('source_url'):
                reviewed[identity]=dict(reason=inspection.get('reason'),source_url=inspection['source_url'],
                    sha256=inspection['sha256'],version_id=inspection.get('version_id'),checked_at=inspection.get('checked_at'),
                    source_context=inspection.get('source_context',{}))
            related = [j for j in jobs if j.get('document_id') == identity
                       or (entry.get('source_url') and j.get('payload', {}).get('url') == entry['source_url'])]
            failures = [j for j in related if j.get('state') in ('retry', 'blocked')]
            if failures:
                unavailable[identity] = [dict(job_id=j['id'], state=j['state'], reason=j.get('last_error_code')) for j in failures]
            if entry['applicability'] != 'applicable':
                unresolved[identity] = entry['scope_reason']
        result['categories'][kind] = dict(discovered_sources=entries, processed_sources=processed,
            unavailable_sources=unavailable, unresolved_sources=unresolved, reviewed_sources=reviewed, closure=closure,
            state='CLOSED' if closed else 'UNKNOWN',
            reason=closure.get('closure_reason') if closed else 'exhaustive_phase_enumeration_not_proven')
        if closed:
            result['evidence'].extend(closure['evidence'])
    all_closed = all(c['state'] == 'CLOSED' for c in result['categories'].values())
    result['state'] = 'complete' if all_closed and 'unclassified' not in grouped else 'unknown'
    result['reason'] = 'all_relevant_categories_closed' if result['state'] == 'complete' else 'phase_source_inventory_requires_review'
    result['fingerprint'] = stable_key(VERSION, result)
    return result


def complete(inventory, amendment, venue, sources, event_ids):
    if inventory.get('version') != VERSION or inventory.get('state') != 'complete':
        return False
    if (not amendment.get('case_id') or inventory.get('case_id') != amendment.get('case_id') or inventory.get('amendment_id') != amendment['id']
            or inventory.get('venue') != venue or inventory.get('source_ids') != sorted(sources)
            or inventory.get('case_event_fingerprint') != stable_key('inventory-case-events', sorted(event_ids))):
        return False
    categories = inventory.get('categories', {})
    if set(categories) != set(CATEGORIES[venue]):
        return False
    represented = {key: entry['source_fingerprint'] for c in categories.values()
                   for key, entry in c.get('discovered_sources', {}).items()}
    represented.update({key: entry['source_fingerprint'] for key, entry in inventory.get('excluded_sources', {}).items()})
    if represented != {key: stable_key('inventory-source', source) for key, source in sources.items()}:
        return False
    return all(closure_valid(c.get('closure', {}), amendment, venue, kind,
                             c.get('discovered_sources', {}), event_ids) for kind, c in categories.items())
