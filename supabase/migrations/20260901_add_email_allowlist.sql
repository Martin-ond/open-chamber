create table if not exists public.allowed_users (
  email text primary key,
  active boolean not null default true,
  created_at timestamptz not null default now(),
  created_by uuid references auth.users(id)
);

alter table public.allowed_users enable row level security;

create or replace function public.is_allowed_user()
returns boolean
language sql
stable
security definer
set search_path = public
as $$
  select case
    when not exists (select 1 from public.allowed_users where active = true) then true
    else exists (
      select 1
      from public.allowed_users
      where active = true
        and lower(email) = lower(coalesce(auth.jwt() ->> 'email', ''))
    )
  end;
$$;

grant execute on function public.is_allowed_user() to authenticated;

create policy "allowed users read allowlist" on public.allowed_users for select to authenticated using (public.is_allowed_user());
create policy "allowed users insert allowlist" on public.allowed_users for insert to authenticated with check (public.is_allowed_user());
create policy "allowed users update allowlist" on public.allowed_users for update to authenticated using (public.is_allowed_user()) with check (public.is_allowed_user());
create policy "allowed users delete allowlist" on public.allowed_users for delete to authenticated using (public.is_allowed_user());

drop policy if exists "auth read events" on public.events;
drop policy if exists "auth read items" on public.agenda_items;
drop policy if exists "auth annotations" on public.item_annotations;
drop policy if exists "auth people" on public.people;
drop policy if exists "auth item_people" on public.item_people;
drop policy if exists "auth rules" on public.category_rules;
drop policy if exists "auth sync" on public.sync_runs;

create policy "allowed read events" on public.events for select to authenticated using (public.is_allowed_user());
create policy "allowed read items" on public.agenda_items for select to authenticated using (public.is_allowed_user());
create policy "allowed annotations" on public.item_annotations for all to authenticated using (public.is_allowed_user()) with check (public.is_allowed_user());
create policy "allowed people" on public.people for all to authenticated using (public.is_allowed_user()) with check (public.is_allowed_user());
create policy "allowed item_people" on public.item_people for all to authenticated using (public.is_allowed_user()) with check (public.is_allowed_user());
create policy "allowed rules" on public.category_rules for all to authenticated using (public.is_allowed_user()) with check (public.is_allowed_user());
create policy "allowed sync" on public.sync_runs for select to authenticated using (public.is_allowed_user());
