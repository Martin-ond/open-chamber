from copy import deepcopy
from phase_review import review, applicability, apply_review, reconcile, resolution_date


def pn():
    return dict(id='pn', sd_no='1734', submitted_on='2026-09-10', source_metadata={})


def source(date='2026-09-11'):
    return dict(venue='committee', body_id='committee', phase='committee_recommendation',
                occurred_on=date, covered_sd=['1734'], scope_evidence={'quote':'A1 (SD 1734)'})


def check(**kwargs):
    args=dict(amendment=pn(),venue='committee',sources={'s':source()},
              inspections={'s':dict(state='checked',source_url='https://www.psp.cz/s',sha256='abc',
                                    no_result_reason='No unambiguous opinion for the explicitly identified part')},
              inventory_complete=True)
    args.update(kwargs)
    return review(**args)


def test_source_before_pn_cannot_close_review():
    result=check(sources={'s':source('2026-09-02')})
    assert result['state']=='BLOCKED'
    assert result['source_validity']['s']['reason']=='source_predates_amendment'
    assert not result['source_review_complete']


def test_source_after_pn_is_candidate_not_automatically_exhaustive():
    s=source();s.pop('covered_sd')
    assert applicability(pn(),'committee',s)[0]=='candidate'
    assert check(sources={'s':s})['state']=='BLOCKED'
    assert check()['state']=='CHECKED / UNVERIFIABLE'


def test_later_source_cannot_be_ignored():
    r=check(sources={'s':source(),'later':source('2026-09-12')},pending_jobs=['later-job'])
    assert r['state']=='PENDING PROCESSING' and r['missing_sources']==['later']


def test_checked_requires_complete_inventory_and_inspection_reason():
    assert check(inventory_complete=False)['state']=='BLOCKED'
    assert check(inspections={})['state']=='BLOCKED'
    assert check(sources={},inspections={})['state']=='BLOCKED'
    assert check(inspections={'s':dict(state='checked',source_url='url',sha256='x')})['state']=='BLOCKED'


def test_future_state_needs_pn_specific_phase_evidence():
    assert check(inventory_complete=False,not_yet_decided_evidence={'source_url':'url','quote':'not yet'})['state']=='BLOCKED'
    evidence=dict(source_url='url',quote='phase not yet started',amendment_id='pn',venue='committee',
                  fact='phase_not_started',verified=True,as_of='2026-09-12')
    assert check(inventory_complete=False,not_yet_decided_evidence=evidence)['state']=='NOT YET DECIDED'
    evidence['as_of']='2026-09-01'
    assert check(inventory_complete=False,not_yet_decided_evidence=evidence)['state']=='BLOCKED'


def test_verified_parts_preserved_and_temporal_conflict_audited():
    a=pn();a['source_metadata']['outcomes']=[dict(venue='committee',link_state='verified',evidence={'url':'x'},
                                               occurred_on='2026-09-02',canonical_event_id='e',label='A1')]
    r=check(amendment=a)
    assert r['state']=='VERIFIED RESULT' and r['verified_conflicts']
    assert check(amendment=a,venue='plenary')['verified_parts']==0
    b=apply_review(a,'committee',r,'now')
    assert a['source_metadata']['outcomes']==b['source_metadata']['outcomes']


def test_previous_classification_preserved_without_refresh_loop():
    a=pn();a['source_metadata']['result_checks']={'committee':{'state':'CHECKED / UNVERIFIABLE','inspections':{'old':'evidence'}}}
    b=apply_review(a,'committee',check(sources={'s':source('2026-09-02')}),'now')
    assert next(iter(b['source_metadata']['result_check_audit'].values()))['previous']==a['source_metadata']['result_checks']['committee']
    assert apply_review(b,'committee',b['source_metadata']['result_checks']['committee'],'later')==b


def test_real_st14_resolution_date_and_same_day_uncertainty():
    assert resolution_date('Usnesení výboru č. 28 ze dne 2. září 2026')=='2026-09-02'
    s=source('2026-09-10');s['covered_sd']=[]
    assert applicability(pn(),'committee',s)==('unknown','same_day_order_unverified')


def test_completed_dependency_and_orphan_reconciliation():
    a=pn();a['case_id']='case';a['source_metadata']['result_checks']={'committee':{'state':'PENDING PROCESSING',
      'inspections':{'d':dict(state='checked',source_url='url',sha256='hash',occurred_on='2026-09-11',
        covered_sd=['1734'],scope_evidence={'quote':'A1 (SD 1734)'},no_result_reason='No safe opinion')}}}
    d={'d':dict(id='d',case_id='case',category='positions',title='Resolution')}
    events={'e':dict(id='e',body_id='committee',occurred_on='2026-09-11')}
    rel=[dict(event_id='e',document_id='d',relationship='output')]
    jobs=[dict(id='j',document_id='d',state='pending',job_type='interpret_document')]
    coverage=[dict(dimension='evidence',status='verified')]
    run=lambda rows:reconcile(rows,d,{},events,rel,jobs,coverage,'now')
    b=run([a])[0];assert b['source_metadata']['result_checks']['committee']['state']=='PENDING PROCESSING'
    jobs[0]['state']='completed'
    unproven=run([b])[0]
    assert unproven['source_metadata']['result_checks']['committee']['state']=='BLOCKED'
    b['source_metadata']['result_checks']['committee']['result_source_inventory']=dict(
        state='complete',case_id='case',amendment_id='pn',venue='committee',source_ids=['d'],case_event_ids=[],
        evidence=[dict(source_url='https://www.psp.cz/s',sha256='hash',checked_at='now',scope_reason='exhaustive phase sources')])
    legacy = b['source_metadata']['result_checks']['committee']['result_source_inventory']
    assert run([b])[0]['source_metadata']['result_checks']['committee']['state'] == 'BLOCKED'
    legacy['categories'] = {kind: dict(closure=dict(state='closed', case_id='case', amendment_id='pn',
        venue='committee', source_type=kind, source_ids=['d'] if kind=='committee_outputs' else [],
        case_event_ids=[], enumeration_method='explicit_proceeding_source_inventory',
        scope_reason='specific PN in committee proceeding', closure_reason='all official phase references enumerated',
        evidence=legacy['evidence'])) for kind in ('committee_outputs','procedure')}
    from foundation_identity import stable_key
    initial_inventory = unproven['source_metadata']['result_checks']['committee']['result_source_inventory']
    for kind, category in legacy['categories'].items():
        category['closure']['source_fingerprint'] = stable_key('inventory-category-input', initial_inventory['categories'][kind]['discovered_sources'])
    c=run([b])[0];assert c['source_metadata']['result_checks']['committee']['state']=='CHECKED / UNVERIFIABLE'
    assert run([c])==[]
    # Government opinion is not a missing committee decision source.
    d['government']=dict(id='government',category='positions',psp_type='Stanovisko vlády')
    assert run([c])==[]
    assert 'government' not in c['source_metadata']['result_checks']['committee']['required_sources']
    events['later']=dict(id='later',change_type='committee_proceeding',body_id='committee',occurred_on='2026-09-12')
    later=reconcile([c],d,{},events,rel,jobs,coverage,'now',case_event_ids=events)[0]
    check=later['source_metadata']['result_checks']['committee']
    assert check['state']=='BLOCKED' and 'event:later' in check['missing_sources']
