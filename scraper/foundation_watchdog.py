"""Bounded re-verification of active cases; never historical full backfill.

The durable queue is the continuation. A pending/retry/blocked job prevents
another watchdog job for the same target, so an outage cannot inflate backlog.
"""
from datetime import datetime, timedelta, timezone

from foundation_store import REGISTRY_SCOPE
from foundation_worker import job
from foundation_identity import stable_key


def stamp(value):
    if not value:
        return None
    result=datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None:
        raise ValueError('Watchdog requires timezone-aware timestamps')
    return result


def plan(cases, jobs, *, now=None, limit=10, interval_hours=24):
    if not 0<=limit<=100 or interval_hours<1:
        raise ValueError('Invalid watchdog budget')
    now=now or datetime.now(timezone.utc)
    pending=set(); verified={}
    for item in jobs:
        if item['job_type']!='discover_case':
            continue
        identity=item.get('case_id')
        if item['state']!='completed':
            pending.add(identity)
        elif item.get('completed_at'):
            verified[identity]=max(verified.get(identity,datetime.min.replace(tzinfo=timezone.utc)),stamp(item['completed_at']))
    cutoff=now-timedelta(hours=interval_hours)
    # A repaired serialization failure needs a current-input successor: blocked
    # rows are immutable evidence and cannot themselves be claimed. Reuse this
    # watchdog's existing bounded budget, never unblocking HOLD/OCR/history jobs.
    recovery=[]
    for case in sorted(cases,key=lambda c:c['id']):
        if case['processing_scope']!='active':continue
        rows=[j for j in jobs if j.get('case_id')==case['id'] and j['job_type']=='discover_case']
        parents=sorted(j['id'] for j in rows if j['state']=='blocked'
            and j.get('last_error_code')=='discovery_rpc_size_limit_exceeded'
            and j.get('input_version')==case['metadata_hash']
            and j.get('payload',{}).get('origin')=='regular_sync'
            and not j.get('payload',{}).get('discovery_chunk_recovery'))
        if not parents or any(j['state'] in {'pending','retry','running'} for j in rows):continue
        if any(j.get('payload',{}).get('discovery_chunk_recovery')=='v1'
               and j.get('payload',{}).get('case_metadata_hash')==case['metadata_hash'] for j in rows):continue
        revision=stable_key('discovery-chunk-recovery-v1',case['metadata_hash'],parents)
        recovery.append(job(REGISTRY_SCOPE,'case',case['id'],'discover_case',revision,now.isoformat(),
            {'reason':'bounded_active_case_watchdog','case_metadata_hash':case['metadata_hash'],
             'origin':'regular_sync','discovery_chunk_recovery':'v1','supersedes_blocked_jobs':parents}))
    due=[case for case in cases if case['processing_scope']=='active'
         and case['id'] not in pending
         and verified.get(case['id'],datetime.min.replace(tzinfo=timezone.utc))<=cutoff]
    due.sort(key=lambda case:(verified.get(case['id'],datetime.min.replace(tzinfo=timezone.utc)),case['id']))
    tasks=recovery[:limit]
    for case in due[:max(0,limit-len(tasks))]:
        # Same completed verification produces the same next job across restarts.
        revision=stable_key('watchdog',case['metadata_hash'],
                            verified[case['id']].isoformat() if case['id'] in verified else 'initial')
        tasks.append(job(REGISTRY_SCOPE,'case',case['id'],'discover_case',revision,now.isoformat(),
                         {'reason':'bounded_active_case_watchdog','case_metadata_hash':case['metadata_hash']}))
    return {'jobs':tasks,'due_count':len(due)+len(recovery),'deferred_count':max(0,len(due)+len(recovery)-len(tasks)),
            'blocked_or_pending_targets':len(pending),'interval_hours':interval_hours}


def schedule(store, **options):
    ignored=set(options.pop('ignored_pending_job_ids',()))
    cases=store.read('psp_cases?select=id,processing_scope,metadata_hash')
    jobs=store.read('psp_processing_jobs?select=id,case_id,document_id,job_type,input_version,payload,state,completed_at,last_error_code')
    from foundation_worker import case_input_matches
    lookup={c['id']:c for c in cases}
    # Retain completed evidence, but obsolete/held queue revisions must not
    # suppress a new bounded verification of the current source.
    jobs=[j for j in jobs if j['state'] not in {'pending','retry'} or (j.get('id') not in ignored and not (
        j['job_type']=='discover_case' and j.get('case_id') in lookup and
        not case_input_matches(j,lookup[j['case_id']],[r for r in jobs if r['job_type']=='discover_case' and r.get('case_id')==j.get('case_id') and r['state']=='completed'])))]
    result=plan(cases,jobs,**options)
    documents=plan_documents(cases,store.read('psp_documents?select=id,case_id,metadata_hash,source_metadata'),jobs,now=options.get('now'))
    tasks=result['jobs']+documents['jobs']
    if tasks:store.apply({'psp_processing_jobs':tasks})
    from interpretation_refresh import schedule as refresh_interpretation
    refreshed=refresh_interpretation(store,limit=10)
    return {key:value for key,value in result.items() if key!='jobs'}|{
        'enqueued':len(tasks)+len(refreshed),'interpretation_refresh_enqueued':len(refreshed),'document_due_count':documents['due_count'],
        'document_deferred_count':documents['deferred_count']}


def plan_documents(cases,documents,jobs,*,now=None,limit=3,interval_hours=168):
    if not 0<=limit<=100 or interval_hours<1:raise ValueError('Invalid document watchdog budget')
    now=now or datetime.now(timezone.utc)
    active={c['id'] for c in cases if c['processing_scope']=='active'}
    wrappers={d['id'] for d in documents if '/tiskt.sqw' in d.get('source_metadata',{}).get('document_url','')}
    # A blocked scan must not hide a later answer or attachment on the wrapper.
    pending={j.get('document_id') for j in jobs if j['state']!='completed'
             and (j['job_type']=='discover_document' or j['job_type']=='revalidate_document' and j.get('document_id') not in wrappers)}
    verified={}
    for j in jobs:
        if j['state']=='completed' and j['job_type'] in {'discover_document','extract_document','revalidate_document'} and j.get('completed_at'):
            identity=j['document_id']
            verified[identity]=max(verified.get(identity,datetime.min.replace(tzinfo=timezone.utc)),stamp(j['completed_at']))
    due=[d for d in documents if d['case_id'] in active and d['id'] not in pending
         and d['id'] in verified and verified[d['id']]<=now-timedelta(hours=interval_hours)]
    due.sort(key=lambda d:(verified[d['id']],d['id']))
    tasks=[job(REGISTRY_SCOPE,'document',d['id'],
               'discover_document' if '/tiskt.sqw' in d.get('source_metadata',{}).get('document_url','') else 'revalidate_document',
               stable_key('document-watchdog',d['metadata_hash'],verified[d['id']].isoformat()),now.isoformat(),
               {'reason':'bounded_content_hash_watchdog','document_metadata_hash':d['metadata_hash']}) for d in due[:limit]]
    return {'jobs':tasks,'due_count':len(due),'deferred_count':max(0,len(due)-len(tasks))}


def prioritize_current(store, rows, ordered_ids, now, discovery_cases):
    """Regular Foundation only: recent canonical inputs first, old work retained.

    Retry/enqueue timestamps do not make old evidence current. Keep the existing
    eligible/type ordering within each group, and give older work every fourth
    turn. Claims and handler dependency checks remain authoritative.
    """
    cutoff=(stamp(now)-timedelta(days=7)).date().isoformat()
    enhanced=getattr(store,'regular_input_priority',False)
    fields='id,case_id,published_on,published_at,first_detected_at' if enhanced else 'id,published_on,first_detected_at'
    documents=store.read('psp_documents?select='+fields)
    published={d['id'] for d in documents if any(value and cutoff<=value[:10]<=now[:10]
        for value in (d.get('published_on'),d.get('published_at')))}
    # Publication dates of individual PN live on the canonical amendment, not
    # on its document (published_on is commonly null). Detection during a bulk
    # inventory must not give historical hydration equal priority to a new PN.
    amendments=store.read('psp_amendments?select=document_id,submitted_at,submitted_on')
    new_pn={a.get('document_id') for a in amendments if any(
        value and cutoff<=value[:10]<=now[:10]
        for value in (a.get('submitted_at'),a.get('submitted_on')))}
    current={d['id'] for d in documents if any(
        value and cutoff<=value[:10]<=now[:10]
        for value in (d.get('published_on'),d.get('first_detected_at')))}
    current.update(new_pn-{None})
    cases=store.read('psp_cases?select=id,first_detected_at'+(',psp_type' if enhanced else ''))
    unresolved={c['id'] for c in cases if c.get('psp_type')=='unknown'} if enhanced else set()
    document_cases={d['id']:d.get('case_id') for d in documents}
    missing_pn_cases=set(discovery_cases)
    discovery_cases=missing_pn_cases|{c['id'] for c in cases
        if c.get('first_detected_at') and cutoff<=c['first_detected_at'][:10]<=now[:10]}
    lookup={r['id']:r for r in rows}
    urgent=[];fresh=[];older=[];deferred={}
    for identity in ordered_ids:
        row=lookup[identity]
        case_id=row.get('case_id') or document_cases.get(row.get('document_id'))
        if case_id in unresolved:
            # Publication stubs cannot establish PN scope or multipart requirements.
            # Leave the job pending: registry enrichment creates the valid revision.
            deferred[identity]={'job_id':identity,'case_id':case_id,'reason':'registry_metadata_not_ready'}
            continue
        if (row.get('document_id') in new_pn or
                (row['job_type']=='discover_case' and row.get('case_id') in missing_pn_cases)):
            urgent.append(identity)
            continue
        target=fresh if (row.get('document_id') in current or
            (row['job_type']=='discover_case' and row.get('case_id') in discovery_cases)) else older
        target.append(identity)
    if enhanced:store.regular_input_deferrals=deferred
    # Preserve lane order within both groups and every fourth older-work turn.
    # The worker reselects after extraction, so its newly-ready interpretation
    # enters this same PN lane without bypassing claim/version/HOLD guards.
    fresh.sort(key=lambda identity:lookup[identity].get('document_id') not in (published if enhanced else new_pn))
    # Within the old-work turn, serve untouched PN extraction before repeated
    # result refreshes. Claims retain retry dates, leases and immutable inputs.
    older.sort(key=lambda identity:not (
        lookup[identity].get('job_type')=='extract_document'
        and lookup[identity].get('attempts')==0
        and str(lookup[identity].get('document_id','')).startswith('psp:10:sd:')))
    # Urgent children used to bypass the history turn on every re-selection.
    # A continuous stream of new PN could therefore starve an old extraction
    # forever. Keep urgent-before-fresh order, but share the same 3:1 rotation.
    fresh=urgent+fresh
    result=[]
    turn=getattr(store,'current_priority_turn',0)
    while fresh or older:
        if older and (turn%4==3 or not fresh):result.append(older.pop(0))
        else:result.append(fresh.pop(0))
        turn+=1
    return result
