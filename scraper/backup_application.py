"""Export application tables only; no Auth, Storage, credentials or production restore."""
import hashlib
import json
import os
import shutil
import uuid
import time
from datetime import datetime, timezone
from pathlib import Path
from contextlib import nullcontext
from runtime import get_all
from run_sync import rpc
import requests
from runtime import headers
from rpc_response import cleanup

TABLES={
    'events':'id','allowed_users':'email','category_rules':'name',
    'agenda_items':'id','legislative_prints':'id','amendments':'id',
    'committee_documents':'id',
    'event_watch_state':'event_id','monitor_alerts':'id','people':'id',
    'item_annotations':'item_id','item_people':'item_id,person_id,role','sync_runs':'id',
}
FOUNDATION=json.loads((Path(__file__).resolve().parents[1]/'config/foundation-schema.json').read_text(encoding='utf8'))


def foundation_available(api,key):
    response=requests.get(api+'/rest/v1/psp_cases?select=id&limit=0',headers=headers(key),timeout=30)
    if response.status_code==404 and response.json().get('code')=='PGRST205':
        if os.getenv('PSP_FOUNDATION_ENABLED')=='true':
            raise RuntimeError('Foundation enabled but schema unavailable')
        return False
    response.raise_for_status()
    return True

def serialized(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')

def digest(value):return hashlib.sha256(serialized(value)).hexdigest()


def check_backup_size(size):
    if size > 1_200_000_000:
        raise ValueError('Application backup exceeds 1200 MB temporary completion limit')
    if size >= 960_000_000:
        print(f'::warning::Application backup raw size {size} bytes exceeds warning threshold 960000000; temporary completion limit 1200000000')


def read_table(api,key,name,order,phase,read=None):
    # Heavy PN audit metadata must not be serialized in a single 500-row query.
    options={'page_size':50} if name=='psp_amendments' else {}
    try:
        return (read or get_all)(api,key,f'{name}?select=*&order={order}',**options)
    except requests.HTTPError as exc:
        response=exc.response
        code=None
        if response is not None:
            try:code=response.json().get('code')
            except (ValueError,AttributeError):pass
        # Whitelisted scalars only: never log headers, error bodies or rows.
        if not isinstance(code,str) or not code.isalnum() or len(code)>16:code=None
        print(json.dumps({'backup':'db_read_failed','phase':phase,'table':name,
            'endpoint':'/rest/v1/'+name,'page_size':options.get('page_size',500),
            'http_status':response.status_code if response is not None else None,
            'error_type':'HTTPError','database_code':code}))
        raise


HEAVY_TABLES = {'psp_amendments', 'psp_document_versions'}


def heavy_export(api, key, name, *, call=None, read=None, progress=None, parallel=None):
    """Export complete rows with server receipts from the SAME RPC observation.

    Enumerate identity only first; the final full-membership hash pass detects
    insertions/removals/changes. No locally emulated Postgres JSON serialization.
    """
    call=call or rpc; read=read or get_all
    ids = [r['id'] for r in read(api, key, f'{name}?select=id&order=id')]
    if len(ids) != len(set(ids)): raise ValueError('Duplicate backup identity')
    rows, known = [], {}
    groups=[ids[offset:offset+2] for offset in range(0,len(ids),2)]
    def fetch(group,call):
        try:
            page = call(api, key, 'psp_snapshot_fingerprints',
                        dict(p_table=name, p_ids=group, p_limit=2, p_full=True))
        except requests.HTTPError as exc:
            response=exc.response
            # Read-only RPC only. One bounded subdivision, never a write retry
            # or an omitted row. A single-row failure remains a hard STOP.
            if len(group)!=2 or response is None or response.status_code not in (500,502,503,504):raise
            pages=[call(api,key,'psp_snapshot_fingerprints',
                        dict(p_table=name,p_ids=[identity],p_limit=1,p_full=True)) for identity in group]
            for item,identity in zip(pages,group):
                validate_page(item,name)
                if (not item['complete'] or item['next'] is not None or item['total']!=1
                        or len(item['rows'])!=1 or item['rows'][0]['id']!=identity):
                    raise RuntimeError('Incomplete subdivided backup receipt')
            page=dict(contract=1,table=name,complete=True,next=None,total=2,
                      rows=[item['rows'][0] for item in pages])
        return page
    reader=parallel(groups,fetch) if parallel else nullcontext((group,fetch(group,call)) for group in groups)
    with reader as pages:
        for group,page in pages:
            validate_page(page, name)
            if not page['complete'] or page['next'] is not None or page['total'] != len(group):
                raise RuntimeError('Incomplete full backup receipt')
            entries = page['rows']
            if len(entries) != len(group) or {r['id'] for r in entries} != set(group):
                raise RuntimeError('Backup receipt membership mismatch')
            mapped = {r['id']: r for r in entries}
            for identity in group:
                receipt = mapped[identity]
                if receipt['full_row']['id'] != identity:
                    raise RuntimeError('Backup row identity mismatch')
                rows.append(receipt['full_row']); known[identity] = receipt['row_hash']
            if progress and (len(rows)%50==0 or len(rows)==len(ids)):progress(name,len(rows),len(ids))
    return rows, known


def validate_page(page, name):
    import re
    if page.get('contract') != 1 or page.get('table') != name:
        raise ValueError('Backup fingerprint contract mismatch')
    if type(page.get('total')) is not int or type(page.get('complete')) is not bool:
        raise ValueError('Invalid backup fingerprint inventory')
    for row in page['rows']:
        if not re.fullmatch('[0-9a-f]{64}', row.get('row_hash', '')):
            raise ValueError('Invalid backup row fingerprint')


def verify_heavy(api, key, name, known, *, call=None):
    """Full server-enumerated second read; unchanged bodies stay server-side."""
    call=call or rpc; cursor = None; seen = set()
    while True:
        hashes = {k: known[k] for k in sorted(known) if cursor is None or k > cursor}
        hashes = dict(list(hashes.items())[:32])
        page = call(api, key, 'psp_snapshot_fingerprints',
                   dict(p_table=name, p_after=cursor, p_limit=32, p_known=hashes))
        validate_page(page, name)
        if page['total'] != len(known): raise RuntimeError('Data changed during backup; membership')
        last = cursor
        for receipt in page['rows']:
            identity = receipt['id']
            if identity in seen or (last is not None and identity <= last):
                raise RuntimeError('Invalid backup fingerprint order')
            if known.get(identity) != receipt['row_hash']:
                raise RuntimeError('Data changed during backup; row fingerprint')
            seen.add(identity); last = identity
        if page['complete']:
            if page['next'] is not None or seen != set(known):
                raise RuntimeError('Incomplete backup fingerprint inventory')
            return
        if not page['rows'] or page['next'] != last:
            raise RuntimeError('Invalid backup fingerprint continuation')
        cursor = last

def export(folder, transport=None):
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    call=(lambda api,key,name,args:transport.rpc(name,args)) if transport else rpc
    read=transport.rows if transport else None
    measure=transport.measure if transport else (lambda phase,table,fn:fn())
    check=transport.check if transport else (lambda:None)
    if call(api,key,'monitor_schema_version',{})!=1:raise ValueError('Unsupported backup schema')
    owner=str(uuid.uuid4())
    acquired=time.monotonic()
    if not call(api,key,'acquire_sync_lease',{'p_owner':owner}):raise RuntimeError('Sync lease busy; no backup published')
    if transport:transport.start_lease(acquired)
    try:
        foundation=foundation_available(api,key)
        selected={**TABLES,**(FOUNDATION['tables'] if foundation else {})}
        tables={}; receipts={}
        for name,order in selected.items():
            if name in HEAVY_TABLES:
                tables[name],receipts[name]=measure('export',name,lambda:heavy_export(api,key,name,
                    call=call,read=read,progress=transport.progress if transport else None,
                    parallel=transport.full_read_batches if transport else None))
            else: tables[name]=measure('export',name,lambda:read_table(api,key,name,order,'export',read=read))
        fingerprints={name:measure('local_checksum',name,lambda:digest(rows)) for name,rows in tables.items()}
        for name,order in reversed(list(selected.items())):
            if name in receipts:
                measure('consistency_verification',name,lambda:verify_heavy(api,key,name,receipts[name],call=call))
                continue
            if fingerprints[name]!=measure('consistency_verification',name,lambda:digest(read_table(api,key,name,order,'consistency_verification',read=read))):
                raise RuntimeError('Data changed during backup; no backup published')
        payload={'format_version':2,'schema_version':1,'exported_at':datetime.now(timezone.utc).isoformat(),
            'scope':'thematic application tables; excludes Auth, Storage, credentials and service configuration',
            'consistency':'two equal reads under sync lease; heavy full-row RPC receipts compared with second server-side SHA256 pass; not a database transaction snapshot',
            'tables':tables,'table_sha256':fingerprints}
        if foundation:
            payload['foundation_schema']=FOUNDATION
        data=measure('serialization','all',lambda:serialized(payload))
        print(json.dumps({'backup':'export_measured','raw_bytes':len(data),
            'table_bytes':{name:len(serialized(rows)) for name,rows in tables.items()}}))
        check_backup_size(len(data))
        check()
        folder=Path(folder)
        folder.mkdir(parents=True,exist_ok=False)
        (folder/'application.json').write_bytes(data)
        shutil.copyfile('supabase/production_schema_snapshot.sql',folder/'schema.sql')
        shutil.copyfile('supabase/migrations/20260917210807_safe_incremental_sync.sql',folder/'migration.sql')
        files=['application.json','schema.sql','migration.sql']
        if foundation:
            for filename in FOUNDATION['migrations']:
                shutil.copyfile(Path('supabase/migrations')/filename,folder/filename)
                files.append(filename)
        manifest={name:hashlib.sha256((folder/name).read_bytes()).hexdigest() for name in files}
        (folder/'manifest.json').write_bytes(serialized(manifest))
        check()
        print(json.dumps({'exported_rows':{k:len(v) for k,v in tables.items()},'bytes':len(data)}))
    finally:cleanup('release_sync_lease',lambda:call(api,key,'release_sync_lease',{'p_owner':owner}))

if __name__=='__main__':
    try:
        from backup_transport import BackupTransport,failure_code
        with requests.Session() as session:
            transport=BackupTransport(os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1',''),
                                      os.environ['SUPABASE_SERVICE_ROLE_KEY'],session=session)
            export('.backups/daily',transport)
    except Exception as exc:
        # HTTP exception details or assertion values must never leak backup rows/credentials.
        print(json.dumps({'backup':'failed','error_type':type(exc).__name__,
                          'reason_code':failure_code(exc) if 'failure_code' in locals() else 'UNCLASSIFIED'}))
        raise SystemExit(1)
