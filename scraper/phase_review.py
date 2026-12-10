"""PN-specific review validity, kept inside existing result_checks metadata.

No parliamentary outcome is created or removed by this module. Missing dates,
phase scope or exhaustive inventory are review gaps, never negative results.
"""
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo
import re

from foundation_identity import stable_key

REVIEW_VERSION = 'pn-phase-review-v4'


def day(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if parsed.tzinfo:
            parsed = parsed.astimezone(ZoneInfo('Europe/Prague'))
        return parsed.date().isoformat()
    except ValueError:
        return None


def resolution_date(text):
    match = re.search(r'ze dne\s+(\d{1,2}\.\s*(?:\d{1,2}\.|[a-záčďéěíňóřšťúůýž]+)\s*\d{4})', text, re.I)
    value = official_date(match[1]) if match else None
    return value.isoformat() if value else None


def official_date(text):
    from sync_calendar import pdate
    match=re.fullmatch(r'(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})',text.strip())
    if match:
        from datetime import date
        try:return date(int(match[3]),int(match[2]),int(match[1]))
        except ValueError:return None
    return pdate(text)


def applicability(amendment, venue, source):
    from dependency_assessment import assessed_role, mapped_scope, NON_BLOCKING
    role = assessed_role(amendment, venue, source)
    if role in NON_BLOCKING:
        return 'excluded', 'audited_' + role.lower()
    submitted = day(amendment.get('submitted_at') or amendment.get('submitted_on'))
    occurred = day(source.get('occurred_on'))
    if source.get('venue') != venue:
        return 'excluded', 'different_or_unknown_phase'
    if venue == 'committee' and (not source.get('body_id') or source['body_id'] == 'PSP'):
        return 'unknown', 'committee_identity_unknown'
    if not submitted or not occurred:
        return 'unknown', 'submission_or_proceeding_date_unknown'
    if occurred < submitted:
        return 'excluded', 'source_predates_amendment'
    # On the same day a date-only record does not prove the ordering. An exact
    # official PN reference can establish participation independently of time.
    mapping = mapped_scope(amendment, venue, source)
    covered = str(amendment.get('sd_no')) in source.get('covered_sd', []) or bool(mapping)
    if occurred == submitted and not covered:
        return 'unknown', 'same_day_order_unverified'
    if source.get('phase') != {'committee':'committee_recommendation','plenary':'plenary_vote'}[venue]:
        return 'unknown', 'procedural_phase_unknown_or_mismatched'
    if not covered or not (source.get('scope_evidence') or mapping):
        return 'candidate', 'date_and_body_match_but_pn_scope_unverified'
    return 'applicable', 'explicit_pn_reference_in_dated_phase_source'


def review(amendment, venue, sources, inspections, *, inventory_complete,
           pending_jobs=(), blocked_jobs=(), not_yet_decided_evidence=None):
    """One phase disposition; verified part outcomes remain separately preserved."""
    outcomes = [o for o in amendment.get('source_metadata', {}).get('outcomes', [])
                if o.get('venue') == venue and o.get('link_state') == 'verified' and o.get('evidence')]
    validity = {key: dict(zip(('state', 'reason'), applicability(amendment, venue, source)))
                for key, source in sorted(sources.items())}
    required = [key for key, value in validity.items() if value['state'] != 'excluded']
    missing = [key for key in required if inspections.get(key, {}).get('state') != 'checked'
               or not inspections[key].get('sha256') or not inspections[key].get('source_url')]
    gaps = [key for key in required if validity[key]['state'] != 'applicable'
            or not inspections.get(key, {}).get('no_result_reason')]
    conflicts = []
    submitted = day(amendment.get('submitted_at') or amendment.get('submitted_on'))
    for outcome in outcomes:
        occurred = day(outcome.get('occurred_on'))
        if submitted and occurred and occurred < submitted:
            conflicts.append({'canonical_event_id': outcome.get('canonical_event_id'),
                              'reason': 'verified_outcome_predates_amendment',
                              'occurred_on': occurred, 'submitted_on': submitted})
        if outcome.get('body_id') and ((venue == 'committee' and outcome['body_id'] == 'PSP')
                                      or (venue == 'plenary' and outcome['body_id'] != 'PSP')):
            conflicts.append({'canonical_event_id':outcome.get('canonical_event_id'),
                              'reason':'verified_outcome_body_phase_conflict'})
    complete = bool(inventory_complete and required and not missing and not gaps
                    and not pending_jobs and not blocked_jobs)
    result = dict(state='PENDING PROCESSING', scope='individual_amendment_phase',
                  review_version=REVIEW_VERSION, required_sources=required,
                  sources=sources, inspections=inspections, source_validity=validity,
                  missing_sources=missing, applicability_gaps=gaps,
                  pending_jobs=sorted(pending_jobs), blocked_jobs=sorted(blocked_jobs),
                  source_inventory_complete=bool(inventory_complete),
                  source_review_complete=complete, verified_parts=len(outcomes),
                  verified_conflicts=conflicts)
    if outcomes:
        result['state'] = 'VERIFIED RESULT'
        result['verification_audit'] = 'conflict' if conflicts else 'no_detected_temporal_conflict'
    elif blocked_jobs:
        result.update(state='BLOCKED', reason='source_processing_blocked')
    elif complete:
        result['state'] = 'CHECKED / UNVERIFIABLE'
    elif not_yet_decided_evidence and valid_future_evidence(amendment, venue, not_yet_decided_evidence):
        result.update(state='NOT YET DECIDED', process_evidence=not_yet_decided_evidence)
    elif not pending_jobs:
        # Do not leave an orphan pretending to have queued work. This is a
        # specifically identified evidence/parser gap, not a checked source.
        result.update(state='BLOCKED', reason='phase_source_scope_unverified')
    result['input_fingerprint'] = stable_key(REVIEW_VERSION, result)
    return result


def valid_future_evidence(amendment, venue, evidence):
    """Only explicit PN-specific non-occurrence evidence; a lifecycle label is insufficient."""
    return bool(evidence.get('source_url') and evidence.get('quote')
                and evidence.get('amendment_id') == amendment['id']
                and evidence.get('venue') == venue
                and evidence.get('fact') == 'phase_not_started'
                and evidence.get('verified') is True
                and day(evidence.get('as_of'))
                and day(amendment.get('submitted_at') or amendment.get('submitted_on'))
                and day(evidence['as_of']) >= day(amendment.get('submitted_at') or amendment.get('submitted_on')))


def apply_review(amendment, venue, result, now, *, planning_only=False, certification_guard=None):
    """Preserve exact former classification once per changed input; no time-driven loop."""
    # A manifest only consumes the projected checks. Never construct historical
    # write payloads there; the normal persistence path still copies and audits.
    row = ({**amendment, 'source_metadata': {**amendment.get('source_metadata', {}),
            'result_checks': dict(amendment.get('source_metadata', {}).get('result_checks', {}))}}
           if planning_only else deepcopy(amendment))
    meta = row.setdefault('source_metadata', {})
    checks = meta.setdefault('result_checks', {})
    old = checks.get(venue)
    if old == result:
        return row
    from phase_certification_guard import certified, CertificationStop
    if certified(old):
        if planning_only:
            # Planning cannot validate receipts or invalidate persisted evidence.
            return row
        if certification_guard is None:
            raise CertificationStop('CERTIFIED_PHASE_STOP: RECEIPT_READER_REQUIRED')
        result = certification_guard.resolve(amendment, venue, old, result)
        if old == result:
            return row
    elif old and old.get('certification_invalidation') and not certified(result):
        # A generic complete flag cannot silently undo an explicit invalidation.
        result = deepcopy(result)
        result.update(certification_invalidation=deepcopy(old['certification_invalidation']),
                      source_review_complete=False, source_inventory_complete=False,
                      state='REVIEW REQUIRED', reason='certification_requires_revalidation')
        result['input_fingerprint'] = stable_key(REVIEW_VERSION, {k:v for k,v in result.items() if k!='input_fingerprint'})
    if old and not planning_only:
        audit = meta.setdefault('result_check_audit', {})
        key = stable_key('phase-review-change', venue, old, result['input_fingerprint'])
        if key not in audit:
            audit[key] = dict(venue=venue, changed_at=now, previous=old,
                             replacement_fingerprint=result['input_fingerprint'],
                             reason=('explicit receipt-backed source invalidation' if result.get('certification_invalidation')
                                     else 'PN-specific temporal/process validity and dependency reconciliation'))
    checks[venue] = result
    return row


def review_evidence_fingerprint(check):
    check=check or {}
    fields=('state','review_version','source_inventory_complete','source_review_complete')
    evidence={k:check.get(k) for k in fields}
    evidence.update(sources=check.get('sources',{}),inspections=check.get('inspections',{}),
        pending_jobs=check.get('pending_jobs',[]),blocked_jobs=check.get('blocked_jobs',[]),
        source_enumerations=check.get('source_enumerations',[]),
        category_closures={k:v['closure'] for k,v in check.get('result_source_inventory',{}).get('categories',{}).items() if v.get('closure')})
    return stable_key('bounded-review-phase-evidence',evidence)


def validate_review_context(context, case, amendments):
    """Exact phase/input scope, including an idempotent own-stage replay."""
    if not context:return
    if not case or case.get('metadata_hash')!=context['case_metadata_hash']:
        raise ValueError('Bounded phase review case revision changed')
    rows={a['id']:a for a in amendments}
    for (identity,venue),expected in context['targets'].items():
        if identity not in rows or rows[identity].get('case_id')!=case['id'] or venue not in ('committee','plenary'):
            raise ValueError('Bounded phase review identity mismatch')
        check=rows[identity].get('source_metadata',{}).get('result_checks',{}).get(venue)
        if expected is None and check in (None,{}):continue
        if (check and expected is not None and check.get('input_fingerprint')==expected
            and review_evidence_fingerprint(check)==context['expected_evidence'][(identity,venue)]):continue
        own=bool(check and check.get('bounded_review_stage_sha256')==context['stage_sha256']
                 and check.get('bounded_review_original_fingerprint')==expected)
        if own:
            body={k:v for k,v in check.items() if k!='input_fingerprint'}
            prefixes=[REVIEW_VERSION,'result-completion-1']
            if context.get('allow_source_inspection'):prefixes.append('result-source-inspection')
            if check.get('input_fingerprint') in tuple(stable_key(prefix,body) for prefix in prefixes):
                continue
        raise ValueError('Bounded phase review input changed')


def current_review_dependencies(jobs, case):
    """Only a proven old case revision is omitted; its queue/HOLD is untouched."""
    from foundation_worker import case_input_matches
    kept=[];excluded=[]
    for task in jobs:
        payload=task.get('payload') or {}
        watchdog=payload.get('reason')=='bounded_active_case_watchdog'
        declared=payload.get('case_metadata_hash') if watchdog else task.get('input_version')
        certain=(case and case.get('metadata_hash') and declared and task.get('case_id')==case['id'])
        if (task.get('job_type')=='discover_case' and task.get('state') in ('pending','retry','blocked') and certain
            and not case_input_matches(task,case,[])):
            excluded.append(dict(job_id=task['id'],reason='different_case_input_revision',
                declared_revision=declared,current_revision=case['metadata_hash'],preserved_state=task['state']))
        else:kept.append(task)
    return kept,sorted(excluded,key=lambda x:x['job_id'])


def reconcile(amendments, documents, versions, events, relations, jobs, coverage, now, case_event_ids=(), case=None, *, planning_only=False, review_context=None, certification_guard=None):
    """Reconcile a bounded case snapshot, including in-flight commit overlays.

    Only already-created checks are touched. Event output relations establish
    the body; UI publication categories never establish parliamentary venue.
    """
    validate_review_context(review_context,case,amendments)
    dependency_jobs,excluded=(current_review_dependencies(jobs,case) if review_context else (jobs,[]))
    output_events = {}
    for relation in relations:
        if relation.get('relationship') == 'output' and relation['event_id'] in events:
            output_events.setdefault(relation['document_id'], []).append(events[relation['event_id']])
    # PN registry coverage only enumerates amendments. It cannot establish that
    # all committee/plenary result sources have been enumerated and inspected.
    changed = []
    linked_sd = ({identity: {str(link.get('sd_no')) for link in event.get('metadata', {}).get('amendment_links', [])}
                  for identity,event in events.items()} if planning_only else {})
    for amendment in amendments:
        row = amendment if planning_only else deepcopy(amendment)
        prior_checks = amendment.get('source_metadata', {}).get('result_checks', {})
        venues = set(prior_checks) | {o.get('venue') for o in amendment.get('source_metadata', {}).get('outcomes', [])}
        for venue in sorted(v for v in venues if v):
            prior = prior_checks.get(venue, {})
            if venue not in ('committee', 'plenary'):
                continue
            if review_context and (row['id'],venue) not in review_context['targets']:
                continue
            # These observations are only read by applicability/inventory/review.
            inspections = prior.get('inspections', {}) if planning_only else deepcopy(prior.get('inspections', {}))
            sources = {}
            relevant_docs = set()
            for doc in documents.values():
                # Government opinions are not committee opinions. Individual PN
                # are inputs, not result sources; their absence cannot close a review.
                if doc.get('document_kind') == 'written_amendment' or doc.get('psp_type') == 'Stanovisko vlády':
                    continue
                outputs = output_events.get(doc['id'], [])
                committee = [e for e in outputs if e.get('body_id') and e['body_id'] != 'PSP']
                if venue == 'committee' and not committee:
                    # Unknown committee documents must remain visible as a gap.
                    if doc.get('category') != 'positions':
                        continue
                if venue == 'plenary' and doc.get('category') not in ('positions', 'proposals'):
                    continue
                item = inspections.get(doc['id'], {})
                bodies = {e['body_id'] for e in committee}
                dates = {day(e.get('occurred_on')) for e in committee if day(e.get('occurred_on'))}
                date = resolution_date(doc.get('title', '')) or item.get('occurred_on')
                if not date and len(dates) == 1:
                    date = next(iter(dates))
                source = dict(venue=venue, body_id=next(iter(bodies)) if len(bodies) == 1 else item.get('body_id'),
                              phase=item.get('phase') or ('committee_recommendation' if committee and venue == 'committee' else None),
                              occurred_on=date, covered_sd=item.get('covered_sd', []),
                              scope_evidence=item.get('scope_evidence'),
                              source_url=item.get('source_url') or doc.get('source_metadata', {}).get('document_url'),
                              event_ids=sorted(e['id'] for e in outputs))
                sources[doc['id']] = source
                if applicability(row, venue, source)[0] != 'excluded':
                    relevant_docs.add(doc['id'])
            debate_urls = set()
            if venue == 'plenary':
                for task in jobs:
                    if task.get('job_type') != 'discover_debate' or not task.get('payload', {}).get('url'):
                        continue
                    url = task['payload']['url']
                    item = inspections.get(url, {})
                    sources[url] = dict(venue=venue, body_id='PSP', phase='plenary_vote',
                                        occurred_on=task['payload'].get('occurred_on') or item.get('occurred_on'),
                                        covered_sd=item.get('covered_sd', []), scope_evidence=item.get('scope_evidence'),
                                        source_url=item.get('source_url') or url)
                    if applicability(row, venue, sources[url])[0] != 'excluded':
                        debate_urls.add(url)
            # Proceedings without a linked, inspected output/transcript are
            # gaps too. An older resolution cannot silently hide a later act.
            represented_events={event_id for source in sources.values() for event_id in source.get('event_ids',[])}
            for identity in sorted(set(case_event_ids)-represented_events):
                event=events[identity]
                kinds={'committee':{'committee_proceeding','resolution','guarantor_position'},
                       'plenary':{'plenary_proceeding','vote'}}
                if event.get('change_type') not in kinds[venue]:
                    continue
                explicit=[]
                if venue=='plenary':
                    if planning_only and str(row['sd_no']) not in linked_sd.get(identity, set()):
                        continue
                    from voting_scope import pn_event_scope
                    explicit=pn_event_scope(event,row['sd_no'])
                    if not explicit:
                        continue
                evidence=event.get('metadata',{}).get('evidence',{})
                if venue=='plenary' and evidence.get('debate_url') in sources:
                    continue
                sources['event:'+identity]=dict(venue=venue,body_id=event.get('body_id'),
                    phase='committee_recommendation' if venue=='committee' else 'plenary_vote',
                    occurred_on=event.get('occurred_on'),covered_sd=[row['sd_no']] if explicit else [],scope_evidence=explicit or None,
                    source_url=evidence.get('source_url'),event_ids=[identity])
            from dependency_assessment import preserve_assessed_sources
            sources = preserve_assessed_sources(row, venue, sources, prior.get('sources', {}))
            dependencies = [j for j in dependency_jobs if j.get('state') != 'completed' and (
                j.get('job_type') == 'discover_case' or j.get('document_id') in relevant_docs
                or (venue == 'plenary' and j.get('job_type') == 'discover_debate'
                    and j.get('payload', {}).get('url') in debate_urls))]
            from result_source_inventory import build_inventory
            inventory = build_inventory(row, venue, sources, inspections, documents, jobs, case_event_ids,
                                        previous=prior.get('result_source_inventory', {}))
            inventory_complete = result_inventory_complete(inventory, row, venue, sources, case_event_ids)
            future = row.get('source_metadata', {}).get('future_phase_evidence', {}).get(venue)
            if case:future=future_phase_from_registry(case,row,venue,now)
            # A newly discovered applicable proceeding invalidates an older
            # non-occurrence assertion even if its original evidence was sound.
            if future and any(day(s.get('occurred_on')) and day(future.get('as_of'))
                              and day(s['occurred_on']) >= day(future['as_of'])
                              and applicability(row, venue, s)[0] != 'excluded' for s in sources.values()):
                future = None
            result = review(row, venue, sources, inspections, inventory_complete=inventory_complete,
                            pending_jobs=[j['id'] for j in dependencies if j.get('state') != 'blocked'],
                            blocked_jobs=[j['id'] for j in dependencies if j.get('state') == 'blocked'],
                            not_yet_decided_evidence=future)
            if inventory:result['result_source_inventory']=inventory
            if prior.get('source_enumerations'):
                result['source_enumerations']=deepcopy(prior['source_enumerations'])
            if review_context:
                result['bounded_review_stage_sha256']=review_context['stage_sha256']
                result['bounded_review_original_fingerprint']=review_context['targets'][(row['id'],venue)]
                result['excluded_obsolete_producers']=excluded
                conflicts=[c for c in review_context['source_date_conflicts'] if c['document_id'] in relevant_docs]
                if conflicts:
                    result['source_review_conflicts']=deepcopy(conflicts)
                    result['source_review_complete']=False
                    result['source_inventory_complete']=False
                    if result['state']!='VERIFIED RESULT':
                        result.update(state='REVIEW REQUIRED',reason='source_date_conflict_requires_review')
            result['input_fingerprint']=stable_key(REVIEW_VERSION,{k:v for k,v in result.items() if k!='input_fingerprint'})
            row = apply_review(row, venue, result, now, planning_only=planning_only,
                               certification_guard=certification_guard)
        if row != amendment:
            changed.append(row)
    return changed


def result_inventory_complete(inventory, amendment, venue, sources, event_ids):
    """An explicit scoped inventory certificate, invalidated by new inputs.

    It is deliberately not generated from PN coverage, extracted text, or the
    absence of a queue job. The enumerator must supply its official evidence.
    """
    from result_source_inventory import complete
    return complete(inventory, amendment, venue, sources, event_ids)


def future_phase_from_registry(case, amendment, venue, now):
    """Narrow, evidenced current-stage rule, never absence-of-result inference.

    After completed second reading the official current guarantor stage precedes
    plenary PN decisions. It says nothing about committee decisions. Do not use
    a stale registry or a case that has already visited third reading.
    """
    from datetime import timedelta
    if venue!='plenary' or case.get('id')!=amendment.get('case_id'):return None
    meta=case.get('source_metadata',{});stage=meta.get('lifecycle',{})
    if case.get('lifecycle')!='open' or stage.get('label')!='Garanční výbor':return None
    history=meta.get('registry_history',[])
    if not history or history[-1].get('to_state')!='Garanční výbor':return None
    if not any(h.get('from_state')=='2. čtení - podrobná rozprava' and h.get('action')=='ukončena' for h in history):return None
    if any('3. čtení' in (h.get('from_state','') or '')+' '+(h.get('to_state','') or '') for h in history):return None
    try:
        checked=datetime.fromisoformat(case['last_verified_at'].replace('Z','+00:00'))
        instant=datetime.fromisoformat(now.replace('Z','+00:00'))
        if not checked.tzinfo or not instant.tzinfo or not timedelta(0)<=instant-checked<=timedelta(hours=24):return None
    except (KeyError,TypeError,ValueError):return None
    if stage.get('source_url')!='https://www.psp.cz/eknih/cdrom/opendata/tisky.zip':return None
    evidence=dict(amendment_id=amendment['id'],venue=venue,fact='phase_not_started',verified=True,
        as_of=case['last_verified_at'],source_url=stage['source_url'],quote='Garanční výbor',
        registry_state_id=stage.get('state_id'),history=history[-2:],rule='completed_second_reading_current_guarantor_no_third_reading')
    return evidence if valid_future_evidence(amendment,venue,evidence) else None
