-- LOCAL REVIEW ONLY: production execution requires approval point B.
-- Additive shadow model. No legacy DML, PK changes, triggers or cleanup.
begin;

create table public.psp_cases (
 id text primary key,
 period integer not null check (period > 0),
 print_no text not null check (print_no ~ '^[0-9]+$'),
 official_registry_id text,
 legacy_id text references public.legislative_prints(id) on delete restrict,
 title text not null,
 psp_type text not null,
 lifecycle text not null default 'unknown' check (lifecycle in ('open','closed','unknown')),
 processing_scope text not null default 'needs_verification'
   check (processing_scope in ('active','metadata_only','needs_verification')),
 scope_reasons jsonb not null default '[]' check (jsonb_typeof(scope_reasons)='array'),
 metadata_hash text,
 first_detected_at timestamptz not null,
 last_verified_at timestamptz,
 source_metadata jsonb not null default '{}',
 unique(period, print_no), unique(period, official_registry_id)
);
create index psp_cases_legacy on public.psp_cases(legacy_id) where legacy_id is not null;
create index psp_cases_scope on public.psp_cases(processing_scope,last_verified_at);

create table public.psp_documents (
 id text primary key,
 case_id text not null references public.psp_cases(id) on delete restrict,
 document_kind text not null check (document_kind in ('print_document','written_amendment','attachment')),
 full_reference text not null,
 title text not null,
 psp_type text not null,
 category text not null check (category in ('new_print','proposals','positions','other')),
 published_on date,
 published_at timestamptz,
 published_precision text not null default 'unknown' check (published_precision in ('unknown','date','timestamp')),
 first_detected_at timestamptz not null,
 last_verified_at timestamptz,
 metadata_hash text,
 source_metadata jsonb not null default '{}',
 check ((published_precision='unknown' and published_on is null and published_at is null)
     or (published_precision='date' and published_on is not null and published_at is null)
     or (published_precision='timestamp' and published_at is not null and published_on is null)),
 unique(case_id,document_kind,full_reference)
);
create index psp_documents_publication on public.psp_documents(published_on);

create table public.psp_document_versions (
 id text primary key,
 document_id text not null references public.psp_documents(id) on delete restrict,
 media_type text not null,
 content_sha256 text not null check (content_sha256 ~ '^[0-9a-f]{64}$'),
 extraction_state text not null default 'pending' check (extraction_state in ('pending','partial','read','retry','blocked')),
 parser_version text,
 extracted_text text,
 first_detected_at timestamptz not null,
 last_verified_at timestamptz,
 metadata jsonb not null default '{}',
 unique(document_id,media_type,content_sha256)
);

create table public.psp_amendments (
 id text primary key,
 case_id text not null references public.psp_cases(id) on delete restrict,
 document_id text not null unique references public.psp_documents(id) on delete restrict,
 period integer not null,
 sd_no text not null,
 official_sd_id text,
 proposer text,
 submitted_on date,
 submitted_at timestamptz,
 -- Submission/publication is not proof of formal introduction or acceptance.
 source_metadata jsonb not null default '{}',
 unique(period,sd_no), unique(period,official_sd_id),
 check (submitted_on is null or submitted_at is null)
);
create index psp_amendments_case on public.psp_amendments(case_id);

create table public.psp_parliamentary_events (
 id text primary key,
 period integer not null,
 change_type text not null,
 institution text not null default 'PSP' check (institution='PSP'),
 body_id text,
 body_name text,
 occurred_on date,
 occurred_at timestamptz,
 occurred_precision text not null default 'unknown' check (occurred_precision in ('unknown','date','timestamp')),
 first_detected_at timestamptz not null,
 last_verified_at timestamptz,
 parent_event_id text references public.psp_parliamentary_events(id) on delete restrict,
 interpretation_state text not null default 'pending' check (interpretation_state in ('pending','verified','blocked')),
 lifecycle_stage text,
 parser_version text not null,
 metadata jsonb not null default '{}',
 check ((occurred_precision='unknown' and occurred_on is null and occurred_at is null)
     or (occurred_precision='date' and occurred_on is not null and occurred_at is null)
     or (occurred_precision='timestamp' and occurred_at is not null and occurred_on is null)),
 check (parent_event_id is distinct from id)
);
create index psp_events_parent on public.psp_parliamentary_events(parent_event_id) where parent_event_id is not null;
create index psp_events_date on public.psp_parliamentary_events(occurred_on);
create table public.psp_event_cases (
 event_id text not null references public.psp_parliamentary_events(id) on delete restrict,
 case_id text not null references public.psp_cases(id) on delete restrict,
 primary key(event_id,case_id)
);
create index psp_event_cases_case on public.psp_event_cases(case_id);
create table public.psp_event_documents (
 event_id text not null references public.psp_parliamentary_events(id) on delete restrict,
 document_id text not null references public.psp_documents(id) on delete restrict,
 relationship text not null,
 primary key(event_id,document_id,relationship)
);
create index psp_event_documents_document on public.psp_event_documents(document_id);

create table public.psp_source_references (
 id text primary key,
 source_type text not null,
 original_url text not null,
 canonical_url text not null,
 parser_version text not null,
 first_detected_at timestamptz not null,
 last_verified_at timestamptz,
 source_metadata jsonb not null default '{}',
 unique(source_type,canonical_url)
);
create table public.psp_source_links (
 id text primary key,
 source_id text not null references public.psp_source_references(id) on delete restrict,
 case_id text references public.psp_cases(id) on delete restrict,
 document_id text references public.psp_documents(id) on delete restrict,
 version_id text references public.psp_document_versions(id) on delete restrict,
 amendment_id text references public.psp_amendments(id) on delete restrict,
 event_id text references public.psp_parliamentary_events(id) on delete restrict,
 relationship text not null,
 evidence jsonb not null default '{}',
 check (num_nonnulls(case_id,document_id,version_id,amendment_id,event_id)=1)
);
create index psp_source_links_source on public.psp_source_links(source_id);
create unique index psp_source_links_case on public.psp_source_links(case_id,source_id,relationship) where case_id is not null;
create unique index psp_source_links_document on public.psp_source_links(document_id,source_id,relationship) where document_id is not null;
create unique index psp_source_links_version on public.psp_source_links(version_id,source_id,relationship) where version_id is not null;
create unique index psp_source_links_amendment on public.psp_source_links(amendment_id,source_id,relationship) where amendment_id is not null;
create unique index psp_source_links_event on public.psp_source_links(event_id,source_id,relationship) where event_id is not null;

create table public.psp_coverage_scopes (
 id text primary key,
 period integer not null,
 category text not null,
 content_start date not null,
 case_id text references public.psp_cases(id) on delete restrict,
 definition jsonb not null,
 checkpoint jsonb not null default '{}',
 first_detected_at timestamptz not null,
 last_verified_at timestamptz
);
create index psp_coverage_scopes_case on public.psp_coverage_scopes(case_id) where case_id is not null;
create table public.psp_coverage_checks (
 id text primary key,
 scope_id text not null references public.psp_coverage_scopes(id) on delete restrict,
 dimension text not null check (dimension in ('evidence','content','interpretation')),
 checked_at timestamptz not null,
 status text not null check (status in ('verified','partial','unverified','failed')),
 expected_count integer check (expected_count >= 0),
 actual_count integer not null check (actual_count >= 0),
 source_complete boolean not null default false,
 parser_version text not null,
 details jsonb not null default '{}',
 check (status <> 'verified' or (source_complete and expected_count is not null))
);
create index psp_coverage_checks_scope on public.psp_coverage_checks(scope_id,checked_at desc);

create table public.psp_processing_jobs (
 id text primary key,
 scope_id text not null references public.psp_coverage_scopes(id) on delete restrict,
 case_id text references public.psp_cases(id) on delete restrict,
 document_id text references public.psp_documents(id) on delete restrict,
 job_type text not null,
 input_version text not null,
 state text not null default 'pending' check (state in ('pending','running','retry','completed','blocked')),
 enqueued_at timestamptz not null,
 available_at timestamptz not null,
 attempts integer not null default 0 check (attempts >= 0),
 lease_owner uuid,
 lease_until timestamptz,
 completed_at timestamptz,
 last_error_code text,
 payload jsonb not null default '{}',
 check (num_nonnulls(case_id,document_id)=1),
 check ((state='running' and lease_owner is not null and lease_until is not null)
     or (state<>'running' and lease_owner is null and lease_until is null)),
 check ((state='completed')=(completed_at is not null))
);
create index psp_jobs_scope on public.psp_processing_jobs(scope_id);
create index psp_jobs_case on public.psp_processing_jobs(case_id) where case_id is not null;
create index psp_jobs_document on public.psp_processing_jobs(document_id) where document_id is not null;
create index psp_jobs_pending on public.psp_processing_jobs(available_at,enqueued_at,id) where state in ('pending','retry');
create index psp_jobs_expired on public.psp_processing_jobs(lease_until) where state='running';

-- New shadow tables: explicit grants and allowlist RLS. No legacy policy edits.
do $$ declare t text; begin
 foreach t in array array['psp_cases','psp_documents','psp_document_versions','psp_amendments',
 'psp_parliamentary_events','psp_event_cases','psp_event_documents','psp_source_references',
 'psp_source_links','psp_coverage_scopes','psp_coverage_checks','psp_processing_jobs'] loop
  execute format('alter table public.%I enable row level security',t);
  execute format('revoke all on public.%I from public,anon,authenticated,service_role',t);
  execute format('grant select,insert,update on public.%I to service_role',t);
  if t <> 'psp_processing_jobs' then
   execute format('grant select on public.%I to authenticated',t);
   execute format('create policy foundation_read on public.%I for select to authenticated using ((select monitoring_private.allowed()))',t);
  end if;
 end loop;
end $$;
commit;
