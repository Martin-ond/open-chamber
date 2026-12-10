"""Official ST83 transcript/vote and ST67/13 recommendation regression."""
import json
from pathlib import Path
import pytest
from amendment_interpretation import procedure_map, vote_result
from foundation_events import transcript_votes, committee_recommendations
from voting_scope import direct_sd_sequence, verify_vote_proof, suitability

BASE=Path(__file__).parent/'fixtures/interpretation'
URL='https://www.psp.cz/eknih/2025ps/stenprot/031schuz/bqbs/b08801301.htm'
COMMITTEE='https://www.psp.cz/sqw/text/orig2.sqw?idd=277793'
NOW='2026-10-11T12:00:00Z'


def test_related_written_proposals_keep_distinct_normative_inputs():
    rows=json.loads((BASE/'pn1040-1437-normative.json').read_text(encoding='utf8'))
    older,newer=rows
    assert [r['sd_no'] for r in rows]==['1040','1437']
    assert older['content_sha256']!=newer['content_sha256']
    assert older['version_id']!=newer['version_id']
    assert older['source_url']!=newer['source_url']
    assert older['normative_text'].replace('5. 5. 2026','24. 6. 2026').replace(
        'v českém jazyce','v českém nebo anglickém jazyce')==newer['normative_text']
    # Neither normative publication is an identity mapping or a voting result.
    for row in rows:
        assert not procedure_map(row['normative_text'],{'1040','1437'},row['source_url'])
        with pytest.raises(ValueError,match='Transcript print identity mismatch'):
            transcript_votes('<p>'+row['normative_text']+'</p>',
                dict(id='psp:10:print:83',print_no='83',period=10),row['source_url'],
                NOW,'2026-06-24',{'1040','1437'})


def test_absence_from_procedure_never_transfers_related_proposal_outcome():
    from amendment_interpretation import explicit_nonvote
    mapping=procedure_map('B (SD 1437)',{'1040','1437'},URL,'definition')
    assert set(mapping)=={'B'}
    outcome=explicit_nonvote('B je nehlasovatelný.',mapping,URL)
    assert [r['sd_no'] for r in outcome]==['1437']
    assert not explicit_nonvote('SD 1040 není uveden v souhrnu.',mapping,URL)
    assert not explicit_nonvote('SD 1437 je obsahově podobný SD 1040.',mapping,URL)


def test_missing_introduction_proof_remains_a_gap_not_a_negative_result():
    from phase_review import review
    row=dict(id='psp:10:sd:1040',sd_no='1040',submitted_on='2026-05-05',source_metadata={})
    check=review(row,'plenary',{}, {},inventory_complete=True)
    assert check['state']=='BLOCKED'
    assert check['reason']=='phase_source_scope_unverified'
    assert check['verified_parts']==0 and not check['source_review_complete']
    assert row['source_metadata']=={}

def test_real_pn1010_requires_exact_vote_proof_not_bill_approval():
    html=(BASE/'pn83-current-transcript.html').read_text(encoding='utf8')
    args=(html,dict(id='psp:10:print:83',print_no='83',period=10),URL,NOW,'2026-09-23',{'1010','1040','1167','1169','1436','1437'})
    rows=transcript_votes(*args)
    assert rows==transcript_votes(*args)
    e=next(e for e in rows if e['metadata']['official_id']=='vote:88547');m=e['metadata']
    assert [x['sd_no'] for x in m['amendment_links']]==['1010']
    assert m['amendment_link_state']=='candidate' and suitability(e)=='REVIEW_REQUIRED'
    assert m['yes']==147 and m['no']==0 and m['outcome']=='adopted'
    proof=vote_result((BASE/'pn1010-vote.html').read_text(encoding='utf8'))
    verify_vote_proof(m,proof,m['vote_url'])
    with pytest.raises(ValueError):verify_vote_proof(m,{**proof,'yes':146},m['vote_url'])
    m.update(vote_result=proof,amendment_link_state='verified')
    assert suitability(e)=='VALID_FOR_PN_RESULT'
    bill=next(e for e in rows if e['metadata']['official_id']=='vote:88548')
    assert not bill['metadata'].get('amendment_links')
    assert not any(x['sd_no']=='1040' for e in rows for x in e['metadata'].get('amendment_links',[]))

@pytest.mark.parametrize('result_only',[False,True])
def test_pn1010_existing_worker_to_reconciled_phase_and_idempotent_resume(result_only):
    from copy import deepcopy
    from types import SimpleNamespace
    from foundation_worker import Worker
    from test_foundation_worker import Memory
    case=dict(id='psp:10:print:83',print_no='83',period=10,source_metadata={})
    a=dict(id='pn1010',case_id=case['id'],sd_no='1010',submitted_on='2026-05-01',source_metadata={})
    store=Memory();store.tables={'psp_cases':{case['id']:case},'psp_amendments':{a['id']:a}}
    sources={URL:'pn83-current-transcript.html','https://www.psp.cz/sqw/hlasy.sqw?g=88547':'pn1010-vote.html'}
    def fetch(url):
        text=(BASE/sources[url]).read_text(encoding='utf8')
        return SimpleNamespace(text=text,content=text.encode('utf8'),url=url)
    if result_only:
        from result_completion import ResultWorker
        from test_result_evidence_boundary import delta_rpc, open_source_plan
        store.processing_rpc='psp_apply_processing_v2';delta_rpc(store)
        store.tables['psp_amendments']['pn1040']=dict(id='pn1040',case_id=case['id'],
            sd_no='1040',submitted_on='2026-05-05',source_metadata={})
    worker=(ResultWorker if result_only else Worker)(store,fetch,now=lambda:NOW,follow_events=True)
    task=dict(id='offline-vote',case_id=case['id'],scope_id=case['id']+':amendments',lease_owner='offline',
        job_type='discover_debate',input_version='offline',payload=dict(url=URL,occurred_on='2026-09-23'))
    worker.discover_debate(task)
    if result_only:
        assert store.commits[-1]['p_finish']
        assert store.tables['psp_amendments'][a['id']]['source_metadata']['result_checks']['plenary']['state']=='PENDING PROCESSING'
        plan=open_source_plan(store,case['id'])
        finalizer=next(j for j in plan['runnable'] if j['job_type']=='reconcile_result_case')
        worker.fetch=lambda _:pytest.fail('reconciliation must use stored evidence')
        worker.reconcile_result_case({**finalizer,'lease_owner':'offline'})
        worker.fetch=fetch
        assert not store.tables['psp_amendments']['pn1040']['source_metadata'].get('outcomes')
        assert all(c['state']!='VERIFIED RESULT' for c in store.tables['psp_amendments']['pn1040']['source_metadata']['result_checks'].values())
        assert not any(j['job_type']=='reconcile_result_case' for j in open_source_plan(store,case['id'])['new_jobs'])
    meta=store.tables['psp_amendments'][a['id']]['source_metadata']
    assert meta['result_checks']['plenary']['state']=='VERIFIED RESULT'
    assert len(meta['outcomes'])==1 and meta['outcomes'][0]['state']=='adopted'
    assert meta['outcomes'][0]['evidence']['vote_result']['yes']==147
    assert meta['outcomes'][0]['evidence']['vote_url'].endswith('g=88547')
    assert store.tables['psp_source_links']
    prior=deepcopy(store.tables['psp_amendments'])
    worker.discover_debate(task)
    assert store.tables['psp_amendments']==prior

@pytest.mark.parametrize('subject',[
 'Pokud nyní přejdeme k pozměňovacímu návrhu C, SD 1010.',
 'Včera nyní přejdeme k pozměňovacímu návrhu C, SD 1010.',
 'Nyní přejdeme k pozměňovacímu návrhu C, SD 9999.',
 'Nyní přejdeme k pozměňovacímu návrhu C, SD 1010 a SD 1040.',
])
def test_no_conditional_unknown_or_ambiguous_transition(subject):
    assert not direct_sd_sequence([subject],{'1010','1040'},URL)

def test_later_subject_and_bounds_remain_authoritative():
    p=['PN B se stal nehlasovatelným. Proto nyní přejdeme k pozměňovacímu návrhu C, SD 1010.']
    assert direct_sd_sequence(p,{'1010'},URL)[0]['sd_no']=='1010'
    assert not direct_sd_sequence(p+['Hlasujeme o zákonu jako celku.'],{'1010'},URL)
    assert not direct_sd_sequence(p+['Další rozprava.']*7,{'1010'},URL)

def test_real_st67_committee_recommendations_not_plenary_results():
    known=set(json.loads((BASE/'st67-sd-identities.json').read_text()))
    assert len(known)==152
    text=(BASE/'committee67-13.txt').read_text(encoding='utf8')
    mapping=procedure_map(text,known,COMMITTEE,'version67-13')
    results=committee_recommendations(text,known,COMMITTEE,'psp:body-page:3500',mapping)
    assert len(results)==122
    assert len({r['sd_no'] for r in results})==122
    assert next(r for r in results if r['sd_no']=='1334')['state']=='committee_recommends_adopt'
    assert next(r for r in results if r['sd_no']=='596')['state']=='committee_recommends_reject'
    assert all(r['venue']=='committee' and r['state'].startswith('committee_recommends_') for r in results)
    assert all(r['occurred_on']=='2026-06-25' and r['evidence']['identity_quote'] and r['evidence']['position_quote'] for r in results)
    assert {r['sd_no'] for r in results}<=known
    assert not any(r['sd_no']=='1212' for r in results)  # K14 has separately decided subparts.

def test_table_advice_rejects_conditional_conflict_and_nested_label_alias():
    identity='Cc. (SD 1290)\n'
    assert procedure_map(identity,{'1290'},COMMITTEE)['Cc']['sd_no']=='1290'
    assert not procedure_map('K.14.2 (SD 1212)',{'1212'},COMMITTEE)
    for text in ['Pokud bude přijat pozměňovací návrh Cc doporučuje',
                 'pozměňovací návrh Cc bez stanoviska',
                 'pozměňovací návrh Cc doporučuje\npozměňovací návrh Cc nedoporučuje']:
        assert not committee_recommendations(identity+text,{'1290'},COMMITTEE,'body')

def test_st67_existing_worker_reconciles_all_pn_without_changing_plenary():
    from copy import deepcopy
    from foundation_worker import Worker
    from test_foundation_worker import Memory
    known=json.loads((BASE/'st67-sd-identities.json').read_text())
    case='psp:10:print:67'
    doc=dict(id=case+':document:13',case_id=case,category='positions',document_kind='print_document')
    version=dict(id='version67-13',document_id=doc['id'],extraction_state='read',
        content_sha256='8b14a5172f2bfe6d7a780662d813566dbaa00163f9e9322085c307baf82defe4',
        extracted_text=(BASE/'committee67-13.txt').read_text(encoding='utf8'),metadata=dict(source_url=COMMITTEE))
    event=dict(id='committee-event',body_id='psp:body-page:3500',body_name='Hospodářský výbor',
        change_type='guarantor_position',occurred_on=None,metadata={})
    amendments=[dict(id='pn'+sd,sd_no=sd,case_id=case,submitted_on='2026-06-01',
        source_metadata={'result_checks':{'plenary':{'state':'PENDING PROCESSING'}}}) for sd in known]
    store=Memory();store.tables=dict(psp_documents={doc['id']:doc},psp_document_versions={version['id']:version},
        psp_amendments={a['id']:a for a in amendments},psp_parliamentary_events={event['id']:event},
        psp_event_documents={'r':dict(document_id=doc['id'],event_id=event['id'],relationship='output')})
    worker=Worker(store,lambda _:pytest.fail('network'),now=lambda:NOW,follow_events=True)
    task=dict(id='offline-committee',document_id=doc['id'],scope_id=case+':amendments',lease_owner='offline',payload={})
    worker.commit(task,worker.result_document_payload(task,doc,version))
    after=store.tables['psp_amendments']
    assert len(after)==152
    assert sum(a['source_metadata']['result_checks']['committee']['state']=='VERIFIED RESULT' for a in after.values())==122
    assert all(a['source_metadata']['result_checks']['plenary']['state']!='VERIFIED RESULT' for a in after.values())
    assert all(o['canonical_event_id']==event['id'] and o['version_id']==version['id']
               for a in after.values() for o in a['source_metadata'].get('outcomes',[]))
    prior=deepcopy(after)
    worker.commit(task,worker.result_document_payload(task,doc,version))
    assert store.tables['psp_amendments']==prior

def test_st67_transcript_shorthand_needs_matching_procedure_and_separate_vote_proof():
    from procedural_mapping import transcript_definition_map
    from source_html import content_root
    known=set(json.loads((BASE/'st67-sd-identities.json').read_text()))
    case=dict(id='psp:10:print:67',print_no='67',period=10)
    doc=dict(id='67/13',case_id=case['id'],full_reference='67/13')
    version=dict(id='v',document_id=doc['id'],extraction_state='read',content_sha256='fixture',
        metadata={'source_url':COMMITTEE},extracted_text=(BASE/'committee67-13.txt').read_text(encoding='utf8'))
    html=(BASE/'pn67-current-transcript.html').read_text(encoding='utf8')
    amendments=[dict(sd_no=sd,case_id=case['id'],submitted_on='2026-06-01') for sd in known]
    mapping=transcript_definition_map(doc,version,amendments,content_root(html).get_text(' ',strip=True),case['id'],'2026-07-10')
    url='https://www.psp.cz/eknih/2025ps/stenprot/027schuz/bqbs/b00100201.htm'
    rows=transcript_votes(html,case,url,NOW,'2026-07-10',known,mapping)
    linked=[e for e in rows if e['metadata'].get('amendment_links')]
    assert len(linked)==8
    assert next(e for e in linked if e['metadata']['official_id']=='vote:88145')['metadata']['amendment_links'][0]['sd_no']=='1334'
    assert all(e['metadata']['amendment_link_state']=='candidate' and suitability(e)=='REVIEW_REQUIRED' for e in linked)
    assert not next(e for e in rows if e['metadata']['official_id']=='vote:88146')['metadata'].get('amendment_links') # P3 except P3.23
    assert not any(e['metadata'].get('amendment_links') for e in transcript_votes(html,case,url,NOW,'2026-07-10',known,{}))

@pytest.mark.parametrize('fault',['sd','label','partial','conditional','variant','next_subject','no_opening','unknown'])
def test_shorthand_scope_fail_closed(fault):
    from voting_scope import procedure_sd_sequence
    mapping={'C':dict(sd_no='1334',label='C',source_url=COMMITTEE,identity_quote='C (SD 1334)',version_id='v')}
    subject='Hlasování šest, pozměňovací návrh C, (dokument) 1334, ochrana archeologie.'
    chair='Zahajuji hlasování. Kdo je pro? Kdo je proti?'
    if fault=='sd':subject=subject.replace('1334','1335')
    if fault=='label':subject=subject.replace('návrh C','návrh D')
    if fault=='partial':subject+=' Vyjma C.3.'
    if fault=='conditional':subject='Pokud bude schválen: '+subject
    if fault=='variant':subject+=' Varianta 1.'
    if fault=='next_subject':chair='Hlasujeme o návrhu zákona jako celku. '+chair
    if fault=='no_opening':chair='Stanovisko navrhovatele souhlasné.'
    if fault=='unknown':mapping={}
    assert not procedure_sd_sequence([subject,chair],mapping)

def test_result_task_revision_changes_without_rewriting_completed_history(monkeypatch):
    import result_work
    from copy import deepcopy
    doc=dict(id='doc',case_id='case')
    version=dict(id='v',document_id='doc',content_sha256='same-content')
    def task():return result_work.document_task('scope',doc,version,'NOT_REQUIRED_FOR_RESULT','test',[],{'doc':doc},[version],NOW)
    old=task();history=deepcopy(old);history['state']='completed'
    monkeypatch.setattr(result_work,'INTERPRETER','future-tested-revision')
    new=task()
    assert old['id']!=new['id'] and old['input_version']!=new['input_version']
    assert old['document_id']==new['document_id']=='doc'
    assert history['state']=='completed' and history['input_version']==old['input_version']
