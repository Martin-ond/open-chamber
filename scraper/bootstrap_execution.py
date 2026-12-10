"""Explicit finite bootstrap orchestration over Worker and the existing queue."""
from collections import Counter
from datetime import datetime,timezone
import hashlib
import json
import time

from bootstrap_assessment import assess
from foundation_content import content_complete
from foundation_worker import Worker
from processing_contract import case_completion


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def validate_manifest(manifest):
    docs=manifest.get('documents',[])
    if not 1<=len(docs)<=30 or len({d['id'] for d in docs})!=len(docs):raise ValueError('Invalid bootstrap document scope')
    if not 1<=len({d['case_id'] for d in docs})<=8:raise ValueError('Invalid bootstrap case scope')
    if manifest.get('mode') not in ('pilot','bootstrap'):raise ValueError('Explicit bootstrap mode required')
    if manifest['mode']=='pilot' and (len(docs)>10 or len({d['case_id'] for d in docs})>3):
        raise ValueError('Only the explicitly approved small pilot is enabled')
    if datetime.now(timezone.utc)>=datetime.fromisoformat(manifest['expires_at']):raise ValueError('Bootstrap manifest expired')
    if any(d['id']=='psp:10:print:149:document:0' for d in docs):raise ValueError('Explicit blocker excluded')
    return {d['id']:d for d in docs}


class TimedWorker(Worker):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.timings=Counter();self.jobs=[]

    def get(self,url):
        started=time.monotonic()
        try:return super().get(url)
        finally:self.timings['download_seconds']+=time.monotonic()-started

    def commit(self,*args,**kwargs):
        start=time.monotonic();db=self.store.api.seconds
        try:return super().commit(*args,**kwargs)
        finally:
            self.timings['reconciliation_seconds']+=max(0,time.monotonic()-start-(self.store.api.seconds-db))

    def timed(self,kind,current,handler):
        start=time.monotonic();db=self.store.api.seconds;calls=self.store.api.calls
        reads=self.store.logical_reads;hits=self.store.hits;before=self.timings.copy()
        try:return handler(current)
        finally:
            elapsed=time.monotonic()-start
            own=max(0,elapsed-(self.store.api.seconds-db)-sum(self.timings[k]-before[k] for k in before.keys()|self.timings.keys()))
            label='extraction_seconds' if kind=='extract_document' else 'interpretation_seconds' if kind=='interpret_document' else 'other_processing_seconds'
            self.timings[label]+=own
            self.jobs.append(dict(id=current['id'],document_id=current.get('document_id'),case_id=current.get('case_id'),
                job_type=kind,seconds=elapsed,db_logical_reads=self.store.logical_reads-reads,
                db_cache_hits=self.store.hits-hits,db_calls=self.store.api.calls-calls,db_seconds=self.store.api.seconds-db))


for _kind in ('extract_document','interpret_document','discover_document','discover_debate'):
    def _wrapper(self,current,kind=_kind):
        return self.timed(kind,current,lambda c:getattr(super(TimedWorker,self),kind)(c))
    setattr(TimedWorker,_kind,_wrapper)


class Selection:
    def __init__(self,store,manifest,clock=time.monotonic):
        self.store=store;self.allowed=validate_manifest(manifest);self.cases=sorted({d['case_id'] for d in self.allowed.values()})
        self.clock=clock;self.deadline=clock()+540;self.attempted=set();self.current_case=None;self.quantum=0
        self.selected=set();self.failures={};self.reason=None;self.last=None
        self.preflight()
        self.store.eligible_rows=self.rows

    def case_rows(self,table):return [r for c in self.cases for r in self.store.rows(table,'case_id',c)]

    def preflight(self):
        docs={d['id']:d for d in self.case_rows('psp_documents')}
        amendments=self.case_rows('psp_amendments')
        required={k for a in amendments for check in a.get('source_metadata',{}).get('result_checks',{}).values() for k in check.get('required_sources',[])}
        for identity,expected in self.allowed.items():
            doc=docs.get(identity)
            if not doc or doc['metadata_hash']!=expected['metadata_hash'] or doc['case_id']!=expected['case_id']:raise ValueError('Bootstrap scope metadata changed')
            case=self.store.one('psp_cases',doc['case_id'])
            category=assess(case,doc,result_document_ids=required)['classification']
            if case['processing_scope']!='active' or not category.startswith('REQUIRED_') or category!=expected['classification']:
                raise ValueError('Document outside approved required scope')
            jobs=self.store.rows('psp_processing_jobs','document_id',identity)
            if any(j['state']=='blocked' for j in jobs):raise ValueError('Blocked document in bootstrap manifest')

    def rows(self):
        return self.case_rows('psp_processing_jobs')+self.store.by_ids('psp_processing_jobs',self.allowed,field='document_id')

    def __call__(self):
        import runtime
        if runtime.STATS['requests']>=120:self.reason='request_budget';return []
        if self.clock()>=self.deadline-60:self.reason='budget_reserve';return []
        if len(self.attempted)>=150:self.reason='job_budget';return []
        failure=self.store.last_failure
        if failure and failure[0] not in self.failures:
            self.failures[failure[0]]=failure[2]
            if Counter(self.failures.values())[failure[2]]>=3:self.reason='systematic_retry';return []
        now=datetime.now(timezone.utc)
        rows={j['id']:j for j in self.rows()}
        amendments=self.case_rows('psp_amendments')
        required={k for a in amendments for c in a.get('source_metadata',{}).get('result_checks',{}).values() for k in c.get('pending_jobs',[])}
        def case(j):return j.get('case_id') or self.allowed.get(j.get('document_id'),{}).get('case_id')
        def permitted(j):
            if j['id'] in self.attempted or j['state'] not in ('pending','retry') or datetime.fromisoformat(j['available_at'].replace('Z','+00:00'))>now:return False
            if j.get('document_id') in self.allowed:return j['job_type'] in ('discover_document','extract_document','interpret_document')
            return j['job_type']=='discover_debate' and j['id'] in required and case(j) in self.cases
        def rank(j):
            d=self.allowed.get(j.get('document_id'),{})
            priority=0 if d.get('classification')=='REQUIRED_FOR_RESULT_RECONSTRUCTION' else 1 if d.get('document_kind')=='written_amendment' else 2 if d.get('classification')=='REQUIRED_FOR_ACTIVE_CASE' else 3
            # Ready interpretation/dependencies precede case continuation. A case
            # quantum admits other/new cases without starving ongoing work.
            return (0 if j['job_type']=='interpret_document' else 1 if j['id'] in required else 2,
                    0 if case(j)==self.current_case and self.quantum<5 else 1,priority,
                    -datetime.fromisoformat(j['enqueued_at'].replace('Z','+00:00')).timestamp(),j['id'])
        eligible=sorted((j for j in rows.values() if permitted(j)),key=rank)
        if self.quantum>=5 and eligible and eligible[0]['job_type']!='interpret_document':
            other=[j for j in eligible if case(j)!=self.current_case]
            if other:eligible=other
        if not eligible:self.reason='no_runnable_scope_work';return []
        selected=eligible[0];identity=selected['id'];c=case(selected)
        self.quantum=self.quantum+1 if c==self.current_case else 1;self.current_case=c
        self.attempted.add(identity);self.last=selected
        if selected.get('document_id'):self.selected.add(selected['document_id'])
        return [identity]


def progress(store,selection):
    documents=selection.case_rows('psp_documents');amendments=selection.case_rows('psp_amendments')
    versions=store.content_versions(d['id'] for d in documents)
    jobs=selection.rows();coverage=[];cases=[]
    for c in selection.cases:
        coverage+=store.rows('psp_coverage_checks','scope_id',c+':documents')+store.rows('psp_coverage_checks','scope_id',c+':amendments')
        cases.append(store.one('psp_cases',c))
    extracted={d['id'] for d in documents if d['id'] in selection.allowed and content_complete(d,versions[d['id']])}
    interpreted={k for k in extracted if all(v.get('metadata',{}).get('interpreter_version') for v in versions[k] if v['extraction_state']=='read')}
    outcomes={a['id']:digest(a['source_metadata'].get('outcomes',[])) for a in amendments}
    matrices={c['id']:case_completion(c,documents,[v for vs in versions.values() for v in vs],amendments,jobs,coverage,datetime.now(timezone.utc)) for c in cases}
    return dict(extracted=sorted(extracted),interpreted=sorted(interpreted),
        pn_completed=sorted(a['id'] for a in amendments if a['document_id'] in interpreted),outcomes=outcomes,
        phase_states={phase:dict(Counter(a.get('source_metadata',{}).get('result_checks',{}).get(phase,{}).get('state','NO_CHECK') for a in amendments)) for phase in ('committee','plenary')},
        case_content={c['id']:sorted(d['id'] for d in documents if d['case_id']==c['id'] and d['id'] in interpreted) for c in cases},
        cases=matrices,queue=dict(Counter(j['state'] for j in {j['id']:j for j in jobs}.values())))


def execute(store,fetch,manifest,*,page_ocr=None,checkpoint=lambda r:None,clock=time.monotonic,worker_factory=TimedWorker):
    started=clock();selection=Selection(store,manifest,clock);selection.deadline=started+540
    before=progress(store,selection);previous=before;stalls=0;reports=[];jobs=[]
    for batch in range(3):
        if clock()>=selection.deadline-60 or selection.reason in ('systematic_retry','job_budget','request_budget'):break
        worker=worker_factory(store,fetch,seconds=min(180,selection.deadline-clock()-60),max_jobs=150-len(selection.attempted),follow_events=True,page_ocr=page_ocr)
        result=worker.run(selector=selection,stop_on_technical=True)
        current=progress(store,selection)
        advanced=(current['extracted']!=previous['extracted'] or current['interpreted']!=previous['interpreted'] or current['outcomes']!=previous['outcomes'] or
                  any(current['cases'][c]['qa_readiness']=='READY' and previous['cases'][c]['qa_readiness']!='READY' for c in selection.cases))
        stalls=0 if advanced else stalls+1
        jobs+=worker.jobs
        reports.append(dict(batch=batch+1,processing=result,timings=dict(worker.timings),progress=current))
        checkpoint(dict(before=before,after=current,batches=reports,jobs=jobs,stop_reason=selection.reason))
        if result['technical_errors'] or stalls>=2 or selection.reason:break
        previous=current
    return dict(before=before,after=progress(store,selection),batches=reports,jobs=jobs,
                stop_reason=selection.reason or ('no_progress' if stalls>=2 else 'batch_limit'),runtime_seconds=clock()-started,
                db_logical_reads=store.logical_reads,db_cache_hits=store.hits,db_calls=store.api.calls,db_seconds=store.api.seconds)
