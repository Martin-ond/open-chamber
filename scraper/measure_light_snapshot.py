"""One before/after read-only lease; never starts a processing job."""
import json
import os
from pathlib import Path
import time
import uuid
from bootstrap_io import MeasuredAPI
from light_snapshot import capture,verify,processing_view,full_row
from result_work import manifest
from result_maintenance import summary
from run_bootstrap import save
from run_bulk_pass import SNAPSHOT_PAGE_SIZES


def heavy_targets(snapshot, plan):
    """Largest runnable case, plus largest rows in the next two cases; no case IDs."""
    docs={d["id"]:d["case_id"] for d in snapshot["psp_documents"]}
    active={j.get("case_id") or docs.get(j.get("document_id")) for j in plan["runnable"]}
    groups={}
    for r in snapshot.receipts["psp_amendments"].values():
        case=r["projection"]["case_id"]
        if case in active:groups.setdefault(case,[]).append(r)
    weight=lambda r:len(json.dumps(r["projection"]).encode())+len(r.get("audit_entries",{}))*1024
    ranked=sorted(groups,key=lambda c:sum(weight(r) for r in groups[c]),reverse=True)
    if not ranked:return [],[]
    selected=list(groups[ranked[0]])
    selected += [max(groups[c],key=weight) for c in ranked[1:3]]
    return selected,[dict(case_id=c,pn_count=len(groups[c]),selected=sum(r["projection"]["case_id"]==c for r in selected)) for c in ranked[:3]]



class ReadOnlyAPI(MeasuredAPI):
    deadline=None
    def request(self,method,path,**kwargs):
        if method!='GET' and path not in ('rpc/acquire_sync_lease','rpc/release_sync_lease','rpc/psp_snapshot_fingerprints'):
            raise ValueError('Read-only snapshot measurement forbids processing')
        if self.deadline and time.monotonic()>self.deadline and path!='rpc/release_sync_lease':
            raise RuntimeError('Snapshot measurement lease reserve')
        return super().request(method,path,**kwargs)


def main():
    api=ReadOnlyAPI(os.environ['SUPABASE_URL'].rstrip('/').removesuffix('/rest/v1'),
        os.environ['SUPABASE_SERVICE_ROLE_KEY'],page_sizes=SNAPSHOT_PAGE_SIZES)
    report={'production_processing':False,'psp_requests':0,'status':'started'}
    path=Path('.sync-state/capacity/light-report.json');owner=str(uuid.uuid4());acquired=False
    campaign=json.loads(Path('config/bootstrap-approved-20260928.json').read_text())
    started=time.monotonic()
    try:
        if not api.rpc('acquire_sync_lease',{'p_owner':owner}):raise RuntimeError('Lease busy')
        acquired=True;api.deadline=started+600
        before=capture(api);report['before']=before.metrics
        # Same pure manifest logic, with deferred targeted content hydration.
        pstart=time.monotonic();pbytes=api.bytes;pcalls=api.calls;pwire=api.wire_bytes;pwirecalls=api.wire_measured_calls
        from datetime import datetime,timezone
        plan=manifest(processing_view(before,api),campaign,datetime.now(timezone.utc).isoformat())
        report['manifest_read_only']=dict(seconds=time.monotonic()-pstart,bytes=api.bytes-pbytes,calls=api.calls-pcalls,
            wire_bytes=(api.wire_bytes-pwire) if api.wire_measured_calls-pwirecalls==api.calls-pcalls else None,
            runnable=len(plan['runnable']),cases=len({j.get('case_id') or next((d['case_id'] for d in before['psp_documents'] if d['id']==j.get('document_id')),None) for j in plan['runnable']}),gaps=plan['gaps'])
        after=capture(api,before);report['after']=after.metrics
        astart=time.monotonic();report['integrity']=verify(before,after,campaign)
        if any(before.receipts[t]!=after.receipts[t] for t in before.receipts):
            raise RuntimeError('Unexpected change during no-processing measurement')
        report['guard_seconds']=time.monotonic()-astart
        # Read-only representative replay: all PN of the largest runnable case,
        # plus the largest PN in two other heavy cases. Never mutates receipts.
        targets,selected_cases=heavy_targets(after,plan)
        tstart=time.monotonic();tbytes=api.bytes;tcalls=api.calls
        timings=[]
        for receipt in targets:
            one=time.monotonic();size=api.bytes
            full_row(api,'psp_amendments',receipt)
            timings.append(dict(id=receipt['id'],seconds=time.monotonic()-one,bytes=api.bytes-size))
        report['targeted_read_probe']=dict(cases=selected_cases,rows=timings,
            seconds=time.monotonic()-tstart,bytes=api.bytes-tbytes,calls=api.calls-tcalls,
            receipt_matched=True,production_mutation=False)
        astart=time.monotonic();report['integrity']=verify(before,after,campaign)
        report['guard_seconds']=time.monotonic()-astart
        report['snapshot_pair_bytes']=sum(m['bytes'] for side in ('before','after') for m in report[side])
        measured_wire=[m['wire_bytes'] for side in ('before','after') for m in report[side]]
        report['snapshot_pair_wire_bytes']=sum(measured_wire) if all(v is not None for v in measured_wire) else None
        report['four_window_snapshot_bytes']=report['snapshot_pair_bytes']*4
        report['preflight_seconds']=sum(m['seconds'] for m in before.metrics)
        report['audit_snapshot_seconds']=sum(m['seconds'] for m in after.metrics)
        report['worst_case_lease_seconds']=360+150+report['audit_snapshot_seconds']+max(30,report['guard_seconds'])
        report['remaining_lease_seconds']=720-(time.monotonic()-started)
        report['measured_deadline_margin']=660-(time.monotonic()-started)
        report['capacity_pass']=report['preflight_seconds']<=120 and report['measured_deadline_margin']>=90
        report['status']='measured'
    except Exception as exc:
        report['status']='failed';report['error']=str(exc)[:400]
        response=getattr(exc,'response',None)
        if response is not None:
            report['http_status']=response.status_code
            try:report['db_error']=response.json()
            except ValueError:pass
        raise
    finally:
        try:
            if acquired:api.rpc('release_sync_lease',{'p_owner':owner});report['lease_released']=True
        finally:
            report['total_seconds']=time.monotonic()-started;save(path,report)


if __name__=='__main__':main()
