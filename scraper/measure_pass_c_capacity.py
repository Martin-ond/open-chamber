"""One authorized read-only capacity capture; never invokes a processing RPC.

The operational lease is the only production mutation. One required snapshot
serves timing, exact serialization and offline projection. This is NOT a verified
backup: the backup's second consistency read/restore contract is not bypassed.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import time
import uuid
import zipfile
from datetime import datetime,timezone

from backup_application import serialized,digest,FOUNDATION
from bootstrap_io import MeasuredAPI
from heavy_reads import PASS_C_PAGE_SIZES
from run_bulk_pass import SNAPSHOT_PAGE_SIZES,measured_snapshot,PREFLIGHT_SECONDS
from run_bootstrap import save


class CaptureAPI(MeasuredAPI):
    deadline=None

    def request(self,method,path,**kwargs):
        if method!='GET' and path not in ('rpc/acquire_sync_lease','rpc/release_sync_lease'):
            raise ValueError('Capacity capture forbids processing and data writes')
        if self.deadline and time.monotonic()>self.deadline and path!='rpc/release_sync_lease':
            raise RuntimeError('Capacity capture shutdown reserve reached')
        return super().request(method,path,**kwargs)


def measurement(tables,at):
    payload=dict(format_version=1,schema_version=1,exported_at=at,
        scope='public application tables; excludes Auth, Storage, credentials and service configuration',
        consistency='two equal reads under sync lease; not a database transaction snapshot',
        tables=tables,table_sha256={t:digest(rows) for t,rows in tables.items()},foundation_schema=FOUNDATION)
    data=serialized(payload)
    return data,dict(raw_bytes=len(data),table_bytes={t:len(serialized(rows)) for t,rows in tables.items()},
        rows={t:len(rows) for t,rows in tables.items()},raw_sha256=hashlib.sha256(data).hexdigest(),
        verified_backup=False,consistency_reads=1)


def main():
    folder=Path('.sync-state/capacity');folder.mkdir(parents=True,exist_ok=True)
    report=dict(status='started',production_processing=False,psp_requests=0,tables=[])
    api=CaptureAPI(os.environ['SUPABASE_URL'].rstrip('/').removesuffix('/rest/v1'),
        os.environ['SUPABASE_SERVICE_ROLE_KEY'],page_sizes={**SNAPSHOT_PAGE_SIZES,**PASS_C_PAGE_SIZES})
    owner=str(uuid.uuid4());acquired=False
    try:
        if not api.rpc('acquire_sync_lease',{'p_owner':owner}):raise RuntimeError('Conflicting operational lease')
        acquired=True;started=time.monotonic();api.deadline=started+600
        tables=measured_snapshot(api,report['tables']);elapsed=time.monotonic()-started
        report.update(snapshot_seconds=elapsed,snapshot_requests=sum(t['calls'] for t in report['tables']),
            snapshot_http_seconds=sum(t['http_seconds'] for t in report['tables']),
            preflight_limit_seconds=PREFLIGHT_SECONDS,preflight_pass=elapsed<=PREFLIGHT_SECONDS,
            remaining_lease_seconds=720-elapsed)
    except Exception as exc:
        report.update(status='failed',error_type=type(exc).__name__)
        response=getattr(exc,'response',None)
        if response is not None:
            report['http_status']=response.status_code
            try:report['db_code']=response.json().get('code')
            except ValueError:pass
        raise
    finally:
        try:
            if acquired:
                api.rpc('release_sync_lease',{'p_owner':owner})
                report['lease_released']=True
        finally:save(folder/'report.json',report)
    # Local computation after release: does not spend lease time or DB egress.
    data,measure=measurement(tables,datetime.now(timezone.utc).isoformat())
    report.update(measure)
    (folder/'snapshot.json').write_bytes(data)
    # Match the package compression method; no packaging/backup guard is bypassed.
    with zipfile.ZipFile(folder/'capacity-capture.zip','w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('snapshot.json',data)
    report['compressed_snapshot_bytes']=(folder/'capacity-capture.zip').stat().st_size
    report['status']='measured';save(folder/'report.json',report)
    print(json.dumps(report,ensure_ascii=True))


if __name__=='__main__':main()
