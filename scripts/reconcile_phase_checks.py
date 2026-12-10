"""Offline proposal for an explicitly authorized, bounded phase-check correction.

Input is a read-only case snapshot. Output is reviewable SQL, never executed here.
Only result_checks/result_check_audit may change; parliamentary outcomes remain.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scraper'))
from phase_review import reconcile


def propose(snapshot, now):
    updates = []
    for case in sorted({a['case_id'] for a in snapshot['amendments']}):
        amendments = [a for a in snapshot['amendments'] if a['case_id'] == case]
        documents = {d['id']: d for d in snapshot['documents'] if d['case_id'] == case}
        jobs = [j for j in snapshot['jobs'] if j.get('case_id') == case or j.get('document_id') in documents]
        changed = reconcile(amendments, documents, {}, {e['id']: e for e in snapshot['events']},
                            snapshot['relations'], jobs,
                            [c for c in snapshot['coverage'] if c['scope_id'] == case + ':amendments'], now,
                            case_event_ids=[r['event_id'] for r in snapshot.get('event_cases',[]) if r['case_id']==case])
        before = {a['id']: a for a in amendments}
        for row in changed:
            checks = row['source_metadata']['result_checks']
            if any(c.get('verified_conflicts') for c in checks.values()):
                raise ValueError('Verified temporal conflict: ' + row['id'])
            updates.append(dict(id=row['id'], before=before[row['id']],
                                checks=checks, audit=row['source_metadata'].get('result_check_audit', {})))
    if len(updates) > 400:
        raise ValueError('Correction exceeds approved bounded review size')
    return updates


def sql(updates, input_fingerprints):
    payload = json.dumps(updates, ensure_ascii=False)
    if '$phase_payload$' in payload:
        raise ValueError('Unsafe SQL delimiter')
    if not input_fingerprints or any(not all(c in '0123456789abcdef' for c in v) or len(v)!=32 for v in input_fingerprints.values()):
        raise ValueError('Read-only input fingerprints required')
    fingerprints_json=json.dumps(input_fingerprints)
    return """BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
DO $phase_correction$
DECLARE
 changes jsonb := $phase_payload$""" + payload + """$phase_payload$::jsonb;
 expected_inputs jsonb := '""" + fingerprints_json + """'::jsonb;
 item jsonb; prior jsonb; actual jsonb; t text; signature text; fingerprints jsonb := '{}';
 tables text[] := ARRAY['agenda_items','allowed_users','amendments','category_rules','client_relevance','client_rules','committee_documents','event_watch_state','events','item_annotations','item_people','legislative_prints','monitor_alerts','people','psp_amendments','psp_cases','psp_coverage_checks','psp_coverage_scopes','psp_document_versions','psp_documents','psp_event_cases','psp_event_documents','psp_parliamentary_events','psp_processing_jobs','psp_source_links','psp_source_references','sync_runs'];
BEGIN
 LOCK TABLE monitoring_private.sync_lease IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM monitoring_private.sync_lease WHERE expires_at>now()) THEN
  RAISE EXCEPTION 'Active writer; correction aborted';
 END IF;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE',t);
 END LOOP;
 IF EXISTS(SELECT 1 FROM public.psp_processing_jobs WHERE state='running') THEN
  RAISE EXCEPTION 'Running job; correction aborted';
 END IF;
 FOR t IN SELECT jsonb_object_keys(expected_inputs) LOOP
  IF NOT t=ANY(tables) THEN RAISE EXCEPTION 'Unexpected fingerprint table'; END IF;
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY to_jsonb(r)::text),'')) FROM public.%I r$q$,t) INTO signature;
  IF signature IS DISTINCT FROM expected_inputs->>t THEN RAISE EXCEPTION 'Input drift in %',t; END IF;
 END LOOP;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5((CASE WHEN $1='psp_amendments' AND EXISTS(SELECT 1 FROM jsonb_array_elements($2) x WHERE x->>'id'=to_jsonb(r)->>'id') THEN to_jsonb(r) #- '{source_metadata,result_checks}' #- '{source_metadata,result_check_audit}' ELSE to_jsonb(r) END)::text),'' ORDER BY to_jsonb(r)->>'id'),'')) FROM public.%I r$q$,t)
   INTO signature USING t,changes;
  fingerprints:=fingerprints||jsonb_build_object(t,signature);
 END LOOP;
 FOR item IN SELECT value FROM jsonb_array_elements(changes) LOOP
  SELECT to_jsonb(a) INTO STRICT prior FROM public.psp_amendments a WHERE id=item->>'id';
  IF prior IS DISTINCT FROM item->'before' THEN
   RAISE EXCEPTION 'PN snapshot drift: %',item->>'id';
  END IF;
  UPDATE public.psp_amendments SET source_metadata=source_metadata||jsonb_build_object(
    'result_checks',item->'checks','result_check_audit',item->'audit') WHERE id=item->>'id';
  SELECT to_jsonb(a) INTO STRICT actual FROM public.psp_amendments a WHERE id=item->>'id';
  IF (actual #- '{source_metadata,result_checks}' #- '{source_metadata,result_check_audit}')
    IS DISTINCT FROM (prior #- '{source_metadata,result_checks}' #- '{source_metadata,result_check_audit}') THEN
   RAISE EXCEPTION 'Unexpected PN change';
  END IF;
 END LOOP;
 FOREACH t IN ARRAY tables LOOP
  EXECUTE format($q$SELECT md5(coalesce(string_agg(md5((CASE WHEN $1='psp_amendments' AND EXISTS(SELECT 1 FROM jsonb_array_elements($2) x WHERE x->>'id'=to_jsonb(r)->>'id') THEN to_jsonb(r) #- '{source_metadata,result_checks}' #- '{source_metadata,result_check_audit}' ELSE to_jsonb(r) END)::text),'' ORDER BY to_jsonb(r)->>'id'),'')) FROM public.%I r$q$,t)
   INTO signature USING t,changes;
  IF signature IS DISTINCT FROM fingerprints->>t THEN RAISE EXCEPTION 'Side effect in %',t; END IF;
 END LOOP;
END
$phase_correction$;
COMMIT;
"""


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    snapshot=json.loads(args.snapshot.read_text(encoding='utf8'))
    changes = propose(snapshot, datetime.now(timezone.utc).isoformat())
    args.output.write_text(sql(changes,snapshot.get('input_fingerprints')), encoding='utf8')
    args.output.with_suffix('.json').write_text(json.dumps(changes, ensure_ascii=False), encoding='utf8')
    print(json.dumps({'changed_amendments':len(changes),'sql':str(args.output),'executed':False}))
