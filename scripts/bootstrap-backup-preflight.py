"""Restore an existing cloud backup locally; no production connection."""
from datetime import datetime,timezone
import hashlib,json,re,subprocess,sys,zipfile,time
from pathlib import Path


def main(run):
    if not re.fullmatch(r'\d+',run):raise ValueError('Invalid backup run')
    repo='example-org/open-chamber'
    call=lambda args:subprocess.check_output(['gh',*args],text=True)
    state=json.loads(call(['run','view',run,'--repo',repo,'--json','conclusion,headBranch,workflowName,createdAt']))
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(state['createdAt'].replace('Z','+00:00'))).total_seconds()
    if state['conclusion']!='success' or state['headBranch']!='main' or state['workflowName']!='Application backup' or not 0<=age<=86400:
        raise ValueError('No fresh successful main backup')
    download=Path('.backups/bootstrap-upload');target=Path('.backups/bootstrap-restore')
    if download.exists() or target.exists():raise ValueError('Refusing to reuse restore directory')
    call(['run','download',run,'--repo',repo,'--name','psp-application-'+run,'--dir',str(download)])
    archive=download/'application-backup.zip'
    with zipfile.ZipFile(archive) as z:
        for name in z.namelist():
            if not (target/name).resolve().is_relative_to(target.resolve()):raise ValueError('Unsafe archive member')
        z.extractall(target)
    subprocess.run(['node',str(target/'scripts/verify-daily-backup.mjs'),str(target)],check=True)
    print(json.dumps({'backup_run':run,'artifact_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'restore':'passed'}))


if __name__=='__main__':
    started=time.monotonic();passed=False
    try:
        main(sys.argv[1]);passed=True
    finally:
        # Measurement only; preserve the existing restore contract and exit status.
        try:
            path=Path('.sync-state/bulk-preflight-timing.json');path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(dict(seconds=time.monotonic()-started,passed=passed,
                category='preflight_backup_verification',includes='artifact download, checksums and isolated restore')))
        except OSError:
            print('Optional backup timing artifact unavailable',file=sys.stderr)
