from bootstrap_assessment import assess

C = dict(id='c', processing_scope='active')
D = dict(id='d', case_id='c', document_kind='print_document', category='positions',
         published_on='2026-06-01', metadata_hash='hash', source_metadata={'document_url':'https://www.psp.cz/doc'})


def test_old_advisory_opinion_optional_but_not_if_explicit_dependency():
    d = {**D, 'psp_type':'Stanovisko vlády'}
    assert assess(C,d)['classification']=='ON_DEMAND'
    assert assess(C,d,result_document_ids=['d'])['classification']=='REQUIRED_FOR_RESULT_RECONSTRUCTION'


def test_current_publication_remains_required():
    assert assess(C,{**D,'published_on':'2026-09-02','psp_type':'Stanovisko vlády'})['classification']=='REQUIRED_FOR_ACTIVE_CASE'


def test_unknown_date_or_type_stays_unknown():
    assert assess(C,{**D,'published_on':None,'psp_type':'Stanovisko vlády'})['classification']=='UNKNOWN'
    assert assess(C,{**D,'psp_type':'Unrecognized opinion'})['classification']=='UNKNOWN'


def test_result_and_committee_documents_remain_required():
    assert assess(C,{**D,'psp_type':'Pozměňovací a jiné návrhy'})['classification']=='REQUIRED_FOR_RESULT_RECONSTRUCTION'
    assert assess(C,{**D,'psp_type':'Usnesení výboru'})['classification']=='REQUIRED_FOR_ACTIVE_CASE'
