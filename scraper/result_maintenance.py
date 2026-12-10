"""PASS C fixed-point admission and audits inside the normal maintenance lease."""
from copy import deepcopy
from datetime import datetime, timezone
from result_work import manifest, refresh_manifest, RESULT_CASE

TABLES=('psp_cases','psp_documents','psp_document_versions','psp_amendments',
        'psp_parliamentary_events','psp_event_cases','psp_event_documents',
        'psp_processing_jobs','psp_coverage_checks','psp_coverage_scopes')


def refresh(store, snapshot, current):
    # A job may add documents/events. Refresh its complete case graph, not the
    # full 27-table snapshot (and all historical audit blobs) after every job.
    case_id=current.get('case_id')
    if not case_id:
        case_id=store.one('psp_documents',current['document_id'])['case_id']
    store._result_dirty=set(getattr(store,'_result_dirty',()))|{case_id}
    # Same fixpoint evaluation below prepare(), but no case-wide I/O when the
    # exact confirmed write affected only this document's processing metadata.
    from result_local_work import metadata_only_document, confirmed_version_only
    from processing_input import processing_input
    writes=getattr(store,'result_refresh_writes',{}).pop(current['id'],[])
    if len(writes)==1 and writes[0] and metadata_only_document(current,snapshot):
        witness=writes[0]
        version=store.one('psp_document_versions',witness['before']['id'])
        completed=store.one('psp_processing_jobs',current['id'])
        if (version['id']==current['payload']['version_id'] and version['document_id']==current['document_id']
                and completed['state']=='completed' and completed.get('document_id')==current['document_id']
                and completed.get('case_id')==current.get('case_id')
                and processing_input(completed,[],case_id)==processing_input(current,[],case_id)
                and confirmed_version_only(witness,version)):
            # Preserve the original shared-event invalidation fan-out even
            # though this transaction itself did not change any event.
            event_ids={r['event_id'] for r in snapshot['psp_event_cases'] if r['case_id']==case_id}
            store._result_dirty.update(r['case_id'] for r in snapshot['psp_event_cases'] if r['event_id'] in event_ids)
            result=dict(snapshot)
            for table,row in (('psp_document_versions',version),('psp_processing_jobs',completed)):
                result[table]=[row if r['id']==row['id'] else r for r in snapshot[table]]
            store.last_result_refresh='confirmed_document_metadata'
            return result
    store.last_result_refresh='full_case_graph'
    documents=store.rows('psp_documents','case_id',case_id)
    ids={d['id'] for d in documents}
    relations=store.rows('psp_event_cases','case_id',case_id)
    event_ids={r['event_id'] for r in relations}
    store._result_dirty.update(r['case_id'] for r in snapshot['psp_event_cases'] if r['event_id'] in event_ids)
    scopes=store.rows('psp_coverage_scopes','case_id',case_id)
    scope_ids={s['id'] for s in scopes}
    jobs=store.rows('psp_processing_jobs','case_id',case_id)+store.by_ids('psp_processing_jobs',ids,field='document_id')
    updates=dict(psp_cases=store.rows('psp_cases','id',case_id),psp_documents=documents,
        psp_amendments=store.rows('psp_amendments','case_id',case_id),
        psp_document_versions=store.by_ids('psp_document_versions',ids,field='document_id'),
        psp_event_cases=relations,psp_parliamentary_events=store.by_ids('psp_parliamentary_events',event_ids),
        psp_event_documents=store.by_ids('psp_event_documents',ids,field='document_id'),
        psp_processing_jobs=jobs,psp_coverage_scopes=scopes,
        psp_coverage_checks=store.by_ids('psp_coverage_checks',scope_ids,field='scope_id'))
    result=dict(snapshot)
    for table,rows in updates.items():
        def key(r):return r.get('id') or tuple(sorted(r.items()))
        merged={key(r):r for r in snapshot[table]}
        merged.update((key(r),r) for r in rows)
        result[table]=list(merged.values())
    return result


def prepare(store,snapshot,campaign,now,*,can_persist=None):
    previous=getattr(store,'_result_plan',None)
    if previous is None or getattr(store,'_result_asof','')[:10]!=now[:10]:
        plan=manifest(snapshot,campaign,now)
    else:
        dirty=set(getattr(store,'_result_dirty',()))
        doc_cases={d['id']:d['case_id'] for d in snapshot['psp_documents']}
        # A backoff becoming runnable is an input change even without a write.
        instant=datetime.fromisoformat(now.replace('Z','+00:00'))
        prior=datetime.fromisoformat(store._result_asof.replace('Z','+00:00'))
        dirty.update(j.get('case_id') or doc_cases.get(j.get('document_id')) for j in previous['jobs']
                     if j['state'] in ('pending','retry') and prior<datetime.fromisoformat(j['available_at'].replace('Z','+00:00'))<=instant)
        plan=refresh_manifest(previous,snapshot,campaign,now,dirty)
    if campaign.get('mode')=='targeted_result_validation':
        from processing_evidence_audit import job_case
        if any(job_case(j,snapshot) not in campaign['case_ids'] for j in plan['jobs']):
            raise ValueError('Result dependency outside targeted scope')
    fresh=plan['new_jobs']
    if fresh:
        # Planning is read-only. Persist only with enough time for insertion
        # and the full closing audit. Processing has its own subsequent admission.
        if can_persist is not None and not can_persist(plan):
            return snapshot,{**plan,'admission_deferred':True}
        # Scope-checked durable queue insertion, under the maintenance DB lease.
        # ON CONFLICT never resets a completed job or its enqueue timestamp.
        for start in range(0,len(fresh),100):
            batch=fresh[start:start+100]
            inserted=store.rpc('psp_apply_discovery',{'p_payload':{'psp_processing_jobs':batch}})
            if type(inserted) is not int or inserted!=len(batch):
                raise RuntimeError('Result work checkpoint insertion not confirmed')
        # RPC confirmed the exact durable rows; no second full manifest scan.
        durable={j['id']:j for j in snapshot['psp_processing_jobs']}
        durable.update((j['id'],deepcopy(j)) for j in fresh)
        snapshot={**snapshot,'psp_processing_jobs':list(durable.values())}
        plan={**plan,'new_jobs':[]}
    store._result_plan=plan;store._result_asof=now;store._result_dirty=set()
    return snapshot,plan


def summary(plan):
    from collections import Counter
    return dict(phases=len(plan['phases']),cases=len(plan['cases']),
        stored_states={v:dict(Counter(p['stored_state'] for p in plan['phases'] if p['venue']==v)) for v in ('committee','plenary')},
        projected_states=plan['phase_states'],dispositions=dict(Counter(p['disposition'] for p in plan['phases'])),
        case_contracts=plan['case_contracts'],
        runnable=len(plan['runnable']),new_jobs=len(plan['new_jobs']),
        runnable_types=dict(Counter(j['job_type'] for j in plan['runnable'])),
        exceptions=plan['exceptions'],gaps=plan['gaps'],complete=plan['complete'],
        document_reviews=[r for r in plan['positions'] if r['role']=='REVIEW_REQUIRED'],
        phase_exceptions=[dict(amendment_id=p['amendment_id'],case_id=p['case_id'],venue=p['venue'],
            disposition=p['disposition'],reasons=p['review_reasons'],missing_producers=p['missing_producers'])
            for p in plan['phases'] if p['disposition'] in ('REVIEW_REQUIRED','BLOCKED')])


def verify_pass_c(before,after,campaign):
    """Immutable acquired content, PASS B outputs, old outcomes and audit history."""
    old_versions={v['id']:v for v in before['psp_document_versions']}
    versions={v['id']:v for v in after['psp_document_versions']}
    for identity,old in old_versions.items():
        new=versions[identity]
        if old['extraction_state']=='read':
            for field in ('extracted_text','content_sha256','document_id','extraction_state'):
                if old.get(field)!=new.get(field):raise ValueError('PASS C altered acquired content')
            for field in ('summary','relevance','interpreter_version','interpretation_state'):
                if old.get('metadata',{}).get(field)!=new.get('metadata',{}).get(field):
                    raise ValueError('PASS C repeated PASS B interpretation')
    jobs={j['id']:j for j in after['psp_processing_jobs']}
    for old in before['psp_processing_jobs']:
        if old['job_type']=='interpret_document' and jobs[old['id']]!=old:
            raise ValueError('PASS C modified content interpretation job')
    amendments={a['id']:a for a in after['psp_amendments']}
    for old in before['psp_amendments']:
        new=amendments[old['id']]['source_metadata'];meta=old.get('source_metadata',{})
        for k,v in meta.get('result_check_audit',{}).items():
            if new.get('result_check_audit',{}).get(k)!=v:raise ValueError('Result audit history lost')
        for outcome in meta.get('outcomes',[]):
            if outcome not in new.get('outcomes',[]):raise ValueError('Existing parliamentary outcome changed')
    docs={d['id'] for d in after['psp_documents'] if d['case_id'] in {d['case_id'] for d in campaign['documents']}}
    for v in after['psp_document_versions']:
        if v['document_id'] in docs and v['extraction_state']=='read' and not any(l.get('version_id')==v['id'] for l in after['psp_source_links']):
            raise ValueError('Result source content lacks provenance')
    return dict(pass_b_not_repeated=True,result_audit_preserved=True,prior_outcomes_preserved=True,result_source_provenance=True)
