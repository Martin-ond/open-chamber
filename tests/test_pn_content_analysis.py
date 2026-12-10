from copy import deepcopy
import hashlib
import pytest
from amendment_interpretation import amendment_content_analysis,CONTENT_VERSION
from foundation_worker import Worker,Blocked,HELD_INTERPRETATION_VERSIONS
from test_foundation_worker import Memory

URL='https://www.psp.cz/sqw/text/orig2.sqw?idd=1'

def test_source_bounded_legal_reading_preserves_conditions_replacements_and_unknowns():
    from amendment_interpretation import amendment_legal_interpretation
    text='V § 30 se částka „350 000 Kč“ nahrazuje částkou „420 000 Kč“.\nV § 21b se doplňuje odstavec 3, který zní:\nObec může stanovit řidiči taxislužby zkoušku, pokud tak stanoví vyhláškou.\nOdůvodnění:\nCílem návrhu je změna.'
    a=amendment_legal_interpretation(text,URL,'v','a'*64)
    assert a['state']=='evidence_checked'
    assert a['original_bill_comparison']['replacements'][0]['before']=='350 000 Kč'
    assert a['original_bill_comparison']['replacements'][0]['after']=='420 000 Kč'
    assert a['process_status']['state']=='unverified'
    assert not a['limitations']['exhaustive_legal_opinion']
    assert any(q['text'].lower()=='obec'for q in a['affected_subjects']['subjects'])
    assert any('pokud'in q['quote']for q in a['normative_statements'])
    for key in('proposed_instructions','normative_statements'):
        for q in a[key]:assert text[q['start']:q['end']]==q['quote']

def test_heading_word_in_amended_law_does_not_start_rationale():
    from pn_relevance import sections
    text='V § 4 se doplňuje odstavec 2, který zní:\nOdůvodnění územního plánu musí obsahovat podklady.\nV § 5 se slovo „den“ nahrazuje slovem „týden“.\nO d ů v o d n ě n í\nCílem návrhu je změna.'
    n,r,_=sections(text)
    assert 'V § 5'in n and r.strip()=='Cílem návrhu je změna.'

def test_legal_reading_does_not_merge_variants_or_infer_adoption():
    from amendment_interpretation import amendment_legal_interpretation
    text='Varianta 1:\nV § 4 se částka „1 Kč“ nahrazuje částkou „2 Kč“.\nVarianta 2:\nV § 4 se částka „1 Kč“ nahrazuje částkou „3 Kč“.\nOdůvodnění:\nVarianty.'
    a=amendment_legal_interpretation(text,URL,'v','a'*64,outcomes=[{'state':'adopted','link_state':'unverified'}])
    assert a['process_status']['state']=='unverified'
    assert a['review_reasons'] and len(a['original_bill_comparison']['replacements'])==2

def test_existing_worker_legal_sidecar_is_explicit_additive_and_idempotent():
    from foundation_identity import document_version_id
    from amendment_interpretation import LEGAL_VERSION
    s=Memory();aid='psp:10:sd:1';did=aid+':document';vid=document_version_id(did,'text/plain','a'*64)
    s.processing_rpc='psp_apply_processing_v2';original=s.call
    def rpc(name,args):
        assert name=='psp_apply_processing_v2'
        return original('psp_apply_processing',args)
    s.rpc=rpc
    s.tables={'psp_documents':{did:{'id':did,'case_id':'psp:10:print:1','document_kind':'written_amendment','metadata_hash':'rev','source_metadata':{'source_url':URL}}},
        'psp_amendments':{aid:{'id':aid,'period':10,'sd_no':'1','case_id':'psp:10:print:1','document_id':did,'source_metadata':{'source_url':URL,'outcomes':[]}}},
        'psp_document_versions':{vid:{'id':vid,'document_id':did,'media_type':'text/plain','content_sha256':'a'*64,'extraction_state':'read','extracted_text':'V § 4 se částka „1 Kč“ nahrazuje částkou „2 Kč“.\nOdůvodnění:\nÚprava.','metadata':{'source_url':URL,'input_version':'rev','content_analysis':{'state':'draft_source_extract','keep':'original'}}}}}
    before=deepcopy(s.tables);w=Worker(s,lambda _:pytest.fail('No source GET'),result_reconstruction=False);w.history_content_only=True
    j={'id':'legal','job_type':'interpret_document','lease_owner':'local','payload':{'version_id':vid,'legal_interpretation_version':LEGAL_VERSION}}
    w.interpret_document(j);first=deepcopy(s.tables['psp_document_versions']);w.interpret_document(j)
    assert s.tables['psp_document_versions']==first and s.commits[-1]['p_payload']=={}
    assert first[vid]['metadata']['content_analysis']==before['psp_document_versions'][vid]['metadata']['content_analysis']
    assert s.tables['psp_amendments']==before['psp_amendments']
    assert all(set(c['p_payload'])<={'psp_document_versions'}for c in s.commits)
    w.history_content_only=False
    with pytest.raises(Blocked,match='scope'):w.interpret_document(j)
# Synthetic unit data only. Never used as PN2091 official evidence.
TEXT='Původní znění:\nPoplatek činí 99 Kč a hradí jej poplatník.\nNavrhovaná změna:\nSazba poplatku se nahrazuje částkou 7 Kč za jednotku.\nPoplatník odvádí zálohové platby správci poplatku.\nTento zákon nabývá účinnosti dnem 1. ledna 2027.\nOdůvodnění:\nCílem návrhu je upravit systém zálohových plateb poplatníka.'
def analysis(text=TEXT):return amendment_content_analysis(text,URL,'v','a'*64)

def test_fields_are_explicit_quotes_not_inferred_impacts_or_law():
    a=analysis();assert a['state']=='draft_source_extract'
    for field in ['proposed_changes','affected_subjects','financial_impacts','regulatory_impacts','effectiveness']:
        for q in a[field]['statements']:assert TEXT[q['start']:q['end']]==q['quote']
    assert not any('99 Kč'in q['quote']for q in a['financial_impacts']['statements'])
    assert a['limitations']['proposal_is_not_enacted_law']
    assert a['limitations']['annual_financial_effect_not_calculated']
    assert a['text_sha256']==hashlib.sha256(TEXT.encode()).hexdigest()
    assert a==analysis()

def test_unknown_is_not_no_effect_and_unsupported_owner_reference_is_not_evidence():
    a=analysis('Navrhovaná změna:\nUstanovení se vypouští beze změny jiných ustanovení.')
    assert a['financial_impacts']['state']=='not_stated_in_extract'
    assert a['effectiveness']['state']=='not_stated_in_extract'
    with pytest.raises(ValueError,match='content_text_missing'):analysis('')
    with pytest.raises(ValueError,match='provenance'):amendment_content_analysis(TEXT,'https://example.org','v','a'*64)

def store():
    s=Memory();s.tables={'psp_documents':{'d':{'id':'d','case_id':'c','document_kind':'written_amendment'}},
      'psp_document_versions':{'v':{'id':'v','document_id':'d','extraction_state':'read','content_sha256':'a'*64,'extracted_text':TEXT,'metadata':{'source_url':URL,'retained_provenance':'keep'}}},
      'psp_amendments':{'a':{'id':'a','case_id':'c','document_id':'d','source_metadata':{'outcomes':[{'state':'retained'}],'result_check_audit':{'old':'keep'},'result_checks':{'plenary':{'content_certification':{'state':'COMPLETE'}}}}}}}
    return s

def test_existing_worker_content_only_has_no_PN_outcome_audit_or_complete_write():
    s=store();before=deepcopy(s.tables['psp_amendments']);w=Worker(s,lambda u:pytest.fail('No GET'),follow_events=True,result_reconstruction=False);w.history_content_only=True
    j={'id':'content','job_type':'interpret_document','lease_owner':'local','payload':{'version_id':'v','content_analysis_version':CONTENT_VERSION}}
    w.interpret_document(j);first=deepcopy(s.tables['psp_document_versions']);w.interpret_document(j)
    assert s.tables['psp_document_versions']==first and s.tables['psp_amendments']==before
    assert all(set(x['p_payload'])<={'psp_document_versions'}for x in s.commits)
    assert s.commits[-1]['p_payload']=={}  # already published: no metadata rewrite
    assert first['v']['metadata']['retained_provenance']=='keep'
    assert 'interpretation_state'not in first['v']['metadata']
    assert first['v']['metadata']['content_analysis']['state']=='draft_source_extract'

@pytest.mark.parametrize('fault',['unread','scope','held','foreign_version','not_PN'])
def test_content_writer_fails_closed_before_RPC(fault):
    s=store();w=Worker(s,lambda u:pytest.fail('No GET'),result_reconstruction=False);w.history_content_only=True
    j={'id':'content','job_type':'interpret_document','lease_owner':'local','payload':{'version_id':'v','content_analysis_version':CONTENT_VERSION}}
    if fault=='unread':s.tables['psp_document_versions']['v']['extraction_state']='pending'
    if fault=='scope':w.result_reconstruction=True
    if fault=='held':
        held=next(iter(HELD_INTERPRETATION_VERSIONS));s.tables['psp_document_versions'][held]=s.tables['psp_document_versions'].pop('v');s.tables['psp_document_versions'][held]['id']=held;j['payload']['version_id']=held
    if fault=='foreign_version':j['payload']['content_analysis_version']='unapproved-version'
    if fault=='not_PN':s.tables['psp_documents']['d']['document_kind']='print_document'
    with pytest.raises(Blocked):w.interpret_document(j)
    assert not s.commits

def test_summary_and_phase_complete_do_not_claim_complete_content_analysis():
    from historical_platform_inventory import pn_content_inventory
    tables={'psp_documents':[{'id':'d','case_id':'c','source_metadata':{'source_url':URL}}],
      'psp_amendments':[{'id':'a','case_id':'c','document_id':'d','source_metadata':{'result_checks':{'plenary':{'content_certification':{'state':'COMPLETE'}}}}}]}
    v={'id':'v','document_id':'d','extraction_state':'read','text_bytes':100,'source_url':URL,'content_sha256':'a'*64,'summary_state':'verified_extract','summary_bytes':10}
    r=pn_content_inventory(tables,versions=[v],held_amendments=['a']);assert r['categories']=={'TEXT_WITHOUT_ANALYSIS':1};assert r['row_hold_PN']==1
    assert pn_content_inventory(tables,versions=[v],held_versions=['v'])['categories']=={'CONFLICT_REVIEW':1}
    assert pn_content_inventory(tables,versions=[])['categories']=={'TEXT_MISSING':1}
    with pytest.raises(ValueError,match='duplicate'):pn_content_inventory({**tables,'psp_amendments':tables['psp_amendments']*2})

def test_content_plan_is_standard_queue_idempotent_and_never_reopens_completed_work():
    from interpretation_refresh import content_plan
    s=store();docs=list(s.tables['psp_documents'].values());vs=list(s.tables['psp_document_versions'].values())
    tasks=content_plan(docs,vs,[],now='2026-11-18T00:00:00Z');assert len(tasks)==1
    assert tasks[0]['job_type']=='interpret_document'and tasks[0]['payload']['content_analysis_version']==CONTENT_VERSION
    assert content_plan(docs,vs,[{**tasks[0],'state':'completed'}])==[]
    assert content_plan(docs,vs,[],excluded_documents={'d'})==[]
    vs[0]['metadata']['content_analysis']={'version':CONTENT_VERSION};assert content_plan(docs,vs,[])==[]


def test_bulk_quote_validation_rejects_changed_numbers_dates_and_revision():
    from interpretation_refresh import validate_content_analysis
    a=analysis();v=lambda x:validate_content_analysis(x,TEXT,'v','a'*64,URL)
    assert v(a)['state']=='source_spans_validated'
    for field in ('financial_impacts','effectiveness'):
        bad=deepcopy(a);bad[field]['statements'][0]['quote']+=' 999'
        with pytest.raises(ValueError,match='QUOTE'):v(bad)
    bad=deepcopy(a);bad['sources'][0]['content_sha256']='b'*64
    with pytest.raises(ValueError,match='REVISION'):v(bad)
    bad=deepcopy(a);bad['summary']['text']+=' unsupported'
    with pytest.raises(ValueError,match='SUMMARY'):v(bad)


def test_content_only_preserves_all_preexisting_metadata_and_process_state():
    s=store();s.tables['psp_document_versions']['v']['metadata'].update(interpretation_state='verified',summary={'old':'keep'},relevance={'state':'verified'},result_reconstruction_deferred=False)
    before=deepcopy(s.tables['psp_document_versions']['v']['metadata'])
    w=Worker(s,lambda u:pytest.fail('No GET'),result_reconstruction=False);w.history_content_only=True
    w.interpret_document({'id':'j','lease_owner':'local','payload':{'version_id':'v','content_analysis_version':CONTENT_VERSION}})
    after=s.tables['psp_document_versions']['v']['metadata'];after.pop('content_analysis')
    assert after==before


def test_metadata_import_sql_has_only_fixed_update_and_safe_data_literals():
    from interpretation_refresh import content_import_sql
    e=dict(amendment_id='a',case_id='c',document_id='d',version_id='v',analysis=analysis(),
        **{k:'a'*64 for k in ('content_sha256','text_sha256','metadata_sha256','amendment_sha256','document_sha256')})
    sql=content_import_sql(e)
    assert sql.count('UPDATE public.psp_document_versions SET metadata=')==1
    assert 'CONTENT_DOCUMENT_CAS_STOP'in sql and 'CONTENT_PN_CAS_STOP'in sql
    assert 'pg_try_advisory_xact_lock(941732,10)'in sql
    assert 'UPDATE public.psp_amendments'not in sql and 'DELETE FROM'not in sql
    e['analysis']['injected']='$content_patch$'
    with pytest.raises(ValueError,match='DELIMITER'):content_import_sql(e)


def test_invalid_source_date_is_reviewed_not_silently_corrected():
    from interpretation_refresh import validate_content_analysis
    text='Navrhovaná změna:\nTento zákon nabývá účinnosti dnem 31. února 2027.'
    a=analysis(text)
    result=validate_content_analysis(a,text,'v','a'*64,URL)
    assert 'invalid_calendar_literal_in_source'in result['review_reasons']
    assert a['effectiveness']['statements'][0]['quote'].endswith('31. února 2027.')


def test_complete_quotes_expand_only_caps_and_keep_exact_source_spans():
    text='Navrhovaná změna:\n'+('\n'.join('Ustanovení se nahrazuje částkou '+str(i)+' Kč a poplatník je odvádí obci.'for i in range(12)))
    limited=analysis(text);full=amendment_content_analysis(text,URL,'v','a'*64,complete_quotes=True)
    assert limited['financial_impacts']['truncated']and not full['financial_impacts']['truncated']
    assert len(full['financial_impacts']['statements'])==12
    for q in full['financial_impacts']['statements']:assert text[q['start']:q['end']]==q['quote']


def test_regular_interpretation_preserves_imported_content_and_new_revision_is_separate():
    from interpretation_refresh import content_plan
    s=store();s.tables['psp_amendments']={}
    v=s.tables['psp_document_versions']['v'];v['metadata']['content_analysis']=analysis()
    before=deepcopy(v['metadata']['content_analysis'])
    w=Worker(s,lambda u:pytest.fail('No GET'),result_reconstruction=False,follow_events=False)
    w.interpret_document({'id':'j','lease_owner':'local','payload':{'version_id':'v'}})
    assert s.tables['psp_document_versions']['v']['metadata']['content_analysis']==before
    docs=list(s.tables['psp_documents'].values());v=s.tables['psp_document_versions']['v']
    assert content_plan(docs,[v],[])==[]
    new=deepcopy(v);new['id']='new-revision';new['content_sha256']='b'*64;new['metadata'].pop('content_analysis')
    tasks=content_plan(docs,[v,new],[])
    assert len(tasks)==1 and tasks[0]['payload']['version_id']=='new-revision'


def test_scoped_restore_is_source_guarded_and_cannot_overwrite_later_metadata():
    from interpretation_refresh import content_restore_sql
    e=dict(amendment_id='a',case_id='c',document_id='d',version_id='v',analysis=analysis(),
        **{k:'a'*64 for k in ('content_sha256','text_sha256','metadata_sha256','amendment_sha256','document_sha256')})
    sql=content_restore_sql(e,{'provenance':"owner's existing metadata"})
    assert 'CONTENT_RESTORE_BACKUP_HASH_STOP'in sql and 'CONTENT_RESTORE_POSTIMAGE_STOP'in sql
    assert 'CONTENT_PN_CAS_STOP'in sql and 'CONTENT_SOURCE_CAS_STOP'in sql
    assert sql.count('UPDATE public.psp_document_versions SET metadata=')==1
    assert 'UPDATE public.psp_amendments'not in sql and "owner''s existing metadata"in sql


def test_bounded_transport_preserves_all_guards_and_approved_spans():
    from interpretation_refresh import content_import_transport_sql
    e=dict(amendment_id='a',case_id='c',document_id='d',version_id='v',analysis=analysis(),
        **{k:'a'*64 for k in ('content_sha256','metadata_sha256','amendment_sha256','document_sha256')},text_sha256=hashlib.sha256(TEXT.encode()).hexdigest())
    sql=content_import_transport_sql(e,TEXT,'b'*64)
    for guard in ('WRITER','CASE_SCOPE','PN_CAS','DOCUMENT_CAS','SOURCE_CAS','METADATA_CAS','TRANSPORT_POSTIMAGE'):
        assert 'CONTENT_'+guard+'_STOP'in sql
    assert 'source_lines AS MATERIALIZED'in sql
    with pytest.raises(ValueError,match='SOURCE'):content_import_transport_sql(e,TEXT+'changed','b'*64)
    bad=deepcopy(e);bad['analysis']['financial_impacts']['statements'][0]['quote']='invented'
    with pytest.raises(ValueError,match='QUOTE'):content_import_transport_sql(bad,TEXT,'b'*64)


@pytest.mark.parametrize('sentence',[
    'Tento zákon nabývá účinnosti dnem 1. ledna 2027.',
    'V příloze se částka 100 milionů Kč zvyšuje o 20 milionů Kč.',
    'V § 13 odstavci 5 se přidává bod d) o prodeji vánočních stromků.',
    'V části první se novelizační bod číslo 430 zrušuje bez náhrady.',
])
def test_operative_content_fallback_uses_complete_official_line(sentence):
    from interpretation_refresh import validate_content_analysis
    text='Pozměňovací návrh\n'+sentence
    a=amendment_content_analysis(text,URL,'v','a'*64,complete_quotes=True)
    assert a['proposed_changes']['statements'][0]['quote']==sentence
    assert a['summary']['state']=='verified_extract'
    assert a['summary']['text'] in text
    assert not validate_content_analysis(a,text,'v','a'*64,URL)['review_reasons']


def test_fallback_does_not_promote_original_wording_or_choose_alternative():
    from interpretation_refresh import validate_content_analysis
    text='Původní znění:\nTento zákon nabývá účinnosti dnem 1. ledna 2027.'
    a=amendment_content_analysis(text,URL,'v','a'*64,complete_quotes=True)
    assert not a['proposed_changes']['statements']
    assert a['summary']['state']=='unverified'
    text='Navrhovaná změna: Varianta 1.\nV příloze se částka 100 milionů Kč zvyšuje o 20 milionů Kč.\nNavrhovaná změna: Varianta 2.\nV příloze se částka 100 milionů Kč snižuje o 20 milionů Kč.'
    a=amendment_content_analysis(text,URL,'v','a'*64,complete_quotes=True)
    assert 'multiple_proposal_alternatives' in validate_content_analysis(a,text,'v','a'*64,URL)['review_reasons']


def test_pn2091_owner_reference_is_not_official_text():
    with pytest.raises(ValueError,match='content_text_missing'):
        amendment_content_analysis('',URL,'pn2091','a'*64,complete_quotes=True)


def test_spaced_rationale_heading_and_comparison_annex_are_not_proposed_law():
    text=('Navrhovaná změna:\nV příloze se sazba nahrazuje částkou 7,00 Kč.\n'
          'O D Ů V O D N Ě N Í\nPoplatník podle předkladatele ušetří finanční náklady.\n'
          'Platné znění s vyznačením navrhovaných změn\nDosavadní sazba se stanoví částkou 2,00 Kč.')
    a=amendment_content_analysis(text,URL,'v','a'*64,complete_quotes=True)
    assert len(a['proposed_changes']['statements'])==1
    assert any(q['section']=='rationale'for q in a['financial_impacts']['statements'])
    assert all('2,00'not in q['quote']for q in a['financial_impacts']['statements'])


def test_pn2091_fetched_source_regression_if_local_evidence_available():
    from pathlib import Path
    import json
    p=Path('.sync-state/local-backfill/pn-content-20261118/review-20261119/source-recovery')
    if not(p/'PN2091-VERIFIED-SOURCE-FACTS.json').exists():pytest.skip('Private source evidence is not a public fixture')
    v=json.loads((p/'PN2091-VERIFIED-SOURCE-FACTS.json').read_text(encoding='utf8'))
    raw=(p/(v['raw_sha256']+'.raw')).read_bytes();text=(p/(v['raw_sha256']+'.txt')).read_text(encoding='utf8')
    assert hashlib.sha256(raw).hexdigest()==v['raw_sha256']
    assert hashlib.sha256(text.encode()).hexdigest()==v['text_sha256']
    for q in v['facts'].values():assert text[q['start']:q['end']]==q['quote']
    assert '7,00'in v['facts']['rate']['quote']
    assert '1. dubna 2027'in v['facts']['effectiveness']['quote']
    assert v['row_HOLD_preserved']and not v['production_import_authorized']


@pytest.mark.parametrize('value,expected',[
    ("owner's metadata", "'owner''s metadata'"),
    ("back\\slash", "'back\\slash'"),
    ({'z':900719925474099312345,'a':[True,None,1.25]},
     "'{\"a\":[true,null,1.25],\"z\":900719925474099312345}'"),
    (42,"'42'"),
])
def test_content_sql_literal_is_standalone_and_preserves_exact_data(value,expected):
    import ast
    from pathlib import Path
    from interpretation_refresh import _content_sql_literal
    assert _content_sql_literal(value)==expected
    source=Path(__file__).parents[1]/'scraper/interpretation_refresh.py'
    assert not any(isinstance(n,ast.ImportFrom)and n.module=='local_backfill' for n in ast.walk(ast.parse(source.read_text(encoding='utf-8'))))


@pytest.mark.parametrize('value',["bad\x00value",{'bad':float('nan')},[float('inf')]])
def test_content_sql_literal_rejects_nul_and_nonfinite_json(value):
    from interpretation_refresh import _content_sql_literal
    with pytest.raises(ValueError):_content_sql_literal(value)
