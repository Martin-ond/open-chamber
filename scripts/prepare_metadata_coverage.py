"""Prepare append-only coverage observations; does not run workers or write DB."""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scraper'))
from coverage import compare_coverage
from foundation_identity import stable_key
from foundation_store import scope_row


def prepare(snapshot, documents, registry, registry_fetch, observations):
    checks = []; scopes = []; latest = {}
    for c in sorted(snapshot['coverage'], key=lambda x:x['checked_at'], reverse=True):
        latest.setdefault((c['scope_id'],c['dimension']),c)
    cases = {c['id']:c for c in snapshot['cases']}
    for number in ('296','299','304','305','306','307','310','315','145'):
        identity = 'psp:10:print:' + number
        scope = identity + ':documents'
        expected = sorted(d['id'] for d in registry['documents'] if d['case_id']==identity)
        actual = sorted(d['id'] for d in documents if d['case_id']==identity and d['document_kind']=='print_document')
        if not expected or expected != actual:
            raise ValueError('Official document identity mismatch: '+identity)
        result = compare_coverage(expected,actual,source_complete=True)
        result['details'].update(source=registry_fetch,expected_ids=expected,actual_ids=actual,
            previous_check_id=latest.get((scope,'evidence'),{}).get('id'),
            reason='print_document_registry_only_individual_PN_excluded_from_denominator')
        checks.append(dict(id=stable_key('metadata-coverage',scope,registry_fetch['sha256'],result),scope_id=scope,
            checked_at=registry_fetch['checked_at'],parser_version='metadata-coverage-1',**result))
        if (scope,'evidence') not in latest:
            scopes.append(scope_row(scope,'case_documents',{},registry_fetch['checked_at'],identity))
    if len(observations)!=176 or len({o['case_id'] for o in observations})!=176:
        raise ValueError('Expected exactly 176 distinct authorized PN scopes')
    for observation in observations:
        scope = observation['case_id']+':amendments'
        prior = latest.get((scope,'evidence'),{})
        if prior.get('status')=='verified':
            raise ValueError('Do not downgrade known verified inventory')
        if observation['classification'] not in ('FETCH_FAILED','DENOMINATOR_UNKNOWN'):
            raise ValueError('New positive or zero evidence requires identity reconciliation before proposal')
        actual = prior.get('actual_count',0)
        checks.append(dict(id=stable_key('metadata-pn-observation',scope,observation),scope_id=scope,
            checked_at=observation['history']['checked_at'],parser_version='metadata-coverage-1',dimension='evidence',
            status='failed' if observation['classification']=='FETCH_FAILED' else 'unverified',
            source_complete=False,expected_count=None,actual_count=actual,
            details=dict(classification=observation['classification'],reason=observation.get('reason') or
                observation.get('disposition',{}).get('independent_search',{}).get('reason','official_denominator_not_established'),
                observation=observation,previous_check_id=prior.get('id'),
                technical_retry_created=False,unknown_is_not_zero=True)))
    return dict(scopes=scopes,checks=checks)


def sql(payload):
    text=json.dumps(payload,ensure_ascii=False)
    if '$metadata$' in text:raise ValueError('Unsafe SQL delimiter')
    return """BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
DO $apply$
DECLARE p jsonb := $metadata$"""+text+"""$metadata$::jsonb;
 item jsonb; previous jsonb; identities jsonb; t text; signature text; before_hashes jsonb := '{}';
BEGIN
 LOCK TABLE monitoring_private.sync_lease IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM monitoring_private.sync_lease WHERE expires_at>now()) THEN RAISE EXCEPTION 'Active lease'; END IF;
 IF EXISTS(SELECT 1 FROM psp_processing_jobs WHERE state='running') THEN RAISE EXCEPTION 'Running jobs'; END IF;
 FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename LOOP
  EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE',t);
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),\'\' ORDER BY to_jsonb(r)::text),\'\')) FROM public.%I r$q$,t) INTO signature;
  before_hashes:=before_hashes||jsonb_build_object(t,signature);
 END LOOP;
 FOR item IN SELECT value FROM jsonb_array_elements(p->'checks') LOOP
  SELECT to_jsonb(c) INTO previous FROM psp_coverage_checks c WHERE scope_id=item->>'scope_id' AND dimension='evidence' ORDER BY checked_at DESC LIMIT 1;
  IF (previous->>'id') IS DISTINCT FROM (item#>>'{details,previous_check_id}') THEN RAISE EXCEPTION 'Coverage drift %',item->>'scope_id'; END IF;
  IF item#>>'{details,expected_ids}' IS NOT NULL THEN
   SELECT coalesce(jsonb_agg(id ORDER BY id),'[]') INTO identities FROM psp_documents
    WHERE case_id=regexp_replace(item->>'scope_id',':documents$','') AND document_kind='print_document';
   IF identities IS DISTINCT FROM item#>'{details,expected_ids}' THEN RAISE EXCEPTION 'Document inventory drift'; END IF;
  ELSE
   IF (SELECT count(*) FROM psp_amendments WHERE case_id=regexp_replace(item->>'scope_id',':amendments$','')) <> (item->>'actual_count')::int THEN RAISE EXCEPTION 'PN evidence drift'; END IF;
  END IF;
 END LOOP;
 INSERT INTO psp_coverage_scopes SELECT * FROM jsonb_populate_recordset(null::psp_coverage_scopes,p->'scopes');
 INSERT INTO psp_coverage_checks SELECT * FROM jsonb_populate_recordset(null::psp_coverage_checks,p->'checks');
 FOR t IN SELECT jsonb_object_keys(before_hashes) LOOP
  IF t IN ('psp_coverage_checks','psp_coverage_scopes') THEN
   EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),\'\' ORDER BY to_jsonb(r)::text),\'\')) FROM public.%I r WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements($1) x WHERE x->>\'id\'=r.id)$q$,t)
     INTO signature USING CASE WHEN t='psp_coverage_checks' THEN p->'checks' ELSE p->'scopes' END;
  ELSE
   EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),\'\' ORDER BY to_jsonb(r)::text),\'\')) FROM public.%I r$q$,t) INTO signature;
  END IF;
  IF signature IS DISTINCT FROM before_hashes->>t THEN RAISE EXCEPTION 'Unexpected mutation in %',t; END IF;
 END LOOP;
END $apply$;
COMMIT;
"""


if __name__=='__main__':
    root=Path(sys.argv[1]); source=root/'metadata-sources-20260928'
    read=lambda p:json.loads(p.read_text(encoding='utf8'))
    payload=prepare(read(root/'metadata-source-snapshot.json'),read(root/'metadata-documents.json'),
        read(source/'registry.json'),read(source/'registry-fetch.json'),
        [read(p) for p in source.glob('*-audit.json')])
    (root/'metadata-coverage-payload.json').write_text(json.dumps(payload,ensure_ascii=False),encoding='utf8')
    (root/'metadata-coverage.sql').write_text(sql(payload),encoding='utf8')
    print('scopes',len(payload['scopes']),'checks',len(payload['checks']))
