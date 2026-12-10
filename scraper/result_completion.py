"""Result-only consumer on the existing worker, queue, parsers and RPCs."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
from foundation_identity import stable_key
from foundation_worker import Worker, Blocked, job
from phase_review import valid_future_evidence, review
from result_source_inventory import CATEGORIES, closure_valid, complete
from result_work import VERSION, RESULT_DOCUMENT, RESULT_CASE, RESULT_TYPES, position_role, document_task

PHASE_REVIEW_STAGE='config/pn-result-phase-review-20261102.json'
PHASE_REVIEW_SHA='3d24b96019c9ca635f1cc8e91927d2f110e847c7c8f7a7cf240346ad1fc3256a'
PRODUCER_STAGE='config/pn-result-producers-resealed-20261103.json'
PRODUCER_SHA='ec9e2c51ad9c103c23e41f267fdfc4eaf25f4ec8e8d74a9a799597e6e410ecbe'


def producer_stage():
    stage=json.loads(Path(PRODUCER_STAGE).read_text(encoding='utf8'))
    digest=hashlib.sha256(json.dumps(stage,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    if digest!=PRODUCER_SHA or stage['base_review_sha256']!=PHASE_REVIEW_SHA:
        raise ValueError('Bounded producer stage changed')
    phase_review_stage()  # Retain the original campaign/manifest hash checks.
    return stage


def ready_producers(stage):
    rows=[p for p in stage['producers'] if p['revision_current']
          and p['role'] in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL') and not p['held']]
    if len(rows)!=stage['limits']['source_jobs'] or len({p['job_id'] for p in rows})!=len(rows):
        raise ValueError('Bounded producer selection changed')
    return rows


def producer_plan(snapshot,now,attempted=()):
    """Read-only exact-ID selection; never run the general fixpoint/enqueue."""
    stage=producer_stage();jobs={j['id']:j for j in snapshot['psp_processing_jobs']}
    versions={v['id']:v for v in snapshot['psp_document_versions']};runnable=[];done=[];deferred=[]
    # The handler checks the sealed case revision too. Check the WHOLE batch
    # before returning even the first candidate, without spending a claim/attempt.
    cases={c['id']:c for c in snapshot.get('psp_cases',[])}
    changed=[identity for identity in sorted({p['case_id'] for p in ready_producers(stage)})
             if identity not in cases
             or cases[identity].get('metadata_hash')!=stage['case_metadata_hashes'][identity]]
    if changed:
        raise ValueError('Bounded producer case revisions changed before claim: '+', '.join(changed))
    from foundation_worker import HELD_INTERPRETATION_VERSIONS
    for p in ready_producers(stage):
        j=jobs.get(p['job_id']);v=versions.get(p['version_id'])
        if (not j or j.get('job_type')!=RESULT_DOCUMENT or j.get('input_version')!=p['input_version']
            or j.get('document_id')!=p['document_id'] or j.get('payload',{}).get('version_id')!=p['version_id']
            or j.get('case_id') not in (None,p['case_id'])
            or not v or v.get('document_id')!=p['document_id'] or v['id'] in HELD_INTERPRETATION_VERSIONS
            or v.get('content_sha256')!=p['content_sha256'] or v.get('extraction_state')!='read'):
            raise ValueError('Bounded producer baseline changed')
        if j['state']=='completed':done.append(j['id']);continue
        if j['state']=='running':raise ValueError('Conflicting bounded producer lease')
        if j['id'] not in attempted and j['state'] in ('pending','retry') and datetime.fromisoformat(j['available_at'].replace('Z','+00:00'))<=datetime.fromisoformat(now.replace('Z','+00:00')):
            runnable.append(j)
        else:deferred.append(j['id'])
    from collections import Counter
    amendments={a['id']:a for a in snapshot.get('psp_amendments',[])}
    states=Counter();verified=[]
    for t in stage['targets']:
        a=amendments.get(t['amendment_id'])
        if not a or a.get('case_id')!=t['case_id']:raise ValueError('Bounded producer PN scope changed')
        meta=a.get('source_metadata',{})
        states[meta.get('result_checks',{}).get(t['venue'],{}).get('state','MISSING')]+=1
        if any(o.get('venue')==t['venue'] and o.get('link_state')=='verified' and o.get('evidence') for o in meta.get('outcomes',[])):
            verified.append(dict(amendment_id=a['id'],venue=t['venue']))
    return dict(runnable=sorted(runnable,key=lambda j:(j['payload'].get('role')!='SUPPORTING_BUT_NON_TERMINAL',j['id'])),
        completed=done,deferred=deferred,complete=False,producer_batch_complete=len(done)==len(ready_producers(stage)),
        stage_sha256=PRODUCER_SHA,phases=len(stage['targets']),phase_states=dict(states),
        verified_outcome_positions=verified,new_jobs=[])


def producer_summary(plan):
    return {**{k:v for k,v in plan.items() if k not in ('runnable','new_jobs')},
            'runnable':len(plan['runnable']),'new_jobs':0}


def verify_producer_jobs(before,after):
    """No queue growth or changes to any other job, including historical HOLD."""
    allowed={p['job_id'] for p in ready_producers(producer_stage())}
    old={j['id']:j for j in before['psp_processing_jobs']};new={j['id']:j for j in after['psp_processing_jobs']}
    if set(old)!=set(new):raise ValueError('Bounded producer created/removed jobs')
    if any(new[i]!=j for i,j in old.items() if i not in allowed):
        raise ValueError('Bounded producer changed unrelated/HOLD job')
    return dict(no_new_jobs=True,unrelated_jobs_unchanged=True)


def phase_review_stage():
    stage=json.loads(Path(PHASE_REVIEW_STAGE).read_text(encoding='utf8'))
    digest=lambda value:hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    if (digest(stage)!=PHASE_REVIEW_SHA
        or digest(json.loads(Path(stage['original_manifest_path']).read_text(encoding='utf8')))!=stage['original_manifest_sha256']
        or digest(json.loads(Path(stage['original_campaign_path']).read_text(encoding='utf8')))!=stage['original_campaign_sha256']):
        raise ValueError('Exact bounded phase review stage changed')
    return stage


def phase_review_context(stage,case,amendments,versions,events, *, stage_sha256=PHASE_REVIEW_SHA):
    """A bounded projection, not an activation policy or a replacement queue."""
    from phase_review import validate_review_context
    identity=case['id'];targets={(t['amendment_id'],t['venue']):t['expected_fingerprint']
        for t in stage['targets'] if t['case_id']==identity}
    if not targets or identity not in stage['case_metadata_hashes']:
        raise ValueError('Case outside bounded phase review')
    version_by={v['id']:v for v in versions};conflicts=[]
    for conflict in stage['source_date_conflicts']:
        if not conflict['document_id'].startswith(identity+':document:'):continue
        v=version_by.get(conflict['version_id'])
        if not v or v.get('content_sha256')!=conflict['content_sha256'] or v.get('document_id')!=conflict['document_id']:
            raise ValueError('Date conflict source version changed/missing')
        if any(e['id'] not in events or events[e['id']].get('occurred_on')!=e['occurred_on'] for e in conflict['canonical_events']):
            raise ValueError('Canonical date conflict evidence changed/missing')
        conflicts.append(deepcopy(conflict))
    context=dict(stage_sha256=stage_sha256,case_metadata_hash=stage['case_metadata_hashes'][identity],
        targets=targets,source_date_conflicts=conflicts,
        expected_evidence={(t['amendment_id'],t['venue']):t['expected_evidence_fingerprint']
            for t in stage['targets'] if t['case_id']==identity})
    if stage_sha256==PRODUCER_SHA:context['allow_source_inspection']=True
    validate_review_context(context,case,amendments)
    return context


def bounded_phase_review_plan(snapshot,now):
    """Prepare existing result-case jobs locally; no network or production writes."""
    from phase_review import reconcile
    stage=phase_review_stage();phases=[];tasks=[]
    for identity in stage['case_metadata_hashes']:
        matches=[c for c in snapshot['psp_cases'] if c['id']==identity]
        if len(matches)!=1:raise ValueError('Bounded review case missing/duplicated')
        case=matches[0];docs={d['id']:d for d in snapshot['psp_documents'] if d['case_id']==identity}
        amendments=deepcopy([a for a in snapshot['psp_amendments'] if a['case_id']==identity])
        versions=[v for v in snapshot['psp_document_versions'] if v['document_id'] in docs]
        links=[r for r in snapshot['psp_event_cases'] if r['case_id']==identity]
        events={e['id']:e for e in snapshot['psp_parliamentary_events'] if e['id'] in {r['event_id'] for r in links}}
        relations=[r for r in snapshot['psp_event_documents'] if r['document_id'] in docs]
        jobs=[j for j in snapshot['psp_processing_jobs'] if j.get('case_id')==identity or j.get('document_id') in docs]
        context=phase_review_context(stage,case,amendments,versions,events)
        original={a['id']:deepcopy(a) for a in amendments}
        for a in amendments:
            for i,venue in context['targets']:
                if i==a['id']:a.setdefault('source_metadata',{}).setdefault('result_checks',{}).setdefault(venue,{})
        changes=reconcile(amendments,docs,{},events,relations,jobs,[],now,case_event_ids=events,case=case,
                          planning_only=True,review_context=context)
        effective={a['id']:a for a in amendments};effective.update({a['id']:a for a in changes})
        evaluated=finalize_checks(list(effective.values()),docs,events,jobs,now,planning_only=True,review_context=context)
        for a in evaluated:
            for i,venue in context['targets']:
                if i!=a['id']:continue
                check=a['source_metadata']['result_checks'][venue]
                before=original[i].get('source_metadata',{}).get('result_checks',{}).get(venue,{})
                ready=bool(not check.get('source_review_conflicts') and not check.get('pending_jobs') and not check.get('blocked_jobs')
                    and ((check.get('source_inventory_complete') and check.get('source_review_complete')
                          and check['state'] in ('VERIFIED RESULT','CHECKED / UNVERIFIABLE'))
                         or check['state']=='NOT YET DECIDED' and valid_future_evidence(a,venue,check.get('process_evidence',{}))))
                phases.append(dict(amendment_id=i,case_id=identity,venue=venue,before=before.get('state','MISSING'),
                    after=check['state'],reason=check.get('reason'),safe_evidence_closure=ready,
                    excluded_obsolete_producers=check.get('excluded_obsolete_producers',[]),
                    source_review_conflicts=check.get('source_review_conflicts',[]),
                    pending_jobs=check.get('pending_jobs',[]),blocked_jobs=check.get('blocked_jobs',[])))
        scopes={j['scope_id'] for j in jobs if j.get('scope_id')}
        if not scopes:raise ValueError('Existing case processing scope missing')
        scope=next((j['scope_id'] for j in jobs if j['job_type']==RESULT_CASE),sorted(scopes)[0])
        task=job(scope,'case',identity,RESULT_CASE,stable_key('bounded-result-phase-review',PHASE_REVIEW_SHA,identity),now,
                 dict(result_only=True,review_stage_sha256=PHASE_REVIEW_SHA))
        existing=[j for j in jobs if j['id']==task['id']]
        tasks.append(deepcopy(existing[0]) if existing else task)
    required={i for p in phases for i in p['pending_jobs']+p['blocked_jobs']}
    job_by={j['id']:j for j in snapshot['psp_processing_jobs']}
    version_by={v['id']:v for v in snapshot['psp_document_versions']}
    producers=[]
    for identity in sorted(required):
        task=job_by.get(identity)
        if not task:producers.append(dict(job_id=identity,reason='missing_producer'));continue
        version=version_by.get(task.get('payload',{}).get('version_id'))
        producers.append(dict(job_id=identity,job_type=task['job_type'],state=task['state'],
            stored_result_only=bool(task['job_type']==RESULT_DOCUMENT and version and version['extraction_state']=='read'),
            execution_authorized_by_this_plan=False))
    source_preparation=[]
    for item in stage.get('separate_source_preparation',[]):
        entry=deepcopy(item);entry['execution_authorized']=False
        if item.get('document_id'):
            found=[d for d in snapshot['psp_documents'] if d['id']==item['document_id']]
            if len(found)!=1 or found[0].get('source_metadata',{}).get('document_url')!=item['source_url']:
                raise ValueError('Bounded source document identity/binding changed')
            doc=found[0]
            candidates=[j for j in snapshot['psp_processing_jobs'] if j.get('document_id')==doc['id']
                and j['job_type']=='discover_document' and j['input_version']==doc['metadata_hash']]
            entry.update(expected_metadata_hash=doc['metadata_hash'],existing_job_ids=sorted(j['id'] for j in candidates),
                         fresh_source_check_required=True,no_ocr=True)
        elif item['purpose']=='resolve_exact_third_reading_transcript_not_whole_day':
            candidates=[j for j in snapshot['psp_processing_jobs'] if j.get('case_id')==item['case_id']
                and j['job_type']=='discover_debate' and j.get('payload',{}).get('url')==item['source_url']]
            if len(candidates)!=1:raise ValueError('Exact bounded transcript producer missing/ambiguous')
            entry.update(existing_job_ids=[candidates[0]['id']],expected_input_version=candidates[0]['input_version'],
                         exact_segment_resolution_required=True)
        else:entry.update(requires_fresh_official_process_evidence=True,can_infer_completed_vote=False)
        source_preparation.append(entry)
    return dict(stage_sha256=PHASE_REVIEW_SHA,production_activation_authorized=False,phases=phases,jobs=tasks,
        remaining_producers=producers,
        separate_source_preparation=source_preparation,
        standalone_finalizer_dispatch_recommended=any(p['safe_evidence_closure'] for p in phases),
        safe_evidence_closures=sum(p['safe_evidence_closure'] for p in phases),
        unresolved=sum(not p['safe_evidence_closure'] for p in phases),budget=deepcopy(stage['budget']))


def close_inventory(inventory, amendment, venue, events, observations):
    """Materialize certificates only from an explicit exhaustive source enumeration.

    Known source lists and PN denominator observations are not enumerations of
    phase results. Unavailable/ambiguous inputs never receive closure evidence.
    """
    result=deepcopy(inventory)
    if not result:return result
    for category in CATEGORIES[venue]:
        part=result.get('categories',{}).get(category)
        if not part:continue
        entries=part.get('discovered_sources',{})
        if not closure_valid(part.get('closure',{}),amendment,venue,category,entries,events):
            part.update(state='UNKNOWN',reason='closure_input_changed')
        for observation in observations:
            if observation.get('source_type')!=category:continue
            certificate={**deepcopy(observation),'state':'closed'}
            if not closure_valid(certificate,amendment,venue,category,entries,events):continue
            if set(part.get('processed_sources',[]))!=set(entries):continue
            if part.get('unavailable_sources') or part.get('unresolved_sources'):continue
            part.update(closure=certificate,state='CLOSED',reason=certificate['closure_reason'])
            break
    categories=result.get('categories',{})
    closed=set(categories)==set(CATEGORIES[venue]) and all(
        c.get('state')=='CLOSED' and not c.get('unavailable_sources') and not c.get('unresolved_sources')
        and set(c.get('processed_sources',[]))==set(c.get('discovered_sources',{})) for c in categories.values())
    result['state']='complete' if closed else 'unknown'
    result['evidence']=[e for c in categories.values() if c.get('state')=='CLOSED'
                        for e in c.get('closure',{}).get('evidence',[])]
    result['reason']='all_relevant_categories_closed' if closed else 'exhaustive_phase_enumeration_not_proven'
    result['fingerprint']=stable_key('result-inventory-closure', {k:v for k,v in result.items() if k!='fingerprint'})
    return result


def finalize_checks(amendments,documents,events,jobs,now, *, planning_only=False, review_context=None, certification_guard=None):
    """No discarded dependencies and no queue-empty => CHECKED shortcut."""
    # Only check dictionaries are mutated below. Inventories are independently
    # copied by close_inventory; source observations remain read-only in plans.
    rows=([{**a, 'source_metadata': {**a.get('source_metadata', {}),
             'result_checks': {v:dict(c) for v,c in a.get('source_metadata', {}).get('result_checks', {}).items()}}}
           for a in amendments] if planning_only else deepcopy(amendments))
    job_by_id={j['id']:j for j in jobs}
    instant=datetime.fromisoformat(now.replace('Z','+00:00'))
    if review_context:
        identities={identity for identity,venue in review_context['targets']}
        rows=[a for a in rows if a['id'] in identities]
    for a in rows:
        for venue,check in a.get('source_metadata',{}).get('result_checks',{}).items():
            if venue not in CATEGORIES:continue
            if review_context and (a['id'],venue) not in review_context['targets']:continue
            from phase_certification_guard import certified
            if certified(check):
                # This finalizer also used to mutate checks without apply_review.
                # Reuse the same receipt boundary, never a queue-empty shortcut.
                from phase_review import apply_review
                guarded=apply_review(a,venue,{},now,planning_only=planning_only,
                                     certification_guard=certification_guard)
                a['source_metadata']=guarded['source_metadata']
                continue
            inventory=close_inventory(check.get('result_source_inventory',{}),a,venue,events,
                                      check.get('source_enumerations',[]))
            if inventory:check['result_source_inventory']=inventory
            closed=complete(inventory,a,venue,check.get('sources',{}),events)
            # Existing outcome and temporal/process rules remain authoritative.
            evaluated=review(a,venue,check.get('sources',{}),check.get('inspections',{}),
                inventory_complete=closed,pending_jobs=check.get('pending_jobs',[]),
                blocked_jobs=check.get('blocked_jobs',[]),not_yet_decided_evidence=check.get('process_evidence'))
            check.update(evaluated)
            future=check.get('process_evidence',{})
            if check['state']=='NOT YET DECIDED' and valid_future_evidence(a,venue,future):
                inventory=deepcopy(inventory)
                inventory.update(state='waiting_for_future_action',reason='verified_phase_not_started',
                                 future_evidence=future)
                for category in inventory.get('categories',{}).values():
                    category.update(state='NOT_YET_APPLICABLE',reason='verified_phase_not_started')
                check['result_source_inventory']=inventory
            needed=[job_by_id[i] for i in check.get('pending_jobs',[]) if i in job_by_id]
            missing=sorted(set(check.get('pending_jobs',[]))-set(job_by_id))
            ready=[j['id'] for j in needed if j.get('job_type') in RESULT_TYPES and (j['state']=='running' or
                   (j['state'] in ('pending','retry') and datetime.fromisoformat(j['available_at'].replace('Z','+00:00'))<=instant))]
            waiting=[dict(job_id=j['id'],available_at=j['available_at'],reason=j.get('last_error_code'))
                     for j in needed if j['state']=='retry' and j['id'] not in ready]
            check['completion_evidence']=dict(rule=VERSION,missing_producers=missing,
                runnable_dependencies=ready,retry_backoff=waiting,
                out_of_pass_dependencies=[j['id'] for j in needed if j.get('job_type') not in RESULT_TYPES],
                inventory_reason=inventory.get('reason','no_phase_inventory'))
            if check['state']=='PENDING PROCESSING' and not ready:
                check.update(state='BLOCKED' if waiting else 'REVIEW REQUIRED',
                    reason='source_retry_backoff' if waiting else 'dependency_without_producer' if missing else 'result_scope_requires_review')
            elif check['state']=='BLOCKED' and check.get('reason')=='phase_source_scope_unverified':
                check.update(state='REVIEW REQUIRED',reason='exhaustive_phase_inventory_or_explicit_scope_not_proven')
            if review_context and check.get('source_review_conflicts'):
                check['source_inventory_complete']=False;check['source_review_complete']=False
                if check.get('result_source_inventory'):
                    check['result_source_inventory'].update(state='unknown',reason='source_date_conflict_requires_review')
                if check['state']!='VERIFIED RESULT':
                    check.update(state='REVIEW REQUIRED',reason='source_date_conflict_requires_review')
            check['input_fingerprint']=stable_key(VERSION,{k:v for k,v in check.items() if k!='input_fingerprint'})
    return rows


def preserve_outcome_evidence(old,new,payload):
    """Keep an established fact intact; fresh citations stay on source inspections.

    Only textual citations and transcript body revisions may differ. Every
    identity, source address, decision, vote count and procedural relation must
    remain identical. The ordinary source/event guards still validate the write.
    """
    event_id=old.get('canonical_event_id')
    if not event_id or event_id!=new.get('canonical_event_id') or old==new:return None
    def semantics(value):
        if isinstance(value,dict):
            return {k:semantics(v) for k,v in value.items()
                    if k not in ('quote','identity_quote','subject_quote','transcript_sha256')}
        if isinstance(value,list):return [semantics(v) for v in value]
        return value
    if semantics(old)!=semantics(new):return None
    events=[e for e in payload.get('psp_parliamentary_events',[]) if e['id']==event_id]
    if len(events)!=1 or events[0].get('metadata',{}).get('outcome')!=new.get('state'):return None
    source=new.get('evidence',{}).get('source_url')
    refs=[r for r in payload.get('psp_source_references',[]) if r.get('original_url')==source
          and r.get('source_metadata',{}).get('content_sha256')]
    if len(refs)!=1:return None
    def transcript_hashes(value):
        if isinstance(value,dict):
            return [v for k,v in value.items() if k=='transcript_sha256']+[
                h for v in value.values() for h in transcript_hashes(v)]
        if isinstance(value,list):return [h for v in value for h in transcript_hashes(v)]
        return []
    if any(h!=refs[0]['source_metadata']['content_sha256'] for h in transcript_hashes(new)):return None
    # Exact old-outcome membership is required by the final integrity audit.
    # Do not mutate it even by adding fields. New citations remain in the
    # unchanged canonical event/source payload and the phase inspection audit.
    return deepcopy(old)


class ResultWorker(Worker):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.result_completion=True
        self.result_handlers={RESULT_DOCUMENT:self.reconstruct_result_document,
                              RESULT_CASE:self.reconcile_result_case}

    def interpret_document(self,current):
        raise ValueError('PASS C cannot repeat PASS B interpretation')

    def reconstruct_bounded_producer(self,current):
        """Explicit stored-only admission into the existing result handler.

        This does not enqueue, claim, dispatch or authorize production work.
        The existing maintenance lease/CAS/RPC boundary remains mandatory.
        """
        stage=producer_stage()
        entry=next((p for p in stage['producers'] if p['job_id']==current['id']),None)
        if (not entry or not entry['revision_current'] or entry['held']
            or entry['role'] not in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL')
            or current.get('job_type')!=RESULT_DOCUMENT
            or current.get('state') not in ('pending','retry','running')
            or current.get('input_version')!=entry['input_version']
            or current.get('document_id')!=entry['document_id']
            or current.get('case_id') not in (None,entry['case_id'])
            or current.get('payload',{}).get('version_id')!=entry['version_id']):
            raise ValueError('Producer outside exact stored-only scope')
        v=self.store.one('psp_document_versions',entry['version_id'])
        from foundation_worker import HELD_INTERPRETATION_VERSIONS
        if v['id'] in HELD_INTERPRETATION_VERSIONS:
            raise ValueError('Bounded producer source is HOLD')
        if self.store.one('psp_documents',entry['document_id'])['case_id']!=entry['case_id']:
            raise ValueError('Bounded producer document case changed')
        versions=self.store.rows('psp_document_versions','document_id',entry['document_id'])
        if (v.get('content_sha256')!=entry['content_sha256'] or v.get('extraction_state')!='read'
            or not v.get('extracted_text') or sum(x.get('extraction_state')=='read' for x in versions)!=1
            or hashlib.sha256(v['extracted_text'].encode()).hexdigest()!=entry['extracted_text_sha256']):
            raise ValueError('Bounded producer source changed/unreadable')
        case=self.store.one('psp_cases',entry['case_id'])
        context=phase_review_context(stage,case,self.store.rows('psp_amendments','case_id',case['id']),[],{},stage_sha256=PRODUCER_SHA)
        prior=getattr(self,'_producer_context',None);fetch=self.get
        def forbidden(*args,**kwargs):raise ValueError('Stored-only producer cannot acquire sources')
        try:
            self._producer_context=context;self.get=forbidden
            return self.reconstruct_result_document(current)
        finally:
            self._producer_context=prior;self.get=fetch

    def run_bounded_producers(self):
        """Use the existing scoped claim/run loop; no new scheduler or queue."""
        stage=producer_stage()
        ids=[p['job_id'] for p in stage['producers'] if p['revision_current']
             and p['role'] in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL') and not p['held']]
        if len(ids)!=stage['limits']['source_jobs'] or len(set(ids))!=len(ids):
            raise ValueError('Bounded producer selection changed')
        handlers=self.result_handlers;limit=self.max_jobs
        def once(current):
            if current['id'] not in ids:raise ValueError('Unapproved/repeated producer claim')
            # The standard explicit-ID loop can otherwise revisit a retry whose
            # cooldown expires while other producers run. This batch is once only.
            ids.remove(current['id'])
            return self.reconstruct_bounded_producer(current)
        try:
            self.result_handlers={RESULT_DOCUMENT:once}
            self.max_jobs=min(limit,len(ids))
            return self.run(job_ids=ids,stop_on_technical=True)
        finally:self.result_handlers=handlers;self.max_jobs=limit

    def reconstruct_result_document(self,current):
        v=self.store.one('psp_document_versions',current['payload']['version_id'])
        if v['extraction_state']!='read':raise Blocked('result_source_content_not_available')
        doc=self.store.one('psp_documents',v['document_id'])
        if doc['id']!=current['document_id']:raise ValueError('Result document identity mismatch')
        docs={doc['id']:doc}
        versions=self.store.rows('psp_document_versions','document_id',doc['id'])
        outputs=[self.store.one('psp_parliamentary_events',r['event_id'])
                 for r in self.store.rows('psp_event_documents','document_id',doc['id']) if r['relationship']=='output']
        role,reason=position_role(doc,outputs,[x for x in versions if x['document_id']==doc['id']])
        if role in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL'):
            if hasattr(self.store,'prepare_transcript'):
                # The same PN evidence/versions are consumed by both handlers.
                # Reuse the existing lease-local, receipt-backed lazy preload.
                self.store.prepare_transcript(doc['case_id'])
            docs={d['id']:d for d in self.store.rows('psp_documents','case_id',doc['case_id'])}
            versions=self.store.by_ids('psp_document_versions',docs,field='document_id')
        from phase_review import resolution_date
        context=dict(event_ids=sorted(e['id'] for e in outputs),
            event_dates=sorted({e['occurred_on'] for e in outputs if e.get('occurred_on')}),
            document_dates=sorted({resolution_date(x.get('extracted_text') or '') for x in versions
                                  if x['document_id']==doc['id']}-{None}),
            source_versions=[dict(id=x['id'],sha256=x.get('content_sha256'),source_url=x.get('metadata',{}).get('source_url'))
                             for x in versions if x['document_id']==doc['id']])
        replacement=document_task(current['scope_id'],doc,v,role,reason,outputs,docs,versions,self.now(),context)
        if getattr(self,'_producer_context',None) and (replacement['input_version']!=current['input_version']
                or role not in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL')):
            raise ValueError('Bounded producer revision/role changed')
        if replacement['input_version']!=current['input_version']:
            # A newly acquired procedure can obsolete an already queued revision.
            # Finish the old checkpoint only together with its durable successor;
            # preserve the supersession proof, not a fake result or interpretation.
            audit=deepcopy(v.get('metadata',{}).get('result_work_audit',{}))
            audit[current['id']]=dict(reason='relevant_source_revision_changed',replacement_job_id=replacement['id'],
                old_revision=current['input_version'],new_revision=replacement['input_version'])
            thin={k:v[k] for k in ('id','document_id','content_sha256','media_type')}
            thin['metadata']={'result_work_audit':audit}
            self.store.commit(current,{'psp_processing_jobs':[replacement],'psp_document_versions':[thin]})
            return
        before=deepcopy(v.get('metadata',{}))
        readable=[x for x in versions if x['document_id']==doc['id'] and x['extraction_state']=='read']
        if len(readable)!=1:
            role='REVIEW_REQUIRED';reason='multiple_content_versions_require_scope_review'
        payload={'psp_document_versions':[v]}
        if role in ('REQUIRED_RESULT_SOURCE','SUPPORTING_BUT_NON_TERMINAL'):
            payload=self.result_document_payload(current,doc,v,payload)
        elif role=='REVIEW_REQUIRED':
            updated=[]
            for venue in ('committee','plenary'):
                updated=self.phase_checks(doc['case_id'],updated,venue,dict(key=doc['id'],
                    state='review_required',reason=reason,source_url=v['metadata']['source_url'],
                    sha256=v['content_sha256'],version_id=v['id'],checked_at=self.now(),
                    source_context=current['payload'].get('source_context',{})),current['id'])
            payload['psp_amendments']=updated
        for field in ('relevance','summary','interpreter_version','interpretation_state'):
            if v['metadata'].get(field)!=before.get(field):raise ValueError('PASS B metadata changed by result handler')
        v['metadata'].update(result_reconstruction_deferred=False,result_processing=dict(
            version=VERSION,input_revision=current['input_version'],role=role,reason=reason,
            source_version_id=v['id'],content_sha256=v['content_sha256'],source_context=current['payload'].get('source_context',{})))
        if role=='NOT_REQUIRED_FOR_RESULT' and self.store.processing_rpc=='psp_apply_processing_v2':
            thin={k:v[k] for k in ('id','document_id','content_sha256','media_type','metadata')}
            self.store.commit(current,{'psp_document_versions':[thin]})
            return
        self.commit(current,payload)

    def reconcile_result_case(self,current):
        if hasattr(self.store,'prepare_transcript'):
            # Reuse current receipt-backed PN projections and lazy history.
            # Reconciliation consumes stored evidence, not document text.
            self.store.prepare_transcript(current['case_id'],include_versions=False)
        amendments=deepcopy(self.store.rows('psp_amendments','case_id',current['case_id']))
        context=None
        if current.get('payload',{}).get('review_stage_sha256'):
            if current['payload']['review_stage_sha256']!=PHASE_REVIEW_SHA or current['payload'].get('result_only') is not True:
                raise ValueError('Unapproved bounded phase review stage')
            stage=phase_review_stage();case=self.store.one('psp_cases',current['case_id'])
            ids=[c['version_id'] for c in stage['source_date_conflicts'] if c['document_id'].startswith(case['id']+':document:')]
            versions=self.store.by_ids('psp_document_versions',ids) if ids else []
            event_ids=[r['event_id'] for r in self.store.rows('psp_event_cases','case_id',case['id'])]
            events={e['id']:e for e in self.store.by_ids('psp_parliamentary_events',event_ids)}
            context=phase_review_context(stage,case,amendments,versions,events)
        for a in amendments:
            checks=a.setdefault('source_metadata',{}).setdefault('result_checks',{})
            for venue in CATEGORIES:
                if not context or (a['id'],venue) in context['targets']:checks.setdefault(venue,{})
        if context:amendments=[a for a in amendments if any(i==a['id'] for i,v in context['targets'])]
        prior=getattr(self,'_phase_review_context',None)
        try:
            self._phase_review_context=context
            self.commit(current,{'psp_amendments':amendments})
        finally:self._phase_review_context=prior

    def phase_checks(self,case_id,updated,venue,inspection,current_id):
        from foundation_worker import INTERPRETER
        return super().phase_checks(case_id,updated,venue,
            {**inspection,'interpreter_version':INTERPRETER},current_id)

    def commit(self,current,payload,finish=True):
        producer_context=getattr(self,'_producer_context',None)
        if producer_context:
            # Keep unselected PN/phases byte-for-byte; no implicit descendants.
            payload=deepcopy(payload)
            proposed=payload.pop('psp_processing_jobs',[])
            if proposed:
                for version in payload.get('psp_document_versions',[]):
                    version.setdefault('metadata',{})['bounded_result_deferred_jobs']={
                        'stage_sha256':PRODUCER_SHA,'jobs':proposed,'enqueued':False}
            targets=producer_context['targets'];rows=[]
            original_rows=self.store.rows('psp_amendments','case_id',
                current.get('case_id') or self.store.one('psp_documents',current['document_id'])['case_id'])
            target_sd={str(a['sd_no']) for a in original_rows if any(i==a['id'] for i,v in targets)}
            for event in payload.get('psp_parliamentary_events',[]):
                old=self.store.one('psp_parliamentary_events',event['id']).get('metadata',{}).get('amendment_results',[])
                meta=event.get('metadata',{})
                if 'amendment_results' in meta:
                    meta['amendment_results']=deepcopy(old)+[o for o in meta['amendment_results']
                        if o not in old and str(o.get('sd_no')) in target_sd]
            for row in payload.get('psp_amendments',[]):
                venues={v for i,v in targets if i==row['id']}
                if not venues:continue
                old=self.store.one('psp_amendments',row['id']).get('source_metadata',{})
                meta=row['source_metadata'];checks=meta.get('result_checks',{})
                meta['result_checks']={**deepcopy(old.get('result_checks',{})),
                    **{v:c for v,c in checks.items() if v in venues}}
                # A committee producer cannot publish an unrelated plenary fact.
                existing=old.get('outcomes',[])
                meta['outcomes']=deepcopy(existing)+[o for o in meta.get('outcomes',[])
                    if o not in existing and o.get('venue') in venues]
                rows.append(row)
            payload['psp_amendments']=rows
        if current.get('payload',{}).get('review_stage_sha256') and (
            current['job_type']!=RESULT_CASE or current['payload']['review_stage_sha256']!=PHASE_REVIEW_SHA
            or not getattr(self,'_phase_review_context',None)):
            raise ValueError('Bounded review cannot authorize other processing')
        for event in payload.get('psp_parliamentary_events',[]):
            states={}
            for outcome in event.get('metadata',{}).get('amendment_results',[]):
                key=(outcome.get('sd_no'),outcome.get('label'))
                states.setdefault(key,set()).add(outcome.get('state'))
            if any(len(s)>1 for s in states.values()):
                raise ValueError('Conflicting canonical committee outcomes')
        for amended in payload.get('psp_amendments',[]):
            previous=self.store.rows('psp_amendments','id',amended['id'])
            if previous:
                from metadata_delta import contains_evidence
                proposed=amended.get('source_metadata',{}).get('outcomes',[])
                for old in previous[0].get('source_metadata',{}).get('outcomes',[]):
                    if old in proposed:continue
                    for i,new in enumerate(proposed):
                        enriched=preserve_outcome_evidence(old,new,payload)
                        if enriched is not None:
                            proposed[i]=enriched
                    matches=[i for i,new in enumerate(proposed) if contains_evidence(new,old)]
                    if len(matches)!=1:raise ValueError('Result write would replace existing outcome evidence')
                    # An already VERIFIED fact is not rewritten just to attach
                    # redundant mapping fields. New mapping remains on the
                    # inspected source version and its phase inspection.
                    proposed[matches[0]]=deepcopy(old)
        # Source acquisition/discovery is atomic as before. Its subsequent result
        # projection is independently checkpointed by the case manifest job.
        if current['job_type'] in ('discover_case','discover_document','extract_document'):
            payload=deepcopy(payload)
            if 'psp_processing_jobs' in payload:
                # New result-source extraction feeds the result-only consumer,
                # not a second content interpretation pass. Existing jobs stay.
                payload['psp_processing_jobs']=[j for j in payload['psp_processing_jobs'] if j['job_type']!='interpret_document']
            if self.store.processing_rpc=='psp_apply_processing_v2' and payload.get('psp_amendments'):
                # Discovery keeps one source transaction, but unchanged PN rows
                # and their historical audit blobs need not travel over the wire.
                from metadata_delta import compact_amendments
                originals={a['id']:a for a in self.store.rows('psp_amendments','case_id',current['case_id'])}
                payload=compact_amendments(payload,originals)
            follow,self.follow_events=self.follow_events,False
            try:return self.store.commit(current,payload,finish=finish)
            finally:self.follow_events=follow
        if current['job_type'] in ('discover_debate', RESULT_DOCUMENT):
            # A source records facts and inspections, not a case-wide dependency
            # projection. The existing case finalizer alone certifies the phase.
            from phase_review import apply_review
            from phase_certification_guard import ReceiptGuard
            certification_guard=ReceiptGuard(self.store,payload)
            from metadata_delta import compact_amendments
            case_id=current.get('case_id') or self.store.one('psp_documents',current['document_id'])['case_id']
            originals={a['id']:a for a in self.store.rows('psp_amendments','case_id',case_id)}
            rows=[]
            for amended in payload.get('psp_amendments',[]):
                row=deepcopy(amended)
                old=originals[row['id']].get('source_metadata',{})
                checks=row['source_metadata'].get('result_checks',{})
                row['source_metadata']['result_checks']=deepcopy(old.get('result_checks',{}))
                row['source_metadata']['result_check_audit']=deepcopy(old.get('result_check_audit',{}))
                for venue,check in checks.items():
                    prior=old.get('result_checks',{}).get(venue,{})
                    if check==prior:continue
                    check=deepcopy(check)
                    check['state']=prior.get('state','PENDING PROCESSING')
                    if producer_context:
                        check['bounded_review_stage_sha256']=PRODUCER_SHA
                        check['bounded_review_original_fingerprint']=producer_context['targets'][(row['id'],venue)]
                    check['input_fingerprint']=stable_key('result-source-inspection',
                        {k:v for k,v in check.items() if k!='input_fingerprint'})
                    row=apply_review(row,venue,check,self.now(),certification_guard=certification_guard)
                rows.append(row)
            payload={**payload,'psp_amendments':rows}
            if self.store.processing_rpc=='psp_apply_processing_v2':
                payload=compact_amendments(payload,originals)
            follow,self.follow_events=self.follow_events,False
            try:return super().commit(current,payload,finish=finish)
            finally:self.follow_events=follow
        return super().commit(current,payload,finish=finish)
