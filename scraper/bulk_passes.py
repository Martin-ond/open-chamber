"""One-off phase selectors over the existing queue. No new parser or storage."""
from datetime import datetime
from bootstrap_campaign import inventory
from foundation_worker import Worker

TYPES = {'A': {'discover_document', 'extract_document'},
         'B': {'interpret_document'}, 'D': set()}


def candidates(snapshot, campaign, phase, attempted, now):
    if phase=='C':
        from result_work import manifest
        return [j for j in manifest(snapshot,campaign,now.isoformat())['runnable'] if j['id'] not in attempted]
    rows = inventory(snapshot, campaign)  # validates immutable scope and current policy
    allowed = {d['id']: d for d in rows if not d['blocked']}
    selected = []
    for j in snapshot['psp_processing_jobs']:
        if j['id'] in attempted or j['job_type'] not in TYPES[phase]: continue
        if j['state'] not in ('pending', 'retry') or datetime.fromisoformat(j['available_at'].replace('Z','+00:00')) > now: continue
        d = allowed.get(j.get('document_id'))
        if not d or (phase == 'A' and d['extracted']) or (phase == 'B' and (not d['extracted'] or d.get('interpreted'))): continue
        priority = (0 if d and d['classification'] == 'REQUIRED_FOR_RESULT_RECONSTRUCTION' else
                    1 if d and d['document_kind'] == 'written_amendment' else
                    2 if d and d['classification'] == 'REQUIRED_FOR_ACTIVE_CASE' else 3)
        if phase == 'B':
            priority = (0 if d['document_kind']=='written_amendment' else
                        1 if d['classification']=='REQUIRED_FOR_ACTIVE_CASE' else
                        2 if d['classification']=='REQUIRED_FOR_RELEVANCE/SUMMARY' else 3)
        selected.append((priority, j.get('case_id') or d['case_id'], j['available_at'], j['id'], j))
    return [item[-1] for item in sorted(selected)]


def worker_for(phase, store, fetch, *, page_ocr=None, seconds=150):
    # A intentionally omits only result reconciliation. Extraction's atomic content,
    # hash, provenance, coverage, OCR reservations and child interpretation job remain.
    from result_completion import ResultWorker
    implementation=ResultWorker if phase=='C' else Worker
    return implementation(store, fetch, follow_events=phase != 'A', result_reconstruction=phase != 'B', page_ocr=page_ocr,
                  seconds=seconds, max_jobs=1)


def verify_pass_b(before, after):
    """B can interpret metadata, never acquire or modify parliamentary evidence."""
    for table in ('psp_cases','psp_documents','psp_parliamentary_events','psp_event_cases',
                  'psp_event_documents','psp_source_references','psp_source_links'):
        if before[table]!=after[table]:
            raise ValueError('PASS B source evidence changed: '+table)
    def content(rows):
        return {r['id']:{k:v for k,v in r.items() if k!='metadata'} for r in rows}
    if content(before['psp_document_versions'])!=content(after['psp_document_versions']):
        raise ValueError('PASS B acquired content changed')
    def other_jobs(rows):
        return {r['id']:r for r in rows if r['job_type']!='interpret_document'}
    if other_jobs(before['psp_processing_jobs'])!=other_jobs(after['psp_processing_jobs']):
        raise ValueError('PASS B changed acquisition/result jobs')
    amendments={a['id']:a for a in after.get('psp_amendments',[])}
    if {a['id'] for a in before.get('psp_amendments',[])}!=set(amendments):
        raise ValueError('PASS B amendment inventory changed')
    from copy import deepcopy
    for old in before.get('psp_amendments',[]):
        new=amendments[old['id']]
        history=old.get('source_metadata',{}).get('result_check_audit',{})
        current=new.get('source_metadata',{}).get('result_check_audit',{})
        if any(k not in current or current[k]!=v for k,v in history.items()):
            raise ValueError('PASS B audit history changed')
        def nonreview(row):
            row=deepcopy(row)
            for k in ('result_checks','result_check_audit'):row.get('source_metadata',{}).pop(k,None)
            return row
        if nonreview(old)!=nonreview(new):raise ValueError('PASS B amendment evidence/outcome changed')
    return dict(acquired_content_unchanged=True,source_evidence_unchanged=True,other_jobs_unchanged=True,
                amendment_audit_preserved=True,amendment_evidence_outcomes_unchanged=True)


def exception_inventory(snapshot, campaign):
    ids = {d['id'] for d in campaign['documents']}
    cases = {d['case_id'] for d in campaign['documents']}
    return [dict(id=j['id'], document_id=j.get('document_id'), case_id=j.get('case_id'),
                 state=j['state'], reason=j.get('last_error_code'), available_at=j['available_at'])
            for j in snapshot['psp_processing_jobs']
            if (j.get('document_id') in ids or j.get('case_id') in cases)
            and j['state'] in ('retry', 'blocked')]
