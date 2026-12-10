-- Narrow read-only contract. No table/data/write-RPC changes.
create or replace function public.psp_snapshot_fingerprints(
  p_table text, p_after text default null, p_limit integer default 16,
  p_known jsonb default '{}'::jsonb, p_ids text[] default null,
  p_full boolean default false
) returns jsonb
language plpgsql stable security invoker
set search_path = ''
as $$
declare
  item record; body jsonb; projection jsonb; proof jsonb; history jsonb;
  row_hash text; entries jsonb; result jsonb := '[]'::jsonb;
  last_id text; seen integer := 0; more boolean := false; total bigint;
begin
  if current_user <> 'service_role' then
    raise exception 'Service role required' using errcode='42501';
  end if;
  if p_table in ('events','allowed_users','category_rules','client_rules','agenda_items',
      'legislative_prints','amendments','client_relevance','committee_documents',
      'event_watch_state','monitor_alerts','people','item_annotations','item_people','sync_runs') then
    if p_full is distinct from false or p_after is not null or p_ids is not null then
      raise exception 'Legacy snapshot is digest-only' using errcode='22023';
    end if;
    execute format('with hashes as materialized (
      select encode(sha256(convert_to(to_jsonb(t)::text,''UTF8'')),''hex'') as h from public.%I t)
      select jsonb_build_object(''contract'',1,''table'',$1,''kind'',''table_digest'',
        ''total'',count(*),''sha256'',encode(sha256(convert_to(coalesce(string_agg(h,'''' order by h),''''),''UTF8'')),''hex'')) from hashes',p_table)
      into proof using p_table;
    return proof;
  end if;
  if p_table not in ('psp_amendments','psp_document_versions')
     or p_table is null or p_limit is null or p_limit < 1 or p_limit > 64
     or p_full is null or p_known is null or jsonb_typeof(p_known) <> 'object'
     or pg_column_size(p_known) > 65536
     or (p_ids is not null and (cardinality(p_ids) < 1 or cardinality(p_ids) > 64))
     or (p_full and (p_ids is null or cardinality(p_ids) > 2)) then
    raise exception 'Invalid bounded snapshot request' using errcode='22023';
  end if;
  execute format('select count(*) from public.%I where ($1 is null or id=any($1))',p_table)
    into total using p_ids;
  for item in execute format(
    'with page as materialized (select id from public.%I
     where ($1 is null or id collate "C" > $1 collate "C") and ($2 is null or id=any($2))
     order by id collate "C" limit $3)
     select t.id,to_jsonb(t) as body from page join public.%I t using(id)
     order by page.id collate "C"',p_table,p_table)
    using p_after,p_ids,p_limit+1
  loop
    if seen=p_limit then more:=true; exit; end if;
    seen:=seen+1; last_id:=item.id; body:=item.body;
    row_hash:=encode(sha256(convert_to(body::text,'UTF8')),'hex');
    proof:=jsonb_build_object('id',item.id,'row_hash',row_hash);
    if p_full then
      proof:=proof || jsonb_build_object('full_row',body);
    elsif p_known->>item.id is distinct from row_hash then
      if p_table='psp_amendments' then
        history:=body->'source_metadata'->'result_check_audit';
        if history is not null and jsonb_typeof(history) <> 'object' then
          raise exception 'Unexpected audit shape';
        end if;
        select coalesce(jsonb_object_agg(e.key,encode(sha256(convert_to(e.value::text,'UTF8')),'hex')),'{}'::jsonb)
          into entries from jsonb_each(coalesce(history,'{}'::jsonb)) e;
        projection:=jsonb_set(body,'{source_metadata}',(body->'source_metadata')-'result_check_audit');
        proof:=proof || jsonb_build_object('projection',projection,
          'metadata_hash',encode(sha256(convert_to((body->'source_metadata')::text,'UTF8')),'hex'),
          'audit_present',(body->'source_metadata') ? 'result_check_audit',
          'audit_hash',encode(sha256(convert_to(coalesce(history::text,'<missing>'),'UTF8')),'hex'),
          'audit_entries',entries);
      else
        proof:=proof || jsonb_build_object('projection',body-'extracted_text',
          'text_hash',encode(sha256(convert_to(coalesce((body->'extracted_text')::text,'<missing>'),'UTF8')),'hex'));
      end if;
    end if;
    result:=result || jsonb_build_array(proof);
  end loop;
  return jsonb_build_object('contract',1,'table',p_table,'total',total,'rows',result,
    'next',case when more then last_id else null end,'complete',not more);
end;
$$;
revoke all on function public.psp_snapshot_fingerprints(text,text,integer,jsonb,text[],boolean) from public,anon,authenticated;
grant execute on function public.psp_snapshot_fingerprints(text,text,integer,jsonb,text[],boolean) to service_role;
comment on function public.psp_snapshot_fingerprints(text,text,integer,jsonb,text[],boolean)
is 'Read-only SHA256 receipts and bounded projections; preserves missing/null, audit-entry history and full-row semantics. Full rows only by explicit IDs.';
