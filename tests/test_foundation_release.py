from pathlib import Path
from copy import deepcopy
import foundation_shadow
from test_foundation_sync import registry


def test_shadow_audit_is_read_only_and_distinguishes_missing_from_deletion(monkeypatch):
    sample=registry();monkeypatch.setattr(foundation_shadow,'discover_registry',lambda _:deepcopy(sample))
    tables={'psp_cases':sample['cases'][:-1],'psp_documents':sample['documents']}
    report=foundation_shadow.inspect(lambda q:tables[q.split('?')[0]],None)
    assert report['writes'] is False and report['deletion_authorized'] is False
    assert report['cases']['status']=='partial'
    assert report['documents']['status']=='verified'
    assert len(report['changed_case_ids'])==1


def test_release_workflow_has_no_push_trigger_and_cannot_bypass_gates():
    text=Path('.github/workflows/foundation.yml').read_text(encoding='utf8')
    assert '  push:' not in text
    assert "github.ref == 'refs/heads/main'" in text
    assert "vars.PSP_FOUNDATION_ENABLED == 'true' && vars.PSP_PROCESSING_ENABLED == 'true'" in text
    assert 'group: parliament-data-sync' in text
    assert '--seconds 180 --max-jobs 100' in text
    assert 'sync_senate' not in text and 'run_sync.py' not in text


def test_regular_backup_packages_and_restores_exact_artifact_with_fixed_limit():
    text=Path('.github/workflows/backup.yml').read_text(encoding='utf8')
    assert 'scripts/package-backup.py' in text
    assert 'verify-daily-backup.mjs' in Path('scripts/package-backup.py').read_text(encoding='utf8')
    assert '200_000_000' in Path('scripts/package-backup.py').read_text(encoding='utf8')
