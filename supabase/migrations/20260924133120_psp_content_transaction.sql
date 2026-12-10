-- Local additive preparation only. No legacy/schema replacement, no production execution.
begin;
create function public.psp_apply_processing(p_job text,p_owner uuid,p_payload jsonb,p_finish boolean default true)
returns boolean language plpgsql security invoker set search_path='' as $$
declare t text; item jsonb; prior jsonb; merged jsonb; fields text; conflict_key text;
 extra text[]:=array['psp_document_versions','psp_amendments','psp_parliamentary_events','psp_event_cases','psp_event_documents'];
 discovery jsonb; links jsonb;
begin
 perform pg_advisory_xact_lock(941732,10);
 perform 1 from public.psp_processing_jobs where id=p_job and state='running'
   and lease_owner=p_owner and lease_until>now() for update;
 if not found then raise exception 'Processing lease lost'; end if;
 if p_payload is null or jsonb_typeof(p_payload)<>'object' then raise exception 'Invalid processing payload'; end if;
 discovery:=p_payload-extra-'psp_source_links';
 links:=p_payload->'psp_source_links';
 -- The existing validator also rejects unknown tables. Discovery and child jobs are atomic.
 perform public.psp_apply_discovery(discovery);
 foreach t in array extra loop
  if not p_payload ? t then continue; end if;
  if jsonb_typeof(p_payload->t)<>'array' or jsonb_array_length(p_payload->t)>1000 then raise exception 'Invalid processing batch'; end if;
  for item in select value from jsonb_array_elements(p_payload->t) loop
   if exists(select 1 from jsonb_object_keys(item) k where not exists(
     select 1 from information_schema.columns where table_schema='public' and table_name=t and column_name=k)) then
     raise exception 'Unknown processing field';
   end if;
   if t in ('psp_event_cases','psp_event_documents') then
    execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I,$1) on conflict do nothing',t,t) using item;
    continue;
   end if;
   if nullif(item->>'id','') is null then raise exception 'Missing processing identity'; end if;
   prior:=null;
   execute format('select to_jsonb(r) from public.%I r where id=$1 for update',t) into prior using item->>'id';
   merged:=coalesce(prior,'{}'::jsonb)||jsonb_strip_nulls(item);
   if prior is not null then
    if prior ? 'first_detected_at' then merged:=jsonb_set(merged,'{first_detected_at}',prior->'first_detected_at'); end if;
    if t='psp_document_versions' then
     if item->>'extraction_state'='pending' and item->'metadata'->>'ocr_attempted'='true'
       and (prior->>'extraction_state'='read' or prior->'metadata'->>'ocr_attempted'='true') then
      raise exception 'OCR already reserved or content complete';
     end if;
     if item->>'document_id' is distinct from prior->>'document_id' or item->>'content_sha256' is distinct from prior->>'content_sha256'
       or item->>'media_type' is distinct from prior->>'media_type' then raise exception 'Immutable document version'; end if;
     -- A failed/partial extraction cannot replace an already complete version.
     if prior->>'extraction_state'='read' then merged:=prior;
     elsif length(coalesce(item->>'extracted_text',''))<length(coalesce(prior->>'extracted_text','')) then
      merged:=jsonb_set(merged,'{extracted_text}',prior->'extracted_text');
     end if;
    end if;
    if prior ? 'metadata' then merged:=jsonb_set(merged,'{metadata}',coalesce(prior->'metadata','{}')||coalesce(item->'metadata','{}')); end if;
    if prior ? 'source_metadata' then merged:=jsonb_set(merged,'{source_metadata}',coalesce(prior->'source_metadata','{}')||coalesce(item->'source_metadata','{}')); end if;
   end if;
   select string_agg(format('%I=excluded.%I',column_name,column_name),',') into fields
     from information_schema.columns where table_schema='public' and table_name=t and column_name<>'id';
   execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I,$1) on conflict(id) do update set %s',t,t,fields) using merged;
  end loop;
 end loop;
 if links is not null then perform public.psp_apply_discovery(jsonb_build_object('psp_source_links',links)); end if;
 if p_finish and not public.psp_finish_job(p_job,p_owner,'completed',null) then raise exception 'Processing completion lost'; end if;
 return true;
end $$;
revoke all on function public.psp_apply_processing(text,uuid,jsonb,boolean) from public,anon,authenticated;
grant execute on function public.psp_apply_processing(text,uuid,jsonb,boolean) to service_role;
-- Explicit finite ID allowlist for approved processing pilots; never broadens scope.
create function public.psp_claim_scoped_job(p_owner uuid,p_ids text[],p_types text[])
returns setof public.psp_processing_jobs language plpgsql security invoker set search_path='' as $$
begin
 if p_owner is null or coalesce(cardinality(p_ids),0) not between 1 and 32 or coalesce(cardinality(p_types),0)=0 then
  raise exception 'Invalid scoped claim';
 end if;
 return query with candidate as (
  select id from public.psp_processing_jobs where id=any(p_ids) and job_type=any(p_types)
   and ((state in ('pending','retry') and available_at<=now()) or (state='running' and lease_until<=now()))
  order by enqueued_at,id for update skip locked limit 1
 ) update public.psp_processing_jobs j set state='running',lease_owner=p_owner,
   lease_until=now()+interval '12 minutes',attempts=attempts+1,last_error_code=null
 from candidate c where j.id=c.id returning j.*;
end $$;
revoke all on function public.psp_claim_scoped_job(uuid,text[],text[]) from public,anon,authenticated;
grant execute on function public.psp_claim_scoped_job(uuid,text[],text[]) to service_role;
create function public.psp_fail_processing(p_id text,p_owner uuid,p_state text,p_error_code text)
returns boolean language plpgsql security invoker set search_path='' as $$
begin
 if p_state not in ('retry','blocked') then raise exception 'Invalid failure state'; end if;
 update public.psp_processing_jobs set payload=payload||jsonb_build_object(
   'state_entered_at',now(),
   'first_retry_at',case when p_state='retry' then coalesce(payload->'first_retry_at',to_jsonb(now())) else payload->'first_retry_at' end,
   'blocked_since',case when p_state='blocked' then to_jsonb(now()) else payload->'blocked_since' end)
 where id=p_id and state='running' and lease_owner=p_owner and lease_until>now();
 if not found then raise exception 'Failure reporting lease lost'; end if;
 if not public.psp_finish_job(p_id,p_owner,p_state,p_error_code) then raise exception 'Failure completion lost'; end if;
 return true;
end $$;
revoke all on function public.psp_fail_processing(text,uuid,text,text) from public,anon,authenticated;
grant execute on function public.psp_fail_processing(text,uuid,text,text) to service_role;
commit;
