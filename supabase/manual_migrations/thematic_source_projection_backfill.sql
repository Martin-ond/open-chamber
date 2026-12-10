-- Prepared only; separate production authorization and fresh writer preflight required.
-- Derived read data only. Original PN, versions, legal analyses and HOLD rows are never UPDATEd.
begin;
do $$ begin
 if not pg_try_advisory_xact_lock(941732,10) then raise exception 'SOURCE_PROJECTION_WRITER_STOP';end if;
 if exists(select 1 from monitoring_private.sync_lease where expires_at>clock_timestamp()) then raise exception 'SOURCE_PROJECTION_LEASE_STOP';end if;
end $$;
lock table public.psp_amendments,public.psp_document_versions in share mode;
insert into monitoring_private.legislative_read_projection(source_type,source_id,source_fingerprint,metadata)
 select 'amendment',id,encode(sha256(convert_to(coalesce(source_metadata::text,'null'),'UTF8')),'hex'),monitoring_private.public_pn_metadata(source_metadata) from public.psp_amendments
 on conflict(source_type,source_id) do update set source_fingerprint=excluded.source_fingerprint,metadata=excluded.metadata
 where monitoring_private.legislative_read_projection.source_fingerprint is distinct from excluded.source_fingerprint
    or monitoring_private.legislative_read_projection.metadata is distinct from excluded.metadata;
insert into monitoring_private.legislative_read_projection(source_type,source_id,source_fingerprint,metadata)
 select 'version',id,encode(sha256(convert_to(coalesce(metadata::text,'null'),'UTF8')),'hex'),monitoring_private.public_version_metadata(metadata) from public.psp_document_versions
 on conflict(source_type,source_id) do update set source_fingerprint=excluded.source_fingerprint,metadata=excluded.metadata
 where monitoring_private.legislative_read_projection.source_fingerprint is distinct from excluded.source_fingerprint
    or monitoring_private.legislative_read_projection.metadata is distinct from excluded.metadata;
notify pgrst,'reload schema';
commit;
