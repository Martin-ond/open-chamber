-- Explicit one-record data repair. No DDL or result changes. Atomic and replay-safe.
do $repair$
declare
 original public.psp_source_links%rowtype;
 v public.psp_document_versions%rowtype;
 s public.psp_source_references%rowtype;
 prior public.psp_source_links%rowtype;
 owner uuid := 'c38e1b72-1d0a-4d14-b892-b53c0ddda577';
 original_id constant text := 'psp:source-link:878abf7d4e0a207f309d3b3f799c5977ea27abc9ba3b7c3249dfa3c181699ca3';
 target_id constant text := 'psp:source-link:02bbfea60dd667cfc1ee8734ae4a7cb076ba3fee2d28af964fd0990a1415d56d';
 expected_version constant text := 'psp:document-version:42c10e97d96bc11e1f322071e60754f530cf872a33967c629a2213a873dd2947';
 doc_id constant text := 'psp:10:print:77:document:5';
 expected_source constant text := 'psp:source:23a65ad063f4fe9d05d181972431e067855f3c19399a21c61ce6ee22987345ba';
 content_hash constant text := 'c5f3c442422ac5c6a4fddfbca2f86420bb75215b0af6189f3a4e28090e4d7970';
 source_url constant text := 'https://www.psp.cz/sqw/text/orig2.sqw?idd=269851';
 proof jsonb;
begin
 if not public.acquire_sync_lease(owner) then raise exception 'Repair lease unavailable'; end if;
 lock table public.psp_source_links,public.psp_document_versions in share row exclusive mode;
 select * into strict original from public.psp_source_links where id=original_id;
 select * into strict v from public.psp_document_versions where id=expected_version;
 select * into strict s from public.psp_source_references where id=expected_source for share;
 if original.document_id is distinct from doc_id or original.version_id is not null
    or original.source_id is distinct from expected_source or original.relationship<>'lists'
    or original.evidence->>'document_id' is distinct from doc_id
    or original.evidence->>'version_id' is distinct from expected_version
    or original.evidence->>'content_sha256' is distinct from content_hash
    or original.evidence->>'source_url' is distinct from source_url
    or v.document_id is distinct from doc_id or v.content_sha256 is distinct from content_hash
    or v.metadata->>'source_url' is distinct from source_url or v.extraction_state<>'read'
    or s.canonical_url is distinct from source_url or s.original_url is distinct from source_url
    or s.source_type<>'document_content' then raise exception 'ST 77/5 provenance proof mismatch'; end if;
 if (select count(*) from public.psp_document_versions where document_id=doc_id)<>1 then
    raise exception 'Ambiguous ST 77/5 candidate versions'; end if;
 if not exists(select 1 from public.psp_documents where id=doc_id and case_id='psp:10:print:77') then
    raise exception 'Wrong document case'; end if;
 proof := original.evidence || jsonb_build_object('provenance_repair',jsonb_build_object(
    'repair_id','st77-5-version-provenance-20260929',
    'reason','Restore missing version-level edge from unique historical document evidence; no result inference',
    'original_link_id',original_id,'original_link',to_jsonb(original)));
 select l.* into prior from public.psp_source_links l where l.id=target_id
    or (l.version_id=v.id and l.source_id=s.id and l.relationship='lists');
 if found then
    if prior.id<>target_id or prior.source_id<>s.id or prior.version_id<>v.id
       or prior.document_id is not null or prior.case_id is not null or prior.event_id is not null
       or prior.amendment_id is not null or prior.relationship<>'lists' or prior.evidence<>proof then
       raise exception 'Conflicting existing version provenance'; end if;
 else
    insert into public.psp_source_links(id,source_id,version_id,relationship,evidence)
    values(target_id,s.id,v.id,'lists',proof);
 end if;
 if (select to_jsonb(l) from public.psp_source_links l where id=original_id)<>to_jsonb(original) then
    raise exception 'Historical provenance changed'; end if;
 perform public.release_sync_lease(owner);
end $repair$;
