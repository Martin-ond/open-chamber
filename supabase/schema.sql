create extension if not exists pgcrypto;

create table if not exists public.events (
  id text primary key,
  source_type text not null,
  event_type text not null default 'výbor',
  title text not null,
  organ_name text,
  meeting_no text,
  event_date date not null,
  event_time time,
  source_url text not null,
  status text not null default 'active',
  source_updated_at timestamptz,
  last_seen_at timestamptz not null default now(),
  raw jsonb not null default '{}'::jsonb
);

create table if not exists public.agenda_items (
  id text primary key,
  event_id text not null references public.events(id) on delete cascade,
  position int,
  title text not null,
  print_no text,
  categories text[] not null default '{}',
  suggested_relevance text,
  source_url text,
  status text not null default 'active',
  last_seen_at timestamptz not null default now(),
  unique(event_id, id)
);

create table if not exists public.item_annotations (
  item_id text primary key references public.agenda_items(id) on delete cascade,
  relevance text check (relevance in ('vysoká','střední','nízká','nerelevantní')),
  note text,
  updated_at timestamptz not null default now(),
  updated_by uuid references auth.users(id)
);

create table if not exists public.people (
  id uuid primary key default gen_random_uuid(),
  name text not null unique,
  email text,
  active boolean not null default true,
  created_at timestamptz not null default now()
);

create table if not exists public.item_people (
  item_id text references public.agenda_items(id) on delete cascade,
  person_id uuid references public.people(id) on delete cascade,
  role text not null check (role in ('účastní se','sleduje')),
  primary key(item_id, person_id, role)
);

create table if not exists public.category_rules (
  name text primary key,
  keywords text[] not null default '{}',
  enabled boolean not null default true,
  updated_at timestamptz not null default now()
);

create table if not exists public.sync_runs (
  id bigint generated always as identity primary key,
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  status text not null,
  message text,
  stats jsonb not null default '{}'::jsonb
);

alter table public.events enable row level security;
alter table public.agenda_items enable row level security;
alter table public.item_annotations enable row level security;
alter table public.people enable row level security;
alter table public.item_people enable row level security;
alter table public.category_rules enable row level security;
alter table public.sync_runs enable row level security;

create policy "auth read events" on public.events for select to authenticated using (true);
create policy "auth read items" on public.agenda_items for select to authenticated using (true);
create policy "auth annotations" on public.item_annotations for all to authenticated using (true) with check (true);
create policy "auth people" on public.people for all to authenticated using (true) with check (true);
create policy "auth item_people" on public.item_people for all to authenticated using (true) with check (true);
create policy "auth rules" on public.category_rules for all to authenticated using (true) with check (true);
create policy "auth sync" on public.sync_runs for select to authenticated using (true);

create index if not exists events_date_idx on public.events(event_date);
create index if not exists items_event_idx on public.agenda_items(event_id);
create index if not exists items_print_idx on public.agenda_items(print_no);
