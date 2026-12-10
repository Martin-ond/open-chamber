"""Append unknown phase inventory observations, never phase states/outcomes."""
import json
from copy import deepcopy
from datetime import datetime


def sql(rows, observed_at):
    datetime.fromisoformat(observed_at.replace('Z','+00:00'))
    rows=deepcopy(rows)
    if not rows or len(rows)>50:raise ValueError('Inventory observation batch must contain 1..50 PN')
    for row in rows:
        if set(row['inventories']) != {'committee','plenary'}:raise ValueError('Both phases required')
        for venue, inventory in row['inventories'].items():
            if inventory.get('state')!='unknown' or inventory.get('amendment_id')!=row['id'] or inventory.get('venue')!=venue:
                raise ValueError('Only scoped UNKNOWN observations are authorized here')
            inventory['observation']=dict(checked_at=observed_at,method='metadata_only_source_inventory_audit',
                                          fetched_new_content=False,changed_parliamentary_results=False)
        for venue, evidence in row.get('future_phases',{}).items():
            if (venue!='plenary' or evidence.get('amendment_id')!=row['id'] or evidence.get('fact')!='phase_not_started'
                    or evidence.get('verified') is not True or evidence.get('rule')!='completed_second_reading_current_guarantor_no_third_reading'
                    or evidence.get('source_url')!='https://www.psp.cz/eknih/cdrom/opendata/tisky.zip'):
                raise ValueError('Invalid future-phase evidence')
    payload=json.dumps(rows,ensure_ascii=False)
    if '$inventory$' in payload:raise ValueError('Unsafe SQL delimiter')
    return """BEGIN;
SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='60s';
DO $apply$
DECLARE p jsonb := $inventory$"""+payload+"""$inventory$::jsonb;
 item jsonb; old_row jsonb; updated jsonb; metadata jsonb; checks jsonb; phase jsonb; future jsonb; venue text; audit jsonb;
 t text; signature text; hashes jsonb := '{}';
BEGIN
 LOCK TABLE monitoring_private.sync_lease IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM monitoring_private.sync_lease WHERE expires_at>now()) THEN RAISE EXCEPTION 'Active lease'; END IF;
 FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename LOOP
  EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE',t);
  IF t='psp_amendments' THEN
   SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY r.id),'')) INTO signature FROM psp_amendments r
    WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(p) x WHERE x->>'id'=r.id);
  ELSE
   EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY to_jsonb(r)::text),'')) FROM public.%I r$q$,t) INTO signature;
  END IF;
  hashes:=hashes||jsonb_build_object(t,signature);
 END LOOP;
 IF EXISTS(SELECT 1 FROM psp_processing_jobs WHERE state='running') THEN RAISE EXCEPTION 'Running job'; END IF;
 FOR item IN SELECT value FROM jsonb_array_elements(p) LOOP
  SELECT to_jsonb(a) INTO STRICT old_row FROM psp_amendments a WHERE id=item->>'id';
  metadata:=old_row->'source_metadata'; checks:=coalesce(nullif(metadata->'result_checks','null'),'{}');
  FOREACH venue IN ARRAY ARRAY['committee','plenary'] LOOP
   IF item#>>ARRAY['inventories',venue,'case_id'] IS DISTINCT FROM old_row->>'case_id' THEN RAISE EXCEPTION 'Case mismatch'; END IF;
   phase:=coalesce(nullif(checks->venue,'null'),'{}');
   IF phase ? 'result_source_inventory' THEN RAISE EXCEPTION 'Inventory exists; review rather than overwrite'; END IF;
   future:=item#>ARRAY['future_phases',venue];
   IF future IS NOT NULL THEN
    IF phase->>'state'='VERIFIED RESULT' OR EXISTS(SELECT 1 FROM jsonb_array_elements(coalesce(nullif(metadata->'outcomes','null'),'[]')) o WHERE o->>'venue'=venue AND o->>'link_state'='verified') THEN RAISE EXCEPTION 'Do not replace verified result'; END IF;
    IF NOT EXISTS(SELECT 1 FROM psp_cases c WHERE c.id=old_row->>'case_id' AND c.lifecycle='open'
     AND c.source_metadata#>>'{lifecycle,state_id}'=future->>'registry_state_id'
     AND (c.source_metadata->'registry_history') @> (future->'history')) THEN RAISE EXCEPTION 'Lifecycle evidence drift'; END IF;
    IF (future->>'as_of')::timestamptz<now()-interval '24 hours' OR (future->>'as_of')::timestamptz>now() THEN RAISE EXCEPTION 'Stale future evidence'; END IF;
    IF coalesce(old_row->>'submitted_at',old_row->>'submitted_on') IS NULL OR coalesce(old_row->>'submitted_at',old_row->>'submitted_on')::timestamptz>(future->>'as_of')::timestamptz THEN RAISE EXCEPTION 'Submission order unverified'; END IF;
    audit:=coalesce(metadata->'result_check_audit','{}');
    audit:=audit||jsonb_build_object('metadata-future-'||venue,jsonb_build_object('previous',phase,'process_evidence',future,'changed_at',now(),'reason','fresh official registry proves next plenary phase has not started'));
    metadata:=jsonb_set(metadata,'{result_check_audit}',audit,true);
    phase:=phase||jsonb_build_object('state','NOT YET DECIDED','process_evidence',future,'reason','fresh_registry_phase_not_started','source_review_complete',false);
   END IF;
   IF phase->'source_inventory_complete'='true'::jsonb OR phase->'source_review_complete'='true'::jsonb THEN
    audit:=coalesce(metadata->'result_check_audit','{}');
    audit:=audit||jsonb_build_object('metadata-inventory-'||venue,jsonb_build_object('previous_source_inventory_complete',phase->'source_inventory_complete','previous_source_review_complete',phase->'source_review_complete','changed_at',now(),'reason','legacy PN registry completeness does not certify phase source inventory'));
    metadata:=jsonb_set(metadata,'{result_check_audit}',audit,true);
   END IF;
   phase:=phase||jsonb_build_object('result_source_inventory',item#>ARRAY['inventories',venue],'source_inventory_complete',false,'source_review_complete',false);
   checks:=jsonb_set(checks,ARRAY[venue],phase,true);
  END LOOP;
  metadata:=jsonb_set(metadata,'{result_checks}',checks,true);
  UPDATE psp_amendments SET source_metadata=metadata WHERE id=item->>'id';
  SELECT to_jsonb(a) INTO STRICT updated FROM psp_amendments a WHERE id=item->>'id';
  IF updated IS DISTINCT FROM old_row||jsonb_build_object('source_metadata',metadata) THEN RAISE EXCEPTION 'Unexpected PN mutation'; END IF;
 END LOOP;
 FOR t IN SELECT jsonb_object_keys(hashes) LOOP
  IF t='psp_amendments' THEN
   SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY r.id),'')) INTO signature FROM psp_amendments r
    WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(p) x WHERE x->>'id'=r.id);
  ELSE
   EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY to_jsonb(r)::text),'')) FROM public.%I r$q$,t) INTO signature;
  END IF;
  IF signature IS DISTINCT FROM hashes->>t THEN RAISE EXCEPTION 'Unexpected mutation %',t; END IF;
 END LOOP;
END $apply$;
COMMIT;
"""
