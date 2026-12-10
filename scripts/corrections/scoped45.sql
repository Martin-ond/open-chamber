BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
DO $scope45$
DECLARE
 p jsonb := $scope45_payload$__PAYLOAD__$scope45_payload$::jsonb;
 tables text[] := ARRAY['agenda_items','allowed_users','amendments','category_rules','client_relevance','client_rules','committee_documents','event_watch_state','events','item_annotations','item_people','legislative_prints','monitor_alerts','people','psp_amendments','psp_cases','psp_coverage_checks','psp_coverage_scopes','psp_document_versions','psp_documents','psp_event_cases','psp_event_documents','psp_parliamentary_events','psp_processing_jobs','psp_source_links','psp_source_references','sync_runs'];
 t text; signature text; fingerprints jsonb := '{}'; inserted jsonb := '{}';
 item jsonb; prior jsonb; meta jsonb; audits jsonb; actual jsonb; key text; inserted_key text;
BEGIN
 IF jsonb_array_length(p->'updates')<>24 OR jsonb_array_length(p->'new_events')<>2
 OR EXISTS(SELECT 1 FROM jsonb_array_elements(p->'updates') x WHERE jsonb_array_length(x->'appended_outcomes')>0
 AND x->>'id' NOT IN ('psp:10:sd:1437','psp:10:sd:866')) THEN RAISE EXCEPTION 'Scope violation'; END IF;
 LOCK TABLE monitoring_private.sync_lease IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM monitoring_private.sync_lease WHERE expires_at>now()) THEN RAISE EXCEPTION 'Active writer'; END IF;
 FOREACH t IN ARRAY tables LOOP EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE',t); END LOOP;
 IF EXISTS(SELECT 1 FROM psp_processing_jobs WHERE state='running') THEN RAISE EXCEPTION 'Running job'; END IF;
 SELECT md5(coalesce(string_agg(md5(to_jsonb(a)::text),'' ORDER BY to_jsonb(a)::text),'')) INTO signature FROM psp_amendments a;
 IF signature IS DISTINCT FROM p->>'fingerprint' THEN RAISE EXCEPTION 'PN snapshot drift'; END IF;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5((CASE WHEN $1='psp_amendments' AND EXISTS(SELECT 1 FROM jsonb_array_elements($2) x WHERE x->>'id'=to_jsonb(r)->>'id') THEN to_jsonb(r) #- '{source_metadata,result_checks}' #- '{source_metadata,result_check_audit}' #- '{source_metadata,outcomes}' #- '{source_metadata,outcome_state}' ELSE to_jsonb(r) END)::text),'' ORDER BY to_jsonb(r)->>'id',to_jsonb(r)::text),'')) FROM public.%I r$q$,t)
   INTO signature USING t,p->'updates';
  fingerprints:=fingerprints||jsonb_build_object(t,signature);
 END LOOP;
 -- Only insert new evidence records. Existing references/links/versions remain
 -- byte-for-byte protected by the final all-table fingerprints.
 FOREACH t IN ARRAY ARRAY['psp_document_versions','psp_parliamentary_events','psp_source_references','psp_source_links'] LOOP
  key:=CASE t WHEN 'psp_document_versions' THEN 'versions' WHEN 'psp_parliamentary_events' THEN 'new_events' WHEN 'psp_source_references' THEN 'references' ELSE 'links' END;
  FOR item IN SELECT value FROM jsonb_array_elements(p->key) LOOP
   IF t='psp_document_versions' AND EXISTS(SELECT 1 FROM psp_document_versions v WHERE v.id=item->>'id' AND (v.content_sha256 IS DISTINCT FROM item->>'content_sha256' OR v.extracted_text IS DISTINCT FROM item->>'extracted_text')) THEN RAISE EXCEPTION 'Existing document version conflict'; END IF;
   IF t='psp_parliamentary_events' AND EXISTS(SELECT 1 FROM psp_parliamentary_events WHERE id=item->>'id') THEN RAISE EXCEPTION 'Existing canonical result; stop'; END IF;
   inserted_key:=NULL;
   EXECUTE format('INSERT INTO public.%I SELECT * FROM jsonb_populate_record(NULL::public.%I,$1) ON CONFLICT(id) DO NOTHING RETURNING id',t,t) INTO inserted_key USING item;
   IF inserted_key IS NOT NULL THEN inserted:=jsonb_set(inserted,ARRAY[t],coalesce(inserted->t,'[]')||jsonb_build_array(inserted_key),true); END IF;
  END LOOP;
 END LOOP;
 FOR item IN SELECT value FROM jsonb_array_elements(p->'event_cases') LOOP
  INSERT INTO psp_event_cases(event_id,case_id) VALUES(item->>'event_id',item->>'case_id');
  inserted:=jsonb_set(inserted,ARRAY['psp_event_cases'],coalesce(inserted->'psp_event_cases','[]')||jsonb_build_array((item->>'event_id')||':'||(item->>'case_id')),true);
 END LOOP;
 FOR item IN SELECT value FROM jsonb_array_elements(p->'updates') LOOP
  SELECT to_jsonb(a) INTO STRICT prior FROM psp_amendments a WHERE id=item->>'id';
  meta:=prior->'source_metadata';
  SELECT jsonb_object_agg(k,v||jsonb_build_object('previous',meta->'result_checks'->'plenary')) INTO audits FROM jsonb_each(item->'audits') a(k,v);
  IF EXISTS(SELECT 1 FROM jsonb_object_keys(audits) k WHERE coalesce(meta->'result_check_audit','{}') ? k) THEN RAISE EXCEPTION 'Already audited'; END IF;
  meta:=jsonb_set(meta,'{result_checks,plenary}',(item->'review')||jsonb_build_object('sources',(meta->'result_checks'->'plenary'->'sources')||(item->'sources')));
  meta:=meta||jsonb_build_object('result_check_audit',coalesce(meta->'result_check_audit','{}')||audits);
  IF jsonb_array_length(item->'appended_outcomes')>0 THEN
   IF EXISTS(SELECT 1 FROM jsonb_array_elements(item->'appended_outcomes') o WHERE o->>'state'<>'unvotable' OR o->>'venue'<>'plenary' OR o->>'link_state'<>'verified') THEN RAISE EXCEPTION 'Unexpected outcome'; END IF;
   meta:=meta||jsonb_build_object('outcomes',coalesce(meta->'outcomes','[]')||(item->'appended_outcomes'),'outcome_state','verified_individual_votes_only');
  END IF;
  UPDATE psp_amendments SET source_metadata=meta WHERE id=item->>'id';
  SELECT to_jsonb(a) INTO STRICT actual FROM psp_amendments a WHERE id=item->>'id';
  IF actual IS DISTINCT FROM jsonb_set(prior,'{source_metadata}',meta) THEN RAISE EXCEPTION 'Unexpected PN mutation'; END IF;
 END LOOP;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5((CASE WHEN $1='psp_amendments' AND EXISTS(SELECT 1 FROM jsonb_array_elements($2) x WHERE x->>'id'=to_jsonb(r)->>'id') THEN to_jsonb(r) #- '{source_metadata,result_checks}' #- '{source_metadata,result_check_audit}' #- '{source_metadata,outcomes}' #- '{source_metadata,outcome_state}' ELSE to_jsonb(r) END)::text),'' ORDER BY to_jsonb(r)->>'id',to_jsonb(r)::text),'')) FROM public.%I r WHERE NOT ($3 ? coalesce(CASE WHEN $1='psp_event_cases' THEN (to_jsonb(r)->>'event_id')||':'||(to_jsonb(r)->>'case_id') ELSE to_jsonb(r)->>'id' END,''))$q$,t)
   INTO signature USING t,p->'updates',coalesce(inserted->t,'[]');
  IF signature IS DISTINCT FROM fingerprints->>t THEN RAISE EXCEPTION 'Side effect in %',t; END IF;
 END LOOP;
END $scope45$;
COMMIT;
