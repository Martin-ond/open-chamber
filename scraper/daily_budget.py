"""Invocation-local response limits for existing ordinary and scoped daily runners."""
from contextlib import contextmanager
from urllib.parse import urlparse
import time
import requests


# Shared ordinary-run timing; scoped profiles keep their explicit budgets.
DEFAULT_SYNC_SECONDS = 660
SYNC_CLEANUP_SECONDS = 60


class DailyBudgetStop(RuntimeError):
    foundation_prewrite_stop = True
    foundation_write_not_started = True


class DailyStageDeferred(DailyBudgetStop):
    """A local read allocation ended, without an uncertain mutation."""


class DailyBudget:
    def __init__(self, clock=time.monotonic, *, requests_limit=12, http_limit=64_000_000,
                 active_limit=12_000_000, reconcile_limit=2_000_000, seconds=DEFAULT_SYNC_SECONDS,
                 active_seconds=None, reconcile_reports=False, active_write_timeout=None):
        self.clock=clock;self.started=clock();self.phase='active'
        self.requests=0;self.http_bytes=0;self.db={'active':0,'reconcile':0}
        self.limits={'active':active_limit,'reconcile':reconcile_limit}
        self.requests_limit=requests_limit;self.http_limit=http_limit
        self.seconds=seconds;self.active_seconds=seconds if active_seconds is None else active_seconds
        if min(requests_limit,http_limit,active_limit,reconcile_limit,seconds,self.active_seconds)<=0 or self.active_seconds>seconds:
            raise ValueError('Invalid daily budget')
        self.stopped=False;self.reconcile_reports=reconcile_reports
        self.active_write_timeout=active_write_timeout
        self.stage=None;self.stage_db_end=None;self.stage_http_end=None;self.stage_http_bytes_end=None

    def begin_stage(self, name, remaining_stages, *, protect_pn_content=False):
        self.stage=name
        # Reserve useful floors for later phases; all other capacity is borrowable.
        # Normal runner supplies exact remaining phase names; other entrypoints
        # keep a conservative proportional floor with unchanged global caps.
        following=list(remaining_stages)[1:] if not isinstance(remaining_stages,int) else [None]*max(0,remaining_stages-1)
        db_floor={'sync_thematic_relevance':4_000_000,'sync_changes':3_000_000,
                  'sync_committee_originals':1_000_000,'sync_senate':750_000,
                  'sync_committee_watch':750_000,'legislative_evidence':750_000}
        http_floor={'sync_thematic_relevance':0,'sync_changes':0,'sync_calendar':8,
                    'sync_plenary':6,'sync_senate':8,'sync_committee_originals':8,
                    'sync_committee_watch':8,'legislative_evidence':6}
        if protect_pn_content:
            db_floor['pn_documents']=4_000_000
            http_floor['pn_documents']=4
        reserve_db=sum(max(65536,int(db_floor.get(s,250_000)*min(1,self.limits['active']/32_000_000)))for s in following)
        reserve_http=sum(min(http_floor.get(s,2),self.requests_limit//18) for s in following)
        reserve_body=len(following)*min(250_000,self.http_limit//18)
        self.stage_db_end=self.db['active']+max(0,self.remaining(True)-reserve_db)
        self.stage_http_end=self.requests+max(0,self.requests_limit-self.requests-reserve_http)
        self.stage_http_bytes_end=self.http_bytes+max(0,self.remaining(False)-reserve_body)

    def end_stage(self):
        self.stage=None;self.stage_db_end=None;self.stage_http_end=None;self.stage_http_bytes_end=None

    def read_remaining(self, database):
        left=self.remaining(database)
        if database and self.phase=='active' and self.stage_db_end is not None:
            left=min(left,max(0,self.stage_db_end-self.db['active']))
        if not database and self.phase=='active' and self.stage_http_bytes_end is not None:
            left=min(left,max(0,self.stage_http_bytes_end-self.http_bytes))
        return left

    def check(self):
        if self.clock()-self.started>=(self.active_seconds if self.phase=='active' else self.seconds):
            self.stopped=True;raise DailyBudgetStop('DAILY_TIME_STOP')
        if self.stopped and self.phase=='active':raise DailyBudgetStop('DAILY_BUDGET_STOP')

    def remaining(self, database):
        return self.limits[self.phase]-self.db[self.phase] if database else self.http_limit-self.http_bytes

    def start(self, database, mutation=False):
        self.check()
        if self.phase=='active' and self.stage is not None:
            if database and self.stage_db_end-self.db['active']<65536:
                raise DailyStageDeferred('DAILY_STAGE_DB_RESERVE')
            if not database and self.requests>=self.stage_http_end:
                raise DailyStageDeferred('DAILY_STAGE_HTTP_RESERVE')
        if not database:
            if self.phase!='active' or self.requests>=self.requests_limit:
                self.stopped=True;raise DailyBudgetStop('DAILY_HTTP_REQUEST_STOP')
        if self.remaining(database)<(65536 if mutation else 1):
            self.stopped=True;raise DailyBudgetStop('DAILY_RESPONSE_RESERVE_STOP')
        if not database:self.requests+=1 # admitted errors, redirects and retries

    def consume(self, count, database):
        if count>self.remaining(database):
            self.stopped=True;raise DailyBudgetStop('DAILY_RESPONSE_BUDGET_STOP')
        if database:self.db[self.phase]+=count
        else:self.http_bytes+=count

    def receipt(self):
        return dict(http_requests=self.requests,http_bytes=self.http_bytes,db_bytes=dict(self.db),
                    elapsed_seconds=self.clock()-self.started,limits=dict(db_bytes=dict(self.limits),http_requests=self.requests_limit,
                        http_bytes=self.http_limit,seconds=self.seconds,active_seconds=self.active_seconds))

    @contextmanager
    def transport(self, api):
        """Stream application response bodies under fixed separate byte ledgers.

        Never retry a database request. On an interrupted POST its transaction
        outcome is uncertain; the existing caller must reconcile rather than retry.
        No source curl bypass: scoped entry selects the requests transport.
        """
        original=requests.sessions.Session.send
        prefix=api.rstrip('/').replace('/rest/v1','')+'/rest/v1/'
        def send(session, request, **kwargs):
            database=request.url.startswith(prefix)
            if not database and (urlparse(request.url).hostname or '').split('.')[-2:] not in [['psp','cz'],['senat','cz']]:
                raise DailyBudgetStop('DAILY_HOST_STOP')
            readonly_lease=database and request.url in (prefix+'rpc/sync_lease_owned',prefix+'rpc/psp_snapshot_fingerprints')
            mutation=database and request.method not in ('GET','HEAD') and not readonly_lease
            cleanup_write=request.url==prefix+'rpc/release_sync_lease' or (self.reconcile_reports and request.url==prefix+'sync_runs')
            cleanup_write=cleanup_write or (self.reconcile_reports and request.url==prefix+'rpc/psp_fail_processing')
            if self.phase=='reconcile' and mutation and not cleanup_write:
                raise DailyBudgetStop('DAILY_RECONCILE_WRITE_STOP')
            self.start(database,mutation)
            if self.reconcile_reports and database:
                # A late DB call must not outlive the ordinary run's clock and
                # overlap the next 12-minute lease. Preserve shorter timeouts.
                remaining=(self.active_seconds if self.phase=='active' else self.seconds)-(self.clock()-self.started)
                if remaining<=0:
                    self.stopped=True;raise DailyBudgetStop('DAILY_TIME_STOP')
                timeout=kwargs.get('timeout')
                connect,read=timeout if isinstance(timeout,tuple) else (timeout,timeout)
                connect=remaining if connect is None else connect
                read=remaining if read is None else read
                if mutation and self.phase=='active' and self.active_write_timeout:
                    # Admit only with the full, fixed acknowledgement window for this profile.
                    connect=min(connect,self.active_write_timeout[0])
                    read=min(read,self.active_write_timeout[1])
                if mutation and self.phase=='active' and remaining<=connect+read:
                    # Do not shorten a write's existing acknowledgement window.
                    # No request was sent: cleanup may truthfully persist PARTIAL.
                    self.stopped=True
                    raise DailyBudgetStop('DAILY_WRITE_ACK_TIME_STOP')
                scale=min(1,remaining/(connect+read))
                kwargs['timeout']=requests.adapters.TimeoutSauce(total=remaining,connect=connect*scale,read=read*scale)
            kwargs['stream']=True
            kwargs['allow_redirects']=False # source_get validates/follows each hop
            try:
                response=original(session,request,**kwargs)
                declared=response.headers.get('Content-Length')
                if not mutation and declared and int(declared)>self.read_remaining(database) and int(declared)<=self.remaining(database):
                    response.close();raise DailyStageDeferred('DAILY_STAGE_DECLARED_SIZE')
                if declared and int(declared)>self.remaining(database):
                    self.stopped=True;response.close();raise DailyBudgetStop('DAILY_DECLARED_SIZE_STOP')
                parts=[]
                try:
                    while True:
                        self.check()
                        remaining=self.remaining(database) if mutation else self.read_remaining(database)
                        if remaining<=0:
                            if self.remaining(database)>0 and self.stage is not None:
                                raise DailyStageDeferred('DAILY_STAGE_RESPONSE_RESERVE')
                            self.stopped=True;raise DailyBudgetStop('DAILY_RESPONSE_BUDGET_STOP')
                        chunk=response.raw.read(min(16384,remaining),decode_content=True)
                        if not chunk:break
                        self.consume(len(chunk),database);parts.append(chunk)
                    response._content=b''.join(parts);response._content_consumed=True
                    return response
                finally:response.close()
            except Exception as exc:
                if mutation:
                    exc.foundation_rpc_unconfirmed=True
                    exc.foundation_write_not_started=False
                    exc.uncertain_write=True
                raise
        requests.sessions.Session.send=send
        try:yield self
        finally:requests.sessions.Session.send=original
