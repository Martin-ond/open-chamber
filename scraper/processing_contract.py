"""Pure completion/scope contracts over existing foundation records; no storage."""
from datetime import datetime, timezone
from foundation_content import content_complete

VERSION = 'structural-processing-1'


def document_scope(case, document, *, result_document_ids=()):
    """Evidence always retained. Scope is independent of client relevance."""
    if document['id'] in result_document_ids:
        return 'REQUIRED_FOR_RESULT_RECONSTRUCTION'
    if case.get('processing_scope') == 'metadata_only':
        return 'METADATA_ONLY'
    if case.get('processing_scope') != 'active':
        return 'NEEDS_VERIFICATION'
    if document.get('document_kind') == 'written_amendment':
        return 'REQUIRED_FOR_RELEVANCE/SUMMARY'
    date = document.get('published_on') or (document.get('published_at') or '')[:10]
    if not date:
        return 'NEEDS_VERIFICATION'
    if date >= '2026-09-01' or document.get('category') == 'new_print':
        return 'REQUIRED_FOR_ACTIVE_CASE'
    if document.get('category') in {'positions', 'proposals'}:
        # Old decision material cannot be declared unnecessary without a review.
        return 'NEEDS_VERIFICATION'
    return 'ON_DEMAND'


def case_completion(case, documents, versions, amendments, jobs, coverage, now):
    """No pending verdict without an eligible producer. UNKNOWN never means zero."""
    docs = {d['id']: d for d in documents if d['case_id'] == case['id']}
    pns = [a for a in amendments if a['case_id'] == case['id']]
    jobs = [j for j in jobs if j.get('case_id') == case['id'] or j.get('document_id') in docs]
    latest = {}
    for c in sorted(coverage, key=lambda c: c.get('checked_at', ''), reverse=True):
        latest.setdefault((c['scope_id'], c['dimension']), c)
    reasons = []
    checks = [latest.get((case['id'] + ':' + suffix, 'evidence')) for suffix in ('documents', 'amendments')]
    evidence = 'COMPLETE' if all(c and c['status'] == 'verified' for c in checks) else 'UNKNOWN'
    if any(c and c['status'] == 'partial' for c in checks): evidence = 'INCOMPLETE'
    pncheck = checks[1] or {}
    from pn_coverage import NOT_APPLICABLE
    if (checks[0] and checks[0]['status'] == 'verified'
            and (pncheck.get('details', {}).get('classification') == 'PRINT_TYPE_NOT_APPLICABLE'
                 or case.get('psp_type') in NOT_APPLICABLE) and not pns):
        evidence = 'COMPLETE'
    if evidence != 'COMPLETE': reasons.append('evidence_' + evidence.lower())
    result_ids = {k for a in pns for ck in (a.get('source_metadata', {}).get('result_checks') or {}).values()
                  for k in ck.get('required_sources', []) if k in docs}
    from bootstrap_assessment import assess
    scopes = {k: assess(case, d, result_document_ids=result_ids)['classification'] for k, d in docs.items()}
    required = {k for k, scope in scopes.items() if scope.startswith('REQUIRED_')}
    missing = {k for k in required if not content_complete(docs[k], [v for v in versions if v['document_id'] == k])}
    blocked = [j for j in jobs if j['state'] == 'blocked' and j.get('document_id') in missing]
    content = 'BLOCKED' if blocked else 'PARTIAL' if missing else 'COMPLETE_FOR_SCOPE' if required else 'NOT_REQUIRED'
    if missing: reasons.append('required_content_missing')
    if any(s in ('NEEDS_VERIFICATION','UNKNOWN') for s in scopes.values()): reasons.append('document_scope_needs_verification')
    instant = datetime.fromisoformat(now.replace('Z', '+00:00')) if isinstance(now, str) else now
    def runnable(j):
        return j['state'] in ('pending', 'retry') and datetime.fromisoformat(j['available_at'].replace('Z', '+00:00')) <= instant
    ready = {j['id'] for j in jobs if runnable(j)}
    running = {j['id'] for j in jobs if j['state'] == 'running'}
    review = False; waiting = False; hard = False; pending = False
    for a in pns:
        for venue in ('committee', 'plenary'):
            c = (a.get('source_metadata', {}).get('result_checks') or {}).get(venue, {})
            state = c.get('state')
            if c.get('verified_conflicts'): hard = True
            elif state == 'NOT YET DECIDED':
                from phase_review import valid_future_evidence
                if valid_future_evidence(a,venue,c.get('process_evidence',{})):waiting=True
                else:review=True
            elif state == 'CHECKED / UNVERIFIABLE' and c.get('source_review_complete'): pass
            elif state == 'VERIFIED RESULT' and c.get('source_review_complete'): pass
            elif set(c.get('pending_jobs', [])) & (ready | running): pending = True
            elif c.get('blocked_jobs'): hard = True
            else: review = True  # one verified part is not all parts complete
    if any(j['id'] in ready and j.get('document_id') in missing for j in jobs): pending = True
    interpretation = ('BLOCKED' if hard else 'PENDING_RUNNABLE_WORK' if pending else 'REVIEW_REQUIRED' if review
                      else 'WAITING_FOR_FUTURE_PARLIAMENTARY_ACTION' if waiting else 'COMPLETE_FOR_CURRENT_STAGE')
    if evidence != 'COMPLETE' and interpretation == 'COMPLETE_FOR_CURRENT_STAGE': interpretation = 'REVIEW_REQUIRED'
    if interpretation not in ('COMPLETE_FOR_CURRENT_STAGE', 'WAITING_FOR_FUTURE_PARLIAMENTARY_ACTION'):
        reasons.append('result_' + interpretation.lower())
    for k in required - missing:
        if not any(v['document_id'] == k and v.get('metadata', {}).get('interpreter_version') for v in versions):
            reasons.append('interpretation_missing:' + k)
    return dict(version=VERSION, evidence=evidence, content=content, result_interpretation=interpretation,
                qa_readiness='NOT_READY' if reasons else 'READY', reasons=sorted(set(reasons)),
                document_scope=scopes, required_documents=len(required), missing_documents=sorted(missing),
                runnable_jobs=sorted(ready), running_jobs=sorted(running))
