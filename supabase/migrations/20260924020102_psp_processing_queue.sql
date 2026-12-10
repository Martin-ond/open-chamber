-- LOCAL ONLY until approval B. Service-only, invoker rights, no legacy writes.
begin;
create function public.psp_claim_jobs(p_owner uuid, p_limit integer, p_types text[])
returns setof public.psp_processing_jobs language plpgsql security invoker set search_path='' as $$
begin
 if p_owner is null or p_limit is null or p_limit not between 1 and 100 or coalesce(cardinality(p_types),0)=0 then
  raise exception 'Invalid claim bounds';
 end if;
 return query
 with candidates as (
  select id from public.psp_processing_jobs
  where job_type=any(p_types) and
   ((state in ('pending','retry') and available_at<=now()) or (state='running' and lease_until<=now()))
  order by enqueued_at,id
  for update skip locked limit p_limit
 )
 update public.psp_processing_jobs j set state='running',lease_owner=p_owner,
  lease_until=now()+interval '12 minutes',attempts=attempts+1,last_error_code=null
 from candidates c where j.id=c.id returning j.*;
end $$;

create function public.psp_finish_job(p_id text,p_owner uuid,p_state text,p_error_code text default null)
returns boolean language plpgsql security invoker set search_path='' as $$
declare changed integer;
begin
 if p_state is null or p_state not in ('completed','retry','blocked') or length(coalesce(p_error_code,''))>100 then
  raise exception 'Invalid completion state';
 end if;
 update public.psp_processing_jobs set state=p_state,lease_owner=null,lease_until=null,
  completed_at=case when p_state='completed' then now() else null end,
  available_at=case when p_state='retry' then now()+make_interval(secs=>least(86400,60*power(2,least(attempts,10))::integer)) else available_at end,
  last_error_code=p_error_code
 where id=p_id and state='running' and lease_owner=p_owner and lease_until>now();
 get diagnostics changed=row_count;
 return changed=1;
end $$;
revoke all on function public.psp_claim_jobs(uuid,integer,text[]),public.psp_finish_job(text,uuid,text,text) from public,anon,authenticated;
grant execute on function public.psp_claim_jobs(uuid,integer,text[]),public.psp_finish_job(text,uuid,text,text) to service_role;
commit;
