from pathlib import Path
from pn_coverage import global_search_inventory, fetch_global_inventory

FIXTURES=Path(__file__).parent/'fixtures'
PAGES=[dict(url=f'https://www.psp.cz/sqw/sd.sqw?o=10&n={n}&k=3&ra=500&d=1',
            html=(FIXTURES/f'pn-global-20260928-page{n}.html').read_bytes()) for n in (1,2)]


def test_official_two_page_inventory_can_establish_absence():
    result=global_search_inventory(PAGES,first_page_confirmation=PAGES[0]['html'])
    assert result['complete'] and len(result['identities'])==732
    assert result['identities']['psp:10:sd:1435']=='psp:10:print:144'
    assert 'psp:10:print:311' not in result['identities'].values()
    assert sum(c=='psp:10:print:145' for c in result['identities'].values())==18


def test_truncated_pagination_cannot_establish_zero():
    assert not global_search_inventory(PAGES[:1],first_page_confirmation=PAGES[0]['html'])['complete']
    assert not global_search_inventory(PAGES[1:],first_page_confirmation=PAGES[1]['html'])['complete']


def test_snapshot_change_or_missing_confirmation_fails_closed():
    assert not global_search_inventory(PAGES)['complete']
    assert not global_search_inventory(PAGES,first_page_confirmation=PAGES[0]['html']+b'changed')['complete']


def test_scope_filter_or_different_period_rejected():
    pages=[{**PAGES[0],'url':PAGES[0]['url']+'&je_on=1'},PAGES[1]]
    assert not global_search_inventory(pages,first_page_confirmation=PAGES[0]['html'])['complete']
    assert not global_search_inventory(PAGES,period=9,first_page_confirmation=PAGES[0]['html'])['complete']


def test_bounded_fetch_enumerates_and_confirms_first_page():
    from types import SimpleNamespace
    calls=[]
    def fetch(url):
        calls.append(url)
        page=next(p for p in PAGES if p['url']==url)
        return SimpleNamespace(content=page['html'],url=url)
    result=fetch_global_inventory(fetch)
    assert result['complete'] and calls==[PAGES[0]['url'],PAGES[1]['url'],PAGES[0]['url']]
    assert not fetch_global_inventory(fetch,max_pages=1)['complete']
