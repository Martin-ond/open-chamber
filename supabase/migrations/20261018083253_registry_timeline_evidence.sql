-- Existing discovery transaction: guarded registry timeline evidence, no PN results.
begin;
create or replace function public.psp_apply_discovery(p_payload jsonb)
returns integer language plpgsql security invoker set search_path='' as $$
declare t text; item jsonb; prior jsonb; merged jsonb; assignments text; changed integer:=0; guard jsonb; evidence_event jsonb; case_row jsonb; history_row jsonb;
 allowed_tables text[]:=array['psp_cases','psp_documents','psp_parliamentary_events','psp_event_cases','psp_source_references','psp_source_links',
   'psp_coverage_scopes','psp_coverage_checks','psp_processing_jobs'];
begin
 if jsonb_typeof(p_payload)<>'object' or exists(select 1 from jsonb_object_keys(p_payload) k where not k=any(allowed_tables) and k<>'psp_registry_case_guards') then
  raise exception 'Unsupported discovery payload';
 end if;
 -- Serialize shadow writers, without acquiring/releasing the outer sync lease.
 perform pg_advisory_xact_lock(941732,10);
 -- Only this existing service-role RPC is extended. No new table or queue.
 if p_payload ? 'psp_parliamentary_events' or p_payload ? 'psp_event_cases' or p_payload ? 'psp_registry_case_guards' then
  if jsonb_typeof(p_payload->'psp_registry_case_guards') is distinct from 'array'
    or jsonb_array_length(p_payload->'psp_registry_case_guards') not between 1 and 100
    or jsonb_typeof(p_payload->'psp_parliamentary_events') is distinct from 'array'
    or jsonb_typeof(p_payload->'psp_event_cases') is distinct from 'array' then
   raise exception 'Registry events require bounded case guards and links';
  end if;
  for guard in select value from jsonb_array_elements(p_payload->'psp_registry_case_guards') order by value->>'id' loop
   select to_jsonb(c) into prior from public.psp_cases c where c.id=guard->>'id' for update;
   if prior->>'metadata_hash' is distinct from guard->>'metadata_hash' then
    raise exception 'Registry case CAS mismatch';
   end if;
   if not exists(select 1 from jsonb_array_elements(coalesce(p_payload->'psp_cases','[]')) c where c->>'id'=guard->>'id') then
    raise exception 'Registry guarded case missing';
   end if;
  end loop;
  for evidence_event in select value from jsonb_array_elements(p_payload->'psp_parliamentary_events') loop
   case_row:=null;history_row:=null;
   select c,h into case_row,history_row
    from jsonb_array_elements(coalesce(p_payload->'psp_cases','[]')) c
    cross join lateral jsonb_array_elements(coalesce(c->'source_metadata'->'registry_history','[]')) h
    where h=evidence_event->'metadata'->'registry_history'
      and c->>'processing_scope'='active'
      and exists(select 1 from jsonb_array_elements(p_payload->'psp_registry_case_guards') g where g->>'id'=c->>'id')
      and exists(select 1 from jsonb_array_elements(p_payload->'psp_event_cases') l
        where l->>'case_id'=c->>'id' and l->>'event_id'=evidence_event->>'id') limit 1;
   if case_row is null or history_row is null
    or evidence_event->>'id' is distinct from ('psp:event:'||encode(sha256(convert_to(
       '['||(evidence_event->>'period')||','||to_json(evidence_event->>'change_type')::text||','||
       to_json(evidence_event->'metadata'->>'official_id')::text||']','UTF8')),'hex'))
    or evidence_event->>'period' is distinct from case_row->>'period'
    or evidence_event->'metadata'->>'official_id' is distinct from
       (case when nullif(history_row->>'vote_id','') is not null then 'vote:'||(history_row->>'vote_id') else 'history:'||(history_row->>'id') end)
    or evidence_event->>'change_type' is distinct from
       (case when nullif(history_row->>'vote_id','') is not null then 'vote' else 'lifecycle' end)
    or evidence_event->'metadata'->>'amendment_link_state' is distinct from 'unverified'
    or evidence_event->'metadata' ?| array['outcome','yes','no','amendment_results'] then
    raise exception 'Registry event lacks exact case/history evidence or infers result';
   end if;
   if not exists(select 1 from jsonb_array_elements(coalesce(p_payload->'psp_source_references','[]')) r
    join jsonb_array_elements(coalesce(p_payload->'psp_source_links','[]')) l on l->>'source_id'=r->>'id'
    where r->>'canonical_url'='https://www.psp.cz/eknih/cdrom/opendata/tisky.zip'
      and r->>'original_url'=r->>'canonical_url'
      and r->'source_metadata'->>'content_sha256' ~ '^[0-9a-f]{64}$'
      and l->>'event_id'=evidence_event->>'id'
      and l->'evidence'->>'snapshot_sha256'=r->'source_metadata'->>'content_sha256'
      and l->'evidence'->>'history_id'=history_row->>'id') then
    raise exception 'Registry source fingerprint/provenance missing';
   end if;
  end loop;
  if exists(select 1 from jsonb_array_elements(p_payload->'psp_event_cases') l
     where not exists(select 1 from jsonb_array_elements(p_payload->'psp_parliamentary_events') e where e->>'id'=l->>'event_id')
       or not exists(select 1 from jsonb_array_elements(p_payload->'psp_registry_case_guards') g where g->>'id'=l->>'case_id')
       or not exists(select 1 from jsonb_array_elements(p_payload->'psp_cases') c
          join jsonb_array_elements(p_payload->'psp_parliamentary_events') e on e->>'id'=l->>'event_id'
          where c->>'id'=l->>'case_id' and c->'source_metadata'->'registry_history' @> jsonb_build_array(e->'metadata'->'registry_history'))) then
   raise exception 'Registry link outside guarded scope';
  end if;
 end if;

 foreach t in array allowed_tables loop
  if not p_payload ? t then continue; end if;
  if jsonb_typeof(p_payload->t)<>'array' or jsonb_array_length(p_payload->t)>1000 then
   raise exception 'Invalid discovery batch';
  end if;
  select string_agg(format('%I=excluded.%I',column_name,column_name),',') into assignments
   from information_schema.columns where table_schema='public' and table_name=t and column_name<>'id';
  for item in select value from jsonb_array_elements(p_payload->t) loop
   if t='psp_event_cases' then
    if exists(select 1 from jsonb_object_keys(item) k where k not in ('event_id','case_id')) then
     raise exception 'Unknown registry link field';
    end if;
    insert into public.psp_event_cases(event_id,case_id) values(item->>'event_id',item->>'case_id') on conflict do nothing;
    continue;
   end if;
   if nullif(item->>'id','') is null then raise exception 'Missing discovery identity'; end if;
   if exists(select 1 from jsonb_object_keys(item) k where not exists(
     select 1 from information_schema.columns where table_schema='public' and table_name=t and column_name=k)) then
    raise exception 'Unknown discovery field';
   end if;
   if t='psp_processing_jobs' then
    execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I,$1) on conflict(id) do nothing',t,t) using item;
   else
    prior:=null;
    execute format('select to_jsonb(r) from public.%I r where id=$1 for update',t) into prior using item->>'id';
    if t='psp_parliamentary_events' and prior is not null then
     if prior->>'period' is distinct from item->>'period' or prior->'metadata'->>'official_id' is distinct from item->'metadata'->>'official_id' then
      raise exception 'Canonical registry event identity conflict';
     end if;
     continue; -- Retain richer vote counts, results, timestamps and all existing evidence.
    end if;
    merged:=coalesce(prior,'{}'::jsonb)||jsonb_strip_nulls(item);
    if prior is not null then
     if prior ? 'first_detected_at' then merged:=jsonb_set(merged,'{first_detected_at}',prior->'first_detected_at'); end if;
     if t in ('psp_cases','psp_documents') then
      -- Registry metadata is richer than a publication-list stub.
      if coalesce(prior->'source_metadata','{}'::jsonb) ? 'registry_row'
       and not (coalesce(item->'source_metadata','{}'::jsonb) ? 'registry_row') then
       merged:=prior||jsonb_build_object('last_verified_at',coalesce(item->'last_verified_at',prior->'last_verified_at'));
      else
       merged:=jsonb_set(merged,'{source_metadata}',coalesce(prior->'source_metadata','{}')||coalesce(item->'source_metadata','{}'));
      end if;
      if t='psp_cases' then
       if prior->>'processing_scope'='active' or item->>'processing_scope'='active' then
        merged:=jsonb_set(merged,'{processing_scope}','"active"');
       end if;
       merged:=jsonb_set(merged,'{scope_reasons}',(select coalesce(jsonb_agg(distinct value),'[]') from
         jsonb_array_elements(coalesce(prior->'scope_reasons','[]')||coalesce(item->'scope_reasons','[]'))));
      else
       -- Upgrade the entire date group together; never invent midnight or downgrade precision.
       if item->>'published_precision'='timestamp' or (item->>'published_precision'='date' and prior->>'published_precision'<>'timestamp') then
       merged:=merged||jsonb_build_object('published_precision',item->'published_precision',
          'published_on',item->'published_on','published_at',item->'published_at');
       else
        merged:=merged||jsonb_build_object('published_precision',prior->'published_precision',
          'published_on',prior->'published_on','published_at',prior->'published_at');
       end if;
      end if;
     end if;
    end if;
    if merged is distinct from prior then
     execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I,$1) on conflict(id) do update set %s',t,t,assignments) using merged;
    end if;
   end if;
   changed:=changed+1;
  end loop;
 end loop;
 return changed;
end $$;
revoke all on function public.psp_apply_discovery(jsonb) from public,anon,authenticated;
grant execute on function public.psp_apply_discovery(jsonb) to service_role;
commit;
