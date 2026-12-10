"""Deterministic PASS C work graph derived from evidence, not queue emptiness.

No I/O and no result inference. Jobs are projections into the existing queue;
an unavailable producer is an explicit review gap, never a negative PN result.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
from foundation_identity import stable_key
from foundation_worker import job
from phase_review import reconcile, valid_future_evidence
from amendment_interpretation import VERSION as INTERPRETER

VERSION = 'result-completion-1'
RESULT_DOCUMENT = 'reconstruct_result_document'
RESULT_CASE = 'reconcile_result_case'
RESULT_TYPES = {RESULT_DOCUMENT, RESULT_CASE, 'discover_case', 'discover_document',
                'extract_document', 'discover_debate'}


def document_task(scope,document,version,role,reason,outputs,documents,versions,now,source_context=None):
    definitions=[]
    if role in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL'):
        definitions=sorted((v['id'],v.get('content_sha256')) for v in versions
            if documents[v['document_id']].get('category')=='proposals'
            and documents[v['document_id']].get('document_kind')=='print_document' and v['extraction_state']=='read')
    rev=stable_key(VERSION,INTERPRETER,version['id'],version.get('content_sha256'),role,
        sorted(({k:e.get(k) for k in ('id','body_id','occurred_on','change_type')} for e in outputs),key=lambda r:r['id']),definitions)
    return job(scope,'document',document['id'],RESULT_DOCUMENT,rev,now,
        dict(version_id=version['id'],result_only=True,role=role,reason=reason,source_context=source_context or {}))


def position_role(document, output_events, versions=()):
    """Publication category is not proof of a parliamentary decision."""
    if document.get('document_kind') == 'written_amendment':
        return 'NOT_REQUIRED_FOR_RESULT', 'individual_PN_is_input_not_decision'
    if document.get('psp_type') == 'Stanovisko vlády':
        return 'NOT_REQUIRED_FOR_RESULT', 'government_opinion_not_parliamentary_result'
    committee = [e for e in output_events if e.get('body_id') not in (None, '', 'PSP')
                 and e.get('change_type') in ('committee_proceeding', 'resolution', 'guarantor_position')]
    if document.get('category') == 'positions' and committee:
        from phase_review import resolution_date
        versions=[v for v in versions if v['document_id']==document['id']]
        dates={resolution_date(v.get('extracted_text') or '') for v in versions if v['extraction_state']=='read'}-{None}
        event_dates={e['occurred_on'] for e in committee if e.get('occurred_on')}
        if len(dates|event_dates)>1:return 'REVIEW_REQUIRED','conflicting_resolution_dates'
        if len({e['body_id'] for e in committee}) == 1 and (all(e.get('occurred_on') for e in committee) or len(dates)==1):
            return 'REQUIRED_RESULT_SOURCE', 'dated_canonical_committee_output'
        if len({e['body_id'] for e in committee})==1 and not any(v['extraction_state']=='read' for v in versions):
            return 'REQUIRED_RESULT_SOURCE', 'canonical_committee_output_date_requires_content'
        return 'REVIEW_REQUIRED', 'ambiguous_committee_or_date'
    if document.get('category') == 'proposals':
        return 'SUPPORTING_BUT_NON_TERMINAL', 'procedure_definition_requires_separate_decision'
    if document.get('category') == 'positions':
        return 'REVIEW_REQUIRED', 'no_dated_canonical_output_scope'
    return 'NOT_REQUIRED_FOR_RESULT', 'no_result_source_role_evidenced'


def case_evidence(snapshot, case_id):
    documents = {d['id']: d for d in snapshot['psp_documents'] if d['case_id'] == case_id}
    event_ids = {r['event_id'] for r in snapshot['psp_event_cases'] if r['case_id'] == case_id}
    events = {e['id']: e for e in snapshot['psp_parliamentary_events'] if e['id'] in event_ids}
    relations = [r for r in snapshot['psp_event_documents'] if r['document_id'] in documents]
    jobs = [j for j in snapshot['psp_processing_jobs'] if j.get('case_id') == case_id or j.get('document_id') in documents]
    amendments = [a for a in snapshot['psp_amendments'] if a['case_id'] == case_id]
    versions = [v for v in snapshot['psp_document_versions'] if v['document_id'] in documents]
    coverage = [c for c in snapshot.get('psp_coverage_checks', []) if c['scope_id'] == case_id+':amendments']
    case = next(c for c in snapshot['psp_cases'] if c['id'] == case_id)
    return case, documents, versions, amendments, events, relations, jobs, coverage


def input_revision(case, documents, versions, amendments, events, relations, jobs):
    # Exclude our own projections/check states, clock, audit, and queue attempts.
    # Source changes, inspections, outcomes and dependency completion are inputs.
    return stable_key(VERSION, case, sorted(documents.values(), key=lambda r:r['id']),
        sorted((v['id'], v.get('content_sha256'), v['extraction_state'],
                v.get('metadata', {}).get('result_processing')) for v in versions),
        sorted((a['id'], a.get('submitted_at'), a.get('source_metadata', {}).get('outcomes', []),
                {k:{f:c[f] for f in ('inspections','source_enumerations') if c.get(f)}
                 for k,c in a.get('source_metadata', {}).get('result_checks', {}).items()
                 if c.get('inspections') or c.get('source_enumerations')}) for a in amendments),
        sorted(events.values(), key=lambda r:r['id']), sorted(relations, key=str),
        sorted((j['id'],j['state'],j.get('last_error_code')) for j in jobs if j['job_type'] != RESULT_CASE))


def phase_projection(amendment, venue, check, jobs, work_ids):
    """Keep a verified part distinct from completeness of the entire phase."""
    required = sorted(set(check.get('pending_jobs', [])) | set(check.get('blocked_jobs', [])))
    missing_producers = sorted(set(required)-set(jobs))
    pending = [identity for identity in required if identity in jobs and jobs[identity]['state'] in ('pending','retry','running')]
    reasons = []
    if missing_producers: reasons.append('dependency_without_producer')
    if check.get('verified_conflicts'): raise ValueError('Verified result evidence conflict: '+amendment['id'])
    future = check.get('process_evidence', {})
    if check.get('state') == 'NOT YET DECIDED' and valid_future_evidence(amendment, venue, future):
        disposition = 'WAITING_FOR_FUTURE_ACTION'
    elif check.get('completion_evidence',{}).get('retry_backoff') and not work_ids:
        disposition = 'BLOCKED'
    elif check.get('completion_evidence',{}).get('runnable_dependencies',pending) or work_ids:
        disposition = 'PENDING_RUNNABLE_WORK'
    elif check.get('blocked_jobs'):
        disposition = 'BLOCKED'
    elif check.get('source_review_complete') and check.get('source_inventory_complete'):
        disposition = 'TERMINAL'
    else:
        disposition = 'REVIEW_REQUIRED'
        reasons.append(check.get('reason') or 'result_inventory_or_procedural_scope_not_closed')
    return dict(amendment_id=amendment['id'], case_id=amendment['case_id'], venue=venue,
        current_state=check.get('state', 'NO_CHECK'), disposition=disposition,
        known_sources=check.get('sources', {}), required_dependencies=required,
        pending_dependencies=pending, missing_producers=missing_producers,
        deferred_work=sorted(work_ids), future_evidence=future,
        inventory=check.get('result_source_inventory', {}), review_reasons=reasons)


def manifest(snapshot, campaign, now, *, case_ids=None):
    cases = sorted({d['case_id'] for d in campaign['documents']})
    if case_ids is not None:cases=[c for c in cases if c in case_ids]
    all_jobs = {j['id']:j for j in snapshot['psp_processing_jobs']}
    tasks = {}; phases = []; roles = []; gaps = []; contracts=[]
    for case_id in cases:
        case, docs, versions, amendments, events, relations, jobs, coverage = case_evidence(snapshot, case_id)
        amendments=[{**a,'source_metadata':{k:v for k,v in a.get('source_metadata',{}).items()
                     if k!='result_check_audit'}} for a in amendments]
        if case.get('processing_scope') != 'active': raise ValueError('Result scope no longer active: '+case_id)
        from processing_contract import case_completion
        contract=case_completion(case,list(docs.values()),versions,amendments,jobs,
                                 snapshot.get('psp_coverage_checks',[]),now)
        contracts.append(dict(case_id=case_id,**{k:contract[k] for k in
            ('evidence','content','result_interpretation','qa_readiness','reasons')}))
        scope = case_id+':amendments'
        # Use an existing scope; a case with no amendments need not have PN scope.
        scope_ids = {s['id'] for s in snapshot.get('psp_coverage_scopes', [])}
        if scope not in scope_ids: scope = next((j['scope_id'] for j in jobs), 'psp:10:registry')
        outputs = defaultdict(list)
        for r in relations:
            if r['relationship'] == 'output' and r['event_id'] in events:
                outputs[r['document_id']].append(events[r['event_id']])
        required_sources = {s for a in amendments for c in a.get('source_metadata', {}).get('result_checks', {}).values()
                            for s in c.get('required_sources', [])}
        document_tasks = []
        for doc in sorted(docs.values(), key=lambda d:d['id']):
            role, reason = position_role(doc, outputs[doc['id']], [v for v in versions if v['document_id']==doc['id']])
            from phase_review import resolution_date
            # Context affects the emitted payload, not document_task's revision.
            # Do not hydrate version text for a discarded/completed task or an
            # existing durable job whose payload remains authoritative.
            def source_context():
                return dict(event_ids=sorted(e['id'] for e in outputs[doc['id']]),
                    event_dates=sorted({e['occurred_on'] for e in outputs[doc['id']] if e.get('occurred_on')}),
                    document_dates=sorted({resolution_date(v.get('extracted_text') or '') for v in versions
                                          if v['document_id']==doc['id']}-{None}),
                    source_versions=[dict(id=v['id'],sha256=v.get('content_sha256'),source_url=v.get('metadata',{}).get('source_url'))
                                     for v in versions if v['document_id']==doc['id']])
            if doc.get('category') == 'positions':
                roles.append(dict(document_id=doc['id'],case_id=case_id,role=role,reason=reason,
                                  **source_context()))
            read = [v for v in versions if v['document_id'] == doc['id'] and v['extraction_state'] == 'read']
            for version in read:
                meta = version.get('metadata', {})
                relevant = bool(amendments) and role in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL')
                if not (meta.get('result_reconstruction_deferred') or relevant): continue
                task=document_task(scope,doc,version,role,reason,outputs[doc['id']],docs,versions,now)
                if meta.get('result_processing', {}).get('input_revision') == task['input_version']: continue
                if task['id'] not in all_jobs:
                    task['payload']['source_context']=source_context()
                tasks[task['id']] = all_jobs.get(task['id'], task)
                # Existing admission proofs inspect materialized own-row text;
                # preserve that input for pending document work, without loading
                # unrelated completed documents. Selection itself remains I/O-free.
                if tasks[task['id']]['state'] in ('pending','retry'):
                    version.get('extracted_text')
                document_tasks.append(task['id'])
            if amendments and not read and role!='NOT_REQUIRED_FOR_RESULT' and (role == 'REQUIRED_RESULT_SOURCE' or doc['id'] in required_sources):
                producers = [j for j in jobs if j.get('document_id') == doc['id']
                             and j['job_type'] in ('discover_document','extract_document')]
                if producers:
                    tasks.update((j['id'],j) for j in producers)
                else:
                    # Discovery is the existing representation-aware producer.
                    task = job(scope,'document',doc['id'],'discover_document',
                               stable_key(VERSION,'result-source',doc['metadata_hash']),now,{'result_only':True})
                    tasks[task['id']] = all_jobs.get(task['id'],task)
        # Known canonical transcript links are producers even without old PN queue refs.
        urls = {e.get('metadata',{}).get('evidence',{}).get('debate_url'):e for e in events.values()
                if e.get('metadata',{}).get('evidence',{}).get('debate_url')}
        from voting_scope import pn_event_scope
        for event in events.values():
            # pn_event_scope can only return explicit amendment_links. Avoid
            # repeating its text checks for PN that have no candidate link;
            # every candidate still goes through the unchanged scope validator.
            linked_sd = {str(link.get('sd_no')) for link in event.get('metadata', {}).get('amendment_links', [])}
            for amendment in amendments:
                if str(amendment['sd_no']) not in linked_sd: continue
                for explicit in pn_event_scope(event,amendment['sd_no']):
                    url=explicit.get('source_url','')
                    if url.startswith('https://www.psp.cz/') and '/stenprot/' in url:
                        urls.setdefault(url,event)
        for url, event in sorted(urls.items()):
            existing = [j for j in jobs if j['job_type']=='discover_debate' and j.get('payload',{}).get('url')==url]
            if existing:
                tasks.update((j['id'],j) for j in existing)
            elif amendments:
                task=job(scope,'case',case_id,'discover_debate',stable_key(VERSION,url,event.get('occurred_on')),
                         now,dict(url=url,occurred_on=event.get('occurred_on'),result_only=True))
                tasks[task['id']]=all_jobs.get(task['id'],task)
        # Planning never mutates evidence or emits audit writes. Only the check
        # membership is initialized; reconcile owns each new projected check.
        initialized = [{**a, 'source_metadata': {**a.get('source_metadata', {}),
                        'result_checks': dict(a.get('source_metadata', {}).get('result_checks', {}))}}
                       for a in amendments]
        for a in initialized:
            checks=a.setdefault('source_metadata',{}).setdefault('result_checks',{})
            for venue in ('committee','plenary'): checks.setdefault(venue,{})
        changed = reconcile(initialized,docs,{},events,relations,jobs,coverage,now,case_event_ids=events,case=case,planning_only=True)
        evaluated = {a['id']:a for a in initialized}; evaluated.update((a['id'],a) for a in changed)
        from result_completion import finalize_checks
        evaluated={a['id']:a for a in finalize_checks(list(evaluated.values()),docs,events,jobs,now,planning_only=True)}
        newly_verifiable=False
        for a in evaluated.values():
            for venue in ('committee','plenary'):
                check = a['source_metadata']['result_checks'][venue]
                for identity in check.get('pending_jobs', [])+check.get('blocked_jobs', []):
                    j=all_jobs.get(identity)
                    if j and j in jobs and j['job_type'] in RESULT_TYPES: tasks[identity]=j
                    elif j and j['job_type']=='interpret_document':
                        # PASS B is never replayed. Result-only document work above consumes its content.
                        gaps.append(dict(case_id=case_id,amendment_id=a['id'],job_id=identity,reason='content_interpretation_not_replayed'))
                projection=phase_projection(a,venue,check,all_jobs,
                    [i for i in document_tasks if tasks[i]['state']!='completed'])
                original=next(x for x in amendments if x['id']==a['id'])
                projection['stored_state']=original.get('source_metadata',{}).get('result_checks',{}).get(venue,{}).get('state','NO_CHECK')
                newly_verifiable |= (projection['current_state']=='VERIFIED RESULT'
                                     and projection['stored_state']!='VERIFIED RESULT')
                phases.append(projection)
        instant=datetime.fromisoformat(now.replace('Z','+00:00'))
        case_ready=any((j.get('case_id')==case_id or j.get('document_id') in docs)
                      and (j['state']=='running' or (j['state'] in ('pending','retry')
                      and datetime.fromisoformat(j['available_at'].replace('Z','+00:00'))<=instant))
                      for j in tasks.values())
        # Persist strictly validated individual results without waiting for
        # unrelated producers. Once persisted, unchanged evidence cannot keep
        # scheduling early reconciliation. Full closure still waits for sources.
        if (amendments or document_tasks) and (newly_verifiable or not case_ready):
            revision=input_revision(case,docs,versions,amendments,events,relations,jobs)
            revision=stable_key(revision,sorted((a['id'],v,c.get('state')=='NOT YET DECIDED')
                for a in evaluated.values() for v,c in a['source_metadata']['result_checks'].items()))
            task=job(scope,'case',case_id,RESULT_CASE,revision,now,dict(result_only=True))
            tasks[task['id']]=all_jobs.get(task['id'],task)
    return assemble(snapshot,now,cases,contracts,phases,roles,list(tasks.values()),gaps)


def assemble(snapshot,now,cases,contracts,phases,roles,tasks,gaps):
    document_cases={d['id']:d['case_id'] for d in snapshot['psp_documents']}
    def priority(j):
        kind=j['job_type'];role=j.get('payload',{}).get('role')
        rank=(0 if kind==RESULT_CASE else
              1 if kind==RESULT_DOCUMENT and role in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL') else
              2 if kind=='discover_debate' else
              3 if kind=='discover_case' else 4 if kind in ('discover_document','extract_document') else
              5 if role=='REVIEW_REQUIRED' else 6)
        return rank,j.get('case_id') or document_cases.get(j.get('document_id'),''),j['id']
    ordered=sorted({j['id']:j for j in tasks}.values(),key=priority)
    all_jobs={j['id']:j for j in snapshot['psp_processing_jobs']}
    instant=datetime.fromisoformat(now.replace('Z','+00:00'))
    runnable=[j for j in ordered if j['state'] in ('pending','retry') and
              datetime.fromisoformat(j['available_at'].replace('Z','+00:00'))<=instant]
    exceptions=[dict(job_id=j['id'],state=j['state'],reason=j.get('last_error_code'),available_at=j.get('available_at'))
                for j in ordered if j['state'] in ('retry','blocked')]
    return dict(version=VERSION,cases=cases,case_contracts=contracts,phases=phases,positions=roles,jobs=ordered,runnable=runnable,
                new_jobs=[j for j in ordered if j['id'] not in all_jobs],exceptions=exceptions,gaps=gaps,
                phase_states=dict(Counter(p['current_state'] for p in phases)),
                complete=not runnable and not any(j['state']=='running' for j in ordered)
                    and all(p['stored_state'] in ('VERIFIED RESULT','NOT YET DECIDED','CHECKED / UNVERIFIABLE','REVIEW REQUIRED','BLOCKED') for p in phases)
                    and all(p['disposition'] in ('TERMINAL','WAITING_FOR_FUTURE_ACTION','REVIEW_REQUIRED','BLOCKED') for p in phases))


def refresh_manifest(previous,snapshot,campaign,now,case_ids):
    """Re-evaluate the changed case graph; no changed evidence is cached away."""
    changed=manifest(snapshot,campaign,now,case_ids=case_ids)
    doc_cases={d['id']:d['case_id'] for d in snapshot['psp_documents']}
    def owner(row):return row.get('case_id') or doc_cases.get(row.get('document_id'))
    def merged(key):return [r for r in previous[key] if owner(r) not in case_ids]+changed[key]
    return assemble(snapshot,now,previous['cases'],merged('case_contracts'),merged('phases'),
                    merged('positions'),merged('jobs'),merged('gaps'))
