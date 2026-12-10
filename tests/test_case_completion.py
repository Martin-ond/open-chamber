from copy import deepcopy
import pytest
from foundation_worker import Worker
from test_foundation_worker import Memory


def test_case_completion_admits_new_dependencies_and_never_retries_same_job():
    store=Memory()
    store.tables={'psp_cases':{'c':{'id':'c','processing_scope':'active'}},
                  'psp_documents':{'d':{'id':'d','case_id':'c'},'other':{'id':'other','case_id':'other-case'}},
                  'psp_processing_jobs':{'discover':{'id':'discover','case_id':'c','job_type':'discover_case','state':'pending'},
                                         'unrelated':{'id':'unrelated','document_id':'other','job_type':'extract_document','state':'pending'}}}
    store.eligible=lambda types,now:[j['id'] for j in store.tables['psp_processing_jobs'].values() if j['state'] in ('pending','retry')]
    attempted=[]
    def rpc(name,args):
        assert name=='psp_claim_scoped_job'
        j=store.tables['psp_processing_jobs'][args['p_ids'][0]]
        attempted.append(j['id']);return [deepcopy(j)]
    store.rpc=rpc
    worker=Worker(store,None,follow_events=True,max_jobs=10)
    def discover(j):
        store.tables['psp_processing_jobs']['discover']['state']='completed'
        store.tables['psp_processing_jobs']['extract']={'id':'extract','document_id':'d','job_type':'extract_document','state':'pending'}
    worker.discover_case=discover
    worker.extract_document=lambda j:store.tables['psp_processing_jobs']['extract'].update(state='retry')
    result=worker.run(case_id='c')
    assert attempted==['discover','extract'] and result['processed']==2
    assert store.tables['psp_processing_jobs']['unrelated']['state']=='pending'


def test_metadata_only_case_cannot_be_selected_for_completion():
    store=Memory();store.tables={'psp_cases':{'c':{'id':'c','processing_scope':'metadata_only'}}}
    with pytest.raises(ValueError,match='active case'):
        Worker(store,None,follow_events=True).run(case_id='c')
