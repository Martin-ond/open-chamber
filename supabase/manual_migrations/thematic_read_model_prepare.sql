-- PREPARE ONLY. Explicitly approved production execution required.
-- No source DML, source grants/revokes, changed budgets, or automatic cutover.
begin;
-- Fail before DDL if the existing production writer cannot run invoker triggers.
do $writer_preflight$
begin
 if not exists(select 1 from pg_roles where rolname='service_role' and rolbypassrls)
    or not has_schema_privilege('service_role','monitoring_private','USAGE') then
  raise exception 'THEMATIC_WRITER_PRIVILEGES_STOP';
 end if;
end $writer_preflight$;
create or replace function monitoring_private.ui_public_json(value jsonb)
returns jsonb language plpgsql immutable security invoker set search_path='' as $$
declare kind text:=jsonb_typeof(value); result jsonb; k text; v jsonb; cleaned jsonb;
begin
 if value is null or kind='null' then return value;end if;
 if kind='string' then
  -- Decode structured diagnostic strings only. Never redact official prose,
  -- source quotations or company names appearing in a legislative document.
  if left(ltrim(value#>>'{}'),1) in ('{','[','"') then
   begin return to_jsonb(monitoring_private.ui_public_json((value#>>'{}')::jsonb)::text);
   exception when invalid_text_representation then null;end;
  end if;
  return value;
 elsif kind='array' then
  select coalesce(jsonb_agg(x order by ord),'[]'::jsonb) into result
  from (select monitoring_private.ui_public_json(a) x,ord from jsonb_array_elements(value) with ordinality q(a,ord))s;
  return result;
 elsif kind<>'object' then return value;
 end if;
 -- Individual historical classifications are not anonymous thematic findings.
 if exists(select 1 from jsonb_object_keys(value) key
           where lower(regexp_replace(key,'[^a-zA-Z0-9]','','g')) in ('client','clientid','clientname')) then return 'null'::jsonb;end if;
 result='{}'::jsonb;
 for k,v in select key,val from jsonb_each(value)e(key,val) loop
  if k ~* '^client' or k ~* '_clients$' then continue;end if;
  -- Old profile-derived prose is private history, not a new topic assessment.
  if k in ('pn_relevance','relevance','thematic_relevance') and coalesce(v->>'model','')<>'thematic-v1' then continue;end if;
  result=result||jsonb_build_object(k,case when k in ('quote','evidence','text','identity_quote','position_quote','subject_quote','extracted_text') and jsonb_typeof(v)='string' then v else monitoring_private.ui_public_json(v) end);
 end loop;
 return result;
end $$;
revoke all on function monitoring_private.ui_public_json(jsonb) from public,anon;
grant execute on function monitoring_private.ui_public_json(jsonb) to authenticated,service_role;

-- Source contracts, not profile/name sanitizers. Operational result audit
-- packets stay in their original protected records, not in every public row.
create or replace function monitoring_private.ui_public_sources(value jsonb)
returns jsonb language sql immutable security invoker set search_path='' as $$
 select coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
 'url',x->>'url','source_url',x->>'source_url','original_url',x->>'original_url',
 'version_id',x->>'version_id','document_version_id',x->>'document_version_id',
 'id',x->>'id','sha256',x->>'sha256','content_sha256',x->>'content_sha256',
 'quote',x->>'quote','locator',x->>'locator','label',x->>'label')) order by ord),'[]'::jsonb)
 from jsonb_array_elements(case when jsonb_typeof(value)='array' then value else '[]'::jsonb end) with ordinality q(x,ord)
$$;
create or replace function monitoring_private.ui_public_outcomes(value jsonb)
returns jsonb language sql immutable security invoker set search_path='' as $$
 select coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
 'state',x->>'state','venue',x->>'venue','link_state',x->>'link_state','label',x->>'label',
 'phase',x->>'phase','sd_no',x->'sd_no','body_id',x->'body_id','body_name',x->>'body_name',
 'occurred_on',x->>'occurred_on','occurred_at',x->>'occurred_at','vote_id',x->>'vote_id','vote_no',x->'vote_no',
 'group_vote',x->'group_vote','dependency_label',x->>'dependency_label','resolution_no',x->>'resolution_no',
 'version_id',x->>'version_id','document_id',x->>'document_id','canonical_event_id',x->>'canonical_event_id',
 'evidence',case when jsonb_typeof(x->'evidence')='string' then x->'evidence' when jsonb_typeof(x->'evidence')='object' then jsonb_strip_nulls(jsonb_build_object(
 'source_url',x#>>'{evidence,source_url}','vote_url',x#>>'{evidence,vote_url}',
 'identity_quote',x#>>'{evidence,identity_quote}','position_quote',x#>>'{evidence,position_quote}',
 'quote',x#>>'{evidence,quote}','version_id',x#>>'{evidence,version_id}',
 'procedure',case when x#>'{evidence,procedure}' is not null then jsonb_strip_nulls(jsonb_build_object(
 'source_url',x#>>'{evidence,procedure,source_url}','version_id',x#>>'{evidence,procedure,version_id}',
 'identity_quote',x#>>'{evidence,procedure,identity_quote}','subject_quote',x#>>'{evidence,procedure,subject_quote}',
 'label',x#>>'{evidence,procedure,label}','sd_no',x#>'{evidence,procedure,sd_no}'))end))end)) order by ord),'[]'::jsonb)
 from jsonb_array_elements(case when jsonb_typeof(value)='array' then value else '[]'::jsonb end) with ordinality q(x,ord)
$$;
revoke all on function monitoring_private.ui_public_sources(jsonb),monitoring_private.ui_public_outcomes(jsonb) from public,anon;
grant execute on function monitoring_private.ui_public_sources(jsonb),monitoring_private.ui_public_outcomes(jsonb) to authenticated,service_role;


-- Small, derived read model. No column is added to immutable canonical rows:
-- their CAS/full-row witnesses, receipts and HOLD fingerprints stay identical.
create table if not exists monitoring_private.legislative_read_projection(
 source_type text not null check(source_type in ('amendment','version')),
 source_id text not null,source_fingerprint text not null,metadata jsonb not null,
 primary key(source_type,source_id));
alter table monitoring_private.legislative_read_projection enable row level security;
revoke all on monitoring_private.legislative_read_projection from public,anon,authenticated;
grant select,insert,update on monitoring_private.legislative_read_projection to service_role;

create or replace function monitoring_private.public_pn_metadata(value jsonb)
returns jsonb language sql immutable security invoker set search_path='' as $$
 select monitoring_private.ui_public_json((jsonb_build_object('outcomes',monitoring_private.ui_public_outcomes(projection.outcomes),'outcome_state',projection.outcome_state)||jsonb_build_object('result_checks',jsonb_build_object('committee',(jsonb_build_object('state',projection.result_checks->'committee'->'state','reason',projection.result_checks->'committee'->'reason','checked_at',projection.result_checks->'committee'->'checked_at')||jsonb_build_object('content_certification',jsonb_build_object('state',projection.result_checks->'committee'->'content_certification'->'state','amendment_id',projection.result_checks->'committee'->'content_certification'->'amendment_id','case_id',projection.result_checks->'committee'->'content_certification'->'case_id','position_id',projection.result_checks->'committee'->'content_certification'->'position_id','venue',projection.result_checks->'committee'->'content_certification'->'venue','body_id',projection.result_checks->'committee'->'content_certification'->'body_id','individual_result',projection.result_checks->'committee'->'content_certification'->'individual_result','outcome_kind',projection.result_checks->'committee'->'content_certification'->'outcome_kind','occurred_on',projection.result_checks->'committee'->'content_certification'->'occurred_on','conflicts',projection.result_checks->'committee'->'content_certification'->'conflicts','inventory_complete',projection.result_checks->'committee'->'content_certification'->'inventory_complete','roster_complete',projection.result_checks->'committee'->'content_certification'->'roster_complete','references',monitoring_private.ui_public_sources(projection.result_checks->'committee'->'content_certification'->'references')))),'plenary',(jsonb_build_object('state',projection.result_checks->'plenary'->'state','reason',projection.result_checks->'plenary'->'reason','checked_at',projection.result_checks->'plenary'->'checked_at')||jsonb_build_object('content_certification',jsonb_build_object('state',projection.result_checks->'plenary'->'content_certification'->'state','amendment_id',projection.result_checks->'plenary'->'content_certification'->'amendment_id','case_id',projection.result_checks->'plenary'->'content_certification'->'case_id','position_id',projection.result_checks->'plenary'->'content_certification'->'position_id','venue',projection.result_checks->'plenary'->'content_certification'->'venue','body_id',projection.result_checks->'plenary'->'content_certification'->'body_id','individual_result',projection.result_checks->'plenary'->'content_certification'->'individual_result','outcome_kind',projection.result_checks->'plenary'->'content_certification'->'outcome_kind','occurred_on',projection.result_checks->'plenary'->'content_certification'->'occurred_on','conflicts',projection.result_checks->'plenary'->'content_certification'->'conflicts','inventory_complete',projection.result_checks->'plenary'->'content_certification'->'inventory_complete','roster_complete',projection.result_checks->'plenary'->'content_certification'->'roster_complete','references',monitoring_private.ui_public_sources(projection.result_checks->'plenary'->'content_certification'->'references')))))))) from jsonb_to_record(case when jsonb_typeof(value)='object' then value else '{}'::jsonb end) as projection(outcomes jsonb,outcome_state jsonb,result_checks jsonb)
$$;
revoke all on function monitoring_private.public_pn_metadata(jsonb) from public,anon;
grant execute on function monitoring_private.public_pn_metadata(jsonb) to authenticated,service_role;


create or replace function monitoring_private.public_version_metadata(value jsonb)
returns jsonb language sql immutable security invoker set search_path='' as $$
 select monitoring_private.ui_public_json((jsonb_build_object('summary',projection.summary,'relevance',projection.relevance,'interpretation_state',projection.interpretation_state,'source_url',projection.source_url,'source_urls',projection.source_urls,'content_analysis',projection.content_analysis,'legal_interpretation',projection.legal_interpretation))) from jsonb_to_record(case when jsonb_typeof(value)='object' then value else '{}'::jsonb end) as projection(summary jsonb,relevance jsonb,interpretation_state jsonb,source_url jsonb,source_urls jsonb,content_analysis jsonb,legal_interpretation jsonb)
$$;
revoke all on function monitoring_private.public_version_metadata(jsonb) from public,anon;
grant execute on function monitoring_private.public_version_metadata(jsonb) to authenticated,service_role;

create or replace function monitoring_private.update_legislative_read_projection()
returns trigger language plpgsql security invoker set search_path='' as $$
declare kind text; source_value jsonb; safe_value jsonb;
begin
 if TG_TABLE_SCHEMA<>'public' then raise exception 'PUBLIC_PROJECTION_SOURCE_STOP';end if;
 if TG_TABLE_NAME='psp_amendments' then
  if TG_OP='UPDATE' and new.source_metadata is not distinct from old.source_metadata then return new;end if;
  kind='amendment';source_value=new.source_metadata;safe_value=monitoring_private.public_pn_metadata(source_value);
 elsif TG_TABLE_NAME='psp_document_versions' then
  if TG_OP='UPDATE' and new.metadata is not distinct from old.metadata then return new;end if;
  kind='version';source_value=new.metadata;safe_value=monitoring_private.public_version_metadata(source_value);
 else raise exception 'PUBLIC_PROJECTION_SOURCE_STOP';end if;
 insert into monitoring_private.legislative_read_projection(source_type,source_id,source_fingerprint,metadata)
 values(kind,new.id,encode(sha256(convert_to(coalesce(source_value::text,'null'),'UTF8')),'hex'),safe_value)
 on conflict(source_type,source_id) do update set source_fingerprint=excluded.source_fingerprint,metadata=excluded.metadata
 where monitoring_private.legislative_read_projection.source_fingerprint is distinct from excluded.source_fingerprint
    or monitoring_private.legislative_read_projection.metadata is distinct from excluded.metadata;
 return new;
end $$;
revoke all on function monitoring_private.update_legislative_read_projection() from public,anon,authenticated;
grant execute on function monitoring_private.update_legislative_read_projection() to service_role;
drop trigger if exists legislative_read_projection on public.psp_amendments;
create trigger legislative_read_projection after insert or update of source_metadata on public.psp_amendments
 for each row execute function monitoring_private.update_legislative_read_projection();
drop trigger if exists legislative_read_projection on public.psp_document_versions;
create trigger legislative_read_projection after insert or update of metadata on public.psp_document_versions
 for each row execute function monitoring_private.update_legislative_read_projection();

create or replace view public.ui_read_agenda_items with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."event_id" as "event_id",
        t."position" as "position",
        monitoring_private.ui_public_json(to_jsonb(t."title"))#>>'{}' as "title",
        t."print_no" as "print_no",
        array(select jsonb_array_elements_text(monitoring_private.ui_public_json(to_jsonb(t."categories")))) as "categories",
        monitoring_private.ui_public_json(to_jsonb(t."suggested_relevance"))#>>'{}' as "suggested_relevance",
        t."source_url" as "source_url",
        t."status" as "status",
        t."last_seen_at" as "last_seen_at",
        monitoring_private.ui_public_json(to_jsonb(t."annotation"))#>>'{}' as "annotation",
        monitoring_private.ui_public_json(to_jsonb(t."summary"))#>>'{}' as "summary",
        t."legislative_status" as "legislative_status",
        t."detail_url" as "detail_url",
        t."print_institution" as "print_institution"
 from public."agenda_items" t where (select monitoring_private.allowed());

create or replace view public.ui_read_amendments with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."institution" as "institution",
        t."print_no" as "print_no",
        t."amendment_no" as "amendment_no",
        t."proposer" as "proposer",
        monitoring_private.ui_public_json(to_jsonb(t."title"))#>>'{}' as "title",
        monitoring_private.ui_public_json(to_jsonb(t."summary"))#>>'{}' as "summary",
        t."submitted_at" as "submitted_at",
        t."source_url" as "source_url",
        t."document_url" as "document_url",
        monitoring_private.ui_public_json(to_jsonb(t."raw_text"))#>>'{}' as "raw_text",
        t."updated_at" as "updated_at",
        monitoring_private.ui_public_json((t."metadata")) as "metadata",
        t."period" as "period"
 from public."amendments" t where (select monitoring_private.allowed());

create or replace view public.ui_read_committee_documents with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."event_id" as "event_id",
        t."institution" as "institution",
        t."print_no" as "print_no",
        monitoring_private.ui_public_json(to_jsonb(t."title"))#>>'{}' as "title",
        t."document_url" as "document_url",
        t."document_type" as "document_type",
        t."proposer" as "proposer",
        monitoring_private.ui_public_json(to_jsonb(t."summary"))#>>'{}' as "summary",
        monitoring_private.ui_public_json(to_jsonb(t."raw_text"))#>>'{}' as "raw_text",
        t."first_seen_at" as "first_seen_at",
        t."last_seen_at" as "last_seen_at",
        t."first_seen_phase" as "first_seen_phase",
        monitoring_private.ui_public_json((t."metadata")) as "metadata"
 from public."committee_documents" t where (select monitoring_private.allowed());

create or replace view public.ui_read_event_watch_state with(security_barrier=true,security_invoker=false) as
 select t."event_id" as "event_id",
        t."lifecycle_state" as "lifecycle_state",
        t."watch_until" as "watch_until",
        t."last_checked_at" as "last_checked_at",
        t."outcome_seen_at" as "outcome_seen_at",
        t."known_document_count" as "known_document_count",
        monitoring_private.ui_public_json((t."metadata")) as "metadata"
 from public."event_watch_state" t where (select monitoring_private.allowed());

create or replace view public.ui_read_events with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."source_type" as "source_type",
        t."event_type" as "event_type",
        monitoring_private.ui_public_json(to_jsonb(t."title"))#>>'{}' as "title",
        t."organ_name" as "organ_name",
        t."meeting_no" as "meeting_no",
        t."event_date" as "event_date",
        t."event_time" as "event_time",
        t."source_url" as "source_url",
        t."status" as "status",
        t."source_updated_at" as "source_updated_at",
        t."last_seen_at" as "last_seen_at",
        monitoring_private.ui_public_json((t."raw")) as "raw",
        t."institution" as "institution",
        t."period" as "period"
 from public."events" t where (select monitoring_private.allowed());

create or replace view public.ui_read_legislative_prints with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."institution" as "institution",
        t."print_no" as "print_no",
        monitoring_private.ui_public_json(to_jsonb(t."title"))#>>'{}' as "title",
        t."status" as "status",
        monitoring_private.ui_public_json(to_jsonb(t."summary"))#>>'{}' as "summary",
        t."source_url" as "source_url",
        t."related_psp_print_no" as "related_psp_print_no",
        t."updated_at" as "updated_at",
        monitoring_private.ui_public_json((t."metadata")) as "metadata",
        t."period" as "period"
 from public."legislative_prints" t where (select monitoring_private.allowed());

create or replace view public.ui_read_monitor_alerts with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."alert_type" as "alert_type",
        t."event_id" as "event_id",
        t."entity_type" as "entity_type",
        t."entity_id" as "entity_id",
        t."print_no" as "print_no",
        monitoring_private.ui_public_json(to_jsonb(t."title"))#>>'{}' as "title",
        monitoring_private.ui_public_json(to_jsonb(t."summary"))#>>'{}' as "summary",
        t."relevance_score" as "relevance_score",
        t."relevance_level" as "relevance_level",
        t."source_url" as "source_url",
        t."detected_at" as "detected_at",
        monitoring_private.ui_public_json((t."metadata")) as "metadata",
        t."institution" as "institution",
        t."period" as "period",
        t."occurred_at" as "occurred_at",
        t."first_detected_at" as "first_detected_at",
        t."status" as "status",
        t."change_key" as "change_key"
 from public."monitor_alerts" t where (select monitoring_private.allowed()) and (t.alert_type not in ('pn_relevance_assessment','relevant_pn','pn_review_required','thematic_assessment') or t.metadata->>'relevance_model'='thematic-v1');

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
        coalesce(cache.metadata,monitoring_private.public_pn_metadata(t."source_metadata")) as "source_metadata"
 from public."psp_amendments" t left join monitoring_private.legislative_read_projection cache on cache.source_type='amendment' and cache.source_id=t.id
 where (select monitoring_private.allowed()) order by t.id;

create or replace view public.ui_read_psp_cases with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."period" as "period",
        t."print_no" as "print_no",
        t."official_registry_id" as "official_registry_id",
        t."legacy_id" as "legacy_id",
        monitoring_private.ui_public_json(to_jsonb(t."title"))#>>'{}' as "title",
        t."psp_type" as "psp_type",
        t."lifecycle" as "lifecycle",
        t."processing_scope" as "processing_scope",
        monitoring_private.ui_public_json((t."scope_reasons")) as "scope_reasons",
        t."metadata_hash" as "metadata_hash",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        monitoring_private.ui_public_json((jsonb_build_object('lifecycle',t."source_metadata"->'lifecycle','relevance',t."source_metadata"->'relevance','created_on',t."source_metadata"->'created_on','registry_proposer',t."source_metadata"->'registry_proposer','registry_row',t."source_metadata"->'registry_row','source_url',t."source_metadata"->'source_url')||jsonb_build_object('registry_process',jsonb_build_object('source_url',t.source_metadata->'registry_process'->'source_url','facts',jsonb_build_object('proposer_references',t.source_metadata->'registry_process'->'facts'->'proposer_references','committee_assignments',t.source_metadata->'registry_process'->'facts'->'committee_assignments'))))) as "source_metadata"
 from public."psp_cases" t where (select monitoring_private.allowed());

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
        monitoring_private.ui_public_json((t."details")) as "details"
 from public."psp_coverage_checks" t where (select monitoring_private.allowed());

create or replace view public.ui_read_psp_coverage_scopes with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."period" as "period",
        t."category" as "category",
        t."content_start" as "content_start",
        t."case_id" as "case_id",
        jsonb_build_object('source_url',t.definition->>'source_url','category',t.category) as "definition",
        jsonb_build_object('inventory_complete',t.checkpoint->'inventory_complete','content_complete',t.checkpoint->'content_complete','state',t.checkpoint->'state') as "checkpoint",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at"
 from public."psp_coverage_scopes" t where (select monitoring_private.allowed());

create or replace view public.ui_read_psp_document_versions with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."document_id" as "document_id",
        t."media_type" as "media_type",
        t."content_sha256" as "content_sha256",
        t."extraction_state" as "extraction_state",
        t."parser_version" as "parser_version",
        t."extracted_text" as "extracted_text",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        coalesce(cache.metadata,monitoring_private.public_version_metadata(t."metadata")) as "metadata"
 from public."psp_document_versions" t left join monitoring_private.legislative_read_projection cache on cache.source_type='version' and cache.source_id=t.id
 where (select monitoring_private.allowed()) order by t.id;

create or replace view public.ui_read_psp_documents with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."case_id" as "case_id",
        t."document_kind" as "document_kind",
        t."full_reference" as "full_reference",
        monitoring_private.ui_public_json(to_jsonb(t."title"))#>>'{}' as "title",
        t."psp_type" as "psp_type",
        t."category" as "category",
        t."published_on" as "published_on",
        t."published_at" as "published_at",
        t."published_precision" as "published_precision",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        t."metadata_hash" as "metadata_hash",
        monitoring_private.ui_public_json((t."source_metadata")) as "source_metadata"
 from public."psp_documents" t where (select monitoring_private.allowed());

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
        monitoring_private.ui_public_json((jsonb_build_object('summary',t."metadata"->'summary','evidence',t."metadata"->'evidence','registry_history',t."metadata"->'registry_history','published_on',t."metadata"->'published_on','published_at',t."metadata"->'published_at','date_conflict',t."metadata"->'date_conflict','vote_url',t."metadata"->'vote_url','yes',t."metadata"->'yes','no',t."metadata"->'no','outcome',t."metadata"->'outcome','vote_no',t."metadata"->'vote_no','official_id',t."metadata"->'official_id','amendment_link_state',t."metadata"->'amendment_link_state','procedure_approval',t."metadata"->'procedure_approval','vote_result',t."metadata"->'vote_result','amendment_links',t."metadata"->'amendment_links','proceeding_id',t."metadata"->'proceeding_id'))) as "metadata"
 from public."psp_parliamentary_events" t where (select monitoring_private.allowed());

create or replace view public.ui_read_psp_source_links with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."source_id" as "source_id",
        t."case_id" as "case_id",
        t."document_id" as "document_id",
        t."version_id" as "version_id",
        t."amendment_id" as "amendment_id",
        t."event_id" as "event_id",
        t."relationship" as "relationship",
        monitoring_private.ui_public_json((t."evidence")) as "evidence"
 from public."psp_source_links" t where (select monitoring_private.allowed());

create or replace view public.ui_read_psp_source_references with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."source_type" as "source_type",
        t."original_url" as "original_url",
        t."canonical_url" as "canonical_url",
        t."parser_version" as "parser_version",
        t."first_detected_at" as "first_detected_at",
        t."last_verified_at" as "last_verified_at",
        monitoring_private.ui_public_json((t."source_metadata")) as "source_metadata"
 from public."psp_source_references" t where (select monitoring_private.allowed());

create or replace view public.ui_read_sync_runs with(security_barrier=true,security_invoker=false) as
 select t."id" as "id",
        t."started_at" as "started_at",
        t."finished_at" as "finished_at",
        t."status" as "status",
        t."message" as "message",
        monitoring_private.ui_public_json((t."stats")) as "stats"
 from public."sync_runs" t where (select monitoring_private.allowed());

create or replace view public.ui_read_thematic_relevance with(security_barrier=true,security_invoker=false) as
 select t.entity_type,t.entity_id,
 coalesce(a.value->>'regulatory_level','unverified') regulatory_level,
 a.value->>'reason' reason,
 monitoring_private.ui_public_json(a.value->'areas') topics,
 monitoring_private.ui_public_json(a.value->'source_versions') source_versions
 from public.monitor_alerts t
 cross join lateral (select coalesce(t.metadata->'pn_relevance',t.metadata->'thematic_relevance')) a(value)
 where (select monitoring_private.allowed()) and t.metadata->>'relevance_model'='thematic-v1'
 and t.alert_type in ('pn_relevance_assessment','thematic_assessment');
alter view public.ui_read_thematic_relevance owner to postgres;
revoke all on public.ui_read_thematic_relevance from public,anon;
grant select on public.ui_read_thematic_relevance to authenticated;
-- Backward-compatible regulator-level endpoint; no client source dependency.
create or replace view public.ui_read_client_relevance with(security_barrier=true,security_invoker=false) as
 select entity_type,entity_id,regulatory_level,reason from public.ui_read_thematic_relevance;
notify pgrst,'reload schema';
commit;
