import runpy
from pathlib import Path

render=runpy.run_path(str(Path(__file__).parents[1]/'scripts/bulk-summary.py'))['render']


def test_missing_audit_is_not_success():
    text=render({}, {})
    assert 'UNVERIFIED' in text and 'NOT VERIFIED / FAILED' in text


def test_counts_restore_and_no_source_leak():
    report={'windows':[{'after':{'acquired':44,'awaiting_acquisition':['d']},'integrity':{'preserved':True}}],
            'exceptions':[{'reason':'secret source text'}], 'runtime_seconds':2.123,'psp_requests':4}
    text=render(report,{'restore':'passed','restored_rows':{'one':10,'two':20}})
    assert '| Acquired | 44 |' in text and '| Restored rows | 30 |' in text
    assert 'secret source text' not in text and '| Integrity | PASS |' in text


def test_incomplete_last_window_not_verified():
    assert '| Integrity | PASS |' not in render({'windows':[{'integrity':{'ok':True}},{}]}, {})
