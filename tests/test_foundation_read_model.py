from datetime import datetime,timezone
from foundation_read_model import project,in_window

NOW=datetime(2026,9,24,12,tzinfo=timezone.utc)


def test_lookback_is_backward_and_unknown_dates_are_not_ingestion_dates():
    assert in_window('2026-09-18',NOW,7)
    assert not in_window('2026-09-17',NOW,7)
    assert not in_window('2026-09-25',NOW,7)
    assert not in_window(None,NOW,7)


def test_all_pn_and_child_relevance_survive_projection_without_document_bodies():
    tables={'psp_cases':[{'id':'c','print_no':'145','period':10,'title':'Case'}],
        'psp_documents':[{'id':f'd{i}','case_id':'c','document_kind':'written_amendment','category':'proposals','published_on':'2026-09-24','first_detected_at':'2026-09-24T00:00:00Z'} for i in range(12)],
        'psp_amendments':[{'id':f'a{i}','case_id':'c','document_id':f'd{i}','sd_no':str(i+1)} for i in range(12)],
        'psp_document_versions':[{'id':'v','document_id':'d5','extraction_state':'read','first_detected_at':'2026-09-24T00:00:00Z','extracted_text':'PRIVATE LARGE TEXT',
            'metadata':{'relevance':{'state':'relevant','score':9,'topics':['Transport'],'reasons':[]}}}]}
    model=project(tables,NOW)
    assert model['cases'][0]['pn_total']==12 and model['cases'][0]['pn_relevant']==1
    assert model['cases'][0]['score']==9 and model['cases'][0]['pn_unevaluated']==11
    assert len(model['cases'][0]['amendments'])==12
    assert 'PRIVATE LARGE TEXT' not in str(model)
    assert model['publications'][1]['total']==12
    assert not any(c['category']=='other' for c in model['publications'])


def test_same_day_wrapper_does_not_merge_distinct_official_actions():
    tables={'psp_cases':[{'id':'c'}], 'psp_parliamentary_events':[
        {'id':'e1','change_type':'vote','body_id':'PSP','occurred_on':'2026-09-23','first_detected_at':'2026-09-24T00:00:00Z'},
        {'id':'e2','change_type':'resolution','body_id':'committee','occurred_on':'2026-09-23','first_detected_at':'2026-09-24T00:00:00Z'},
        {'id':'e3','change_type':'resolution','body_id':'committee','first_detected_at':'2026-09-24T00:00:00Z'}],
        'psp_event_cases':[{'case_id':'c','event_id':f'e{i}'} for i in (1,2,3)]}
    result=project(tables,NOW)
    assert len(result['cards'])==1 and len(result['cards'][0]['events'])==2
    assert result['unknown_event_dates']==1
    assert len(result['cases'][0]['timeline'])==3


def test_conflicting_event_date_is_not_presented_as_verified_day():
    tables={'psp_cases':[{'id':'c'}],'psp_parliamentary_events':[
        {'id':'e','change_type':'lifecycle','occurred_on':'2026-09-23','first_detected_at':'2026-09-24T00:00:00Z',
         'metadata':{'date_conflict':{'observed':'2026-09-22'}}}],
        'psp_event_cases':[{'case_id':'c','event_id':'e'}]}
    result=project(tables,NOW)
    assert result['cards']==[]
    assert result['cases'][0]['timeline'][0]['time_conflict'] is True
    assert result['cases'][0]['timeline'][0]['occurred_on'] is None


def test_multipart_pn_projection_never_claims_read_after_only_one_attachment():
    parts=[{'url':'https://www.psp.cz/one','label':'one'},{'url':'https://www.psp.cz/two','label':'two'}]
    tables={'psp_cases':[{'id':'c'}],'psp_documents':[{'id':'d','case_id':'c','source_metadata':{'required_parts':parts}}],
      'psp_document_versions':[{'id':'v1','document_id':'d','extraction_state':'read','first_detected_at':'2026-09-24T00:00:00Z',
      'metadata':{'source_url':parts[0]['url'],'relevance':{'state':'relevant','score':9,'topics':['A'],'reasons':[]}}}]}
    doc=project(tables,NOW)['cases'][0]['documents'][0]
    assert doc['extraction_state']=='pending' and len(doc['required_parts'])==2
    assert doc['relevance']['score']==9 and doc['relevance']['partial'] is True
    tables['psp_document_versions'].append({'id':'v2','document_id':'d','extraction_state':'read','first_detected_at':'2026-09-25T00:00:00Z',
      'metadata':{'source_url':parts[1]['url'],'relevance':{'state':'evaluated_without_match','score':0,'topics':[],'reasons':[]}}})
    doc=project(tables,NOW)['cases'][0]['documents'][0]
    assert doc['extraction_state']=='read' and doc['relevance']['score']==9
