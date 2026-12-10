"""Lightweight operational reporting; no document text is fetched."""
from coverage import backlog_report
from datetime import datetime,timezone
from foundation_store import scope_row

OPERATIONS_SCOPE='psp:10:operations'


def pn_metrics(amendments,documents,versions,jobs,*,now=None,window_hours=24):
    """Counts of distinct PN, not jobs or internal COMPLETE certificates.

    Pure projection over existing tables. A missing persisted validation draft
    is unknown, never zero admission blocks. No text or audit packet is read.
    """
    from datetime import timedelta
    from interpretation_refresh import CONTENT_HOLD_PN
    now=now or datetime.now(timezone.utc);cutoff=now-timedelta(hours=window_hours)
    stamp=lambda x:datetime.fromisoformat(x.replace('Z','+00:00'))
    docs={d['id']:d for d in documents if d.get('id')};pn={a['document_id']:a['id']for a in amendments if a.get('id')and a.get('document_id')}
    read={v['document_id']for v in versions if v.get('extraction_state')=='read'}
    analyzed={v['document_id']for v in versions if v.get('has_analysis') or v.get('content_analysis')}
    pending=[j for j in jobs if j.get('document_id')in pn and j.get('state')=='pending'
             and j.get('attempts')==0 and j.get('job_type')in('extract_document','interpret_document','revalidate_document')]
    blocked=[j for j in jobs if j.get('document_id')in pn and j.get('state')in('blocked','retry')]
    times=[stamp(j['enqueued_at'])for j in pending if j.get('enqueued_at')]
    return {'new_pn':sum(bool(docs.get(d,{}).get('first_detected_at')) and stamp(docs[d]['first_detected_at'])>=cutoff for d in pn),
        'pn_with_extraction':len(set(pn)&read),'pn_with_content_analysis':len(set(pn)&analyzed),
        'pn_waiting_without_attempt':len({j['document_id']for j in pending}),
        'pn_without_text_waiting_without_attempt':len({j['document_id']for j in pending}-read),
        'oldest_unattempted_seconds':max(0,(now-min(times)).total_seconds())if times else None,
        'content_admission_blocked_jobs':sum(str(j.get('last_error_code','')).startswith('CONTENT_') for j in blocked),
        'validated_content_blocked_admission':None,
        'validation_count_note':'Unimported local drafts are not persisted in the production queue; reconcile the existing local review CSV.',
        'pn_on_installed_HOLD43':len(set(pn.values())&CONTENT_HOLD_PN),
        'cas_conflict_jobs':sum('CAS' in str(j.get('last_error_code',''))for j in blocked)}


def report(read, *, now=None, metrics=None):
    now=now or datetime.now(timezone.utc)
    jobs=read('psp_processing_jobs?select=id,document_id,job_type,state,attempts,enqueued_at,completed_at,last_error_code,first_retry_at:payload->>first_retry_at,blocked_since:payload->>blocked_since,state_entered_at:payload->>state_entered_at')
    jobs=[{**j,'payload':j.get('payload',{k:j.get(k) for k in ('first_retry_at','blocked_since','state_entered_at')})} for j in jobs]
    scopes=read('psp_coverage_scopes?select=id,first_detected_at,remaining_cases:checkpoint->remaining_cases,backlog:checkpoint->backlog')
    scopes=[{**s,'checkpoint':s.get('checkpoint',{'remaining_cases':s.get('remaining_cases') or 0,'backlog':s.get('backlog')})} for s in scopes]
    checks=read('psp_coverage_checks?select=scope_id,dimension,status,expected_count,actual_count,source_complete,checked_at&order=checked_at.desc')
    blocked_events=[e for e in read('psp_parliamentary_events?select=id,interpretation_state&interpretation_state=eq.blocked') if e.get('interpretation_state')=='blocked']
    latest={}
    for check in checks:
        latest.setdefault(check['scope_id']+':'+check['dimension'],check)
    previous=next((s['checkpoint'].get('backlog') for s in scopes if s['id']==OPERATIONS_SCOPE),None)
    backlog=backlog_report(jobs,now,previous)
    def dimension(name):
        rows=[c for c in latest.values() if c['dimension']==name]
        ages=[]
        for row in rows:
            try:
                stamp=datetime.fromisoformat(row['checked_at'].replace('Z','+00:00'))
                if stamp.tzinfo is None:continue
                ages.append(max(0,(now-stamp).total_seconds()))
            except (KeyError,TypeError,ValueError,AttributeError):continue
        # Never sum overlapping scopes into a misleading global percentage.
        status=('failed' if any(c['status']=='failed' for c in rows) else
                'unverified' if not rows or any(c['status']=='unverified' for c in rows) else
                'partial' if any(c['status']=='partial' for c in rows) else 'verified')
        return {'status':status,'scopes':rows,'oldest_check_age_seconds':max(ages) if ages else None,
                'checks_older_than_24h':sum(a>86400 for a in ages),'unknown_check_timestamp':len(rows)-len(ages)}
    elapsed=None
    if previous:
        elapsed=(now-datetime.fromisoformat(previous['observed_at'])).total_seconds()
    completed=sum(j['state']=='completed' and bool(j.get('completed_at')) and
                  bool(previous) and datetime.fromisoformat(j['completed_at'].replace('Z','+00:00'))>
                  datetime.fromisoformat(previous['observed_at'].replace('Z','+00:00')) for j in jobs)
    pn=pn_metrics(read('psp_amendments?select=id,document_id&period=eq.10'),
                  read('psp_documents?select=id,first_detected_at&document_kind=eq.written_amendment'),
                  read('psp_document_versions?select=document_id,extraction_state,content_analysis:metadata->content_analysis->>version'),
                  jobs,now=now)
    return {'backlog':backlog,'pn_content':pn,
            'processing_per_hour':completed*3600/elapsed if elapsed and elapsed>0 else None,
            'failed_jobs':[{'id':j.get('id'),'state':j['state'],'reason':j.get('last_error_code')}
                           for j in jobs if j['state'] in ('retry','blocked')],
            'runtime':metrics or {},
            'blocked_events':blocked_events,
            'inventory_continuations':[{'scope_id':s['id'],'remaining_cases':s['checkpoint'].get('remaining_cases'),
                                       'inventory_started_at':s['first_detected_at']}
                                      for s in scopes if s['checkpoint'].get('remaining_cases',0)>0],
            'evidence':dimension('evidence'),
            'content':dimension('content'),
            'interpretation':dimension('interpretation')}


def record(store, **options):
    result=report(store.read,**options)
    stamp=result['backlog']['observed_at']
    row=scope_row(OPERATIONS_SCOPE,'operations',{'backlog':result['backlog'],
        'discovery_source_failures':result['runtime'].get('discovery',{}).get('source_failures',[])},stamp)
    row['last_verified_at']=stamp
    store.apply({'psp_coverage_scopes':[row]})
    return result
