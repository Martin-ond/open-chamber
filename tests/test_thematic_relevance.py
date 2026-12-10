"""Topic model regressions against the same immutable source material."""
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch,Mock
import thematic_relevance as topic

ROOT=Path(__file__).parents[1]
PROOF=[{'id':'version:1','url':'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','sha256':'a'*64}]


class ThematicRelevanceTests(unittest.TestCase):
    def test_taxonomy_matches_verified_thematic_version(self):
        data=(ROOT/'config/thematic-topics.json').read_bytes().replace(b'\r\n',b'\n')
        self.assertEqual(hashlib.sha256(data).hexdigest(),'38853f8a4eb27574974998a6831d616ef551585c9c7ae838ba43e688ef5d1c60')
        self.assertEqual(len(topic.TAXONOMY['topics']),50)

    def test_real_source_corpus_no_individual_classifications(self):
        cases=json.loads((ROOT/'tests/fixtures/thematic-source-documents.json').read_text(encoding='utf8'))['cases']
        counts={}
        for c in cases:
            self.assertEqual(hashlib.sha256(c['text'].encode()).hexdigest(),c['text_sha256'])
            a=topic.evaluate(c['text'],[{'id':c['version_id'],'url':c['source_url'],'sha256':c['binary_sha256']}],fresh=True)
            counts[a['regulatory_level']]=counts.get(a['regulatory_level'],0)+1
            for area in a['areas']:
                self.assertNotIn('client',area);self.assertNotIn('score',area)
                self.assertTrue(area['source_versions']);self.assertTrue(area['reason'])
            self.assertNotIn('clients',a)
        self.assertGreaterEqual(len(cases),8)
        self.assertIn('direct',counts)

    def test_regulated_actor_and_operative_change_required_for_direct(self):
        text='V § 21b se doplňuje odstavec 3, který zní:\nŘidič taxislužby musí prokázat odbornou způsobilost.'
        a=topic.evaluate(text,PROOF,fresh=True)
        self.assertEqual(a['regulatory_level'],'direct')
        weak=topic.evaluate('Návrh se zabývá taxislužbou.\nOdůvodnění:\nTaxislužba je významná.',PROOF,fresh=True)
        self.assertEqual(weak['regulatory_level'],'unverified')

    def test_missing_or_stale_source_is_not_negative(self):
        for text,proof,fresh in [('',PROOF,True),('V § 1 se slovo mění.',[],True),('V § 1 se slovo mění.',PROOF,False)]:
            self.assertEqual(topic.evaluate(text,proof,fresh=fresh)['regulatory_level'],'unverified')

    def test_context_does_not_join_different_agenda_items_into_direct(self):
        a=topic.evaluate_context([{'id':'a','text':'taxi','url':PROOF[0]['url']},{'id':'b','text':'musí mít povolení','url':PROOF[0]['url']}],complete=True)
        self.assertNotEqual(a['regulatory_level'],'direct')


    def test_source_company_name_is_not_redacted(self):
        text='V § 1 se doplňuje věta, která zní:\nSpolečnost FictionalCompany musí zveřejnit pravidla platebních služeb.'
        a=topic.evaluate(text,PROOF,fresh=True)
        self.assertEqual(a['text_sha256'],hashlib.sha256(text.encode()).hexdigest())
        self.assertTrue(any('FictionalCompany' in x.get('evidence','') for x in a['areas']))

    def test_incremental_alert_identity_does_not_replace_legacy(self):
        pn={'id':'psp:amend:1:1','print_no':'1','amendment_no':'1','document_url':PROOF[0]['url']}
        a=topic.evaluate('V § 21b se doplňuje odstavec 3, který zní:\nŘidič taxislužby musí mít oprávnění.',PROOF,fresh=True)
        rows=topic.build_alerts(pn,a)
        self.assertEqual(rows[0]['id'],'psp:10:sd:1:thematic-assessment')
        self.assertTrue(all(r['metadata']['relevance_model']==topic.MODEL for r in rows))
        for level,score in [('direct',9),('potential',6),('thematic',2),('none',0),('unverified',None)]:
            projected=topic.build_alerts(pn,{**a,'regulatory_level':level})
            self.assertTrue(all(r['relevance_score']==score for r in projected))

    def test_daily_continuation_keeps_history_and_is_idempotent(self):
        from datetime import datetime,timezone
        from test_pn_independent_relevance import StoredPN,queue_rows
        db=StoredPN(queue_rows(2,start=90001))
        now=datetime(2026,11,24,tzinfo=timezone.utc)
        result=topic.sync_pn(db.read,db.write,db.rows,now=now)
        self.assertEqual(result['pn_assessed'],2)
        rows=json.loads(json.dumps(list(db.alerts.values())))
        self.assertTrue(all(r['metadata']['relevance_model']==topic.MODEL for r in rows))
        result=topic.sync_pn(db.read,db.write,db.rows,now=now)
        self.assertEqual(result['pn_assessed'],0)
        self.assertEqual(rows,list(db.alerts.values()))
        db.rows[0]['status']='committee-review'
        result=topic.sync_pn(db.read,db.write,db.rows,now=now)
        self.assertGreater(result['pn_assessed'],0)
        self.assertTrue(any(r['metadata']['phase_history'] for r in db.alerts.values() if r['alert_type']=='pn_relevance_assessment'))

    def test_active_entry_points_do_not_publish_client_rows(self):
        for name in ('sync_thematic_relevance.py','sync_committee_watch.py','legislative_enrich.py','sync_changes.py'):
            text=(ROOT/'scraper'/name).read_text(encoding='utf8')
            self.assertNotIn("'client_rules?",text)
            self.assertNotIn("'client_relevance'",text)

    def test_daily_scoped_inputs_and_publisher_cas_stop(self):
        from test_pn_independent_relevance import StoredPN,queue_rows
        db=StoredPN(queue_rows(3,start=91001))
        chosen={('amendment',db.rows[0]['id'])}
        result=topic.sync_pn(db.read,db.write,db.rows,only_entities=chosen)
        self.assertEqual(result['pn_assessed'],1)
        self.assertEqual({r['entity_id'] for r in db.alerts.values()},{'psp:10:sd:91001'})
        db.rows[0]['raw_text']+='\nV § 21 se doplňuje nový odstavec.'
        fail=Mock(side_effect=ValueError('ALERT_UPDATE_CAS_CONFLICT'))
        with self.assertRaisesRegex(ValueError,'CAS_CONFLICT'):topic.sync_pn(db.read,fail,db.rows,only_entities=chosen)
        self.assertEqual(fail.call_count,1)

    def test_daily_held_version_is_not_evaluated(self):
        from test_pn_independent_relevance import StoredPN,queue_rows
        db=StoredPN(queue_rows(1,start=92001));version=db.records()[0]['version']['id']
        with patch.object(topic,'PROTECTED_VERSIONS',frozenset({version})):
            result=topic.sync_pn(db.read,db.write,db.rows)
        self.assertEqual(result['pn_assessed'],0);self.assertEqual(result['pn_held'],1);self.assertFalse(db.alerts)

    def test_missing_daily_source_retains_uncertainty(self):
        from test_pn_independent_relevance import StoredPN,queue_rows
        db=StoredPN(queue_rows(1,start=93001))
        result=topic.sync_pn(db.read,db.write,db.rows,freshness=lambda _:False)
        self.assertEqual(result['pn_unverified'],1)
        self.assertTrue(all(r['metadata']['pn_relevance']['regulatory_level']=='unverified' for r in db.alerts.values()))

    def test_actual_daily_entry_uses_no_portfolio_queries(self):
        import sync_thematic_relevance as runner
        calls=[]
        def read(api,key,path):
            calls.append(path);self.assertFalse(path.startswith(('client_rules?','client_relevance?')));return []
        with patch.dict('os.environ',{'SUPABASE_URL':'https://example.test','SUPABASE_SERVICE_ROLE_KEY':'test'}),patch.object(runner,'get_all',read):
            self.assertEqual(runner.main(canonical_case_ids=[])['relevance_changed'],0)
        self.assertTrue(calls)


if __name__=='__main__':unittest.main()
