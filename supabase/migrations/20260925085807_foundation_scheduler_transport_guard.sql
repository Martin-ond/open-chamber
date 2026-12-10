-- Fail closed BEFORE decrypting a credential or making any HTTP request.
create or replace function foundation_ops.github_request(p_kind text, p_slot text, p_run bigint default null)
returns bigint language plpgsql security invoker set search_path = '' as $$
declare token text; headers jsonb; base text := 'https://api.github.com/repos/example-org/open-chamber';
begin
  if p_kind not in ('list','dispatch','run') then raise exception 'Invalid request kind'; end if;
  if exists(select 1 from unnest(array['anon','authenticated','service_role']) r
      where has_table_privilege(r,'net.http_request_queue','SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
         or has_table_privilege(r,'net._http_response','SELECT,INSERT,UPDATE,DELETE,TRUNCATE')) then
    raise exception using errcode='42501', message='Scheduler transport permissions are unsafe';
  end if;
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
revoke all on function foundation_ops.github_request(text,text,bigint) from public, anon, authenticated, service_role;
