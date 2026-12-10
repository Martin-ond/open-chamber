-- PHASE D ONLY: deliberately NOT in supabase/migrations.
-- Never run with db push/reset or a recursive SQL sweep.
-- Requires separately approved B (real authenticated REST) and C (production UI).
-- In a dedicated DBA session only, after recording B/C evidence and approval:
-- SET psp.client_read_boundary_cutover = 'B_C_THEMATIC_VERIFIED_AND_APPROVED';
-- Then execute this entire file with stop-on-error. This session assertion is
-- an operator acknowledgement, NOT proof that B/C ran and NOT an auth bypass.
-- No new table, persisted checkpoint, scheduler or privileged RPC is introduced.
begin;
do $phase_d$
begin
 if current_setting('psp.client_read_boundary_cutover',true) is distinct from 'B_C_THEMATIC_VERIFIED_AND_APPROVED' then
  raise exception 'STOP: phase D requires explicit approval after authenticated REST and frontend acceptance';
 end if;
 if (select count(*) from pg_class c join pg_namespace n on n.oid=c.relnamespace
     where n.nspname='public' and c.relkind='v' and c.relname=any(array['ui_read_agenda_items','ui_read_amendments','ui_read_committee_documents','ui_read_event_watch_state','ui_read_events','ui_read_legislative_prints','ui_read_monitor_alerts','ui_read_psp_amendments','ui_read_psp_cases','ui_read_psp_coverage_checks','ui_read_psp_coverage_scopes','ui_read_psp_document_versions','ui_read_psp_documents','ui_read_psp_parliamentary_events','ui_read_psp_source_links','ui_read_psp_source_references','ui_read_sync_runs','ui_read_client_relevance','ui_read_thematic_relevance'])
       and c.reloptions @> array['security_barrier=true','security_invoker=false'])<>19 then
  raise exception 'STOP: phase A guarded views missing or changed';
 end if;
end $phase_d$;
revoke select on public."agenda_items" from public,anon,authenticated;
revoke select("id","event_id","position","title","print_no","categories","suggested_relevance","source_url","status","last_seen_at","annotation","summary","legislative_status","detail_url","print_institution") on public."agenda_items" from public,anon,authenticated;
revoke select on public."amendments" from public,anon,authenticated;
revoke select("id","institution","print_no","amendment_no","proposer","title","summary","submitted_at","source_url","document_url","raw_text","updated_at","metadata","period") on public."amendments" from public,anon,authenticated;
revoke select on public."committee_documents" from public,anon,authenticated;
revoke select("id","event_id","institution","print_no","title","document_url","document_type","proposer","summary","raw_text","first_seen_at","last_seen_at","first_seen_phase","metadata") on public."committee_documents" from public,anon,authenticated;
revoke select on public."event_watch_state" from public,anon,authenticated;
revoke select("event_id","lifecycle_state","watch_until","last_checked_at","outcome_seen_at","known_document_count","metadata") on public."event_watch_state" from public,anon,authenticated;
revoke select on public."events" from public,anon,authenticated;
revoke select("id","source_type","event_type","title","organ_name","meeting_no","event_date","event_time","source_url","status","source_updated_at","last_seen_at","raw","institution","period") on public."events" from public,anon,authenticated;
revoke select on public."legislative_prints" from public,anon,authenticated;
revoke select("id","institution","print_no","title","status","summary","source_url","related_psp_print_no","updated_at","metadata","period") on public."legislative_prints" from public,anon,authenticated;
revoke select on public."monitor_alerts" from public,anon,authenticated;
revoke select("id","alert_type","event_id","entity_type","entity_id","print_no","title","summary","relevance_score","relevance_level","source_url","detected_at","metadata","institution","period","occurred_at","first_detected_at","status","change_key") on public."monitor_alerts" from public,anon,authenticated;
revoke select on public."psp_amendments" from public,anon,authenticated;
revoke select("id","case_id","document_id","period","sd_no","official_sd_id","proposer","submitted_on","submitted_at","source_metadata") on public."psp_amendments" from public,anon,authenticated;
revoke select on public."psp_cases" from public,anon,authenticated;
revoke select("id","period","print_no","official_registry_id","legacy_id","title","psp_type","lifecycle","processing_scope","scope_reasons","metadata_hash","first_detected_at","last_verified_at","source_metadata") on public."psp_cases" from public,anon,authenticated;
revoke select on public."psp_coverage_checks" from public,anon,authenticated;
revoke select("id","scope_id","dimension","checked_at","status","expected_count","actual_count","source_complete","parser_version","details") on public."psp_coverage_checks" from public,anon,authenticated;
revoke select on public."psp_coverage_scopes" from public,anon,authenticated;
revoke select("id","period","category","content_start","case_id","definition","checkpoint","first_detected_at","last_verified_at") on public."psp_coverage_scopes" from public,anon,authenticated;
revoke select on public."psp_document_versions" from public,anon,authenticated;
revoke select("id","document_id","media_type","content_sha256","extraction_state","parser_version","extracted_text","first_detected_at","last_verified_at","metadata") on public."psp_document_versions" from public,anon,authenticated;
revoke select on public."psp_documents" from public,anon,authenticated;
revoke select("id","case_id","document_kind","full_reference","title","psp_type","category","published_on","published_at","published_precision","first_detected_at","last_verified_at","metadata_hash","source_metadata") on public."psp_documents" from public,anon,authenticated;
revoke select on public."psp_parliamentary_events" from public,anon,authenticated;
revoke select("id","period","change_type","institution","body_id","body_name","occurred_on","occurred_at","occurred_precision","first_detected_at","last_verified_at","parent_event_id","interpretation_state","lifecycle_stage","parser_version","metadata") on public."psp_parliamentary_events" from public,anon,authenticated;
revoke select on public."psp_source_links" from public,anon,authenticated;
revoke select("id","source_id","case_id","document_id","version_id","amendment_id","event_id","relationship","evidence") on public."psp_source_links" from public,anon,authenticated;
revoke select on public."psp_source_references" from public,anon,authenticated;
revoke select("id","source_type","original_url","canonical_url","parser_version","first_detected_at","last_verified_at","source_metadata") on public."psp_source_references" from public,anon,authenticated;
revoke select on public."sync_runs" from public,anon,authenticated;
revoke select("id","started_at","finished_at","status","message","stats") on public."sync_runs" from public,anon,authenticated;
revoke select on public."client_relevance" from public,anon,authenticated;
revoke select("entity_type","entity_id","client_name","score","level","reason","updated_at","input_hash","rule_version") on public."client_relevance" from public,anon,authenticated;
revoke select on public."client_rules" from public,anon,authenticated;
revoke select("client_name","keywords","strong_keywords","context","enabled","updated_at") on public."client_rules" from public,anon,authenticated;
-- Abort the entire transaction rather than silently leave an inherited,
-- SET ROLE, column-grant, view or SECURITY DEFINER path open. No role membership
-- or unrelated grant is silently rewritten; unexpected paths need fresh review.
do $effective_access$
declare rel text; role_name text;
begin
 foreach rel in array array['agenda_items','amendments','committee_documents','event_watch_state','events','legislative_prints','monitor_alerts','psp_amendments','psp_cases','psp_coverage_checks','psp_coverage_scopes','psp_document_versions','psp_documents','psp_parliamentary_events','psp_source_links','psp_source_references','sync_runs','client_relevance','client_rules'] loop
  foreach role_name in array array['anon','authenticated'] loop
   if has_table_privilege(role_name,'public.'||quote_ident(rel),'SELECT')
      or has_any_column_privilege(role_name,'public.'||quote_ident(rel),'SELECT') then
    raise exception 'STOP: effective source SELECT remains for % on %',role_name,rel;
   end if;
  end loop;
 end loop;
 if exists(select 1 from pg_roles r where r.rolname not in('anon','authenticated')
   and (pg_has_role('anon',r.oid,'MEMBER') or pg_has_role('authenticated',r.oid,'MEMBER'))
   and (r.rolsuper or r.rolbypassrls or exists(select 1 from unnest(array['agenda_items','amendments','committee_documents','event_watch_state','events','legislative_prints','monitor_alerts','psp_amendments','psp_cases','psp_coverage_checks','psp_coverage_scopes','psp_document_versions','psp_documents','psp_parliamentary_events','psp_source_links','psp_source_references','sync_runs','client_relevance','client_rules']) t
     where has_table_privilege(r.oid,('public.'||quote_ident(t))::regclass,'SELECT')
       or has_any_column_privilege(r.oid,('public.'||quote_ident(t))::regclass,'SELECT')))) then
  raise exception 'STOP: inherited or SET ROLE source access requires separate review';
 end if;
 if exists(select 1 from pg_class v join pg_namespace n on n.oid=v.relnamespace
   join pg_rewrite w on w.ev_class=v.oid join pg_depend d on d.objid=w.oid
   join pg_class src on src.oid=d.refobjid join pg_namespace sn on sn.oid=src.relnamespace
   where n.nspname='public' and v.relkind in('v','m') and not(v.relname=any(array['ui_read_agenda_items','ui_read_amendments','ui_read_committee_documents','ui_read_event_watch_state','ui_read_events','ui_read_legislative_prints','ui_read_monitor_alerts','ui_read_psp_amendments','ui_read_psp_cases','ui_read_psp_coverage_checks','ui_read_psp_coverage_scopes','ui_read_psp_document_versions','ui_read_psp_documents','ui_read_psp_parliamentary_events','ui_read_psp_source_links','ui_read_psp_source_references','ui_read_sync_runs','ui_read_client_relevance','ui_read_thematic_relevance']))
     and sn.nspname='public' and src.relname=any(array['agenda_items','amendments','committee_documents','event_watch_state','events','legislative_prints','monitor_alerts','psp_amendments','psp_cases','psp_coverage_checks','psp_coverage_scopes','psp_document_versions','psp_documents','psp_parliamentary_events','psp_source_links','psp_source_references','sync_runs','client_relevance','client_rules'])
     and (has_table_privilege('anon',v.oid,'SELECT') or has_table_privilege('authenticated',v.oid,'SELECT')
       or has_any_column_privilege('anon',v.oid,'SELECT') or has_any_column_privilege('authenticated',v.oid,'SELECT'))) then
  raise exception 'STOP: alternative exposed source view requires separate review';
 end if;
 if exists(select 1 from pg_proc p join pg_namespace n on n.oid=p.pronamespace
   where n.nspname in('public','monitoring_private') and p.prosecdef
     and p.oid<> 'monitoring_private.allowed()'::regprocedure
     and (has_function_privilege('anon',p.oid,'EXECUTE') or has_function_privilege('authenticated',p.oid,'EXECUTE'))) then
  raise exception 'STOP: unexpected user-executable SECURITY DEFINER requires separate review';
 end if;
end $effective_access$;
notify pgrst,'reload schema';
commit;
