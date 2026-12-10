-- LOCAL ONLY. One atomic shadow batch, including its durable continuation.
begin;
create function public.psp_apply_discovery(p_payload jsonb)
returns integer language plpgsql security invoker set search_path='' as $$
declare t text; item jsonb; prior jsonb; merged jsonb; assignments text; changed integer:=0;
 allowed_tables text[]:=array['psp_cases','psp_documents','psp_source_references','psp_source_links',
   'psp_coverage_scopes','psp_coverage_checks','psp_processing_jobs'];
begin
 if jsonb_typeof(p_payload)<>'object' or exists(select 1 from jsonb_object_keys(p_payload) k where not k=any(allowed_tables)) then
  raise exception 'Unsupported discovery payload';
 end if;
 -- Serialize shadow writers, without acquiring/releasing the outer sync lease.
 perform pg_advisory_xact_lock(941732,10);
 foreach t in array allowed_tables loop
  if not p_payload ? t then continue; end if;
  if jsonb_typeof(p_payload->t)<>'array' or jsonb_array_length(p_payload->t)>1000 then
   raise exception 'Invalid discovery batch';
  end if;
  select string_agg(format('%I=excluded.%I',column_name,column_name),',') into assignments
   from information_schema.columns where table_schema='public' and table_name=t and column_name<>'id';
  for item in select value from jsonb_array_elements(p_payload->t) loop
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
