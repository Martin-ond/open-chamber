-- Audited production schema snapshot, 2026-09-18. NO ROW DATA.
-- Historical test fixture only: contains unsafe legacy triggers/RLS.
-- Always apply safe_incremental_sync immediately after this snapshot.
SET search_path=public;
CREATE TABLE public."events" (
id text NOT NULL,
source_type text,
event_type text DEFAULT 'výbor'::text,
title text NOT NULL,
organ_name text,
meeting_no text,
event_date date NOT NULL,
event_time time without time zone,
source_url text NOT NULL,
status text DEFAULT 'active'::text,
source_updated_at timestamp with time zone,
last_seen_at timestamp with time zone DEFAULT now(),
raw jsonb DEFAULT '{}'::jsonb,
institution text DEFAULT 'PSP'::text
);
CREATE TABLE public."agenda_items" (
id text NOT NULL,
event_id text NOT NULL,
"position" integer,
title text NOT NULL,
print_no text,
categories text[] DEFAULT '{}'::text[],
suggested_relevance text,
source_url text,
status text DEFAULT 'active'::text,
last_seen_at timestamp with time zone DEFAULT now(),
annotation text,
summary text,
legislative_status text,
detail_url text
);
CREATE TABLE public."category_rules" (
name text NOT NULL,
keywords text[] DEFAULT '{}'::text[],
enabled boolean DEFAULT true,
updated_at timestamp with time zone DEFAULT now()
);
CREATE TABLE public."allowed_users" (
email text NOT NULL,
active boolean DEFAULT true,
created_at timestamp with time zone DEFAULT now(),
created_by uuid
);
CREATE TABLE public."legislative_prints" (
id text NOT NULL,
institution text NOT NULL,
print_no text NOT NULL,
title text,
status text,
summary text,
source_url text NOT NULL,
related_psp_print_no text,
updated_at timestamp with time zone DEFAULT now(),
metadata jsonb DEFAULT '{}'::jsonb
);
CREATE TABLE public."client_rules" (
client_name text NOT NULL,
keywords text[] DEFAULT '{}'::text[],
strong_keywords text[] DEFAULT '{}'::text[],
context text,
enabled boolean DEFAULT true,
updated_at timestamp with time zone DEFAULT now()
);
CREATE TABLE public."client_relevance" (
entity_type text NOT NULL,
entity_id text NOT NULL,
client_name text NOT NULL,
score smallint DEFAULT 0,
level text,
reason text,
updated_at timestamp with time zone DEFAULT now()
);
CREATE TABLE public."committee_documents" (
id text NOT NULL,
event_id text NOT NULL,
institution text DEFAULT 'PSP'::text,
print_no text,
title text NOT NULL,
document_url text NOT NULL,
document_type text DEFAULT 'document'::text,
proposer text,
summary text,
raw_text text,
first_seen_at timestamp with time zone DEFAULT now(),
last_seen_at timestamp with time zone DEFAULT now(),
first_seen_phase text DEFAULT 'unknown'::text,
metadata jsonb DEFAULT '{}'::jsonb
);
CREATE TABLE public."monitor_alerts" (
id text NOT NULL,
alert_type text NOT NULL,
event_id text,
entity_type text,
entity_id text,
print_no text,
title text NOT NULL,
summary text,
relevance_score smallint DEFAULT 0,
relevance_level text DEFAULT 'none'::text,
source_url text,
detected_at timestamp with time zone DEFAULT now(),
metadata jsonb DEFAULT '{}'::jsonb
);
CREATE TABLE public."event_watch_state" (
event_id text NOT NULL,
lifecycle_state text DEFAULT 'scheduled'::text,
watch_until timestamp with time zone,
last_checked_at timestamp with time zone,
outcome_seen_at timestamp with time zone,
known_document_count integer DEFAULT 0,
metadata jsonb DEFAULT '{}'::jsonb
);
CREATE TABLE public."amendments" (
id text NOT NULL,
institution text NOT NULL,
print_no text NOT NULL,
amendment_no text,
proposer text,
title text,
summary text,
submitted_at timestamp with time zone,
source_url text,
document_url text,
raw_text text,
updated_at timestamp with time zone DEFAULT now(),
metadata jsonb DEFAULT '{}'::jsonb
);
ALTER TABLE public."amendments" ADD CONSTRAINT "amendments_pkey" PRIMARY KEY (id);
ALTER TABLE public."client_rules" ADD CONSTRAINT "client_rules_pkey" PRIMARY KEY (client_name);
ALTER TABLE public."client_relevance" ADD CONSTRAINT "client_relevance_pkey" PRIMARY KEY (entity_type, entity_id, client_name);
ALTER TABLE public."events" ADD CONSTRAINT "events_pkey" PRIMARY KEY (id);
ALTER TABLE public."agenda_items" ADD CONSTRAINT "agenda_items_pkey" PRIMARY KEY (id);
ALTER TABLE public."category_rules" ADD CONSTRAINT "category_rules_pkey" PRIMARY KEY (name);
ALTER TABLE public."allowed_users" ADD CONSTRAINT "allowed_users_pkey" PRIMARY KEY (email);
ALTER TABLE public."legislative_prints" ADD CONSTRAINT "legislative_prints_pkey" PRIMARY KEY (id);
ALTER TABLE public."committee_documents" ADD CONSTRAINT "committee_documents_pkey" PRIMARY KEY (id);
ALTER TABLE public."monitor_alerts" ADD CONSTRAINT "monitor_alerts_pkey" PRIMARY KEY (id);
ALTER TABLE public."event_watch_state" ADD CONSTRAINT "event_watch_state_pkey" PRIMARY KEY (event_id);
ALTER TABLE public."client_relevance" ADD CONSTRAINT "client_relevance_client_name_fkey" FOREIGN KEY (client_name) REFERENCES client_rules(client_name) ON DELETE CASCADE;
ALTER TABLE public."agenda_items" ADD CONSTRAINT "agenda_items_event_id_fkey" FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE;
ALTER TABLE public."committee_documents" ADD CONSTRAINT "committee_documents_event_id_fkey" FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE;
ALTER TABLE public."monitor_alerts" ADD CONSTRAINT "monitor_alerts_event_id_fkey" FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE SET NULL;
ALTER TABLE public."event_watch_state" ADD CONSTRAINT "event_watch_state_event_id_fkey" FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE;
CREATE OR REPLACE FUNCTION public.block_agenda_navigation_noise()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$ begin if lower(coalesce(new.title,'')) like 'sněmovní tisky nově přidané%' or lower(coalesce(new.title,'')) like 'poskytování informací informace dle zákona%' or lower(coalesce(new.title,'')) like 'nabídka zaměstnání%' then return null; end if; return new; end; $function$
;
CREATE OR REPLACE FUNCTION public.purge_removed_agenda_item()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$ begin if new.status = 'removed' then delete from public.agenda_items where id = new.id; return null; end if; return new; end; $function$
;
CREATE OR REPLACE FUNCTION public.set_amendment_submitted_at_from_metadata()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
declare s text;
begin
  if new.institution = 'PSP' and new.submitted_at is null then
    s := new.metadata->>'submitted_text';
    if s ~ '^\s*\d{1,2}\.\s*\d{1,2}\.\s*\d{4}\s+v\s+\d{1,2}:\d{2}:\d{2}\s*$' then
      new.submitted_at := to_timestamp(regexp_replace(trim(s), '\s+v\s+', ' '), 'DD. MM. YYYY HH24:MI:SS');
    end if;
  end if;
  return new;
end $function$
;
CREATE TRIGGER trg_purge_removed_agenda_item AFTER UPDATE OF status ON public.agenda_items FOR EACH ROW WHEN ((new.status = 'removed'::text)) EXECUTE FUNCTION purge_removed_agenda_item();
CREATE TRIGGER trg_block_agenda_navigation_noise BEFORE INSERT OR UPDATE OF title ON public.agenda_items FOR EACH ROW EXECUTE FUNCTION block_agenda_navigation_noise();
CREATE TRIGGER trg_amendment_submitted_at_from_metadata BEFORE INSERT OR UPDATE OF metadata, submitted_at ON public.amendments FOR EACH ROW EXECUTE FUNCTION set_amendment_submitted_at_from_metadata();
ALTER TABLE public."events" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."agenda_items" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."category_rules" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."allowed_users" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."legislative_prints" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."client_rules" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."client_relevance" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."committee_documents" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."monitor_alerts" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."event_watch_state" ENABLE ROW LEVEL SECURITY;
ALTER TABLE public."amendments" ENABLE ROW LEVEL SECURITY;
CREATE POLICY "authenticated_read" ON public."events" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "authenticated_read" ON public."agenda_items" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "authenticated_read" ON public."category_rules" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "own_allowlist_read" ON public."allowed_users" FOR SELECT TO authenticated USING ((lower(email) = lower(COALESCE((auth.jwt() ->> 'email'::text), ''::text)))) ;
CREATE POLICY "authenticated_read" ON public."legislative_prints" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "authenticated_read" ON public."client_rules" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "authenticated_read" ON public."client_relevance" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "authenticated_read" ON public."committee_documents" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "authenticated_read" ON public."monitor_alerts" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "authenticated_read" ON public."event_watch_state" FOR SELECT TO authenticated USING (true) ;
CREATE POLICY "authenticated_read" ON public."amendments" FOR SELECT TO authenticated USING (true) ;
