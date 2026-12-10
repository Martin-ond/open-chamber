import json
from pathlib import Path

import yaml

from run_sync import _main, public_summary


WORKFLOWS = Path(__file__).parents[1] / '.github/workflows'


def workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(encoding='utf-8'), Loader=yaml.BaseLoader)


def test_public_summary_exports_only_allowlisted_status_and_counts(tmp_path, monkeypatch):
    record = {
        'operational_status': 'PARTIAL',
        'error_message': 'synthetic private detail',
        'stats': {
            'requests': 7,
            'request_errors': 2,
            'diagnostics': {'details': 'synthetic private detail'},
            'stages': [{'stage': 'sync_changes', 'feed': {'status': 'COMPLETE'}}],
        },
    }
    summary = tmp_path / 'summary'
    (tmp_path / 'last-run.json').write_text(json.dumps(record), encoding='utf-8')
    monkeypatch.setenv('SYNC_STATE_DIR', str(tmp_path))
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    assert _main(['--public-summary']) == 0
    assert summary.read_text(encoding='utf-8').splitlines() == [
        '## PSP sync: PARTIAL',
        '- Logical source requests: 7',
        '- Source request errors: 2',
        '- Change feed: COMPLETE',
    ]
    assert public_summary({'operational_status':'arbitrary text','stats':{'requests':'arbitrary text'}}) == '## PSP sync: UNVERIFIED\n'


def test_public_forks_cannot_reach_secret_jobs_or_upload_operation_details():
    regular = workflow('sync.yml')
    assert set(regular['on']) == {'schedule','workflow_dispatch'}
    sync = regular['jobs']['sync']
    assert "github.repository_id == vars.OPEN_CHAMBER_INSTALLATION_REPOSITORY_ID" in sync['if']
    steps = {step.get('name'):step for step in sync['steps'] if 'name' in step}
    assert steps['Preserve regular sync diagnostics']['if'] == 'always() && github.event.repository.private'
    assert '--public-summary' in steps['Run summary']['run']
    assert 'private-sync.log' in steps['Bounded pipeline']['run']
    assert steps['Persistent safety verdict']['run'] == 'python scraper/run_sync.py --safety-verdict'
    ci = workflow('test.yml')
    assert ci['permissions'] == {'contents':'read'}
    assert ci['jobs']['test']['steps'][0]['with']['persist-credentials'] == 'false'
    assert 'secrets.' not in json.dumps(ci['jobs']['test'])
    for name in ('test.yml','foundation.yml','backup.yml','historical-content.yml','pass-c-continuation.yml'):
        for job in workflow(name)['jobs'].values():
            if any('upload-artifact' in step.get('uses','') or 'secrets.' in json.dumps(step) for step in job['steps']):
                assert 'github.event.repository.private' in job['if']
