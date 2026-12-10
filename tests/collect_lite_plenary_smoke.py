"""Exercise the collect-lite plenary path with only its production dependencies."""

from datetime import datetime
from importlib.util import find_spec
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo


def main():
    for package in ('docx', 'pypdf', 'lxml'):
        assert find_spec(package) is None, f'Smoke environment unexpectedly has {package}'
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scraper'))
    import run_sync
    import runtime
    from short_collect import choose_handoff, collect_plenary
    from short_handoff import publication_heading
    from sync_foundation import continue_pn

    assert publication_heading('<h1>Sněmovní tisk 300 “Předloha”</h1>', '300')
    assert choose_handoff({'archive_pending': {}, 'publication_pending': {}}, set()) is None
    assert continue_pn('https://example.invalid','offline',{},0,admission_only=True,targets=set())['admitted']==0

    case = 'psp:10:print:300'
    index = 'https://www.psp.cz/eknih/2025ps/stenprot/039schuz/index.htm'
    votes = 'https://www.psp.cz/sqw/phlasa.sqw?o=10&s=39'
    pages = {
        index: '<main><h1>39. schůze</h1><b>1. <a href="/sqw/historie.sqw?o=10&t=300">'
               'Změna zákoníku práce /sněmovní tisk 300/</a> – třetí čtení</b>'
               '<a href="39-1.html#q1">Projednávání (9. prosince 2026)</a></main>',
        votes: '<h1>Hlasování / 39. schůze</h1>',
    }
    fetched = []
    calls = []
    task = None

    def read(_api, _key, query, *, count_scoped):
        assert count_scoped
        if query.startswith('events?'):
            return [{'id': 'psp:plenary:10:39', 'event_date': '2026-12-09',
                     'event_time': '09:00', 'status': 'active'}]
        assert query == 'psp_cases?select=id&id=eq.' + case + '&limit=1', query
        return [{'id': case}]

    def fetch(url, *, timeout):
        fetched.append(url)
        html = pages[url]
        return SimpleNamespace(url=url, text=html, content=html.encode(), raise_for_status=lambda: None)

    def rpc(_api, _key, name, args):
        nonlocal task
        calls.append(name)
        if name == 'psp_apply_discovery':
            task, = args['p_payload']['psp_processing_jobs']
            return 1
        if name == 'psp_claim_scoped_job':
            assert args['p_ids'] == [task['id']]
            return [{**task, 'lease_owner': args['p_owner']}]
        assert name == 'psp_apply_processing_v2', name
        event, = args['p_payload']['psp_parliamentary_events']
        assert event['change_type'] == 'plenary_proceeding'
        assert args['p_payload']['psp_event_cases'] == [{'event_id': event['id'], 'case_id': case}]
        assert args['p_payload']['psp_source_links']
        return True

    report = {'checkpoint': {}, 'unverified': {}}
    now = datetime(2026, 12, 9, 13, 15, tzinfo=ZoneInfo('Europe/Prague'))
    with (patch('socket.getaddrinfo', side_effect=AssertionError('Unexpected network request')),
          patch.object(runtime, 'get_all', side_effect=read),
          patch.object(runtime, 'source_get', side_effect=fetch),
          patch.object(run_sync, 'rpc', side_effect=rpc)):
        assert collect_plenary('https://example.invalid', 'offline', now, report)
    assert fetched == [index, votes], fetched
    assert calls == ['psp_apply_discovery', 'psp_claim_scoped_job', 'psp_apply_processing_v2'], calls
    assert report['feed'] == {'status': 'SCOPED', 'canonical_plenary_events': 1}, report
    assert report['plenary']['unfinished'] == 1, report
    print('Collect-lite plenary import, polling, publication and checkpoint passed')


if __name__ == '__main__':
    main()
