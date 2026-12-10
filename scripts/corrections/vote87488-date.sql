-- Approved single-event data correction. No schema or RPC modification.
-- Official evidence captured 2026-09-27; see vote87488-date-evidence.json.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
DO $correction$
DECLARE
 target constant text := 'psp:event:759999cc841bd0a6c4dd585f8686ccb8db716853286208bc299892aaaef08365';
 correction_id constant text := 'vote87488-date-20260927';
 tables constant text[] := ARRAY['agenda_items','allowed_users','amendments','category_rules','client_relevance','client_rules','committee_documents','event_watch_state','events','item_annotations','item_people','legislative_prints','monitor_alerts','people','psp_amendments','psp_cases','psp_coverage_checks','psp_coverage_scopes','psp_document_versions','psp_documents','psp_event_cases','psp_event_documents','psp_parliamentary_events','psp_processing_jobs','psp_source_links','psp_source_references','sync_runs'];
 t text; before_row jsonb; after_row jsonb; fingerprints jsonb := '{}'; fingerprint text;
 audit jsonb;
BEGIN
 LOCK TABLE monitoring_private.sync_lease IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM monitoring_private.sync_lease WHERE expires_at>now()) THEN
  RAISE EXCEPTION 'Active sync lease; correction aborted';
 END IF;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE',t);
 END LOOP;
 IF EXISTS(SELECT 1 FROM public.psp_processing_jobs WHERE state='running') THEN
  RAISE EXCEPTION 'Running processing job; correction aborted';
 END IF;
 SELECT to_jsonb(e) INTO STRICT before_row FROM public.psp_parliamentary_events e WHERE id=target;
 IF before_row->'metadata'->'data_corrections' ? correction_id THEN
  IF before_row->>'occurred_on'<>'2026-05-26' OR before_row->'metadata' ? 'date_conflict' THEN
   RAISE EXCEPTION 'Previously corrected event has drifted';
  END IF;
  RETURN;
 END IF;
 IF before_row->>'change_type' IS DISTINCT FROM 'vote' OR before_row->>'body_id' IS DISTINCT FROM 'PSP'
  OR before_row->>'occurred_on' IS DISTINCT FROM '2026-05-07' OR before_row->>'occurred_precision' IS DISTINCT FROM 'date'
  OR before_row->>'interpretation_state' IS DISTINCT FROM 'blocked'
  OR before_row->'metadata'->>'official_id' IS DISTINCT FROM 'vote:87488'
  OR before_row->'metadata'->>'vote_url' IS DISTINCT FROM 'https://www.psp.cz/sqw/hlasy.sqw?g=87488'
  OR before_row#>>'{metadata,date_conflict,previous,on}' IS DISTINCT FROM '2026-05-07'
  OR before_row#>>'{metadata,date_conflict,observed,on}' IS DISTINCT FROM '2026-05-26'
  OR before_row#>>'{metadata,registry_history,date}' IS DISTINCT FROM '2026-05-26 00:00' THEN
  RAISE EXCEPTION 'Unexpected event identity or conflict; correction aborted';
 END IF;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY to_jsonb(r)::text),'')) FROM public.%I r WHERE $1<>'psp_parliamentary_events' OR to_jsonb(r)->>'id'<>$2$q$,t)
   INTO fingerprint USING t,target;
  fingerprints:=fingerprints||jsonb_build_object(t,fingerprint);
 END LOOP;
 audit:=jsonb_build_object('correction_id',correction_id,'corrected_at',clock_timestamp(),
  'authorized_by','Explicit user approval for vote 87488 only',
  'reason','History parser selected 7 May document dispatch date instead of explicit 26 May voting clause',
  'before_row',before_row,'after_date','2026-05-26','after_interpretation_state','pending',
  'other_application_rows_md5',fingerprints,
  'evidence','{"vote87488": {"url": "https://www.psp.cz/sqw/hlasy.sqw?g=87488", "sha256": "5d39b65f71f8a83372163ddf233e171f52267b6567075d135d3cfb1aff75fb6b", "quote": "Hlasování Poslanecké sněmovny - 20/56 Přejít na hlavní navigaci Přejít na navigaci sekce Nacházíte se: Úvod › Jednání a dokumenty › Hlasování › 20. schůze › 26. května 2026 20. schůze, 56. hlasování , 26. května 2026, 22:00:00 Novela z. o pojistném na sociální zabezpečení Dle poslaneckých klubů Dle volebních krajů Minulé Následující NÁVRH BYL PŘIJAT Přítomno: 158 | Je třeba: 101 A Ano: 118 N Ne: 0 0 Nepřihlášen: 17 M Omluven: 25 Z Zdržel se: 40 ANO2011 ( A Ano: 77 M Omluven: 3 ) A Věra Adámková M Andrej Babiš A Ondřej Babka M Pavel Bartoň A Jana Berkovcová A Drahomír Blažej A Jiří Bouška A Milan Brázdil A František Bureš A Jana Demjanová A Denis Doksanský A Lenka Dražilová A Jaroslav Faltýne"}, "history11": {"url": "https://www.psp.cz/sqw/historie.sqw?o=10&t=11", "sha256": "71b6ba59aba5ba1d4a3293699246c59d3e5b8a60addafea9995597bb315e5601", "quote": "Návrh zákona ve znění, ve kterém byl postoupen Senátu rozeslán 7. 5. 2026 poslancům jako tisk 11/7 . Dokument Senátu doručen sněmovně a rozeslán 7. 5. 2026 poslancům jako tisk 11/8 . O návrhu zákona vráceném Senátem hlasováno 26. 5. 2026 na 20. schůzi. Sněmovna setrvala na původním návrhu zákona (hlasování č. 56 , usnesení č. 183 )."}}'::jsonb);
 UPDATE public.psp_parliamentary_events SET occurred_on='2026-05-26',interpretation_state='pending',
  metadata=(metadata-'date_conflict')||jsonb_build_object('data_corrections',
    coalesce(metadata->'data_corrections','{}')||jsonb_build_object(correction_id,audit))
 WHERE id=target;
 SELECT to_jsonb(e) INTO STRICT after_row FROM public.psp_parliamentary_events e WHERE id=target;
 IF (after_row-ARRAY['occurred_on','interpretation_state','metadata']) IS DISTINCT FROM
    (before_row-ARRAY['occurred_on','interpretation_state','metadata'])
   OR ((after_row->'metadata')-'data_corrections') IS DISTINCT FROM ((before_row->'metadata')-'date_conflict'-'data_corrections') THEN
  RAISE EXCEPTION 'Unexpected change to target event';
 END IF;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY to_jsonb(r)::text),'')) FROM public.%I r WHERE $1<>'psp_parliamentary_events' OR to_jsonb(r)->>'id'<>$2$q$,t)
   INTO fingerprint USING t,target;
  IF fingerprint IS DISTINCT FROM fingerprints->>t THEN
   RAISE EXCEPTION 'Unexpected side effect in %; rolled back',t;
  END IF;
 END LOOP;
END
$correction$;
COMMIT;
