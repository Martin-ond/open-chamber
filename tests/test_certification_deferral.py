"""Job isolation only. No production IO, migrations or closure controller."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from foundation_worker import Worker
from phase_certification_guard import (ReceiptGuard, CertificationStop, UnsupportedCertifiedFormat,
                                       known_unsupported_st174)
from phase_review import apply_review
from test_foundation_worker import Memory

DATA=json.loads((Path(__file__).parent/'fixtures/st174-legacy-deferral.json').read_text(encoding='utf8'))
NOW='2026-11-08T09:00:00Z'


def legacy_row(identity='psp:10:sd:2043'):
    return dict(id=identity,case_id='psp:10:print:174',source_metadata=dict(
        result_checks=dict(committee=dict(state='VERIFIED RESULT',source_review_complete=True,
            source_inventory_complete=True,input_fingerprint=DATA['phases'][identity],
            content_certification=deepcopy(DATA['certificate']))),
        result_check_audit={'existing-isolation-audit': {'unchanged': True}},
        relevance={'input_hash':'preserve-existing'},outcomes=[{'venue':'committee','state':'committee_without_opinion'}]))


class IntegrationStore(Memory):
    def __init__(self, solo=False):
        super().__init__();self.events=[];self.processing_rpc='psp_apply_processing_v2'
        row=legacy_row();self.tables['psp_amendments']={row['id']:row,'unrelated-PN':dict(id='unrelated-PN',case_id='psp:10:print:189',source_metadata={'relevance':{'input_hash':'other'}})}
        self.tables['psp_cases']={i:dict(id=i,metadata_hash='isolation-case-revision') for i in ['psp:10:print:174','psp:10:print:189']}
        self.tables['psp_coverage_checks']={'receipt': {'id':'receipt','status':'verified','details':{'untouched':True}}}
        self.tables['psp_processing_jobs']={'legacy':dict(id='legacy',case_id='psp:10:print:174',job_type='interpret_document',state='pending',completed_at=None,available_at=NOW)}
        if not solo:self.tables['psp_processing_jobs']['other']=dict(id='other',case_id='psp:10:print:189',job_type='interpret_document',state='pending',completed_at=None,available_at=NOW)
        self.fail_response=True;self.fail_error=None;self.rpc_error=None

    def eligible(self,types,now):
        return [j['id'] for j in self.tables['psp_processing_jobs'].values()
                if j['job_type'] in types and j['state'] in ('pending','retry') and j['available_at']<=now]

    def call(self,name,args):
        self.events.append((name,deepcopy(args)))
        if name=='psp_claim_scoped_job':
            for i in args['p_ids']:
                j=self.tables['psp_processing_jobs'][i]
                if j['state'] not in ('pending','retry') or j['available_at']>NOW:continue
                j.update(state='running',lease_owner=args['p_owner'],lease_until='2026-11-08T09:10:00Z')
                return [deepcopy(j)]
            return []
        if name=='psp_fail_processing':
            if self.fail_error:raise self.fail_error
            if not self.fail_response:return self.fail_response
            j=self.tables['psp_processing_jobs'][args['p_id']]
            assert j['state']=='running' and j['lease_owner']==args['p_owner']
            j.update(state=args['p_state'],last_error_code=args['p_error_code'],lease_owner=None,
                     lease_until=None,available_at='2026-11-08T10:00:00Z')
            return True
        if name in ('psp_apply_processing_v2','psp_apply_processing'):
            if self.rpc_error:raise self.rpc_error
            assert args['p_payload']=={}  # No PN/audit/receipt writes in isolation scenario.
            if args['p_finish']:
                self.tables['psp_processing_jobs'][args['p_job']].update(state='completed',completed_at=NOW,lease_owner=None,lease_until=None)
            return True
        return super().call(name,args)


def runner(store,fault=None):
    calls=[]
    class Runner(Worker):
        def interpret_document(self,current):
            calls.append(current['id'])
            if current['id']=='legacy':
                if fault: fault(self,current)
            # Real common case-wide commit/reconcile/guard path, not a raised mock.
            return self.commit(current,{})
    worker=Runner(store,lambda _:pytest.fail('No GET'),follow_events=True,max_jobs=4,now=lambda:NOW)
    return worker,calls


@pytest.mark.parametrize('identity',sorted(DATA['phases']))
def test_recognizes_only_the_25_stored_phase_identities(identity):
    row=legacy_row(identity);before=deepcopy(row)
    with pytest.raises(UnsupportedCertifiedFormat,match='DEFERRED_UNSUPPORTED_FORMAT'):
        apply_review(row,'committee',dict(input_fingerprint='generic'),NOW,certification_guard=ReceiptGuard(IntegrationStore()))
    assert row==before


@pytest.mark.parametrize('mutation',['case','venue','id','certificate','fingerprint','incomplete'])
def test_changed_or_unknown_proof_does_not_receive_job_scoped_exception(mutation):
    row=legacy_row();venue='committee';old=row['source_metadata']['result_checks']['committee']
    if mutation=='case':row['case_id']='psp:10:print:189'
    elif mutation=='venue':venue='plenary'
    elif mutation=='id':row['id']='psp:10:sd:2052'
    elif mutation=='certificate':old['content_certification']['resolution_no']=41
    elif mutation=='fingerprint':old['input_fingerprint']='other-revision'
    else:old['source_review_complete']=False
    with pytest.raises(CertificationStop) as caught:
        ReceiptGuard(IntegrationStore()).resolve(row,venue,old,{})
    assert type(caught.value) is CertificationStop


@pytest.mark.parametrize('solo',[False,True])
def test_known_legacy_job_is_retry_not_complete_and_unrelated_work_continues(solo):
    store=IntegrationStore(solo);before=deepcopy(store.tables);worker,calls=runner(store)
    result=worker.run(stop_on_technical=True)
    assert calls==(['legacy'] if solo else ['legacy','other'])
    assert store.tables['psp_amendments']==before['psp_amendments']
    assert store.tables['psp_coverage_checks']==before['psp_coverage_checks']
    assert not worker.technical_errors
    assert result['deferred_unsupported_formats']==[dict(job_id='legacy',amendment_id='psp:10:sd:2043',venue='committee',state='DEFERRED_UNSUPPORTED_FORMAT')]
    assert result['failed_sources'][0]['reason']=='DEFERRED_UNSUPPORTED_FORMAT'
    j=store.tables['psp_processing_jobs']['legacy']
    assert j['state']=='retry' and j['completed_at'] is None
    assert j['last_error_code']=='DEFERRED_UNSUPPORTED_FORMAT' and j['lease_owner'] is None and j['lease_until'] is None
    if not solo:assert store.tables['psp_processing_jobs']['other']['state']=='completed'
    assert len([e for e in store.events if e[0]=='psp_claim_scoped_job' and e[1]['p_ids']==['legacy']])==1
    # Nothing reports the deferral as a completion; processed remains the
    # existing attempted-job counter (including unsuccessful attempts).
    assert result['processed']==(1 if solo else 2)


@pytest.mark.parametrize('reason',['CAS_CONFLICT','LEASE_CONFLICT','SNAPSHOT_INCONSISTENCY','RECEIPT_CONFLICT'])
def test_real_shared_invariant_violation_still_stops_everything(reason):
    def fault(worker,current):raise CertificationStop('CERTIFIED_PHASE_STOP: '+reason)
    store=IntegrationStore();worker,calls=runner(store,fault)
    result=worker.run(stop_on_technical=True)
    assert calls==['legacy'] and not result.get('deferred_unsupported_formats')
    assert result['technical_errors'] and store.tables['psp_processing_jobs']['other']['state']=='pending'


@pytest.mark.parametrize('message',['SQLSTATE57014','COMMIT_OUTCOME_UNKNOWN','unexpected SQL/transport failure'])
def test_sql_or_ambiguous_rpc_never_becomes_format_deferral(message):
    store=IntegrationStore();store.rpc_error=RuntimeError(message)
    # Force a real processing RPC before reaching the unsupported format.
    def fault(worker,current):worker.store.commit(current,{})
    worker,calls=runner(store,fault);result=worker.run(stop_on_technical=True)
    assert calls==['legacy'] and not result.get('deferred_unsupported_formats')
    assert result['technical_errors'] and worker.store.write_metrics[-1]['confirmed'] is False
    assert store.tables['psp_processing_jobs']['other']['state']=='pending'


def test_unknown_handler_error_is_not_swallowed_by_specific_deferral():
    def fault(worker,current):raise LookupError('unknown')
    store=IntegrationStore();worker,calls=runner(store,fault)
    result=worker.run(stop_on_technical=True)
    assert calls==['legacy'] and result['technical_errors']
    assert not result.get('deferred_unsupported_formats')


@pytest.mark.parametrize('failure',['false','exception'])
def test_failed_deferral_lease_update_cannot_continue(failure):
    store=IntegrationStore();worker,calls=runner(store)
    if failure=='false':store.fail_response=False
    else:store.fail_error=RuntimeError('lease lost during failure report')
    with pytest.raises((CertificationStop,RuntimeError)):
        worker.run()
    assert calls==['legacy'] and not worker.deferred_unsupported_formats
    assert store.tables['psp_processing_jobs']['other']['state']=='pending'


def test_deferral_after_confirmed_prefix_cannot_hide_partial_work():
    def fault(worker,current):worker.store.commit(current,{},finish=False)
    store=IntegrationStore();worker,calls=runner(store,fault)
    with pytest.raises(CertificationStop,match='UNSUPPORTED_FORMAT_AFTER_PROCESSING_RPC'):
        worker.run()
    assert calls==['legacy'] and not worker.deferred_unsupported_formats
    assert store.tables['psp_processing_jobs']['other']['state']=='pending'


def test_ambiguous_flag_on_typed_error_still_forces_global_stop():
    def fault(worker,current):
        exc=UnsupportedCertifiedFormat('psp:10:sd:2043','committee');exc.foundation_rpc_unconfirmed=True
        raise exc
    store=IntegrationStore();worker,calls=runner(store,fault)
    with pytest.raises(UnsupportedCertifiedFormat):worker.run()
    assert calls==['legacy'] and not worker.deferred_unsupported_formats


def test_unobservable_write_boundary_cannot_enable_deferral():
    store=IntegrationStore();del store.write_metrics
    worker,calls=runner(store)
    with pytest.raises(CertificationStop,match='DEFERRAL_WRITE_BOUNDARY_UNVERIFIED'):
        worker.run()
    assert calls==['legacy'] and not worker.deferred_unsupported_formats


@pytest.mark.parametrize('conflict',['case','document','version'])
def test_deferral_does_not_hide_job_scope_conflicts(conflict):
    store=IntegrationStore();current=store.tables['psp_processing_jobs']['legacy']
    if conflict=='case':current['case_id']='psp:10:print:189'
    elif conflict=='document':
        current['document_id']='wrong-doc'
        store.tables['psp_documents']={'wrong-doc':dict(id='wrong-doc',case_id='psp:10:print:189')}
    else:
        current['document_id']='expected-doc';current['payload']={'version_id':'mismatched-version'}
        store.tables['psp_document_versions']={'mismatched-version':dict(id='mismatched-version',document_id='wrong-doc')}
    def fault(worker,current):
        row=legacy_row()
        apply_review(row,'committee',dict(input_fingerprint='generic'),NOW,certification_guard=ReceiptGuard(store))
    worker,calls=runner(store,fault)
    with pytest.raises(CertificationStop,match='DEFERRAL_JOB_.*CONFLICT'):
        worker.run()
    assert calls==['legacy'] and not worker.deferred_unsupported_formats
    assert store.tables['psp_processing_jobs']['other']['state']=='pending'
