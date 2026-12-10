"""Build one allowlisted ZIP, then restore its extracted bytes; no network or DB writes."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import traceback
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def check_backup_size(size):
    if size > 1_200_000_000:
        raise ValueError('Application backup exceeds 1200 MB temporary completion limit')
    if size >= 960_000_000:
        print(f'::warning::Application backup raw size {size} bytes exceeds warning threshold 960000000; temporary completion limit 1200000000')


def package(source, destination):
    source, destination = Path(source), Path(destination)
    if destination.exists():
        raise ValueError('Refusing to replace an existing artifact')
    data = (source / 'application.json').read_bytes()
    check_backup_size(len(data))
    payload = json.loads(data)
    supported = json.loads((ROOT / 'config/foundation-schema.json').read_text())
    foundation = payload.get('foundation_schema')
    if foundation is not None and foundation != supported:
        raise ValueError('Incomplete or unsupported foundation schema')
    names = ['application.json', 'schema.sql', 'migration.sql']
    if foundation:
        names += supported['migrations']
    manifest = json.loads((source / 'manifest.json').read_text())
    if set(manifest) != set(names):
        raise ValueError('Incomplete or unexpected manifest')
    for name in names:
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != manifest[name]:
            raise ValueError('Checksum mismatch')
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = ROOT / '.backups'
    staging.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='psp-package-', dir=staging) as temporary:
        archive = Path(temporary) / 'application-backup.zip'
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as out:
            for name in names + ['manifest.json']:
                out.write(source / name, name)
            for name in ['config/foundation-schema.json', 'scripts/verify-daily-backup.mjs', 'scripts/bounded-restore.mjs', 'scripts/stream-backup.mjs',
                         'package.json', 'package-lock.json']:
                out.write(ROOT / name, name)
            attachments = {}
            for name in supported['migrations']:
                attachment = 'foundation-migrations/' + name
                content = (ROOT / 'supabase/migrations' / name).read_bytes()
                attachments[attachment] = hashlib.sha256(content).hexdigest()
                out.writestr(attachment, content)
            out.writestr('migration-attachments.json', json.dumps(attachments, sort_keys=True))
            out.writestr('RESTORE.txt', 'Application data only; excludes Auth accounts, Storage and service configuration.\n'
                         'Extract into an isolated directory. Install Node.js, then run npm ci --ignore-scripts.\n'
                         'Run node scripts/verify-daily-backup.mjs . for an isolated PGlite restore.\n'
                         'SQL order: schema.sql, migration.sql, then foundation_schema.migrations from application.json.\n'
                         'foundation-migrations/ contains reviewed migration attachments, NOT applied to a legacy restore.\n'
                         'This verifier never restores to production. Auth IDs are placeholders, not restored accounts.\n')
        extracted = Path(temporary) / 'extracted'
        with zipfile.ZipFile(archive) as incoming:
            incoming.extractall(extracted)
        # Execute the bundled verifier. Node finds already installed dependencies in ROOT;
        # no data, SQL, config or verifier is borrowed from the export directory.
        result = subprocess.run(['node', str(extracted / 'scripts/verify-daily-backup.mjs'), str(extracted)],
                                cwd=extracted, capture_output=True, text=True)
        if result.returncode:
            # Forward only the verifier's structured diagnostic, never raw subprocess output.
            for line in result.stderr.splitlines():
                try:
                    diagnostic = json.loads(line)
                except ValueError:
                    continue
                if isinstance(diagnostic, dict) and diagnostic.get('restore') == 'failed':
                    print(json.dumps({key: diagnostic[key] for key in
                        ('restore', 'stage', 'error_type', 'sqlstate', 'constraint', 'stack_frames')
                        if key in diagnostic}), file=sys.stderr)
            raise ValueError('Packaged artifact restore failed')
        shutil.copyfile(archive, destination)
        print(result.stdout.strip())
        print(json.dumps({'artifact_sha256': hashlib.sha256(destination.read_bytes()).hexdigest()}))


if __name__ == '__main__':
    try:
        package(sys.argv[1], sys.argv[2])
    except Exception as error:
        print(json.dumps({'packaging': 'failed', 'error_type': type(error).__name__,
            'stack_frames': [{'file': frame.filename, 'function': frame.name, 'line': frame.lineno}
                             for frame in traceback.extract_tb(error.__traceback__)]}))
        raise SystemExit(1)
