from foundation_worker import Store,Worker
from result_drain import selected_jobs
from test_foundation_worker import Memory,NOW


def test_selection_is_interpretation_first_and_no_general_extraction():
    def read(path):
        if path.startswith('psp_amendments'):
            return [{'plenary':['dep']},{'plenary':None,'committee':None}]
        return [{'id':'wide','job_type':'extract_document'},
                {'id':'dep','job_type':'extract_document'},
                {'id':'text','job_type':'interpret_document'}]
    assert selected_jobs(Store(None,read))==['text','dep']


def test_weighted_ready_interpretation_has_priority_but_other_types_get_turn():
    rows=[dict(id=str(i),job_type='interpret_document',state='pending',available_at=NOW,enqueued_at=NOW) for i in range(10)]
    rows.append(dict(id='new',job_type='discover_case',state='pending',available_at=NOW,enqueued_at=NOW))
    order=Store(None,lambda _:rows).eligible(['interpret_document','discover_case'],NOW)
    assert order[:5]==['0','1','2','3','new']
    assert len(order)==11


def test_budget_spent_during_selection_does_not_claim_or_retry():
    store=Memory();ticks=[0]
    def eligible(*args):
        ticks[0]=180
        return ['d']
    store.eligible=eligible
    store.rpc=lambda *args:(_ for _ in ()).throw(AssertionError('must not claim'))
    result=Worker(store,None,follow_events=True,seconds=180,clock=lambda:ticks[0]).run()
    assert result['processed']==0 and result['failed_sources']==[]


def test_selector_intersects_retry_eligibility_and_refreshes_children():
    store=Memory();done=[]
    store.eligible=lambda *args:['parent','child','unrelated']
    def rpc(name,args):
        identity=args['p_ids'][0]
        assert identity not in ('future-retry','unrelated')
        return [{'id':identity,'job_type':'interpret_document'}]
    store.rpc=rpc
    worker=Worker(store,None,follow_events=True)
    worker.interpret_document=lambda j:done.append(j['id'])
    result=worker.run(selector=lambda:['future-retry','parent']+(['child'] if done else []))
    assert done==['parent','child'] and result['processed']==2
