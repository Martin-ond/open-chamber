-- Apply only after review. Compatible with the audited production schema and schema.sql.
-- No full backfill, hard delete, or replacement of existing human annotations.
begin;

alter table public.events add column if not exists institution text default 'PSP';
alter table public.events add column if not exists period integer default 10;
alter table public.agenda_items add column if not exists summary text;
alter table public.agenda_items add column if not exists annotation text;
alter table public.agenda_items add column if not exists legislative_status text;
alter table public.agenda_items add column if not exists detail_url text;
alter table public.agenda_items add column if not exists print_institution text;

create table if not exists public.allowed_users (
 email text primary key, active boolean default true, created_at timestamptz default now(), created_by uuid references auth.users(id)
);
create table if not exists public.legislative_prints (
 id text primary key, institution text not null, print_no text not null, title text, status text, summary text,
 source_url text not null, related_psp_print_no text, updated_at timestamptz default now(), metadata jsonb default '{}'::jsonb
);
create table if not exists public.amendments (
 id text primary key, institution text not null, print_no text not null, amendment_no text, proposer text,
 title text, summary text, submitted_at timestamptz, source_url text, document_url text, raw_text text,
 updated_at timestamptz default now(), metadata jsonb default '{}'::jsonb
);
alter table public.legislative_prints add column if not exists period integer default 10;
alter table public.amendments add column if not exists period integer default 10;
create table if not exists public.client_rules (
 client_name text primary key, keywords text[] default '{}', strong_keywords text[] default '{}',
 context text, enabled boolean default true, updated_at timestamptz default now()
);
create table if not exists public.client_relevance (
 entity_type text not null, entity_id text not null, client_name text references public.client_rules(client_name),
 score smallint default 0, level text, reason text, updated_at timestamptz default now(),
 primary key(entity_type,entity_id,client_name)
);
alter table public.client_relevance add column if not exists input_hash text;
alter table public.client_relevance add column if not exists rule_version text;
create table if not exists public.committee_documents (
 id text primary key, event_id text not null references public.events(id), institution text default 'PSP',
 print_no text, title text not null, document_url text not null, document_type text default 'document', proposer text,
 summary text, raw_text text, first_seen_at timestamptz default now(), last_seen_at timestamptz default now(),
 first_seen_phase text default 'unknown', metadata jsonb default '{}'::jsonb
);
create table if not exists public.event_watch_state (
 event_id text primary key references public.events(id), lifecycle_state text default 'scheduled',
 watch_until timestamptz, last_checked_at timestamptz, outcome_seen_at timestamptz,
 known_document_count integer default 0, metadata jsonb default '{}'::jsonb
);
create table if not exists public.monitor_alerts (
 id text primary key, alert_type text not null, event_id text references public.events(id), entity_type text,
 entity_id text, print_no text, title text not null, summary text, relevance_score smallint default 0,
 relevance_level text default 'none', source_url text, detected_at timestamptz default now(), metadata jsonb default '{}'::jsonb
);
alter table public.monitor_alerts add column if not exists institution text default 'PSP';
alter table public.monitor_alerts add column if not exists period integer default 10;
alter table public.monitor_alerts add column if not exists occurred_at timestamptz;
alter table public.monitor_alerts add column if not exists first_detected_at timestamptz;
alter table public.monitor_alerts add column if not exists status text default 'active';
alter table public.monitor_alerts add column if not exists change_key text;
-- Only existing rows explicitly attributed to PSP history contain action dates.
update public.monitor_alerts set occurred_at=detected_at
 where occurred_at is null and metadata->>'date_source'='PSP history';
-- Legacy detection time is not recoverable: do not invent a first_detected_at for these rows.
create index if not exists alerts_occurred_idx on public.monitor_alerts(occurred_at desc, id);
create unique index if not exists alerts_change_key_idx on public.monitor_alerts(change_key) where change_key is not null;
create index if not exists relevance_entity_idx on public.client_relevance(entity_type,entity_id);

create table if not exists public.item_annotations (
 item_id text primary key references public.agenda_items(id) on delete restrict,
 relevance text check(relevance in ('vysoká','střední','nízká','nerelevantní')), note text,
 updated_at timestamptz not null default now(), updated_by uuid references auth.users(id)
);
create table if not exists public.people (
 id uuid primary key default gen_random_uuid(), name text not null unique, email text,
 active boolean not null default true, created_at timestamptz not null default now()
);
create table if not exists public.item_people (
 item_id text references public.agenda_items(id) on delete restrict,
 person_id uuid references public.people(id) on delete restrict,
 role text not null check(role in ('účastní se','sleduje')), primary key(item_id,person_id,role)
);
create table if not exists public.sync_runs (
 id bigint generated always as identity primary key, started_at timestamptz not null default now(),
 finished_at timestamptz, status text not null, message text, stats jsonb not null default '{}'::jsonb
);
-- Both audited production and legacy local installations retain soft-removed rows.
drop trigger if exists trg_purge_removed_agenda_item on public.agenda_items;
drop function if exists public.purge_removed_agenda_item();
do $$ begin
 if to_regprocedure('public.block_agenda_navigation_noise()') is not null then
  alter function public.block_agenda_navigation_noise() set search_path='';
 end if;
end $$;

-- Keep the metadata fallback consistent with Python: explicit Prague timezone,
-- invalid dates remain unknown and cannot abort a whole bulk insert.
create or replace function public.set_amendment_submitted_at_from_metadata()
returns trigger language plpgsql security invoker set search_path='' as $$
declare parts text[]; begin
 if new.institution='PSP' and new.submitted_at is null then
  parts=regexp_match(new.metadata->>'submitted_text','^\s*(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})(?:\s+v\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?\s*$');
  if parts is not null then
   new.submitted_at=make_timestamptz(parts[3]::integer,parts[2]::integer,parts[1]::integer,
    coalesce(parts[4]::integer,12),coalesce(parts[5]::integer,0),coalesce(parts[6]::double precision,0),'Europe/Prague');
  end if;
 end if;
 return new;
exception when datetime_field_overflow or invalid_datetime_format then return new;
end $$;
revoke all on function public.set_amendment_submitted_at_from_metadata() from public,anon,authenticated;
grant execute on function public.set_amendment_submitted_at_from_metadata() to service_role;
drop trigger if exists trg_amendment_submitted_at_from_metadata on public.amendments;
create trigger trg_amendment_submitted_at_from_metadata before insert or update of metadata,submitted_at
 on public.amendments for each row execute function public.set_amendment_submitted_at_from_metadata();
alter table public.item_annotations drop constraint if exists item_annotations_item_id_fkey;
alter table public.item_annotations add constraint item_annotations_item_id_fkey foreign key(item_id) references public.agenda_items(id) on delete restrict;
alter table public.item_people drop constraint if exists item_people_item_id_fkey;
alter table public.item_people add constraint item_people_item_id_fkey foreign key(item_id) references public.agenda_items(id) on delete restrict;

create schema if not exists monitoring_private;
revoke all on schema monitoring_private from public;
grant usage on schema monitoring_private to authenticated,service_role;
create or replace function monitoring_private.allowed()
returns boolean language sql stable security definer set search_path = '' as $$
 select auth.uid() is not null and exists (
  select 1 from public.allowed_users where active is true and lower(email)=lower(coalesce(auth.jwt()->>'email',''))
 );
$$;
revoke all on function monitoring_private.allowed() from public,anon;
grant execute on function monitoring_private.allowed() to authenticated,service_role;

-- Remove permissive historical policies; allowed users can read, not administer the allowlist.
do $$ declare t text; p record; begin
 foreach t in array array['events','agenda_items','legislative_prints','amendments','client_rules','client_relevance',
  'committee_documents','event_watch_state','monitor_alerts','category_rules','sync_runs','allowed_users',
  'item_annotations','people','item_people'] loop
  execute format('alter table public.%I enable row level security',t);
  for p in select policyname from pg_policies where schemaname='public' and tablename=t loop
   execute format('drop policy %I on public.%I',p.policyname,t);
  end loop;
  execute format('revoke all on public.%I from anon,authenticated',t);
  execute format('grant select on public.%I to authenticated',t);
  execute format('grant all on public.%I to service_role',t);
  execute format('create policy monitor_read on public.%I for select to authenticated using ((select monitoring_private.allowed()))',t);
 end loop;
 foreach t in array array['item_annotations','people','item_people'] loop
  execute format('grant insert,update,delete on public.%I to authenticated',t);
  execute format('create policy monitor_write on public.%I for all to authenticated using ((select monitoring_private.allowed())) with check ((select monitoring_private.allowed()))',t);
 end loop;
end $$;
grant usage,select on all sequences in schema public to service_role;

create or replace function public.reconcile_agenda(p_event_id text,p_items jsonb,p_complete boolean default false)
returns integer language plpgsql security invoker set search_path='' as $$
declare n integer; changed integer; begin
 perform 1 from public.events where id=p_event_id for update;
 if not found then raise exception 'Unknown event'; end if;
 if jsonb_typeof(p_items)<>'array' or jsonb_array_length(p_items)=0 then
  raise exception 'Empty/unknown programme is not evidence of removal';
 end if;
 if exists(select 1 from jsonb_array_elements(p_items) x where x->>'event_id' is distinct from p_event_id or coalesce(x->>'title','')='' or coalesce(x->>'id','')='') then
  raise exception 'Invalid agenda identity';
 end if;
 if exists(select 1 from public.agenda_items a join jsonb_array_elements(p_items) x on a.id=x->>'id' where a.event_id<>p_event_id) then
  raise exception 'Cross-event identity collision';
 end if;
 if (select count(distinct x->>'id') from jsonb_array_elements(p_items) x)<>jsonb_array_length(p_items) then
  raise exception 'Duplicate agenda identity';
 end if;
 insert into public.agenda_items(id,event_id,position,title,print_no,categories,suggested_relevance,source_url,status,last_seen_at)
 select x.id,p_event_id,x.position,x.title,x.print_no,coalesce(x.categories,'{}'),x.suggested_relevance,x.source_url,'active',now()
 from jsonb_to_recordset(p_items) as x(id text,position integer,title text,print_no text,categories text[],suggested_relevance text,source_url text)
 on conflict(id) do update set position=excluded.position,title=excluded.title,print_no=excluded.print_no,
  categories=excluded.categories,suggested_relevance=excluded.suggested_relevance,source_url=excluded.source_url,
  status='active',last_seen_at=excluded.last_seen_at
 where (agenda_items.position,agenda_items.title,agenda_items.print_no,agenda_items.categories,agenda_items.suggested_relevance,agenda_items.source_url,agenda_items.status)
  is distinct from (excluded.position,excluded.title,excluded.print_no,excluded.categories,excluded.suggested_relevance,excluded.source_url,excluded.status);
 get diagnostics changed=row_count;
 if (select count(*) from public.agenda_items a join jsonb_array_elements(p_items) x on x->>'id'=a.id where a.event_id=p_event_id)<>jsonb_array_length(p_items) then
  raise exception 'A database validation trigger rejected an agenda row';
 end if;
 if p_complete then
  update public.agenda_items a set status='removed' where event_id=p_event_id and status is distinct from 'removed'
   and not exists(select 1 from jsonb_array_elements(p_items) x where x->>'id'=a.id);
  get diagnostics n=row_count;changed=changed+n;
 end if;
 return changed;
end $$;
revoke all on function public.reconcile_agenda(text,jsonb,boolean) from public,anon,authenticated;
grant execute on function public.reconcile_agenda(text,jsonb,boolean) to service_role;

create table if not exists monitoring_private.sync_lease (
 name text primary key, owner uuid not null, expires_at timestamptz not null
);
grant all on monitoring_private.sync_lease to service_role;
create or replace function public.acquire_sync_lease(p_owner uuid)
returns boolean language plpgsql security invoker set search_path='' as $$
declare acquired integer; begin
 insert into monitoring_private.sync_lease values('parliament',p_owner,now()+interval '12 minutes')
 on conflict(name) do update set owner=excluded.owner,expires_at=excluded.expires_at
 where monitoring_private.sync_lease.expires_at<now();
 get diagnostics acquired=row_count;return acquired=1;
end $$;
create or replace function public.release_sync_lease(p_owner uuid)
returns void language sql security invoker set search_path='' as $$
 delete from monitoring_private.sync_lease where name='parliament' and owner=p_owner;
$$;
create or replace function public.monitor_schema_version()
returns integer language sql stable security invoker as $$ select 1 $$;
revoke all on function public.acquire_sync_lease(uuid),public.release_sync_lease(uuid),public.monitor_schema_version() from public,anon,authenticated;
grant execute on function public.acquire_sync_lease(uuid),public.release_sync_lease(uuid),public.monitor_schema_version() to service_role;

-- Observe content changes separately from source-provided action dates.
create or replace function monitoring_private.record_change()
returns trigger language plpgsql security invoker set search_path='' as $$
declare before_value jsonb; after_value jsonb; eid text; kind text; url text; chamber text; alert_id text; begin
 if tg_table_name='events' then
  before_value=jsonb_build_object('title',old.title,'date',old.event_date,'time',old.event_time,'status',old.status);
  after_value=jsonb_build_object('title',new.title,'date',new.event_date,'time',new.event_time,'status',new.status);
  eid=new.id;kind='event';url=new.source_url;chamber=new.institution;
 else
  before_value=jsonb_build_object('title',old.title,'position',old.position,'print_no',old.print_no,'status',old.status);
  after_value=jsonb_build_object('title',new.title,'position',new.position,'print_no',new.print_no,'status',new.status);
  eid=new.event_id;kind='agenda_item';url=new.source_url;
  select institution into chamber from public.events where id=eid;
 end if;
 if before_value=after_value then return new; end if;
 alert_id='observed:'||gen_random_uuid()::text;
 insert into public.monitor_alerts(id,change_key,alert_type,event_id,entity_type,entity_id,institution,title,source_url,first_detected_at,metadata)
 values(alert_id,alert_id,'source_content_changed',eid,kind,new.id,chamber,new.title,url,now(),
  jsonb_build_object('before',before_value,'after',after_value,'date_source','unknown'));
 return new;
end $$;
revoke all on function monitoring_private.record_change() from public,anon,authenticated;
grant execute on function monitoring_private.record_change() to service_role;
drop trigger if exists monitor_event_change on public.events;
create trigger monitor_event_change after update on public.events for each row execute function monitoring_private.record_change();
drop trigger if exists monitor_agenda_change on public.agenda_items;
create trigger monitor_agenda_change after update on public.agenda_items for each row execute function monitoring_private.record_change();
commit;
