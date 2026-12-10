-- RC LOCAL ONLY. Additive v2 RPC; v1 and all existing objects remain unchanged.
begin;
create function public.psp_apply_processing_v2(p_job text,p_owner uuid,p_payload jsonb,p_finish boolean default true)
returns boolean language plpgsql security invoker set search_path='' as $$
declare t text; item jsonb; prior jsonb; merged jsonb; fields text; conflict_key text; evidence_field text;
 extra text[]:=array['psp_document_versions','psp_amendments','psp_parliamentary_events','psp_event_cases','psp_event_documents'];
 discovery jsonb; links jsonb;
begin
 perform pg_advisory_xact_lock(941732,10);
 perform 1 from public.psp_processing_jobs where id=p_job and state='running'
   and lease_owner=p_owner and lease_until>now() for update;
 if not found then raise exception 'Processing lease lost'; end if;
 if p_payload is null or jsonb_typeof(p_payload)<>'object' then raise exception 'Invalid processing payload'; end if;
 discovery:=p_payload-extra-'psp_source_links';
 links:=p_payload->'psp_source_links';
 -- The existing validator also rejects unknown tables. Discovery and child jobs are atomic.
 perform public.psp_apply_discovery(discovery);
 foreach t in array extra loop
  if not p_payload ? t then continue; end if;
  if jsonb_typeof(p_payload->t)<>'array' or jsonb_array_length(p_payload->t)>1000 then raise exception 'Invalid processing batch'; end if;
  for item in select value from jsonb_array_elements(p_payload->t) loop
   if exists(select 1 from jsonb_object_keys(item) k where not exists(
     select 1 from information_schema.columns where table_schema='public' and table_name=t and column_name=k)) then
     raise exception 'Unknown processing field';
   end if;
   if t in ('psp_event_cases','psp_event_documents') then
    execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I,$1) on conflict do nothing',t,t) using item;
    continue;
   end if;
   if nullif(item->>'id','') is null then raise exception 'Missing processing identity'; end if;
   prior:=null;
   execute format('select to_jsonb(r) from public.%I r where id=$1 for update',t) into prior using item->>'id';
   merged:=coalesce(prior,'{}'::jsonb)||jsonb_strip_nulls(item);
   if prior is not null then
    if prior ? 'first_detected_at' then merged:=jsonb_set(merged,'{first_detected_at}',prior->'first_detected_at'); end if;
    if t='psp_document_versions' then
     if item->>'extraction_state'='pending' and item->'metadata'->>'ocr_attempted'='true'
       and (prior->>'extraction_state'='read' or prior->'metadata'->>'ocr_attempted'='true') then
      raise exception 'OCR already reserved or content complete';
     end if;
     if item->>'document_id' is distinct from prior->>'document_id' or item->>'content_sha256' is distinct from prior->>'content_sha256'
       or item->>'media_type' is distinct from prior->>'media_type' then raise exception 'Immutable document version'; end if;
     -- A failed/partial extraction cannot replace an already complete version.
     if prior->>'extraction_state'='read' then merged:=prior;
     elsif length(coalesce(item->>'extracted_text',''))<length(coalesce(prior->>'extracted_text','')) then
      merged:=jsonb_set(merged,'{extracted_text}',prior->'extracted_text');
     end if;
    end if;
    if prior ? 'metadata' then merged:=jsonb_set(merged,'{metadata}',coalesce(prior->'metadata','{}')||coalesce(item->'metadata','{}')); end if;
    if prior ? 'source_metadata' then merged:=jsonb_set(merged,'{source_metadata}',coalesce(prior->'source_metadata','{}')||coalesce(item->'source_metadata','{}')); end if;
    if t='psp_parliamentary_events' then
     -- A summary/history revisit is less specific than an evidenced transcript.
     -- It must not erase known vote counts or a proven SD association.
     foreach evidence_field in array array['yes','no','outcome'] loop
      if prior->'metadata'->>evidence_field is not null
       and coalesce(item->'metadata'->>evidence_field,'unverified')='unverified' then
       merged:=jsonb_set(merged,array['metadata',evidence_field],prior->'metadata'->evidence_field);
      end if;
     end loop;
     if prior->'metadata'->>'amendment_link_state'='verified'
      and coalesce(item->'metadata'->>'amendment_link_state','unverified')='unverified' then
      foreach evidence_field in array array['amendment_link_state','sd_no','amendment_label','identity_quote'] loop
       if prior->'metadata' ? evidence_field then
        merged:=jsonb_set(merged,array['metadata',evidence_field],prior->'metadata'->evidence_field);
       end if;
      end loop;
     end if;
     -- Precision is a group: jsonb_strip_nulls must not leave a previous date
     -- alongside a newly supplied timestamp (or downgrade known time to unknown).
     if item->>'occurred_precision'='unknown'
       or (prior->>'occurred_precision'='timestamp' and item->>'occurred_precision'='date') then
      merged:=merged||jsonb_build_object('occurred_precision',prior->'occurred_precision',
       'occurred_on',prior->'occurred_on','occurred_at',prior->'occurred_at');
     elsif item->>'occurred_precision' in ('date','timestamp') then
      merged:=merged||jsonb_build_object('occurred_precision',item->'occurred_precision',
       'occurred_on',item->'occurred_on','occurred_at',item->'occurred_at');
     end if;
     -- Conflicting known days are evidence to review, not a silent correction.
     if prior->>'occurred_precision'<>'unknown' and item->>'occurred_precision'<>'unknown'
      and coalesce((prior->>'occurred_on')::date,((prior->>'occurred_at')::timestamptz at time zone 'Europe/Prague')::date)
       is distinct from coalesce((item->>'occurred_on')::date,((item->>'occurred_at')::timestamptz at time zone 'Europe/Prague')::date) then
      merged:=merged||jsonb_build_object('occurred_precision',prior->'occurred_precision',
       'occurred_on',prior->'occurred_on','occurred_at',prior->'occurred_at','interpretation_state','blocked');
      merged:=jsonb_set(merged,'{metadata,date_conflict}',jsonb_build_object(
       'previous',jsonb_build_object('on',prior->'occurred_on','at',prior->'occurred_at'),
       'observed',jsonb_build_object('on',item->'occurred_on','at',item->'occurred_at'),
       'evidence',item->'metadata'->'evidence'));
     end if;
     if merged->'metadata' ? 'date_conflict' then
      merged:=jsonb_set(merged,'{interpretation_state}','"blocked"');
     end if;
    end if;
   end if;
   select string_agg(format('%I=excluded.%I',column_name,column_name),',') into fields
     from information_schema.columns where table_schema='public' and table_name=t and column_name<>'id';
   execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I,$1) on conflict(id) do update set %s',t,t,fields) using merged;
  end loop;
 end loop;
 if links is not null then perform public.psp_apply_discovery(jsonb_build_object('psp_source_links',links)); end if;
 if p_finish and not public.psp_finish_job(p_job,p_owner,'completed',null) then raise exception 'Processing completion lost'; end if;
 return true;
end $$;
revoke all on function public.psp_apply_processing_v2(text,uuid,jsonb,boolean) from public,anon,authenticated;
grant execute on function public.psp_apply_processing_v2(text,uuid,jsonb,boolean) to service_role;
commit;
