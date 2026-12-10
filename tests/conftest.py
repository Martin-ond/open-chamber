import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).parents[1]/'scraper'))


@pytest.fixture(autouse=True)
def isolated_io(monkeypatch,tmp_path):
    import requests
    import runtime
    # Each test is an independent invocation, not one 480s sync spanning a suite.
    monkeypatch.setattr(runtime,'_started',runtime.time.monotonic())
    monkeypatch.setattr(runtime,'_last_source_request',0)
    monkeypatch.setenv('SYNC_STATE_DIR',str(tmp_path))
    monkeypatch.setenv('SOURCE_TRANSPORT','requests')
    def prohibited(*args,**kwargs):raise AssertionError('Tests must not use external HTTP or production data')
    monkeypatch.setattr(requests.sessions.Session,'request',prohibited)
    runtime._snapshots.clear();runtime._requests=0
    runtime._fetch_failures.clear()
    runtime._failure_reports=0
    runtime._host_failures.clear()
    runtime._host_opened.clear();runtime._host_probed.clear()
    for key in runtime.STATS:runtime.STATS[key]=0
