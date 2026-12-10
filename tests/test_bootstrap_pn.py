from types import SimpleNamespace
import pytest
from run_foundation import unchecked_pn_jobs,execute
from foundation_worker import Worker


def test_select_only_existing_unchecked_active_case_jobs():
    def read(query):
        if query.startswith('psp_cases?'):return [{'id':'a'},{'id':'b'},{'id':'c'}]
        if query.startswith('psp_coverage_scopes?'):return [{'id':'s','case_id':'b'}]
        if query.startswith('psp_coverage_checks?'):return [{'scope_id':'s'}]
        assert 'job_type=eq.discover_case' in query and 'state=in.(pending,retry)' in query
        return [{'id':'ja','case_id':'a'},{'id':'jb','case_id':'b'},{'id':'jc','case_id':'c'},{'id':'inactive','case_id':'z'}]
    assert unchecked_pn_jobs(SimpleNamespace(read=read))==['ja','jc']


def test_pn_filter_cannot_change_regular_pipeline():
    with pytest.raises(ValueError,match='temporary bootstrap'):
        execute(None,None,None,bootstrap_pn=True)


def test_empty_pn_selection_never_claims_unrelated_jobs():
    def forbidden(*args,**kwargs):raise AssertionError('No work authorized')
    result=Worker(SimpleNamespace(rpc=forbidden),forbidden,follow_events=True).run(job_ids=[])
    assert result['processed']==0 and result['source_requests']==0
