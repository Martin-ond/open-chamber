"""Backup-only pooled transport and bounded measurements; no retry or writes."""
import json
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Lock, local
import requests
from bootstrap_io import MeasuredAPI

EXPORT_SECONDS = 600

FAILURE_CODES={
    'Insufficient lease reserve for database request':'DB_REQUEST_TIME_RESERVE',
    'Backup export lease reserve exhausted':'EXPORT_TIME_RESERVE',
    'Data changed during backup; membership':'MEMBERSHIP_CHANGED',
    'Data changed during backup; row fingerprint':'ROW_FINGERPRINT_CHANGED',
    'Invalid backup fingerprint order':'FINGERPRINT_ORDER',
    'Incomplete backup fingerprint inventory':'INCOMPLETE_FINGERPRINT_INVENTORY',
    'Invalid backup fingerprint continuation':'FINGERPRINT_CONTINUATION',
    'Data changed during backup; no backup published':'TABLE_CHANGED',
}


def failure_code(exc):
    # Exact allowlist only; never output exception text, rows or credentials.
    return FAILURE_CODES.get(str(exc),'UNCLASSIFIED') if isinstance(exc,RuntimeError) else 'UNCLASSIFIED'


class BackupTransport(MeasuredAPI):
    def __init__(self, api, key, **kwargs):
        super().__init__(api, key, **kwargs)
        self.deadline = None

    def start_lease(self, acquired):
        # Unchanged 720s lease: finish export within 600s, not the Actions budget.
        self.deadline = acquired + EXPORT_SECONDS
        self.read_deadline = self.deadline

    def check(self):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise RuntimeError('Backup export lease reserve exhausted')

    def rows(self, api, key, query, **kwargs):
        return self.read(query)

    @contextmanager
    def full_read_batches(self,groups,fetch):
        """At most two read-only full-row RPCs; each thread owns its session.

        No eager queue of the whole inventory. Drain/cancel outstanding reads
        before returning an error and before the parent releases its lease.
        """
        if self.deadline is None:raise RuntimeError('Parallel backup reads require a lease budget')
        pending=deque();sessions=[];state=local();lock=Lock()
        pool=ThreadPoolExecutor(max_workers=2)
        def read(group):
            if not hasattr(state,'transport'):
                session=requests.Session()
                with lock:sessions.append(session)
                child=BackupTransport(self.api,self.key,session=session)
                child.deadline=self.deadline;child.read_deadline=self.read_deadline
                state.transport=child
            child=state.transport
            fields=('calls','seconds','bytes','wire_bytes','wire_measured_calls')
            before={k:getattr(child,k) for k in fields}
            def readonly(api,key,name,args):
                ids=args.get('p_ids') or []
                if (name!='psp_snapshot_fingerprints' or args.get('p_full') is not True
                    or args.get('p_table') not in ('psp_amendments','psp_document_versions')
                    or not 1<=len(ids)<=2 or not set(ids)<=set(group)):
                    raise ValueError('Parallel backup permits only scoped read-only receipts')
                return child.rpc(name,args)
            try:
                return group,fetch(group,readonly)
            finally:
                with lock:
                    for k in fields:setattr(self,k,getattr(self,k)+getattr(child,k)-before[k])
        def pages():
            source=iter(groups)
            for _ in range(2):
                group=next(source,None)
                if group is not None:pending.append(pool.submit(read,group))
            while pending:
                yield pending.popleft().result()
                group=next(source,None)
                if group is not None:
                    self.check();pending.append(pool.submit(read,group))
        iterator=pages()
        try:yield iterator
        finally:
            iterator.close()
            for future in pending:future.cancel()
            pool.shutdown(wait=True,cancel_futures=True)
            for session in sessions:session.close()

    def rpc(self,name,args):
        try:return super().rpc(name,args)
        except requests.HTTPError as exc:
            response=exc.response;code=None
            if response is not None:
                try:code=response.json().get('code')
                except (ValueError,AttributeError):pass
            if not isinstance(code,str) or not code.isalnum() or len(code)>16:code=None
            print(json.dumps(dict(backup='rpc_read_failed' if name=='psp_snapshot_fingerprints' else 'rpc_failed',
                rpc=name,http_status=response.status_code if response is not None else None,
                database_code=code,table=args.get('p_table'),ids_count=len(args.get('p_ids') or []))),flush=True)
            raise

    def measure(self, phase, table, function):
        self.check()
        start=time.monotonic(); calls=self.calls; seconds=self.seconds; size=self.bytes
        passed=False;reason=None
        try:
            result=function(); self.check(); passed=True
            return result
        except Exception as exc:
            reason=failure_code(exc)
            raise
        finally:
            elapsed=time.monotonic()-start
            print(json.dumps(dict(backup='timing',phase=phase,table=table,passed=passed,
                seconds=elapsed,http_seconds=self.seconds-seconds,calls=self.calls-calls,
                response_bytes=self.bytes-size,
                client_seconds=max(0,elapsed-(self.seconds-seconds)),
                **({'reason_code':reason} if reason else {}))),flush=True)

    def progress(self, table, done, total):
        self.check()
        print(json.dumps(dict(backup='progress',table=table,rows=done,total=total,
            calls=self.calls,response_bytes=self.bytes)),flush=True)
