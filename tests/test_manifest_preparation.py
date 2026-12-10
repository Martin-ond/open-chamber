"""Read-only planning equivalence; persistence keeps its original audit path."""
from copy import deepcopy
import pytest
import result_work
from phase_review import reconcile, apply_review
from test_result_completion import snapshot, campaign, NOW


@pytest.mark.parametrize('count', [2, 23, 42, 152])
def test_planning_preserves_every_phase_and_followup_without_copying_audit(count, monkeypatch):
    s = snapshot()
    template = s['psp_amendments'][0]
    s['psp_amendments'] = [{**deepcopy(template), 'id': 'a'+str(i), 'sd_no': str(1000+i)}
                           for i in range(count)]
    for a in s['psp_amendments']:
        a['source_metadata']['result_checks'] = {
            v: dict(state='PENDING PROCESSING', inspections={}, pending_jobs=['missing'])
            for v in ('committee', 'plenary')}
        a['source_metadata']['result_check_audit'] = {'old': {'proof': 'immutable'}}
    before = deepcopy(s)
    optimized = result_work.manifest(s, campaign(s), NOW)
    def original(*args, **kwargs):
        kwargs.pop('planning_only')
        return reconcile(*args, **kwargs)
    monkeypatch.setattr(result_work, 'reconcile', original)
    baseline = result_work.manifest(s, campaign(s), NOW)
    assert optimized == baseline
    assert s == before
    assert len(optimized['phases']) == 2*count
    assert {p['amendment_id'] for p in optimized['phases']} == {a['id'] for a in s['psp_amendments']}
    assert not optimized['complete']


def test_planning_does_not_build_write_audit_but_real_update_still_does():
    old = dict(id='a', source_metadata=dict(result_checks={'plenary': {'state': 'PENDING PROCESSING'}},
                                           result_check_audit={'historical': {'proof': 'exact'}}))
    saved = deepcopy(old)
    result = dict(state='REVIEW REQUIRED', input_fingerprint='new')
    planned = apply_review(old, 'plenary', result, NOW, planning_only=True)
    actual = apply_review(old, 'plenary', result, NOW)
    assert old == saved
    assert planned['source_metadata']['result_checks'] == actual['source_metadata']['result_checks']
    assert planned['source_metadata']['result_check_audit'] == saved['source_metadata']['result_check_audit']
    assert len(actual['source_metadata']['result_check_audit']) == 2
    assert actual['source_metadata']['result_check_audit']['historical'] == {'proof': 'exact'}
    assert apply_review(actual, 'plenary', result, NOW) == actual


def test_optimized_preparation_allows_heavy_work_without_lowering_reserves():
    from run_bulk_pass import result_admission, result_deadlines
    costs = result_admission(110, {}, 'discover_debate', 'heavy')
    assert costs['allowed']
    assert costs['costs'] == dict(job=180, refresh=60, audit=180, release=30)
    assert not result_admission(121, {}, 'discover_debate', 'heavy')['allowed']
    assert result_deadlines(0, {})['release'] == 570
    assert costs['minimum_safety_reserve'] == 90


def test_replanning_observes_changed_sources_and_keeps_retry_work():
    s = snapshot()
    first = result_work.manifest(s, campaign(s), NOW)
    task = deepcopy(first['runnable'][0])
    task.update(state='retry', available_at=NOW, last_error_code='SourceUnavailable')
    s['psp_processing_jobs'] = [task]
    second = result_work.manifest(s, campaign(s), NOW)
    assert task['id'] in {j['id'] for j in second['runnable']}
    s['psp_document_versions'][0]['content_sha256'] = 'changed'
    third = result_work.manifest(s, campaign(s), NOW)
    assert {j['id'] for j in third['jobs']} != {j['id'] for j in second['jobs']}
    assert not third['complete']


def test_scope_prefilter_preserves_explicit_and_confused_vote_validation(monkeypatch):
    import voting_scope
    s = snapshot()
    a = s['psp_amendments'][0]
    event = dict(id='vote', change_type='vote', body_id='PSP', occurred_on='2026-09-28',
        metadata=dict(summary='zmatečné hlasování', amendment_links=[dict(sd_no=a['sd_no'],
            source_url='https://www.psp.cz/eknih/2025ps/stenprot/001schuz/x.htm', identity_quote='PN')]))
    s['psp_parliamentary_events'].append(event)
    s['psp_event_cases'].append(dict(case_id=a['case_id'], event_id=event['id']))
    original = voting_scope.pn_event_scope
    seen = []
    def check(e, sd):
        seen.append((e['id'], str(sd)))
        return original(e, sd)
    monkeypatch.setattr(voting_scope, 'pn_event_scope', check)
    plan = result_work.manifest(s, campaign(s), NOW)
    assert ('vote', str(a['sd_no'])) in seen
    assert not original(event, a['sd_no'])
    assert not any(j.get('payload', {}).get('url') == event['metadata']['amendment_links'][0]['source_url']
                   for j in plan['jobs'])
