from pathlib import Path
from types import SimpleNamespace
import pytest
from psp_publications import parse_page,discover_publications
import requests
from copy import deepcopy

BASE=Path(__file__).parent/'fixtures/foundation'
PAGE1=(BASE/'publications-page1.html').read_text(encoding='utf8')
PAGE2=(BASE/'publications-page2.html').read_text(encoding='utf8')
CURRENT=(BASE/'publications-current-20261101.html').read_text(encoding='utf8')


def test_nine_current_base_prints_have_official_type_and_history_without_changing_document_hashes():
    from psp_registry import metadata_hash
    page=parse_page(CURRENT)
    for no in range(347,356):
        identity='psp:10:print:'+str(no)
        hint=page['case_hints'][identity]
        assert hint['history_url']=='https://www.psp.cz/sqw/historie.sqw?o=10&t='+str(no)
        assert hint['psp_type']==('Písemná interpelace' if no<=353 else 'Vládní návrh zákona')
        doc=next(d for d in page['documents'] if d['id']==hint['document_id'])
        assert 'history_url' not in doc['source_metadata']
        assert doc['metadata_hash']==metadata_hash({k:v for k,v in doc.items() if k!='metadata_hash'})
    assert 'psp:10:print:231' not in page['case_hints'] # A committee annex is not a bill type.


@pytest.mark.parametrize('bad',[
    'historie.sqw?o=9&amp;T=347','historie.sqw?o=10&amp;T=999',
    'https://other.invalid/sqw/historie.sqw?o=10&amp;T=347'])
def test_publication_history_links_require_matching_chamber_period_and_print(bad):
    altered=CURRENT.replace('historie.sqw?o=10&T=347',bad)
    assert altered!=CURRENT
    with pytest.raises(ValueError):parse_page(altered)


@pytest.mark.parametrize('error',[requests.Timeout('secret-must-not-appear'),
    requests.ConnectionError('unavailable'),RuntimeError('Source request/time budget exhausted; resume next run')])
def test_head_failure_preserves_cursor_without_claiming_empty_or_complete(error):
    checkpoint={'next_url':'https://www.psp.cz/sqw/tisky.sqw?o=10&tx=1&str=3',
                'seen_ids':['known-document'],'fingerprint':'known'}
    original=deepcopy(checkpoint)
    def fetch(_):raise error
    result=discover_publications(fetch,checkpoint)
    assert result['checkpoint']==original and checkpoint==original
    assert result['documents']==[] and result['expected_count'] is None
    assert result['source_complete'] is False and result['head_unavailable'] is True
    assert result['technical_error'] is False
    assert 'secret-must-not-appear' not in repr(result)


def test_http_failure_retains_status_and_first_page_parser_error_is_not_hidden():
    response=requests.Response();response.status_code=503
    def fetch(_):raise requests.HTTPError('private-message',response=response)
    result=discover_publications(fetch)
    assert result['failure']['http_status']==503
    with pytest.raises(ValueError,match='paging contract'):
        discover_publications(lambda _:SimpleNamespace(text='<main>broken</main>'))


def test_actual_page_types_and_publication_dates_are_not_action_dates():
    page=parse_page(PAGE1)
    assert (page['total'],page['pages'],page['page'])==(82,5,1)
    assert len(page['documents'])==20
    docs={d['full_reference']:d for d in page['documents']}
    assert docs['58/2']['category']=='proposals'
    assert docs['58/2']['document_kind']=='print_document'
    assert docs['311/0']['category']=='new_print'
    assert docs['246/3']['category']=='positions'
    assert docs['246/3']['published_on']=='2026-09-18'
    assert 'occurred_at' not in docs['246/3']
    assert any(d['category']=='other' for d in parse_page(PAGE2)['documents'])


def test_invalid_request_configuration_remains_technical_failure():
    def fetch(_):raise requests.exceptions.InvalidURL('invalid source configuration')
    with pytest.raises(requests.exceptions.InvalidURL):
        discover_publications(fetch)


def test_bounded_pass_keeps_next_page_and_complete_identity_set():
    result=discover_publications(lambda url:SimpleNamespace(text=PAGE1 if 'str=' not in url else PAGE2),max_pages=2)
    assert len(result['documents'])==40 and len(result['observed_ids'])==40
    assert result['source_complete'] is False and 'str=3' in result['checkpoint']['next_url']


def test_middle_fetch_failure_preserves_page_and_does_not_confirm_empty_source():
    def fetch(url):
        if 'str=' in url:raise TimeoutError('synthetic failure')
        return SimpleNamespace(text=PAGE1)
    result=discover_publications(fetch)
    assert len(result['documents'])==20 and result['error']=='TimeoutError'
    assert 'str=2' in result['checkpoint']['next_url']
    assert result['source_complete'] is False


@pytest.mark.parametrize('error,technical',[
    (RuntimeError('Source request/time budget exhausted; resume next run'),False),
    (ValueError('Publication index moved during scan'),False),
    (ValueError('Missing PN identity'),True),(KeyError('unexpected parser bug'),True)])
def test_publication_reporting_preserves_checkpoint_and_marks_technical_errors(error,technical):
    def fetch(url):
        if 'str=' in url:raise error
        return SimpleNamespace(text=PAGE1)
    result=discover_publications(fetch)
    assert result['technical_error']==technical
    assert len(result['documents'])==20 and 'str=2' in result['checkpoint']['next_url']
    assert result['source_complete'] is False


def test_shifted_or_repeated_page_cannot_complete_coverage():
    result=discover_publications(lambda _:SimpleNamespace(text=PAGE1))
    assert result['source_complete'] is False and result['error']=='ValueError'


def test_changed_head_restarts_old_cursor_without_discarding_source_rows():
    stale={'fingerprint':'old','next_url':'https://www.psp.cz/sqw/tisky.sqw?str=4','seen_ids':['old']}
    result=discover_publications(lambda _:SimpleNamespace(text=PAGE1),stale,max_pages=1)
    assert 'str=2' in result['checkpoint']['next_url'] and 'old' not in result['observed_ids']


def test_missing_row_or_date_fails_page_instead_of_silently_skipping():
    with pytest.raises(ValueError):parse_page(PAGE1.replace('colspan="4"','colspan="3"'))
    with pytest.raises(ValueError):parse_page('<main>No documents</main>')


def test_moving_head_preserves_valid_tail_cursor_without_claiming_complete():
    stale={'fingerprint':'old','next_url':'https://www.psp.cz/sqw/tisky.sqw?o=10&tx=1&str=2','seen_ids':['old']}
    result=discover_publications(lambda url:SimpleNamespace(text=PAGE2 if 'str=2' in url else PAGE1),stale,max_pages=2)
    assert 'str=3' in result['checkpoint']['next_url']
    assert result['checkpoint']['moved'] is True
    assert result['source_complete'] is False and result['error'] is None
    # A further head change must not reset the next durable page to page two.
    again=discover_publications(lambda _:SimpleNamespace(text=PAGE1),result['checkpoint'],max_pages=1)
    assert 'str=3' in again['checkpoint']['next_url']
