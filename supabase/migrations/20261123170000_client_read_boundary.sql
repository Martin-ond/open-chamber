-- PHASE A ONLY. Requires separate production authorization.
-- Preserves all existing source SELECT privileges. Phase D is deliberately
-- outside supabase/migrations and must never be applied by a migration sweep.
-- Existing PostgREST only: no server, table, scheduler or second API.
-- Views intentionally use owner permissions because authenticated must NOT have
-- SELECT on raw JSON. Every view has security_barrier and the existing allowed()
-- JWT predicate. No user-controlled SQL, relation name or privileged RPC.
begin;
-- Pure presentation transform. No table access, dynamic SQL or privileged role.
-- Invoked by guarded views with names obtained inside their fixed owner query.
create or replace function monitoring_private.ui_regulatory_json(value jsonb, private_names text[])
returns jsonb language plpgsql immutable security invoker set search_path='' as $$
declare result jsonb; item jsonb; cleaned jsonb; k text; v jsonb; name text;
        s text; rest text; rendered text; pos integer; areas jsonb := '[]'::jsonb;
        kind text; has_private boolean;
begin
 if value is null or value='null'::jsonb then return value; end if;
 if jsonb_typeof(value)='string' then
  s=value#>>'{}';
  -- Encoded diagnostic JSON must not be an alternate route to private records.
  if left(ltrim(s),1) in ('{','[') then
   begin
    cleaned=monitoring_private.ui_regulatory_json(s::jsonb,private_names);
    return to_jsonb(cleaned::text);
   exception when invalid_text_representation then null;
   end;
  end if;
  foreach name in array coalesce(private_names,array[]::text[]) loop
   if name is null or name='' then continue; end if;
   rest=s;rendered='';pos=strpos(lower(rest),lower(name));
   while pos>0 loop
    rendered=rendered||substr(rest,1,pos-1)||'[interní subjekt]';
    rest=substr(rest,pos+length(name));pos=strpos(lower(rest),lower(name));
   end loop;
   s=rendered||rest;
  end loop;
  return to_jsonb(s);
 elsif jsonb_typeof(value)='array' then
  result='[]'::jsonb;
  for item in select x from jsonb_array_elements(value) x loop
   cleaned=monitoring_private.ui_regulatory_json(item,private_names);
   if cleaned is not null and cleaned<>'null'::jsonb then result=result||jsonb_build_array(cleaned);end if;
  end loop;
  return result;
 elsif jsonb_typeof(value)<>'object' then return value;
 end if;
 has_private=value ?| array['client','client_name','client_id'];
 if has_private then
  -- An individual classification is never returned under an anonymous label.
  -- Retain only the regulator-level explanation; omit score, hash and client PK.
  if not(value ? 'topic') then return 'null'::jsonb;end if;
  value=(select coalesce(jsonb_object_agg(key,val),'{}'::jsonb)
   from jsonb_each(value) e(key,val)
   where key=any(array['topic','reason','evidence','provision','act_reference','source_versions','basis']));
 end if;
 result='{}'::jsonb;
 foreach k in array array['clients','review_clients','low_clients'] loop
  kind=case k when 'clients' then 'direct' when 'review_clients' then 'potential' else 'thematic' end;
  if jsonb_typeof(value->k)='array' then
   for item in select x from jsonb_array_elements(value->k) x loop
    cleaned=monitoring_private.ui_regulatory_json(item,private_names);
    if cleaned is not null and cleaned<>'null'::jsonb and cleaned ? 'topic' then
     areas=areas||jsonb_build_array(cleaned||jsonb_build_object('kind',kind));
    end if;
   end loop;
  end if;
 end loop;
 if jsonb_array_length(areas)>0 then
  select jsonb_agg(x order by x::text) into areas from(select distinct x from jsonb_array_elements(areas) x)s;
  result=jsonb_build_object('areas',areas);
 end if;
 for k,v in select key,val from jsonb_each(value) e(key,val) loop
  if k ~* '^(clients?|client_.*|.*_clients)$' or exists(select 1 from unnest(coalesce(private_names,array[]::text[])) n where n<>''and strpos(lower(k),lower(n))>0) then continue;end if;
  cleaned=monitoring_private.ui_regulatory_json(v,private_names);
  if cleaned is not null then result=result||jsonb_build_object(k,cleaned);end if;
 end loop;
 return result;
end $$;
revoke all on function monitoring_private.ui_regulatory_json(jsonb,text[]) from public,anon;
-- Views require the caller's EXECUTE permission for expressions. This helper is
-- safe to call: it is SECURITY INVOKER, pure, and knows only caller-supplied data.
grant execute on function monitoring_private.ui_regulatory_json(jsonb,text[]) to authenticated,service_role;

create or replace view public.ui_read_agenda_items with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."event_id" as "event_id",
        t."position" as "position",
        monitoring_private.ui_regulatory_json(to_jsonb(t."title"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "title",
        t."print_no" as "print_no",
        array(select jsonb_array_elements_text(monitoring_private.ui_regulatory_json(to_jsonb(t."categories"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)))) as "categories",
        monitoring_private.ui_regulatory_json(to_jsonb(t."suggested_relevance"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "suggested_relevance",
        t."source_url" as "source_url",
        t."status" as "status",
        t."last_seen_at" as "last_seen_at",
        monitoring_private.ui_regulatory_json(to_jsonb(t."annotation"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "annotation",
        monitoring_private.ui_regulatory_json(to_jsonb(t."summary"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "summary",
        t."legislative_status" as "legislative_status",
        t."detail_url" as "detail_url",
        t."print_institution" as "print_institution"
 from public."agenda_items" t where (select monitoring_private.allowed());
alter view public.ui_read_agenda_items owner to postgres;
revoke all on public.ui_read_agenda_items from public,anon,authenticated;
grant select on public.ui_read_agenda_items to authenticated;

create or replace view public.ui_read_amendments with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."institution" as "institution",
        t."print_no" as "print_no",
        t."amendment_no" as "amendment_no",
        t."proposer" as "proposer",
        monitoring_private.ui_regulatory_json(to_jsonb(t."title"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "title",
        monitoring_private.ui_regulatory_json(to_jsonb(t."summary"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "summary",
        t."submitted_at" as "submitted_at",
        t."source_url" as "source_url",
        t."document_url" as "document_url",
        monitoring_private.ui_regulatory_json(to_jsonb(t."raw_text"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "raw_text",
        t."updated_at" as "updated_at",
        monitoring_private.ui_regulatory_json((t."metadata"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "metadata",
        t."period" as "period"
 from public."amendments" t where (select monitoring_private.allowed());
alter view public.ui_read_amendments owner to postgres;
revoke all on public.ui_read_amendments from public,anon,authenticated;
grant select on public.ui_read_amendments to authenticated;

create or replace view public.ui_read_committee_documents with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."event_id" as "event_id",
        t."institution" as "institution",
        t."print_no" as "print_no",
        monitoring_private.ui_regulatory_json(to_jsonb(t."title"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "title",
        t."document_url" as "document_url",
        t."document_type" as "document_type",
        t."proposer" as "proposer",
        monitoring_private.ui_regulatory_json(to_jsonb(t."summary"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "summary",
        monitoring_private.ui_regulatory_json(to_jsonb(t."raw_text"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "raw_text",
        t."first_seen_at" as "first_seen_at",
        t."last_seen_at" as "last_seen_at",
        t."first_seen_phase" as "first_seen_phase",
        monitoring_private.ui_regulatory_json((t."metadata"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "metadata"
 from public."committee_documents" t where (select monitoring_private.allowed());
alter view public.ui_read_committee_documents owner to postgres;
revoke all on public.ui_read_committee_documents from public,anon,authenticated;
grant select on public.ui_read_committee_documents to authenticated;

create or replace view public.ui_read_event_watch_state with(security_barrier=true,security_invoker=false) as
 select t."event_id" as "event_id",
        t."lifecycle_state" as "lifecycle_state",
        t."watch_until" as "watch_until",
        t."last_checked_at" as "last_checked_at",
        t."outcome_seen_at" as "outcome_seen_at",
        t."known_document_count" as "known_document_count",
        monitoring_private.ui_regulatory_json((t."metadata"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "metadata"
 from public."event_watch_state" t where (select monitoring_private.allowed());
alter view public.ui_read_event_watch_state owner to postgres;
revoke all on public.ui_read_event_watch_state from public,anon,authenticated;
grant select on public.ui_read_event_watch_state to authenticated;

create or replace view public.ui_read_events with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."source_type" as "source_type",
        t."event_type" as "event_type",
        monitoring_private.ui_regulatory_json(to_jsonb(t."title"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "title",
        t."organ_name" as "organ_name",
        t."meeting_no" as "meeting_no",
        t."event_date" as "event_date",
        t."event_time" as "event_time",
        t."source_url" as "source_url",
        t."status" as "status",
        t."source_updated_at" as "source_updated_at",
        t."last_seen_at" as "last_seen_at",
        monitoring_private.ui_regulatory_json((t."raw"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "raw",
        t."institution" as "institution",
        t."period" as "period"
 from public."events" t where (select monitoring_private.allowed());
alter view public.ui_read_events owner to postgres;
revoke all on public.ui_read_events from public,anon,authenticated;
grant select on public.ui_read_events to authenticated;

create or replace view public.ui_read_legislative_prints with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."institution" as "institution",
        t."print_no" as "print_no",
        monitoring_private.ui_regulatory_json(to_jsonb(t."title"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "title",
        t."status" as "status",
        monitoring_private.ui_regulatory_json(to_jsonb(t."summary"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "summary",
        t."source_url" as "source_url",
        t."related_psp_print_no" as "related_psp_print_no",
        t."updated_at" as "updated_at",
        monitoring_private.ui_regulatory_json((t."metadata"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "metadata",
        t."period" as "period"
 from public."legislative_prints" t where (select monitoring_private.allowed());
alter view public.ui_read_legislative_prints owner to postgres;
revoke all on public.ui_read_legislative_prints from public,anon,authenticated;
grant select on public.ui_read_legislative_prints to authenticated;

create or replace view public.ui_read_monitor_alerts with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."alert_type" as "alert_type",
        t."event_id" as "event_id",
        t."entity_type" as "entity_type",
        t."entity_id" as "entity_id",
        t."print_no" as "print_no",
        monitoring_private.ui_regulatory_json(to_jsonb(t."title"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "title",
        monitoring_private.ui_regulatory_json(to_jsonb(t."summary"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "summary",
        t."relevance_score" as "relevance_score",
        t."relevance_level" as "relevance_level",
        t."source_url" as "source_url",
        t."detected_at" as "detected_at",
        monitoring_private.ui_regulatory_json((t."metadata"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "metadata",
        t."institution" as "institution",
        t."period" as "period",
        t."occurred_at" as "occurred_at",
        t."first_detected_at" as "first_detected_at",
        t."status" as "status",
        t."change_key" as "change_key"
 from public."monitor_alerts" t where (select monitoring_private.allowed());
alter view public.ui_read_monitor_alerts owner to postgres;
revoke all on public.ui_read_monitor_alerts from public,anon,authenticated;
grant select on public.ui_read_monitor_alerts to authenticated;

create or replace view public.ui_read_psp_amendments with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."case_id" as "case_id",
        t."document_id" as "document_id",
        t."period" as "period",
        t."sd_no" as "sd_no",
        t."official_sd_id" as "official_sd_id",
        t."proposer" as "proposer",
        t."submitted_on" as "submitted_on",
        t."submitted_at" as "submitted_at",
        monitoring_private.ui_regulatory_json((jsonb_build_object('outcomes',t."source_metadata"->'outcomes','outcome_state',t."source_metadata"->'outcome_state')||jsonb_build_object('result_checks',jsonb_build_object('committee',(jsonb_build_object('state',t.source_metadata->'result_checks'->'committee'->'state','reason',t.source_metadata->'result_checks'->'committee'->'reason','checked_at',t.source_metadata->'result_checks'->'committee'->'checked_at')||jsonb_build_object('content_certification',jsonb_build_object('state',t.source_metadata->'result_checks'->'committee'->'content_certification'->'state','amendment_id',t.source_metadata->'result_checks'->'committee'->'content_certification'->'amendment_id','case_id',t.source_metadata->'result_checks'->'committee'->'content_certification'->'case_id','position_id',t.source_metadata->'result_checks'->'committee'->'content_certification'->'position_id','venue',t.source_metadata->'result_checks'->'committee'->'content_certification'->'venue','body_id',t.source_metadata->'result_checks'->'committee'->'content_certification'->'body_id','individual_result',t.source_metadata->'result_checks'->'committee'->'content_certification'->'individual_result','outcome_kind',t.source_metadata->'result_checks'->'committee'->'content_certification'->'outcome_kind','occurred_on',t.source_metadata->'result_checks'->'committee'->'content_certification'->'occurred_on','conflicts',t.source_metadata->'result_checks'->'committee'->'content_certification'->'conflicts','inventory_complete',t.source_metadata->'result_checks'->'committee'->'content_certification'->'inventory_complete','roster_complete',t.source_metadata->'result_checks'->'committee'->'content_certification'->'roster_complete','references',t.source_metadata->'result_checks'->'committee'->'content_certification'->'references'))),'plenary',(jsonb_build_object('state',t.source_metadata->'result_checks'->'plenary'->'state','reason',t.source_metadata->'result_checks'->'plenary'->'reason','checked_at',t.source_metadata->'result_checks'->'plenary'->'checked_at')||jsonb_build_object('content_certification',jsonb_build_object('state',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'state','amendment_id',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'amendment_id','case_id',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'case_id','position_id',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'position_id','venue',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'venue','body_id',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'body_id','individual_result',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'individual_result','outcome_kind',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'outcome_kind','occurred_on',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'occurred_on','conflicts',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'conflicts','inventory_complete',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'inventory_complete','roster_complete',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'roster_complete','references',t.source_metadata->'result_checks'->'plenary'->'content_certification'->'references')))))),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "source_metadata"
 from public."psp_amendments" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_amendments owner to postgres;
revoke all on public.ui_read_psp_amendments from public,anon,authenticated;
grant select on public.ui_read_psp_amendments to authenticated;

create or replace view public.ui_read_psp_cases with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."period" as "period",
        t."print_no" as "print_no",
        t."official_registry_id" as "official_registry_id",
        t."legacy_id" as "legacy_id",
        monitoring_private.ui_regulatory_json(to_jsonb(t."title"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "title",
        t."psp_type" as "psp_type",
        t."lifecycle" as "lifecycle",
        t."processing_scope" as "processing_scope",
        monitoring_private.ui_regulatory_json((t."scope_reasons"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "scope_reasons",
        t."metadata_hash" as "metadata_hash",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        monitoring_private.ui_regulatory_json((jsonb_build_object('lifecycle',t."source_metadata"->'lifecycle','relevance',t."source_metadata"->'relevance','created_on',t."source_metadata"->'created_on','registry_proposer',t."source_metadata"->'registry_proposer','registry_row',t."source_metadata"->'registry_row','source_url',t."source_metadata"->'source_url')||jsonb_build_object('registry_process',jsonb_build_object('source_url',t.source_metadata->'registry_process'->'source_url','facts',jsonb_build_object('proposer_references',t.source_metadata->'registry_process'->'facts'->'proposer_references','committee_assignments',t.source_metadata->'registry_process'->'facts'->'committee_assignments')))),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "source_metadata"
 from public."psp_cases" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_cases owner to postgres;
revoke all on public.ui_read_psp_cases from public,anon,authenticated;
grant select on public.ui_read_psp_cases to authenticated;

create or replace view public.ui_read_psp_coverage_checks with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."scope_id" as "scope_id",
        t."dimension" as "dimension",
        t."checked_at" as "checked_at",
        t."status" as "status",
        t."expected_count" as "expected_count",
        t."actual_count" as "actual_count",
        t."source_complete" as "source_complete",
        t."parser_version" as "parser_version",
        monitoring_private.ui_regulatory_json((t."details"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "details"
 from public."psp_coverage_checks" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_coverage_checks owner to postgres;
revoke all on public.ui_read_psp_coverage_checks from public,anon,authenticated;
grant select on public.ui_read_psp_coverage_checks to authenticated;

create or replace view public.ui_read_psp_coverage_scopes with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."period" as "period",
        t."category" as "category",
        t."content_start" as "content_start",
        t."case_id" as "case_id",
        monitoring_private.ui_regulatory_json((t."definition"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "definition",
        monitoring_private.ui_regulatory_json((t."checkpoint"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "checkpoint",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at"
 from public."psp_coverage_scopes" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_coverage_scopes owner to postgres;
revoke all on public.ui_read_psp_coverage_scopes from public,anon,authenticated;
grant select on public.ui_read_psp_coverage_scopes to authenticated;

create or replace view public.ui_read_psp_document_versions with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."document_id" as "document_id",
        t."media_type" as "media_type",
        t."content_sha256" as "content_sha256",
        t."extraction_state" as "extraction_state",
        t."parser_version" as "parser_version",
        monitoring_private.ui_regulatory_json(to_jsonb(t."extracted_text"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "extracted_text",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        monitoring_private.ui_regulatory_json((jsonb_build_object('summary',t."metadata"->'summary','relevance',t."metadata"->'relevance','interpretation_state',t."metadata"->'interpretation_state','source_url',t."metadata"->'source_url','source_urls',t."metadata"->'source_urls','content_analysis',t."metadata"->'content_analysis','legal_interpretation',t."metadata"->'legal_interpretation')),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "metadata"
 from public."psp_document_versions" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_document_versions owner to postgres;
revoke all on public.ui_read_psp_document_versions from public,anon,authenticated;
grant select on public.ui_read_psp_document_versions to authenticated;

create or replace view public.ui_read_psp_documents with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."case_id" as "case_id",
        t."document_kind" as "document_kind",
        t."full_reference" as "full_reference",
        monitoring_private.ui_regulatory_json(to_jsonb(t."title"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules))#>>'{}' as "title",
        t."psp_type" as "psp_type",
        t."category" as "category",
        t."published_on" as "published_on",
        t."published_at" as "published_at",
        t."published_precision" as "published_precision",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        t."metadata_hash" as "metadata_hash",
        monitoring_private.ui_regulatory_json((t."source_metadata"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "source_metadata"
 from public."psp_documents" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_documents owner to postgres;
revoke all on public.ui_read_psp_documents from public,anon,authenticated;
grant select on public.ui_read_psp_documents to authenticated;

create or replace view public.ui_read_psp_parliamentary_events with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."period" as "period",
        t."change_type" as "change_type",
        t."institution" as "institution",
        t."body_id" as "body_id",
        t."body_name" as "body_name",
        t."occurred_on" as "occurred_on",
        t."occurred_at" as "occurred_at",
        t."occurred_precision" as "occurred_precision",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        t."parent_event_id" as "parent_event_id",
        t."interpretation_state" as "interpretation_state",
        t."lifecycle_stage" as "lifecycle_stage",
        t."parser_version" as "parser_version",
        monitoring_private.ui_regulatory_json((jsonb_build_object('summary',t."metadata"->'summary','evidence',t."metadata"->'evidence','registry_history',t."metadata"->'registry_history','published_on',t."metadata"->'published_on','published_at',t."metadata"->'published_at','date_conflict',t."metadata"->'date_conflict','vote_url',t."metadata"->'vote_url','yes',t."metadata"->'yes','no',t."metadata"->'no','outcome',t."metadata"->'outcome','vote_no',t."metadata"->'vote_no','official_id',t."metadata"->'official_id','amendment_link_state',t."metadata"->'amendment_link_state','procedure_approval',t."metadata"->'procedure_approval','vote_result',t."metadata"->'vote_result','amendment_links',t."metadata"->'amendment_links','proceeding_id',t."metadata"->'proceeding_id')),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "metadata"
 from public."psp_parliamentary_events" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_parliamentary_events owner to postgres;
revoke all on public.ui_read_psp_parliamentary_events from public,anon,authenticated;
grant select on public.ui_read_psp_parliamentary_events to authenticated;

create or replace view public.ui_read_psp_source_links with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."source_id" as "source_id",
        t."case_id" as "case_id",
        t."document_id" as "document_id",
        t."version_id" as "version_id",
        t."amendment_id" as "amendment_id",
        t."event_id" as "event_id",
        t."relationship" as "relationship",
        monitoring_private.ui_regulatory_json((t."evidence"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "evidence"
 from public."psp_source_links" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_source_links owner to postgres;
revoke all on public.ui_read_psp_source_links from public,anon,authenticated;
grant select on public.ui_read_psp_source_links to authenticated;

create or replace view public.ui_read_psp_source_references with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."source_type" as "source_type",
        t."original_url" as "original_url",
        t."canonical_url" as "canonical_url",
        t."parser_version" as "parser_version",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        monitoring_private.ui_regulatory_json((t."source_metadata"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "source_metadata"
 from public."psp_source_references" t where (select monitoring_private.allowed());
alter view public.ui_read_psp_source_references owner to postgres;
revoke all on public.ui_read_psp_source_references from public,anon,authenticated;
grant select on public.ui_read_psp_source_references to authenticated;

create or replace view public.ui_read_sync_runs with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."started_at" as "started_at",
        t."finished_at" as "finished_at",
        t."status" as "status",
        t."message" as "message",
        monitoring_private.ui_regulatory_json((t."stats"),(select coalesce(array_agg(client_name),array[]::text[])from public.client_rules)) as "stats"
 from public."sync_runs" t where (select monitoring_private.allowed());
alter view public.ui_read_sync_runs owner to postgres;
revoke all on public.ui_read_sync_runs from public,anon,authenticated;
grant select on public.ui_read_sync_runs to authenticated;

-- Exactly one regulator-level row per entity, never one row per client.
create or replace view public.ui_read_client_relevance with(security_barrier=true,security_invoker=false) as
 select r.entity_type,r.entity_id,
 case when max(r.score)>=8 then 'direct' when max(r.score)>=6 then 'potential'
      when max(r.score)>0 then 'thematic'
      when max(r.score)=0 and not bool_or(r.score is null) then 'none' else 'unverified' end as regulatory_level,
 'Agregovaná regulatorní relevance; zdůvodnění je v detailu návrhu.'::text as reason
 from public.client_relevance r join public.client_rules c using(client_name)
 where c.enabled and (select monitoring_private.allowed())
 group by r.entity_type,r.entity_id;
alter view public.ui_read_client_relevance owner to postgres;
revoke all on public.ui_read_client_relevance from public,anon,authenticated;
grant select on public.ui_read_client_relevance to authenticated;
-- Final cutover: table AND column grants cannot bypass the projection.
notify pgrst,'reload schema';
commit;
