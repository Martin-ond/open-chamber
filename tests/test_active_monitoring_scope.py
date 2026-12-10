from copy import deepcopy
from unittest.mock import Mock
import pytest
import run_foundation as runner
from sync_thematic_relevance import canonical_inputs, calendar_sources


def canonical_fixture():
    return {'psp_cases':[{'id':'psp:10:print:1','period':10,'print_no':'1',
                'title':'Návrh zákona','processing_scope':'active','history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t=1'}],
        'psp_amendments':[{'id':'psp:10:sd:1','case_id':'psp:10:print:1','document_id':'d','sd_no':'1','proposer':'Autor'}],
        'psp_documents':[{'id':'d','metadata_hash':'input','required_parts':[]}],
        'psp_document_versions':[{'id':'v','document_id':'d','content_sha256':'a'*64,'extraction_state':'read',
            'extracted_text':'Výsledky studie k platformové práci','input_version':'input','input_versions':[],
            'source_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','source_urls':None}],
        'psp_source_links':[{'version_id':'v'}]}


def project(tables,prints=(),pn=()):
    def read(query):
        assert 'select=*' not in query and 'result_check_audit' not in query
        return deepcopy(tables[query.split('?')[0]])
    return canonical_inputs(read,list(prints),list(pn),['psp:10:print:1'])


def test_canonical_fallback_preserves_sources_and_existing_rows():
    tables=canonical_fixture();before=deepcopy(tables)
    prints,pn=project(tables)
    assert pn[0]['metadata']['canonical_amendment_id']=='psp:10:sd:1'
    assert pn[0]['proposer']=='Autor' and pn[0]['metadata']['source_versions'][0]['sha256']=='a'*64
    sources=calendar_sources([{'id':'e','period':10}],
        [{'id':'i','event_id':'e','print_no':'1','title':'Projednání návrhu'}],prints,pn)
    assert any('idd=1' in b['url'] and b['content_hash']=='a'*64 for b in sources['agenda_item','i'] if b['url'])
    assert tables==before
    # Existing records are neither overwritten nor duplicated by the overlay.
    assert project(tables,prints,pn)==(prints,pn)


def test_complete_canonical_inputs_are_independent_of_failed_legacy_enrichment():
    from sync_thematic_relevance import verified_for_relevance
    prints,pn=project(canonical_fixture())
    failed={'legislative_enrich':'partial'}
    assert verified_for_relevance('amendment',pn[0],None,failed)
    assert verified_for_relevance('print',prints[0],None,failed)
    prints[0]['metadata']['processing_scope']='metadata_only'
    assert not verified_for_relevance('print',prints[0],None,failed)
    pn[0]['_canonical_unverified']=True
    assert not verified_for_relevance('amendment',pn[0],None,failed)
    assert not verified_for_relevance('amendment',{'id':'legacy'},None,failed)


@pytest.mark.parametrize('bad',['input','provenance','hash','text','ambiguous'])
def test_stale_or_incomplete_canonical_evidence_is_not_scored(bad):
    tables=canonical_fixture();v=tables['psp_document_versions'][0]
    if bad=='input':v['input_version']='stale'
    if bad=='provenance':tables['psp_source_links']=[]
    if bad=='hash':v['content_sha256']=''
    if bad=='text':v['extracted_text']=''
    if bad=='ambiguous':
        tables['psp_document_versions'].append({**v,'id':'v2','content_sha256':'b'*64})
        tables['psp_source_links'].append({'version_id':'v2'})
    _,pn=project(tables)
    assert pn[0]['_canonical_unverified'] and not pn[0]['raw_text']


def test_partial_multipart_is_not_complete():
    tables=canonical_fixture()
    tables['psp_documents'][0]['required_parts']=[{'url':tables['psp_document_versions'][0]['source_url']},{'url':'https://www.psp.cz/second'}]
    assert project(tables)[1][0]['_canonical_unverified']


@pytest.mark.parametrize('phase,kind,follow,result',[
    ('content','extract_document',False,True),('interpretation','interpret_document',True,False)])
def test_explicit_content_selection_uses_existing_modes(monkeypatch,phase,kind,follow,result):
    monkeypatch.setattr(runner,'synchronize',lambda *a,**k:pytest.fail('No global discovery'))
    monkeypatch.setattr(runner,'schedule',lambda *a,**k:pytest.fail('No watchdog'))
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[]})
    store=Mock();store.one.return_value={'job_type':kind}
    factory=Mock();factory.return_value.run.return_value={'technical_errors':[]}
    runner.execute(Mock(),store,Mock(),bootstrap_drain=True,content_phase=phase,content_job_ids=['job'],worker_factory=factory)
    factory.return_value.run.assert_called_once_with(job_ids=['job'],stop_on_technical=True)
    assert factory.call_args.kwargs['follow_events']==follow
    assert factory.call_args.kwargs.get('result_reconstruction',True)==result


@pytest.mark.parametrize('kind',['discover_debate','reconstruct_result_document','reconcile_result_case'])
def test_no_result_jobs_enter_scoped_content(monkeypatch,kind):
    store=Mock();store.one.return_value={'job_type':kind}
    with pytest.raises(ValueError,match='unrelated job'):
        runner.execute(Mock(),store,Mock(),bootstrap_drain=True,content_phase='content',content_job_ids=['job'])
    store.rpc.assert_not_called()


def test_scoped_registry_does_not_move_global_cursor_or_other_cases(monkeypatch):
    import sync_foundation as sync
    from test_foundation_sync import registry,Store
    from foundation_store import REGISTRY_SCOPE
    data=registry();target=data['cases'][0]['id'];store=Store()
    store.tables['psp_coverage_scopes']={REGISTRY_SCOPE:{'id':REGISTRY_SCOPE,'checkpoint':{'last_case_id':'unchanged'}}}
    monkeypatch.setattr(sync,'discover_registry',lambda _:deepcopy(data))
    monkeypatch.setattr(sync,'discover_publications',lambda *a,**k:pytest.fail('No unrelated publication scan'))
    sync.synchronize(store,None,case_ids=[target])
    assert set(store.tables['psp_cases'])=={target}
    assert store.checkpoint(REGISTRY_SCOPE)=={'last_case_id':'unchanged'}
    assert all(d['case_id']==target for d in store.tables['psp_documents'].values())
    assert all(c['scope_id']!=REGISTRY_SCOPE for c in store.tables['psp_coverage_checks'].values())


def test_discovery_uses_current_revision_after_registry_refresh(monkeypatch):
    target='psp:10:print:1';store=Mock()
    store.one.side_effect=lambda table,id:({'job_type':'discover_case','case_id':target} if table=='psp_processing_jobs' else {'metadata_hash':'new'})
    store.rows.return_value=[{'id':'old','job_type':'discover_case','input_version':'old'},
                             {'id':'new','job_type':'discover_case','input_version':'new'}]
    sync=Mock(return_value={'publication_error':None})
    monkeypatch.setattr(runner,'synchronize',sync)
    monkeypatch.setattr(runner,'record',lambda *a,**k:{'failed_jobs':[]})
    factory=Mock();factory.return_value.run.return_value={'technical_errors':[]}
    runner.execute(Mock(),store,Mock(),bootstrap_drain=True,content_phase='discovery',content_job_ids=['old'],worker_factory=factory)
    assert sync.call_args.kwargs['case_ids']=={target}
    store.invalidate.assert_called_once()
    factory.return_value.run.assert_called_once_with(job_ids=['new'],stop_on_technical=True)


def scope_relevance_fixture(*,kind='review',count=1):
    """Existing canonical tables plus an unrelated PN; all content is synthetic."""
    tables=canonical_fixture();template=deepcopy(tables)
    text=('V § 13 se doplňuje odstavec 6, který zní: „Evidovanou tržbou nejsou tržby '
          'uskutečněné bezhotovostním převodem.“. Odůvodnění: Změna evidence.') if kind=='high' else template['psp_document_versions'][0]['extracted_text']
    tables.update(client_rules=[{'client_name':'FictionalCompany' if kind=='high' else 'FictionalCompany','enabled':True}],
        events=[{'id':'e','period':10}],agenda_items=[{'id':'i','event_id':'e','print_no':'1',
            'title':'Projednání návrhu','status':'active'}],legislative_prints=[],amendments=[],committee_documents=[],
        client_relevance=[{'entity_type':'event','entity_id':'other','client_name':'inactive','score':9,'level':'high'}],
        monitor_alerts=[])
    for name in ('psp_amendments','psp_documents','psp_document_versions','psp_source_links'):tables[name]=[]
    for no in [*range(1,count+1),99]:
        tables['psp_amendments'].append({**template['psp_amendments'][0],'id':f'psp:10:sd:{no}','sd_no':str(no),'document_id':f'd{no}'})
        tables['psp_documents'].append({**template['psp_documents'][0],'id':f'd{no}'})
        tables['psp_document_versions'].append({**template['psp_document_versions'][0],'id':f'v{no}',
            'document_id':f'd{no}','extracted_text':text,'source_url':f'https://www.psp.cz/sqw/text/orig2.sqw?idd={no}'})
        tables['psp_source_links'].append({'version_id':f'v{no}'})
    # Deliberately readable existing assessments, queue markers and alerts for a
    # forbidden PN. A global read may see them, a scoped write may not touch them.
    for suffix,kind in [('relevance-assessment','pn_relevance_assessment'),('review:old','pn_review_required'),('relevant:old','relevant_pn')]:
        tables['monitor_alerts'].append({'id':f'psp:10:sd:99:{suffix}','entity_type':'amendment',
            'entity_id':'psp:10:sd:99','alert_type':kind,'institution':'PSP','period':10,'print_no':'1',
            'metadata':{'legacy_amendment_id':'psp:amend:1:99','canonical_amendment_id':'psp:10:sd:99',
                'queue':{'state':'pending','first_queued_at':'2026-01-01T00:00:00Z','deferred_runs':2},
                'pn_relevance':{'state':'PENDING','clients':[]},'sentinel':'must remain byte-for-byte unchanged'}})
    return tables


def scope_relevance_store(monkeypatch,tables,allowed):
    """Query-aware local adapter, enforcing write scope separately per table."""
    import sync_thematic_relevance as m
    from urllib.parse import parse_qs
    from runtime import content
    monkeypatch.setenv('SUPABASE_URL','https://example.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','fake')
    writes=[]
    def read(api,key,path):
        table,_,query=path.partition('?');rows=deepcopy(tables[table])
        for field,values in parse_qs(query).items():
            if field in ('select','order','offset','limit'):continue
            value=values[0]
            if value.startswith('in.('):
                ids={x.strip('"') for x in value[4:-1].split(',')}
                rows=[r for r in rows if str(r.get(field)) in ids]
            elif value.startswith('eq.'):
                path=field.split('->>')
                rows=[r for r in rows if str(r.get(field) if len(path)==1 else
                      (r.get(path[0]) or {}).get(path[1])).lower()==value[3:].lower()]
            elif value.startswith('neq.'):
                rows=[r for r in rows if str(r.get(field)).lower()!=value[4:].lower()]
            else:raise AssertionError('Unexpected test query: '+path)
        return rows
    def save(api,key,table,rows,conflict='id'):
        keys=conflict.split(',');changed=0
        assert table in ('client_relevance','monitor_alerts')
        for row in rows:
            if table=='client_relevance':
                assert (row['entity_type'],row['entity_id']) in allowed
            elif row.get('alert_type')=='thematic_assessment':
                assert (row['entity_type'],row['entity_id']) in allowed
            else:
                meta=row['metadata'];legacy=meta['legacy_amendment_id']
                assert ('amendment',legacy) in allowed
                assert row['entity_type']=='amendment'
                assert row['entity_id']==meta['canonical_amendment_id']=='psp:10:sd:'+legacy.rsplit(':',1)[1]
                assert row['id'].startswith(row['entity_id']+':')
                assert meta['case_id']=='psp:10:print:'+legacy.split(':')[2]
                assert row['alert_type'] in ('pn_relevance_assessment','pn_review_required','relevant_pn')
            identity=tuple(row[k] for k in keys)
            previous=next((r for r in tables[table] if tuple(r[k] for k in keys)==identity),None)
            if previous is not None and all(content(previous).get(k)==v for k,v in content(row).items()):continue
            writes.append((table,deepcopy(row)));changed+=1
            if previous is None:tables[table].append(deepcopy(row))
            else:previous.update(deepcopy(row))
        return changed
    monkeypatch.setattr(m,'get_all',read);monkeypatch.setattr(m,'upsert_changed',save)
    def run():return m.main(canonical_case_ids=['psp:10:print:1'],only_entities=allowed)
    return read,run,writes


@pytest.mark.parametrize('kind,expected',[('high','HIGH'),('review','REVIEW_REQUIRED')])
def test_pn_alert_writes_are_scoped_and_unrelated_records_are_preserved(monkeypatch,kind,expected):
    tables=scope_relevance_fixture(kind=kind)
    forbidden=deepcopy(tables['monitor_alerts']);inactive=deepcopy(tables['client_relevance'])
    allowed={('amendment','psp:amend:1:1')}
    read,run,writes=scope_relevance_store(monkeypatch,tables,allowed)
    assert read('','', 'monitor_alerts?select=*')==forbidden # Reading unrelated rows is allowed.
    run()
    new=[r for table,r in writes if table=='monitor_alerts']
    assert {r['alert_type'] for r in new}=={'pn_relevance_assessment','relevant_pn' if kind=='high' else 'pn_review_required'}
    assert all(r['metadata']['pn_relevance']['state']==expected for r in new)
    assert [r for r in tables['monitor_alerts'] if r['entity_id']=='psp:10:sd:99']==forbidden
    assert [r for r in tables['client_relevance'] if r['entity_type']=='event']==inactive
    for _ in range(5):
        writes.clear();run();assert not writes
    assert len({r['id'] for r in tables['monitor_alerts']})==len(tables['monitor_alerts'])


def test_pending_queue_writes_respect_only_entities_and_never_enqueue_forbidden_pn(monkeypatch):
    tables=scope_relevance_fixture(kind='high',count=13);forbidden=deepcopy(tables['monitor_alerts'])
    allowed={('amendment',f'psp:amend:1:{i}') for i in range(1,14)}
    _,run,writes=scope_relevance_store(monkeypatch,tables,allowed)
    report=run()
    assert report['pn_assessed']==12 and report['pn_pending_remaining']==1
    pending=[r for table,r in writes if table=='monitor_alerts' and r['metadata']['pn_relevance']['state']=='PENDING']
    assert len(pending)==1 and pending[0]['metadata']['checked_at'] is None
    assert pending[0]['metadata']['queue']['state']=='pending'
    assert pending[0]['metadata']['pending_inputs']['version_refs']
    for _ in range(5):run()
    current=[r for r in tables['monitor_alerts'] if r['alert_type']=='pn_relevance_assessment' and r['entity_id']!='psp:10:sd:99']
    assert len(current)==13 and all(r['metadata']['pn_relevance']['state']=='HIGH' for r in current)
    assert [r for r in tables['monitor_alerts'] if r['entity_id']=='psp:10:sd:99']==forbidden
    assert len({r['id'] for r in tables['monitor_alerts']})==len(tables['monitor_alerts'])


@pytest.mark.parametrize('allowed',[set(),{('agenda_item','i')}])
def test_empty_or_agenda_only_scope_never_writes_pn_scores_alerts_or_queue(monkeypatch,allowed):
    tables=scope_relevance_fixture();before=deepcopy(tables['monitor_alerts'])
    _,run,writes=scope_relevance_store(monkeypatch,tables,allowed)
    run()
    assert [r for r in tables['monitor_alerts'] if r['entity_type']=='amendment']==before
    assert all(table=='monitor_alerts' and row['alert_type']=='thematic_assessment'
               and row['entity_type']=='agenda_item' for table,row in writes)
    assert bool(writes)==bool(allowed)
