-- pg_net is newly installed for this scheduler. Its default grants expose its
-- transient Authorization headers to database roles. Restrict before any request.
-- This touches only the newly introduced transport, no legacy/application object.
grant select on table net.http_request_queue, net._http_response to postgres;
revoke all on table net.http_request_queue, net._http_response
  from public, anon, authenticated, service_role;
