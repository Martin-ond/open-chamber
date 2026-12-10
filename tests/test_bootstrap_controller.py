import importlib.util
from pathlib import Path

spec=importlib.util.spec_from_file_location('controller',Path('scripts/continue_bootstrap.py'))
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

def result():
    return dict(status='passed',cleanup_errors=[],integrity={'legacy_unchanged':True},
        campaign_before=dict(total=675,extracted=0,interpreted=0,blocked=2),
        campaign_after=dict(total=675,extracted=10,interpreted=10,blocked=2))

def test_progress_continues_and_two_stalled_runs_stop():
    r=result();assert module.verdict(r,1)==(None,0)
    r['campaign_before']=r['campaign_after'].copy()
    assert module.verdict(r,0)==(None,1)
    assert module.verdict(r,1)[0]=='two_runs_without_completion_progress'

def test_cleanup_integrity_and_systematic_retry_stop():
    for key,value in [('cleanup_errors',['release']),('status','failed'),('integrity',{})]:
        r=result();r[key]=value;assert module.verdict(r,0)[0]
    r=result();r['global_after']={'retry_reasons':{'ParserError':3}}
    assert module.verdict(r,0)[0]=='systematic_retry_group:ParserError'

def test_complete_and_no_runnable_are_distinct():
    r=result();r['campaign_after']['interpreted']=673
    assert module.verdict(r,0)[0]=='required_content_complete_except_explicit_blockers'
    r=result();r['stop_reason']='no_runnable_campaign_work'
    assert module.verdict(r,0)[0]=='no_runnable_work_requires_dependency_audit'
