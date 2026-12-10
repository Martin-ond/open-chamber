-- Additive service-only adapter. Existing v2, tables, policies and timeouts unchanged.
begin;
create function public.psp_apply_processing_delta(p_job text,p_owner uuid,p_payload jsonb,p_finish boolean default true)
returns boolean language plpgsql security invoker set search_path='' as $$
declare item jsonb; prior jsonb; merged jsonb; history jsonb; changes jsonb; expected jsonb; addition jsonb;
 k text; v jsonb; target_case text; actual_case text;
begin
 if jsonb_typeof(p_payload)<>'object' or jsonb_typeof(p_payload->'psp_amendment_metadata_deltas') is distinct from 'array'
   or jsonb_array_length(p_payload->'psp_amendment_metadata_deltas')>1000 then raise exception 'Invalid amendment delta batch'; end if;
 -- v2 obtains the advisory lock and checks the processing lease. All writes,
 -- including its discovery payload, are rolled back if any delta is invalid.
 perform public.psp_apply_processing_v2(p_job,p_owner,p_payload-'psp_amendment_metadata_deltas',false);
 select coalesce(j.case_id,d.case_id) into target_case from public.psp_processing_jobs j
 left join public.psp_documents d on d.id=j.document_id where j.id=p_job;
 for item in select value from jsonb_array_elements(p_payload->'psp_amendment_metadata_deltas') loop
  if jsonb_typeof(item)<>'object' or exists(select 1 from jsonb_object_keys(item) x where x not in ('id','changes','expected','audit_append'))
    or nullif(item->>'id','') is null then raise exception 'Invalid amendment delta'; end if;
  changes:=item->'changes'; expected:=item->'expected'; addition:=item->'audit_append';
  if jsonb_typeof(changes) is distinct from 'object' or jsonb_typeof(expected) is distinct from 'object'
    or jsonb_typeof(addition) is distinct from 'object' or changes ? 'result_check_audit'
    or (select array_agg(x order by x) from jsonb_object_keys(changes) x) is distinct from
       (select array_agg(x order by x) from jsonb_object_keys(expected) x) then raise exception 'Invalid amendment metadata patch'; end if;
  if exists(select 1 from jsonb_array_elements(coalesce(p_payload->'psp_amendments','[]')) a where a->>'id'=item->>'id') then
    raise exception 'Full amendment and delta overlap'; end if;
  select source_metadata,case_id into prior,actual_case from public.psp_amendments where id=item->>'id' for update;
  if not found or target_case is null or actual_case is distinct from target_case then raise exception 'Amendment delta scope conflict'; end if;
  history:=coalesce(prior->'result_check_audit','{}');
  if jsonb_typeof(history)<>'object' then raise exception 'Invalid existing audit'; end if;
  for k,v in select * from jsonb_each(addition) loop
   if history ? k and history->k is distinct from v then raise exception 'Audit entry conflict'; end if;
  end loop;
  for k,v in select * from jsonb_each(changes) loop
   -- An identical replay is a no-op; otherwise require the observed old value.
   if prior ? k and prior->k=v then continue; end if;
   if jsonb_typeof(expected->k)<>'object' or jsonb_typeof(expected->k->'present') is distinct from 'boolean'
     or (prior ? k) is distinct from (expected->k->>'present')::boolean
     or ((prior ? k) and prior->k is distinct from expected->k->'value') then
     raise exception 'Stale amendment metadata delta'; end if;
  end loop;
  merged:=prior||changes;
  if addition<>'{}'::jsonb then merged:=jsonb_set(merged,'{result_check_audit}',history||addition); end if;
  if merged is distinct from prior then
   update public.psp_amendments set source_metadata=merged where id=item->>'id';
  end if;
 end loop;
 if p_finish and not public.psp_finish_job(p_job,p_owner,'completed',null) then raise exception 'Processing completion lost'; end if;
 return true;
end $$;
revoke all on function public.psp_apply_processing_delta(text,uuid,jsonb,boolean) from public,anon,authenticated;
grant execute on function public.psp_apply_processing_delta(text,uuid,jsonb,boolean) to service_role;
commit;
