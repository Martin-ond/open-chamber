"""Read-only platform inventory. Completeness is not a publication gate.

Uses the existing Foundation identities/model. No database writes or network
fetches are implemented here; official denominators must be supplied explicitly.
"""
from collections import Counter, defaultdict
from urllib.parse import urlsplit
import json
import re


def pn_content_inventory(tables, *, versions=None, jobs=(), held_versions=(), held_amendments=()):
    """Classify the supplied fixed PN inventory; no IO, inference of votes or writes.

    A verified extract is counted separately from a complete seven-field analysis.
    Historical row HOLDs are an independent execution restriction, not evidence
    that the document's content is necessarily wrong.
    """
    documents={d['id']:d for d in tables.get('psp_documents',[])}
    by_document=defaultdict(dict)
    for v in versions if versions is not None else tables.get('psp_document_versions',[]):
        if v['id'] in by_document[v['document_id']] and by_document[v['document_id']][v['id']]!=v:
            raise ValueError('conflicting_version_identity')
        by_document[v['document_id']][v['id']]=v
    work=defaultdict(list)
    for j in {j['id']:j for j in jobs}.values():work[j.get('document_id')].append(j)
    rows=[];groups=defaultdict(list);seen=set()
    for a in tables.get('psp_amendments',[]):
        if a['id'] in seen:raise ValueError('duplicate_amendment_identity')
        seen.add(a['id']);doc=documents.get(a['document_id']);vs=list(by_document[a['document_id']].values())
        url=(doc or {}).get('source_metadata',{}).get('document_url')or(doc or {}).get('source_metadata',{}).get('source_url')
        reasons=[]
        if not doc or doc['case_id']!=a['case_id']:reasons.append('document_identity_conflict')
        if not official_url(url):reasons.append('official_source_url_unverified')
        if any(v['id']in held_versions for v in vs):reasons.append('explicit_version_hold')
        readable=[v for v in vs if v.get('extraction_state')=='read' and (v.get('text_bytes')or 0)>0]
        for v in readable:
            if not re.fullmatch(r'[0-9a-f]{64}',v.get('content_sha256')or'')or not official_url(v.get('source_url')):
                reasons.append('text_provenance_unverified')
        # A state label alone is not proof of a complete analysis. The current
        # compact reader intentionally cannot confer that status by itself.
        fields={'summary','proposed_changes','affected_subjects','financial_impacts','regulatory_impacts','effectiveness','sources'}
        complete=any(v.get('content_analysis_state')=='verified_analysis'
            and isinstance(v.get('content_analysis'),dict)
            and fields<=v['content_analysis'].keys()
            and v['content_analysis'].get('document_version_id')==v['id']for v in readable)
        category='CONFLICT_REVIEW'if reasons else'ANALYSIS_READY'if complete else'TEXT_WITHOUT_ANALYSIS'if readable else'TEXT_MISSING'
        row={'id':a['id'],'sd_no':a.get('sd_no'),'case_id':a['case_id'],'document_id':a['document_id'],
             'source_url':url,'category':category,'reasons':sorted(set(reasons)),
             'readable_text':bool(readable),'verified_extract':any(v.get('summary_state')=='verified_extract'and(v.get('summary_bytes')or 0)>0 for v in readable),
             'row_hold':a['id']in held_amendments,'versions':sorted(v['id']for v in vs),
             'text_bytes':sum(v.get('text_bytes')or 0 for v in readable),
             'jobs':[{'id':j['id'],'type':j['job_type'],'state':j['state'],'error':j.get('last_error_code')}for j in work[a['document_id']]]}
        rows.append(row);groups[url or a['document_id']].append(a['id'])
    return {'scope':len(rows),'categories':dict(Counter(r['category']for r in rows)),
            'readable_text_PN':sum(r['readable_text']for r in rows),
            'verified_extract_PN':sum(r['verified_extract']for r in rows),
            'row_hold_PN':sum(r['row_hold']for r in rows),'rows':rows,
            'source_groups':[{'url':url,'amendment_ids':ids,'count':len(ids)}for url,ids in sorted(groups.items())]}


def official_url(value):
    try:
        u = urlsplit(value or '')
        return u.scheme in ('https', 'http') and u.hostname in ('psp.cz', 'www.psp.cz', 'public.psp.cz') and not u.username and not u.password and not u.port
    except (ValueError, TypeError):
        return False


def summary(tables, expected=None):
    """Exact stored inventory and explicit gaps, never invented absent records."""
    expected = expected or {}
    rows = lambda name: tables.get('psp_' + name, [])
    cases, docs, pn, versions, events = (rows(n) for n in ('cases', 'documents', 'amendments', 'document_versions', 'parliamentary_events'))
    counts = {k: len(v) for k, v in tables.items() if isinstance(v, list)}
    doc_ids, case_ids, event_ids = ({r['id'] for r in rs} for rs in (docs, cases, events))
    source_ids = {r['id'] for r in rows('source_references')}
    linked_docs = {r.get('document_id') for r in rows('source_links')}
    event_cases = {r['event_id'] for r in rows('event_cases')}
    verified = [(a['id'], o) for a in pn for o in a.get('source_metadata', {}).get('outcomes', []) if isinstance(o, dict) and o.get('link_state') == 'verified' and o.get('evidence')]
    checks = [(a['id'] + '/' + phase, check) for a in pn for phase, check in a.get('source_metadata', {}).get('result_checks', {}).items() if phase in ('committee', 'plenary') and isinstance(check, dict)]
    complete = {pid for pid, c in checks if c.get('content_certification', {}).get('state') == 'COMPLETE'}
    individual_without_complete = [(pid, o) for aid, o in verified for pid in [aid + '/' + str(o.get('venue'))] if pid not in complete]
    gaps = {
        'documents_without_version': sorted(doc_ids - {v['document_id'] for v in versions}),
        'documents_without_official_url': sorted(d['id'] for d in docs if not official_url(d.get('source_metadata', {}).get('document_url') or d.get('source_metadata', {}).get('source_url'))),
        'documents_without_source_link': sorted(doc_ids - linked_docs) if 'psp_source_links' in tables else None,
        'amendments_without_document': sorted(a['id'] for a in pn if a['document_id'] not in doc_ids),
        'events_without_case_link': sorted(event_ids - event_cases),
        'events_without_date': sorted(e['id'] for e in events if not (e.get('occurred_on') or e.get('occurred_at'))),
        'dangling_event_cases': [r for r in rows('event_cases') if r['case_id'] not in case_ids or r['event_id'] not in event_ids],
        'dangling_source_links': [r['id'] for r in rows('source_links') if r['source_id'] not in source_ids] if 'psp_source_links' in tables else None,
    }
    denominators = {}
    for name, key in [('cases', 'id'), ('documents', 'id'), ('amendments', 'id')]:
        have = {r[key] for r in rows(name)}
        denominators[name] = {'known_expected': len(expected[name]) if name in expected else None, 'missing_ids': sorted(set(expected[name]) - have) if name in expected else None, 'note': 'exact against supplied official revision' if name in expected else 'not inferable from stored counts or COMPLETE'}
    return {'counts': counts, 'processing_scope': dict(Counter(c.get('processing_scope') for c in cases)), 'document_kind': dict(Counter(d.get('document_kind') for d in docs)), 'events_by_type': dict(Counter(e.get('change_type') for e in events)), 'extraction_state': dict(Counter(v.get('extraction_state') for v in versions)), 'stored_text_bytes': sum(v.get('text_bytes') or 0 for v in versions), 'complete_phases': len(complete), 'verified_outcome_entries': len(verified), 'verified_entries_without_complete': len(individual_without_complete), 'PN_with_verified_outcome_without_complete': len({pid.rsplit('/', 1)[0] for pid, _ in individual_without_complete}), 'gaps': gaps, 'official_denominators': denominators, 'missing_outcome_is_not_missing_amendment': True}


def missing_from_registry(parsed, tables):
    """Reuse parse_registry output; insert candidates only, no existing rewrites."""
    known = {k: {r['id'] for r in tables.get('psp_' + k, [])} for k in ('cases', 'documents')}
    return {k: [r for r in parsed[k] if r['id'] not in known[k]] for k in known}


def wire_size(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf8'))
