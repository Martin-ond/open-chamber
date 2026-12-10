-- Explicitly authorized correction of ONE case edge. No schema/RPC changes.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
DO $correction$
DECLARE
 target constant text := 'psp:event:5ec2befe62134e9d2484db8323ed1f620686974b53ee030295eaa877fade6c72';
 bad_case constant text := 'psp:10:print:116';
 correction_id constant text := 'vote87221-print-link-20260927';
 tables constant text[] := ARRAY['agenda_items','allowed_users','amendments','category_rules','client_relevance','client_rules','committee_documents','event_watch_state','events','item_annotations','item_people','legislative_prints','monitor_alerts','people','psp_amendments','psp_cases','psp_coverage_checks','psp_coverage_scopes','psp_document_versions','psp_documents','psp_event_cases','psp_event_documents','psp_parliamentary_events','psp_processing_jobs','psp_source_links','psp_source_references','sync_runs'];
 t text; before_row jsonb; after_row jsonb; old_edge jsonb; fingerprints jsonb := '{}'; fingerprint text;
 predicate constant text := $p$NOT ($1='psp_parliamentary_events' AND to_jsonb(r)->>'id'=$2) AND NOT ($1='psp_event_cases' AND to_jsonb(r)->>'event_id'=$2 AND to_jsonb(r)->>'case_id'=$3)$p$;
BEGIN
 LOCK TABLE monitoring_private.sync_lease IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM monitoring_private.sync_lease WHERE expires_at>now()) THEN RAISE EXCEPTION 'Active lease'; END IF;
 FOREACH t IN ARRAY tables LOOP EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE',t); END LOOP;
 IF EXISTS(SELECT 1 FROM public.psp_processing_jobs WHERE state='running') THEN RAISE EXCEPTION 'Running job'; END IF;
 SELECT to_jsonb(e) INTO STRICT before_row FROM public.psp_parliamentary_events e WHERE id=target;
 IF before_row->'metadata'->'data_corrections' ? correction_id THEN
  IF EXISTS(SELECT 1 FROM public.psp_event_cases WHERE event_id=target AND case_id=bad_case) THEN RAISE EXCEPTION 'Invalid edge recreated'; END IF;
  RETURN;
 END IF;
 IF before_row->>'occurred_on' IS DISTINCT FROM '2026-04-21'
    OR before_row->>'interpretation_state' IS DISTINCT FROM 'blocked'
    OR before_row->'metadata'->>'official_id' IS DISTINCT FROM 'vote:87221'
    OR (before_row->'metadata'->'data_corrections' ? 'vote87221-date-20260927') IS NOT TRUE THEN
  RAISE EXCEPTION 'Unexpected event state';
 END IF;
 SELECT to_jsonb(r) INTO STRICT old_edge FROM public.psp_event_cases r WHERE event_id=target AND case_id=bad_case;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format('SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'''' ORDER BY to_jsonb(r)::text),'''')) FROM public.%I r WHERE %s',t,predicate)
   INTO fingerprint USING t,target,bad_case;
  fingerprints:=fingerprints||jsonb_build_object(t,fingerprint);
 END LOOP;
 UPDATE public.psp_parliamentary_events SET metadata=metadata||jsonb_build_object('data_corrections',
  coalesce(metadata->'data_corrections','{}')||jsonb_build_object(correction_id,jsonb_build_object(
   'corrected_at',clock_timestamp(),'action','invalidate_case_edge','before_row',before_row,'before_edge',old_edge,
   'reason','Retrospective reference to a 2019 vote in ST116 debate incorrectly linked the official 2026 state final account timetable vote. Page context is not voting subject.',
   'official_source','https://www.psp.cz/sqw/hlasy.sqw?g=87221',
   'transcript_source','https://www.psp.cz/eknih/2025ps/stenprot/014schuz/bqbs/b23101201.htm',
   'evidence',before_row->'metadata'->'data_corrections'->'vote87221-date-20260927'->'evidence',
   'authorized_by','Explicit user approval: invalidate 87221/ST116 only; preserve event/date/result/provenance',
   'other_application_rows_md5',fingerprints))) WHERE id=target;
 DELETE FROM public.psp_event_cases WHERE event_id=target AND case_id=bad_case;
 SELECT to_jsonb(e) INTO STRICT after_row FROM public.psp_parliamentary_events e WHERE id=target;
 IF (after_row-'metadata') IS DISTINCT FROM (before_row-'metadata')
 OR ((after_row->'metadata')-'data_corrections') IS DISTINCT FROM ((before_row->'metadata')-'data_corrections')
 OR ((after_row->'metadata'->'data_corrections')-correction_id) IS DISTINCT FROM (before_row->'metadata'->'data_corrections') THEN
  RAISE EXCEPTION 'Unexpected event mutation';
 END IF;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format('SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'''' ORDER BY to_jsonb(r)::text),'''')) FROM public.%I r WHERE %s',t,predicate)
   INTO fingerprint USING t,target,bad_case;
  IF fingerprint IS DISTINCT FROM fingerprints->>t THEN RAISE EXCEPTION 'Side effect in %',t; END IF;
 END LOOP;
END $correction$;
COMMIT;
