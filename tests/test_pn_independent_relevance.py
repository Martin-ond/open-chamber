import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from pn_relevance import sync, digest
from thematic_relevance import evaluate, build_alerts as alert_rows, VERSION

FIXTURE=Path(__file__).parent/'fixtures'/'pn-independent-relevance.json'

def test_spaced_rationale_heading_from_st83_pn1040_preserves_normative_body():
    from pn_relevance import sections
    body='V § 21b se doplňují odstavce 3 až 7, které znějí: „Obec může stanovit řidiči taxislužby povinnost prokázat zvláštní odbornou způsobilost zkouškou.“.\n'
    rationale='Cílem pozměňovacího návrhu je umožnit obcím stanovit řidičům taxislužby povinnost.'
    spaced=body+'O d ů v o d n ě n í\n'+rationale
    regular=body+'Odůvodnění\n'+rationale
    assert sections(spaced)[0] == sections(regular)[0] == body
    assert sections(spaced)[1] == sections(regular)[1]
    assert evaluate(spaced,PROOFS,fresh=True)['state'] == evaluate(regular,PROOFS,fresh=True)['state']
    assert VERSION != 'pn-normative-1'  # Persisted signatures must invalidate.
    assert not sections('Pouze tematická zmínka: O d ů v o d n ě n í někde v textu')[0]


def test_historical_binary_bound_read_does_not_require_duplicate_daily_text():
    from foundation_identity import document_version_id
    from sync_thematic_relevance import verified_for_relevance
    aid='psp:10:sd:1539';did=aid+':document';vid=document_version_id(did,'text/plain','a'*64);writes=[];calls=[]
    v={'id':vid,'document_id':did,'media_type':'text/plain','content_sha256':'a'*64,'extracted_text':TEXT,'extraction_state':'read','input_version':'a'*64,'source_url':PROOFS[0]['url']}
    def read(path):
        calls.append(path)
        if path.startswith('monitor_alerts'):return []
        if path.startswith('psp_amendments'):return [{'id':aid,'case_id':'psp:10:print:189','document_id':did,'source_url':PROOFS[0]['url']}]
        if path.startswith('psp_cases'):return []
        if path.startswith('psp_documents'):return [] if 'full_reference='in path else [{'id':did,'case_id':'psp:10:print:189','document_kind':'written_amendment','metadata_hash':'registry-rev','source_url':PROOFS[0]['url']}]
        if path.startswith('psp_document_versions'):return [v]
        if path.startswith('psp_source_links'):return [{'source_id':'s','version_id':vid}]if 'version_id=in.'in path else [{'source_id':'s','document_id':did}]
        if path.startswith('psp_source_references'):return [{'id':'s','canonical_url':PROOFS[0]['url'],'content_sha256':'a'*64}]
        raise AssertionError(path)
    p={**pn(),'raw_text':'','_canonical_unverified':True,'metadata':{'canonical_amendment_id':aid,'document_status':'retry'}}
    result=sync(read,writes.extend,[p],now=datetime(2026,11,4,tzinfo=timezone.utc),freshness=lambda a:verified_for_relevance('amendment',a,None,{'legislative_enrich':'partial'},{}))
    assert result['pn_high']==1 and writes[0]['metadata']['pn_relevance']['source_versions'][0]['id']==vid
    assert p['metadata']['document_status']=='retry'  # No legacy/projection mutation.
    blocked={**p,'metadata':{**p['metadata'],'pending_document_url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=2'}};writes.clear()
    assert sync(read,writes.extend,[blocked],now=datetime(2026,11,4,tzinfo=timezone.utc))['pn_unverified']==1
PROOFS=[{'id':'fixture-version','sha256':'a'*64,'url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'}]
TEXT='V § 13 se doplňuje odstavec 6, který zní: „(6) Evidovanou tržbou nejsou tržby uskutečněné bezhotovostním převodem.“. Odůvodnění: Návrh mění evidenci.'


def test_item_relevance_reads_only_its_pn_and_matches_full_pass(monkeypatch):
    import sync_thematic_relevance as module
    from urllib.parse import parse_qs
    monkeypatch.setenv('SUPABASE_URL','https://db.test')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline')
    results=[];costs=[]
    for scoped in (False,True):
        db=StoredPN([{**pn(),'institution':'PSP'}]);queries=[];outcomes=[]
        def read(api,key,path):
            queries.append(path);table=path.partition('?')[0];params=parse_qs(path.partition('?')[2])
            if 'full_reference' in params:return []
            rec=db.records()[0];v=rec['version'];cid=rec['case_id']
            tables={
                'amendments':db.rows,
                'psp_cases':[{'id':cid,'period':10,'print_no':'189','title':'Parent','processing_scope':'active','history_url':'https://www.psp.cz/history','lifecycle':{'label':'2. čtení'}}],
                'psp_amendments':[{'id':rec['id'],'case_id':cid,'document_id':rec['document_id'],'sd_no':'1539','proposer':'Author','submitted_at':db.rows[0]['submitted_at'],'outcomes':outcomes}],
                'psp_documents':[{'id':rec['document_id'],'metadata_hash':rec['metadata_hash']}],
                'psp_document_versions':[v],
                'psp_source_links':[{'version_id':v['id']}],
                'monitor_alerts':list(db.alerts.values()),
                'legislative_prints':[], 'events':[], 'agenda_items':[], 'committee_documents':[]}
            rows=copy.deepcopy(tables[table])
            for field,values in params.items():
                term=values[0]
                if term.startswith('in.('):
                    ids=[x.strip('"')for x in term[4:-1].split(',')]
                    rows=[r for r in rows if str(r.get(field))in ids]
                elif term.startswith('eq.'):
                    path=field.split('->>')
                    rows=[r for r in rows if str(r.get(field) if len(path)==1 else (r.get(path[0]) or {}).get(path[1]))==term[3:]]
            return rows
        def write(api,key,table,rows,*args):
            if table=='monitor_alerts':db.write(rows)
            return len(rows)
        monkeypatch.setattr(module,'get_all',read);monkeypatch.setattr(module,'upsert_changed',write)
        options={'stage_status':{'legislative_enrich':'success'},'canonical_case_ids':['psp:10:print:189']}
        if scoped:options['only_entities']={('amendment',pn()['id'])}
        report=module.main(**options)
        assert report['pn_assessed']==1
        assessment=db.alerts['psp:10:sd:1539:thematic-assessment']
        results.append(assessment['metadata']['pn_relevance'])
        costs.append(len(queries))
        if scoped:
            assert report['entities_deferred_unverified']==0
            assert not any(q.startswith(('events?','agenda_items?','legislative_prints?','committee_documents?'))for q in queries)
            assert all('id=in.'in q for q in queries if q.startswith('amendments?'))
            assert module.main(**options)['pn_assessed']==0
            outcomes.append({'state':'adopted','link_state':'verified','evidence':'official vote'})
            assert module.main(**options)['pn_assessed']==1
            assert db.alerts[assessment['id']]['metadata']['phase']['verified_outcomes']==outcomes
            assert len({r['change_key']for r in db.alerts.values()})==len(db.alerts)
    assert results[0]==results[1]
    assert costs[1]<costs[0]
    print('same PN full/delta logical SELECTs:',costs)


def pn():
    return {'id':'psp:amend:189:1539','print_no':'189','amendment_no':'1539',
            'period':10,'document_url':PROOFS[0]['url'],'status':'submitted','raw_text':TEXT,
            'submitted_at':'2026-11-03T12:00:00+00:00','metadata':{'document_status':'read'}}


def test_keywords_in_heading_justification_and_reference_cannot_promote():
    text='Platební úřad. V § 4 se doplňuje odstavec 2, který zní: „Rodinný bonus činí 100 Kč.“. Odůvodnění: digitální platformová práce a bezhotovostní platby. Platné znění: platební prostředky.'
    assert evaluate(text,PROOFS,fresh=True)['state']=='NO_MATCH'
    assert evaluate('Platební prostředky bez oddělené změny',PROOFS,fresh=True)['state']=='REVIEW_REQUIRED'


def test_missing_text_stale_and_missing_provenance_are_not_zero():
    for text,proofs,fresh in [('',PROOFS,True),(TEXT,[],True),(TEXT,PROOFS,False)]:
        a=evaluate(text,proofs,fresh=fresh)
        assert a['state']=='UNVERIFIED' and 'score' not in a
        assert len(alert_rows(pn(),a))==1
        assert alert_rows(pn(),a)[0]['relevance_score'] is None


def test_editions_deduplicate_and_process_changes_preserve_history():
    p=pn();a=evaluate(TEXT,PROOFS,fresh=True)
    first=alert_rows(p,a,now='2026-11-03T12:00:00Z')
    again=alert_rows(p,a,first,now='2026-11-04T12:00:00Z')
    assert [x['id'] for x in first]==[x['id'] for x in again]
    assert again[1]['first_detected_at']==first[1]['first_detected_at']
    p['status']='committee_recommends_adopt'
    changed=alert_rows(p,a,first)
    assert changed[1]['id']==first[1]['id']
    assert changed[0]['metadata']['phase_history'][0]['phase']['status']=='submitted'
    b=evaluate(TEXT.replace('odstavec 6','odstavec 7'),PROOFS,fresh=True)
    assert alert_rows(p,b,first)[1]['id']!=first[1]['id']
    # Header/author corrections do not manufacture a substantive edition.
    c=evaluate(TEXT+' Doplňující vysvětlení.',PROOFS,fresh=True)
    assert c['material_hash']==a['material_hash']


def test_official_identity_2115_is_not_2116():
    p=pn();a=evaluate(TEXT,PROOFS,fresh=True)
    p['amendment_no']='2115';one=alert_rows(p,a)
    p['amendment_no']='2116';two=alert_rows(p,a)
    assert {r['id'] for r in one}.isdisjoint(r['id'] for r in two)


def test_bounded_incremental_stored_evidence_and_identity_conflict():
    writes=[];calls=[];p=pn()
    def read(path):
        calls.append(path)
        if path.startswith('monitor_alerts'):return []
        if path.startswith('psp_amendments'):return [{'id':'psp:10:sd:1539','case_id':'psp:10:print:189','document_id':'d'}]
        if path.startswith('psp_cases'):return []
        if 'full_reference=' in path:return [] # Unknown parent still alerts.
        if path.startswith('psp_documents'):return [{'id':'d','metadata_hash':'rev'}]
        if path.startswith('psp_document_versions'):return [{'id':'v','document_id':'d','content_sha256':'a'*64,'extracted_text':TEXT,'extraction_state':'read','input_version':'rev','source_url':PROOFS[0]['url']}]
        if path.startswith('psp_source_links'):return [{'version_id':'v'}]
        raise AssertionError(path)
    now=datetime(2026,11,4,tzinfo=timezone.utc)
    report=sync(read,writes.extend,[p],now=now)
    assert report['pn_high']==1 and len(writes)==2
    assert len(calls)==7 # Current version metadata without a second profile-specific parent lookup.
    assert all(not x.startswith(('http','processing_jobs')) for x in calls)
    saved=copy.deepcopy(writes);calls.clear();writes.clear()
    def again(path):return saved if path.startswith('monitor_alerts') else read(path)
    assert sync(again,writes.extend,[p],now=now)['pn_assessed']==0
    assert not writes and not any('extracted_text' in c for c in calls)
    p['print_no']='999'
    report=sync(read,writes.extend,[p],now=now)
    assert report['pn_unverified']==1


def test_institution_name_or_negated_competence_is_not_a_direct_effect():
    text='V § 4 se doplňuje odstavec 2, který zní: „Název instituce je Platební úřad.“. Odůvodnění: Organizační změna.'
    assert evaluate(text,PROOFS,fresh=True)['state']=='NO_MATCH'
    assert evaluate(TEXT,[{**PROOFS[0],'sha256':None}],fresh=True)['state']=='UNVERIFIED'


def test_limit_and_no_historical_backfill():
    rows=[{**pn(),'id':str(i),'amendment_no':str(i)} for i in range(20)]
    writes=[]
    report=sync(lambda path:[],writes.extend,rows,now=datetime(2026,11,4,tzinfo=timezone.utc),limit=2)
    assert report['pn_assessed']==2 and report['pn_deferred']==18
    # Already discovered/stored readable PN do not expire. No remote discovery
    # or historic document download is introduced to find absent inputs.
    assert sync(lambda path:[],writes.extend,[{**pn(),'submitted_at':'2020-01-01'}],now=datetime(2026,11,4,tzinfo=timezone.utc))['pn_assessed']==1
    assert sync(lambda path:[],writes.extend,[{**pn(),'submitted_at':'2020-01-01','raw_text':''}],now=datetime(2026,11,4,tzinfo=timezone.utc))['pn_unverified']==1
    assert writes[-1]['metadata']['pn_relevance']['state']=='UNVERIFIED'


class StoredPN:
    """In-memory simulation of existing tables; no network or database writes."""
    def __init__(self,rows):
        self.rows=rows;self.alerts={};self.processed=[];self.calls=[];self.extra_versions=[]

    def records(self):
        out=[]
        for p in self.rows:
            identity=f"psp:10:sd:{p['amendment_no']}";sha=digest(p['raw_text'])
            out.append({'id':identity,'case_id':f"psp:10:print:{p['print_no']}",
                'document_id':'doc:'+identity,'metadata_hash':sha,
                'version':{'id':'version:'+identity+':'+sha,'document_id':'doc:'+identity,
                    'content_sha256':sha,'extracted_text':p['raw_text'],'input_version':sha,
                    'extraction_state':'read','source_url':p['document_url']}})
        return out

    def read(self,path):
        from urllib.parse import unquote
        self.calls.append(path)
        if path.startswith('monitor_alerts?'):return copy.deepcopy(list(self.alerts.values()))
        if 'full_reference=' in path:return []
        ids={unquote(x) for x in path.split('=in.(')[1].split(')')[0].split(',')}
        records=self.records()
        if path.startswith('psp_amendments?'):
            return [{k:r[k] for k in ('id','case_id','document_id')} for r in records if r['id'] in ids]
        if path.startswith('psp_cases?'):return [{'id':i,'lifecycle':{'label':'2. čtení'}} for i in ids]
        if path.startswith('psp_documents?'):
            return [{'id':r['document_id'],'metadata_hash':r['metadata_hash']} for r in records if r['document_id'] in ids]
        if path.startswith('psp_document_versions?'):
            return [copy.deepcopy(r['version']) for r in records if r['document_id'] in ids]+copy.deepcopy(self.extra_versions)
        if path.startswith('psp_source_links?'):return [{'version_id':i} for i in ids]
        raise AssertionError(path)

    def write(self,rows):
        self.processed.extend(r['entity_id'] for r in rows if r['alert_type']=='pn_relevance_assessment'
                              and r['metadata']['pn_relevance']['state']!='PENDING')
        self.alerts.update({r['id']:copy.deepcopy(r) for r in rows})

    def run(self,now):
        self.processed=[]
        return sync(self.read,self.write,self.rows,now=now)


def queue_rows(count,start=1000,submitted='2026-10-14'):
    return [{**pn(),'id':f'psp:amend:189:{i}','amendment_no':str(i),
             'document_url':f'https://www.psp.cz/sqw/text/orig2.sqw?idd={i}',
             'submitted_at':submitted+'T12:00:00+00:00'} for i in range(start,start+count)]


def test_twenty_pn_durable_queue_crosses_age_window_and_five_runs_do_not_duplicate():
    db=StoredPN(queue_rows(20))
    first=db.run(datetime(2026,11,4,tzinfo=timezone.utc))
    assert first['pn_assessed']==12 and first['pn_pending_remaining']==8
    pending=[r for r in db.alerts.values() if r['alert_type']=='pn_relevance_assessment'
             and r['metadata']['queue']['state']=='pending']
    assert len(pending)==8
    assert all(r['metadata']['checked_at'] is None and r['metadata']['pending_inputs']['metadata_revisions']
               and r['metadata']['pending_inputs']['version_refs'] for r in pending)
    identities={r['entity_id'] for r in pending}
    second=db.run(datetime(2026,11,5,tzinfo=timezone.utc))
    assert identities.issubset(db.processed) and second['pn_pending_remaining']==0
    # Unchanged completed inputs must not displace or recreate pending work.
    for hour in (1,2,3):db.run(datetime(2026,11,5,hour,tzinfo=timezone.utc))
    assert len(db.alerts)==40 # 20 assessments + exactly 20 substantive editions.
    assert all(r['metadata']['pn_relevance']['state']=='HIGH' for r in db.alerts.values() if r['alert_type']=='pn_relevance_assessment')


def test_unchanged_unverified_input_is_not_recomputed_or_reported_complete():
    db=StoredPN(queue_rows(1,submitted='2026-11-22'));now=datetime(2026,11,22,12,tzinfo=timezone.utc)
    def read(path):return []if path.startswith('psp_source_links?')else db.read(path)
    first=sync(read,db.write,db.rows,now=now)
    assert first['pn_unverified']==1
    retained=copy.deepcopy(db.alerts);processed=len(db.processed)
    second=sync(read,db.write,db.rows,now=now)
    assert second['pn_assessed']==0 and second['pn_unverified_unchanged']==1
    assert db.alerts==retained and len(db.processed)==processed


def test_new_day_alone_does_not_recompute_but_content_revision_does():
    db=StoredPN(queue_rows(1,submitted='2026-11-22'))
    first=sync(db.read,db.write,db.rows,now=datetime(2026,11,22,12,tzinfo=timezone.utc))
    assert first['pn_assessed']==1
    retained=copy.deepcopy(db.alerts)
    next_day=sync(db.read,db.write,db.rows,now=datetime(2026,11,23,12,tzinfo=timezone.utc))
    assert next_day['pn_assessed']==0 and db.alerts==retained
    db.rows[0]['raw_text'] += '\nV § 21 se mění odstavec 1.'
    revised=sync(db.read,db.write,db.rows,now=datetime(2026,11,23,12,tzinfo=timezone.utc))
    assert revised['pn_assessed']==1


def test_material_change_precedes_unchanged_daily_revalidation():
    db=StoredPN(queue_rows(24,submitted='2026-11-03'))
    db.run(datetime(2026,11,4,tzinfo=timezone.utc));db.run(datetime(2026,11,4,1,tzinfo=timezone.utc))
    db.rows[-1]['raw_text']=TEXT.replace('odstavec 6','odstavec 7')
    db.run(datetime(2026,11,5,tzinfo=timezone.utc))
    assert db.processed[0]=='psp:10:sd:1023'


def test_priority_is_new_then_material_change_then_deferred_before_routine():
    db=StoredPN(queue_rows(30,submitted='2026-11-03'))
    db.run(datetime(2026,11,4,tzinfo=timezone.utc))
    db.rows[0]['raw_text']=TEXT.replace('odstavec 6','odstavec 7')
    db.rows.extend(queue_rows(1,start=9000,submitted='2026-11-04'))
    report=db.run(datetime(2026,11,4,1,tzinfo=timezone.utc))
    assert db.processed[:2]==['psp:10:sd:9000','psp:10:sd:1000']
    assert report['pn_fairness_reserved']==0 and report['pn_assessed']==12
    assert all(int(i.rsplit(':',1)[1])>=1012 for i in db.processed[2:])


def test_old_pending_gets_fair_slots_under_continuous_new_arrivals():
    db=StoredPN(queue_rows(20));db.run(datetime(2026,11,4,tzinfo=timezone.utc))
    waiting={r['entity_id'] for r in db.alerts.values() if r['metadata'].get('queue',{}).get('state')=='pending'}
    seen=set();reserved=[]
    for cycle in range(1,6):
        db.rows.extend(queue_rows(12,start=2000+cycle*100,submitted='2026-11-05'))
        report=db.run(datetime(2026,11,5,cycle,tzinfo=timezone.utc))
        assert report['pn_assessed']==12
        reserved.append(report['pn_fairness_reserved']);seen.update(db.processed)
    assert waiting.issubset(seen)
    assert reserved==[0,2,2,2,2]
    assert len(db.alerts)==len(set(db.alerts))


def test_queued_revision_is_replaced_before_evaluation_and_ambiguous_versions_are_not_used():
    db=StoredPN(queue_rows(20));db.run(datetime(2026,11,4,tzinfo=timezone.utc))
    pending=next(r for r in db.alerts.values() if r['metadata'].get('queue',{}).get('state')=='pending')
    p=next(p for p in db.rows if 'psp:10:sd:'+p['amendment_no']==pending['entity_id'])
    old_hash=pending['metadata']['queue']['target_input_hash']
    p['raw_text']=TEXT.replace('odstavec 6','odstavec 8')
    db.run(datetime(2026,11,5,tzinfo=timezone.utc))
    current=db.alerts[pending['id']]
    assert current['metadata']['input_hash']!=old_hash
    assert current['metadata']['pn_relevance']['material_hash']==evaluate(p['raw_text'],PROOFS,fresh=True)['material_hash']
    # Same declared revision with two different readable payloads is a conflict,
    # not permission to select the stale version that happens to match legacy.
    newer=copy.deepcopy(next(r['version'] for r in db.records() if r['id']==pending['entity_id']))
    newer.update(id='newer-version',content_sha256='b'*64,extracted_text=TEXT.replace('odstavec 6','odstavec 9'))
    db.extra_versions=[newer]
    db.run(datetime(2026,11,6,tzinfo=timezone.utc))
    assert db.alerts[pending['id']]['metadata']['pn_relevance']['state']=='UNVERIFIED'


def test_review_is_durable_non_high_edition_with_phase_history():
    fixture=next(c for c in json.loads(FIXTURE.read_text(encoding='utf8'))['cases'] if c['id'].endswith(':2115'))
    evidence=[{**x,'id':'synthetic:'+x['id']} for x in fixture['proofs']]
    a=evaluate(fixture['text'],evidence,fresh=True)
    p={**pn(),'print_no':'213','amendment_no':'2115'}
    first=alert_rows(p,a,now='2026-11-04T12:00:00Z')
    assert first[1]['alert_type']=='pn_review_required' and first[1]['relevance_level']=='medium'
    assert first[1]['metadata']['pn_relevance']['source_versions']==evidence
    for i in range(5):
        p['status']='committee-review' if i else p['status']
        current=alert_rows(p,a,first,now='2026-11-05T12:00:00Z')
        assert [r['id'] for r in current]==[r['id'] for r in first]
    assert current[0]['metadata']['phase_history']


def test_previously_unalerted_review_is_archived_before_queued_revision_replaces_it():
    fixture=next(c for c in json.loads(FIXTURE.read_text(encoding='utf8'))['cases'] if c['id'].endswith(':2115'))
    # Synthetic unheld identity for review-edition mechanics only. Real2115 is
    # on installed HOLD43 and must not be newly assessed by this positive test.
    # The copied text is not evidence that a real PN90000 contains this text.
    p={**queue_rows(1,start=90000,submitted='2026-11-03')[0],'print_no':'213','raw_text':fixture['text']}
    db=StoredPN([p]);db.run(datetime(2026,11,4,tzinfo=timezone.utc))
    original=copy.deepcopy(db.alerts['psp:10:sd:90000:thematic-assessment']['metadata']['pn_relevance'])
    db.alerts={k:r for k,r in db.alerts.items() if r['alert_type']=='pn_relevance_assessment'}
    # Simulates an assessment stored by the approved previous candidate, before
    # review editions existed. No production record is changed by this test.
    db.rows[0]['raw_text']='V § 4 se doplňuje odstavec 2, který zní: „Rodinný bonus činí 100 Kč.“. Odůvodnění: Sociální opatření.'
    db.rows.extend(queue_rows(12,start=3000,submitted='2026-11-05'))
    db.run(datetime(2026,11,5,tzinfo=timezone.utc))
    assert db.alerts['psp:10:sd:90000:thematic-assessment']['metadata']['pn_relevance']['state']=='PENDING'
    reviews=[r for r in db.alerts.values() if r['alert_type']=='pn_review_required']
    assert len(reviews)==1 and reviews[0]['metadata']['pn_relevance']==original
    db.run(datetime(2026,11,5,1,tzinfo=timezone.utc))
    assert db.alerts['psp:10:sd:90000:thematic-assessment']['metadata']['pn_relevance']['state']=='NO_MATCH'
    assert len([r for r in db.alerts.values() if r['alert_type']=='pn_review_required'])==1
