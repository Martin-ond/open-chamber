import importlib.util
from pathlib import Path
import pytest
import backup_application

spec = importlib.util.spec_from_file_location('backup_packaging', Path('scripts/package-backup.py'))
packaging = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packaging)


@pytest.mark.parametrize('module', [backup_application, packaging])
def test_raw_size_boundaries_without_allocating_large_export(module, capsys):
    for size in [0, 30_000_001, 959_999_999]:
        module.check_backup_size(size)
        assert capsys.readouterr().out == ''
    for size in [960_000_000, 1_200_000_000]:
        module.check_backup_size(size)
        assert '::warning::' in capsys.readouterr().out
    with pytest.raises(ValueError, match='1200 MB temporary completion limit'):
        module.check_backup_size(1_200_000_001)


def test_backup_retention_stays_seven_days():
    workflow = Path('.github/workflows/backup.yml').read_text(encoding='utf8')
    assert 'retention-days: 7' in workflow
