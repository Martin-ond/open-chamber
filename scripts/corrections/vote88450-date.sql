-- Approved single-event data correction. No schema or RPC modification.
-- Official evidence captured 2026-09-27; see vote88450-date-evidence.json.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
DO $correction$
DECLARE
 target constant text := 'psp:event:15c245829626bf5f80d8ae7114fc0eaa97f5b5f0bbdb5efd7e58b337d45e2399';
 correction_id constant text := 'vote88450-date-20260927';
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
  IF before_row->>'occurred_on'<>'2026-09-08' OR before_row->'metadata' ? 'date_conflict' THEN
   RAISE EXCEPTION 'Previously corrected event has drifted';
  END IF;
  RETURN;
 END IF;
 IF before_row->>'change_type' IS DISTINCT FROM 'vote' OR before_row->>'body_id' IS DISTINCT FROM 'PSP'
  OR before_row->>'occurred_on' IS DISTINCT FROM '2026-08-24' OR before_row->>'occurred_precision' IS DISTINCT FROM 'date'
  OR before_row->>'interpretation_state' IS DISTINCT FROM 'blocked'
  OR before_row->'metadata'->>'official_id' IS DISTINCT FROM 'vote:88450'
  OR before_row->'metadata'->>'vote_url' IS DISTINCT FROM 'https://www.psp.cz/sqw/hlasy.sqw?G=88450'
  OR before_row#>>'{metadata,date_conflict,previous,on}' IS DISTINCT FROM '2026-08-24'
  OR before_row#>>'{metadata,date_conflict,observed,on}' IS DISTINCT FROM '2026-09-08'
  OR before_row#>>'{metadata,registry_history,date}' IS DISTINCT FROM '2026-09-08 00:00' THEN
  RAISE EXCEPTION 'Unexpected event identity or conflict; correction aborted';
 END IF;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY to_jsonb(r)::text),'')) FROM public.%I r WHERE $1<>'psp_parliamentary_events' OR to_jsonb(r)->>'id'<>$2$q$,t)
   INTO fingerprint USING t,target;
  fingerprints:=fingerprints||jsonb_build_object(t,fingerprint);
 END LOOP;
 audit:=jsonb_build_object('correction_id',correction_id,'corrected_at',clock_timestamp(),
  'authorized_by','Explicit user approval for vote 88450 only',
  'reason','Historical history_events/date_in selected 24 August dispatch date; official voting header and explicit history voting clause confirm 8 September',
  'before_row',before_row,'after_date','2026-09-08','after_interpretation_state','pending',
  'other_application_rows_md5',fingerprints,
  'evidence','{"vote88450": {"url": "https://www.psp.cz/sqw/hlasy.sqw?G=88450", "sha256": "be6e2a955f7c465af2b1e6ffe459fdc9c74bc3268807278f42b249193ce92e5c", "date": "2026-09-08", "quote": "30. schůze, 33. hlasování , 8. září 2026, 20:28:00 Návrh zákona o státních zaměstnancích - související"}, "history77": {"url": "https://www.psp.cz/sqw/historie.sqw?o=10&t=77", "sha256": "2996cdff9854763edafdaf35df6816cb7644f9e012582280c6179ae5407a0047", "quote": "Návrh zákona ve znění, ve kterém byl postoupen Senátu rozeslán 24. 8. 2026 poslancům jako tisk 77/6 . Dokument Senátu doručen sněmovně a rozeslán 24. 8. 2026 poslancům jako tisk 77/7 . O návrhu zákona vráceném Senátem hlasováno 8. 9. 2026 na 30. schůzi. Sněmovna setrvala na původním návrhu zákona (hlasování č. 33 , usnesení č. 271 )."}}'::jsonb);
 UPDATE public.psp_parliamentary_events SET occurred_on='2026-09-08',interpretation_state='pending',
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
