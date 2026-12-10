-- BEFORE PHASE D ONLY. Removes only phase A objects; never grants raw access.
-- Original pre-cutover exposure remains unchanged, not repaired by this rollback.
begin;
do $pre_cutover$
begin
 if not has_table_privilege('authenticated','public.client_rules','SELECT') then
  raise exception 'STOP: use the fail-closed post-cutover rollback';
 end if;
end $pre_cutover$;
drop view if exists public.ui_read_agenda_items;
drop view if exists public.ui_read_amendments;
drop view if exists public.ui_read_committee_documents;
drop view if exists public.ui_read_event_watch_state;
drop view if exists public.ui_read_events;
drop view if exists public.ui_read_legislative_prints;
drop view if exists public.ui_read_monitor_alerts;
drop view if exists public.ui_read_psp_amendments;
drop view if exists public.ui_read_psp_cases;
drop view if exists public.ui_read_psp_coverage_checks;
drop view if exists public.ui_read_psp_coverage_scopes;
drop view if exists public.ui_read_psp_document_versions;
drop view if exists public.ui_read_psp_documents;
drop view if exists public.ui_read_psp_parliamentary_events;
drop view if exists public.ui_read_psp_source_links;
drop view if exists public.ui_read_psp_source_references;
drop view if exists public.ui_read_sync_runs;
drop view if exists public.ui_read_client_relevance;
drop function if exists monitoring_private.ui_regulatory_json(jsonb,text[]);
notify pgrst,'reload schema';
commit;
