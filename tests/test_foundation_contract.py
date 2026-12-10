"""Validate source fixtures now; scope behavior is exercised by foundation models later.

No network or DB writes. Scope inputs are explicitly synthetic.
"""
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from sync_committee_watch import amendment_catalog
from source_html import document_links


FIXTURES = Path(__file__).parent / 'fixtures'
FOUNDATION = FIXTURES / 'foundation'


def test_official_fixture_manifest_matches_bytes_and_provenance():
    entries = json.loads((FOUNDATION / 'manifest.json').read_text(encoding='utf8'))
    assert len(entries) == 5
    for entry in entries:
        path = FOUNDATION / entry['file']
        assert entry['hash_normalization'] == 'UTF-8 with LF line endings'
        assert hashlib.sha256(path.read_text(encoding='utf8').encode('utf8')).hexdigest() == entry['sha256']
        assert urlparse(entry['source_url']).hostname in {'www.psp.cz', 'public.psp.cz'}
        assert entry['transformation']
        if entry['kind'] == 'official_snapshot':
            assert entry['captured_at'] and entry['raw_sha256']
        else:
            assert entry['kind'] == 'reused_official_snapshot'
            assert entry['captured_at'] is None  # Do not invent the original capture time.


def test_history_distinguishes_collected_document_from_individual_sd():
    html = (FIXTURES / 'print145.html').read_text(encoding='utf8')
    catalog = amendment_catalog(html, 'https://www.psp.cz/')
    assert len(catalog) == 18
    assert '1415' in catalog and '145/3' not in catalog
    links = document_links(html, 'https://www.psp.cz/sqw/historie.sqw?o=10&t=145')
    suffixes = set()
    for _, url, _ in links:
        q = {k.lower(): v for k, v in parse_qs(urlparse(url).query).items()}
        if q.get('ct') == ['145'] and q.get('ct1'):
            suffixes.add(q['ct1'][0])
    assert suffixes == {'0', '1', '2', '3', '4'}


def test_publications_fixture_has_real_pagination_and_distinct_document_types():
    pages = [BeautifulSoup((FOUNDATION / f'publications-page{n}.html').read_text(encoding='utf8'), 'html.parser') for n in (1, 2)]
    for n, page in enumerate(pages, 1):
        text = page.get_text(' ', strip=True)
        assert f'{n}. strana, celkem stran: 5' in text
        assert '82 tisků' in text
        assert len([a for a in page.find_all('a', href=True) if 'tiskt.sqw' in a['href']]) == 20
    assert 'Pozměňovací a jiné návrhy' in pages[0].get_text()
    assert 'Usnesení garančního výboru' in pages[0].get_text()
    assert 'Zákon od prezidenta' in pages[1].get_text()
    # These two real pages are intentionally NOT a complete 82-document scope.
    assert 20 * len(pages) < 82


def test_synthetic_contract_examples_cover_independent_activation_signals():
    data = json.loads((FOUNDATION / 'scope_cases.json').read_text(encoding='utf8'))
    assert data['kind'] == 'synthetic_contract_cases'
    assert data['coverage_start'] == '2026-09-01'
    cases = data['cases']
    assert len({c['name'] for c in cases}) == len(cases)
    signals = {c['activity'][0]['kind'] for c in cases if c['activity'] and c['expected'] == 'active'}
    assert signals == {'publication', 'document', 'amendment', 'agenda', 'parliamentary_event', 'source_change'}
    assert {c['expected'] for c in cases} == {'active', 'metadata_only', 'needs_verification'}
