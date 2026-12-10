-- Operational configuration only. No public/legacy/foundation application writes.
-- Vault credential is provisioned separately, never embedded in migration SQL.
create extension if not exists pg_cron;
create extension if not exists pg_net;
create schema foundation_ops;
revoke all on schema foundation_ops from public, anon, authenticated, service_role;

create table foundation_ops.scheduler_config (
  singleton boolean primary key default true check (singleton),
  enabled boolean not null default false,
  regular_from timestamptz,
  last_tick_at timestamptz
);
insert into foundation_ops.scheduler_config(singleton) values(true);

create table foundation_ops.scheduler_slots (
  slot_id text primary key check (slot_id ~ '^(regular|verify)-[0-9]{8}T[0-9]{4}Z$'),
  scheduled_at timestamptz not null unique,
  state text not null default 'queued' check (state in
    ('queued','checking','dispatching','reconciling','monitoring','completed','failed','unknown')),
  created_at timestamptz not null default now(),
  cron_fired_at timestamptz,
  next_check_at timestamptz not null default now(),
  request_id bigint,
  request_kind text check (request_kind in ('list','dispatch','run')),
  request_started_at timestamptz,
  dispatch_request_id bigint,
  dispatch_attempts integer not null default 0 check (dispatch_attempts between 0 and 1),
  dispatched_at timestamptz,
  dispatch_http_status integer,
  github_run_id bigint unique,
  github_status text,
  github_conclusion text,
  last_http_status integer,
  diagnostic text,
  finished_at timestamptz,
  check (dispatch_attempts = 0 or dispatched_at is not null)
);
alter table foundation_ops.scheduler_config enable row level security;
alter table foundation_ops.scheduler_slots enable row level security;
revoke all on all tables in schema foundation_ops from public, anon, authenticated, service_role;

-- Called only by postgres-owned cron. Invoker, empty search_path, no browser RPC.
-- The credential is decrypted only inside this function, transiently passed to pg_net.
create function foundation_ops.github_request(p_kind text, p_slot text, p_run bigint default null)
returns bigint language plpgsql security invoker set search_path = '' as $$
declare token text; headers jsonb; base text := 'https://api.github.com/repos/example-org/open-chamber';
begin
  if p_kind not in ('list','dispatch','run') then raise exception 'Invalid request kind'; end if;
  select decrypted_secret into strict token from vault.decrypted_secrets
    where name = 'psp_foundation_github_token';
  headers := jsonb_build_object('Authorization','Bearer ' || token,
    'Accept','application/vnd.github+json','X-GitHub-Api-Version','2026-03-10',
    'User-Agent','psp-foundation-scheduler','Content-Type','application/json');
  if p_kind = 'dispatch' then
    return net.http_post(url := base || '/actions/workflows/foundation.yml/dispatches',
      body := jsonb_build_object('ref','main','inputs',jsonb_build_object('scheduler_slot',p_slot)),
      headers := headers, timeout_milliseconds := 10000);
  elsif p_kind = 'run' then
    if p_run is null or p_run < 1 then raise exception 'Invalid run ID'; end if;
    return net.http_get(url := base || '/actions/runs/' || p_run::text,
      headers := headers, timeout_milliseconds := 10000);
  else
    return net.http_get(url := base || '/actions/workflows/foundation.yml/runs',
      params := '{"branch":"main","per_page":100}'::jsonb,
      headers := headers, timeout_milliseconds := 10000);
  end if;
end $$;

-- Process one completed HTTP response. Never store response bodies or headers.
create function foundation_ops.accept_response(p_slot text, p_status integer, p_body text, p_error boolean)
returns void language plpgsql security invoker set search_path = '' as $$
declare s foundation_ops.scheduler_slots; payload jsonb; matched jsonb; matches integer;
  request bigint; expected_title text;
begin
  select * into strict s from foundation_ops.scheduler_slots where slot_id=p_slot for update;
  expected_title := 'PSP foundation [' || s.slot_id || ']';
  update foundation_ops.scheduler_slots set request_id=null, last_http_status=p_status,
    next_check_at=now()+interval '1 minute' where slot_id=p_slot;
  if s.request_kind = 'dispatch' then
    -- Even a timeout/5xx may have accepted a POST: reconcile, NEVER resend it.
    update foundation_ops.scheduler_slots set dispatch_http_status=p_status,
      state=case when not p_error and p_status in (400,401,403,404,422) then 'failed' else 'reconciling' end,
      diagnostic=case when not p_error and p_status in (200,204) then 'dispatch_accepted'
        when not p_error and p_status in (400,401,403,404,422) then 'dispatch_rejected'
        else 'dispatch_uncertain_reconcile_only' end,
      finished_at=case when not p_error and p_status in (400,401,403,404,422) then now() end
      where slot_id=p_slot;
    -- Correlate via the exact slot title even when a new API returns a run ID.
    return;
  end if;
  if p_error or p_status is distinct from 200 then
    update foundation_ops.scheduler_slots set
      state=case when p_status in (401,403,404) then 'failed'
        when dispatched_at is not null then 'reconciling' else 'queued' end,
      diagnostic='github_read_failed',
      finished_at=case when p_status in (401,403,404) then now() end where slot_id=p_slot;
    return;
  end if;
  begin payload := p_body::jsonb;
  exception when others then
    update foundation_ops.scheduler_slots set state='unknown', diagnostic='invalid_github_json',finished_at=now()
      where slot_id=p_slot;
    return;
  end;
  if s.request_kind = 'list' then
    if jsonb_typeof(payload->'workflow_runs') is distinct from 'array' then
      update foundation_ops.scheduler_slots set state='unknown',diagnostic='invalid_runs_response',finished_at=now()
        where slot_id=p_slot;
      return;
    end if;
    select count(*), (jsonb_agg(r)->0) into matches,matched
      from jsonb_array_elements(payload->'workflow_runs') r
      where r->>'display_title'=expected_title and r->>'event'='workflow_dispatch'
        and r->>'head_branch'='main';
    if matches > 1 then
      update foundation_ops.scheduler_slots set state='unknown',diagnostic='duplicate_slot_runs',finished_at=now()
        where slot_id=p_slot;
      update foundation_ops.scheduler_config set enabled=false;
      return;
    elsif matches = 0 then
      if s.dispatched_at is not null then
        update foundation_ops.scheduler_slots set state='reconciling',diagnostic='awaiting_run_identity'
          where slot_id=p_slot;
      elsif exists(select 1 from jsonb_array_elements(payload->'workflow_runs') r
          where r->>'status' is distinct from 'completed') then
        update foundation_ops.scheduler_slots set state='queued',diagnostic='existing_run_wait'
          where slot_id=p_slot;
      else
        request := foundation_ops.github_request('dispatch',p_slot);
        update foundation_ops.scheduler_slots set state='dispatching', request_id=request,
          request_kind='dispatch',request_started_at=now(),dispatch_request_id=request,
          dispatch_attempts=1,dispatched_at=now(),diagnostic='dispatch_sent' where slot_id=p_slot;
      end if;
      return;
    end if;
  else
    matched := payload;
  end if;
  if matched->>'display_title' is distinct from expected_title
      or matched->>'event' is distinct from 'workflow_dispatch'
      or matched->>'head_branch' is distinct from 'main'
      or (s.github_run_id is not null and (matched->>'id')::bigint is distinct from s.github_run_id)
      or matched->>'status' is null or (matched->>'id')::bigint is null then
    update foundation_ops.scheduler_slots set state='unknown',diagnostic='run_identity_mismatch',finished_at=now()
      where slot_id=p_slot;
    update foundation_ops.scheduler_config set enabled=false;
    return;
  end if;
  update foundation_ops.scheduler_slots set github_run_id=(matched->>'id')::bigint,
    github_status=matched->>'status',github_conclusion=matched->>'conclusion',
    state=case when matched->>'status'='completed' then
      case when matched->>'conclusion'='success' then 'completed' else 'failed' end else 'monitoring' end,
    finished_at=case when matched->>'status'='completed' then now() end,
    diagnostic=case when matched->>'status'='completed' then 'github_run_finished' else 'github_run_observed' end
    where slot_id=p_slot;
end $$;

create function foundation_ops.scheduler_tick()
returns void language plpgsql security invoker set search_path = '' as $$
declare cfg foundation_ops.scheduler_config; s foundation_ops.scheduler_slots; response record;
  due timestamptz; request bigint; kind text;
begin
  if not pg_try_advisory_xact_lock(7240925,6201820) then return; end if;
  select * into strict cfg from foundation_ops.scheduler_config where singleton;
  update foundation_ops.scheduler_config set last_tick_at=now();
  -- Retain operational logs only for 30 days. Never touches application records.
  if cfg.last_tick_at is null or (cfg.last_tick_at at time zone 'UTC')::date < (now() at time zone 'UTC')::date then
    delete from cron.job_run_details where jobid in
      (select jobid from cron.job where jobname='psp-foundation-dispatch')
      and end_time < now()-interval '30 days';
    delete from foundation_ops.scheduler_slots where finished_at < now()-interval '30 days';
  end if;
  if not cfg.enabled then return; end if;
  if cfg.regular_from is not null then
    -- Only current UTC day, only after activation. No historical catch-up/backfill.
    for due in select ((now() at time zone 'UTC')::date + t) at time zone 'UTC'
      from unnest(array[time '06:20',time '18:20']) t loop
      if due >= cfg.regular_from and due <= now() then
        insert into foundation_ops.scheduler_slots(slot_id,scheduled_at)
          values('regular-' || to_char(due at time zone 'UTC','YYYYMMDD"T"HH24MI"Z"'),due)
          on conflict do nothing;
      end if;
    end loop;
  end if;
  -- Serial handling, bounded to four outstanding slots. No application table writes.
  for s in select * from foundation_ops.scheduler_slots
    where state not in ('completed','failed','unknown') and scheduled_at <= now() and next_check_at <= now()
    order by scheduled_at limit 4 for update loop
    begin
      update foundation_ops.scheduler_slots set cron_fired_at=coalesce(cron_fired_at,now()) where slot_id=s.slot_id;
      if now() > greatest(s.scheduled_at,s.created_at) + interval '2 hours'
          or (s.dispatched_at is not null and s.github_run_id is null
            and now() > s.dispatched_at + interval '30 minutes') then
        update foundation_ops.scheduler_slots set state='unknown',diagnostic='verification_deadline',finished_at=now()
          where slot_id=s.slot_id;
        continue;
      end if;
      if s.request_id is not null then
        select status_code,content,timed_out,error_msg into response from net._http_response where id=s.request_id;
        if found then
          perform foundation_ops.accept_response(s.slot_id,response.status_code,response.content,
            coalesce(response.timed_out,false) or response.error_msg is not null);
        elsif now() > s.request_started_at + interval '2 minutes' then
          perform foundation_ops.accept_response(s.slot_id,null,null,true);
        end if;
      else
        kind := case when s.github_run_id is not null then 'run' else 'list' end;
        request := foundation_ops.github_request(kind,s.slot_id,s.github_run_id);
        update foundation_ops.scheduler_slots set request_id=request,request_kind=kind,request_started_at=now(),
          state=case when github_run_id is not null then 'monitoring'
            when dispatched_at is not null then 'reconciling' else 'checking' end,
          next_check_at=now()+interval '1 minute' where slot_id=s.slot_id;
      end if;
    exception when others then
      -- SQLSTATE only: exception text could contain sensitive request arguments.
      update foundation_ops.scheduler_slots set state='unknown',diagnostic='scheduler_sqlstate_' || sqlstate,
        finished_at=now() where slot_id=s.slot_id;
    end;
  end loop;
end $$;

revoke all on all functions in schema foundation_ops from public, anon, authenticated, service_role;
-- Disabled by default. Activating requires Vault provisioning and reviewed workflow metadata.
select cron.schedule('psp-foundation-dispatch','* * * * *','select foundation_ops.scheduler_tick()');
