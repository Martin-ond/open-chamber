from foundation_report import report


def test_report_keeps_unknown_content_and_interpretation_separate():
    paths=[]
    def read(path):
        paths.append(path)
        if path.startswith('psp_processing_jobs'):return [{'state':'pending','enqueued_at':'2026-09-01T00:00:00Z'}]
        if path.startswith('psp_coverage_scopes'):return [{'id':'registry','checkpoint':{'remaining_cases':254},'first_detected_at':'2026-09-24T00:00:00Z'}]
        return [{'scope_id':'registry','dimension':'evidence','status':'partial','actual_count':60,'expected_count':314}]
    result=report(read)
    assert result['content']['status']==result['interpretation']['status']=='unverified'
    assert result['backlog']['counts']=={'pending':1}
    assert result['inventory_continuations'][0]['remaining_cases']==254
    assert all('raw_text' not in p and 'extracted_text' not in p and 'select=*' not in p for p in paths)


def test_report_uses_persistent_baseline_and_actual_dimension_checks():
    from datetime import datetime,timezone
    tables={'psp_processing_jobs':[
        {'id':'a','state':'completed','enqueued_at':'2026-09-01T00:00:00Z','completed_at':'2026-09-24T00:30:00Z'},
        {'id':'b','state':'retry','enqueued_at':'2026-09-01T00:00:00Z','last_error_code':'HTTP_503',
         'payload':{'first_retry_at':'2026-09-24T00:00:00Z'}}],
        'psp_coverage_scopes':[{'id':'psp:10:operations','checkpoint':{'backlog':{
            'observed_at':'2026-09-24T00:00:00+00:00','backlog_size':2}}}],
        'psp_coverage_checks':[
            {'scope_id':'s','dimension':'content','status':'partial','expected_count':18,'actual_count':2},
            {'scope_id':'s','dimension':'interpretation','status':'unverified','expected_count':None,'actual_count':0}]}
    result=report(lambda q:tables.get(q.split('?')[0],[]),now=datetime(2026,9,24,1,tzinfo=timezone.utc))
    assert result['processing_per_hour']==1
    assert result['backlog']['queue_growth_per_hour']==-1
    assert result['backlog']['retry_age']==3600
    assert result['content']['status']=='partial'
    assert result['interpretation']['status']=='unverified'
    assert result['failed_jobs'][0]['reason']=='HTTP_503'
