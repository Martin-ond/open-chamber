-- Read-only confirmation for the existing void release_sync_lease contract.
-- Do not expose lease owners or change acquisition/release semantics.
create or replace function public.sync_lease_owned(p_owner uuid)
returns boolean language sql stable security definer set search_path='' as $$
 select exists(select 1 from monitoring_private.sync_lease
               where name='parliament' and owner=p_owner);
$$;
revoke all on function public.sync_lease_owned(uuid) from public,anon,authenticated;
grant execute on function public.sync_lease_owned(uuid) to service_role;
