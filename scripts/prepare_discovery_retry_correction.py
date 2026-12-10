"""Offline exact-snapshot administrative correction; never executes SQL."""
import json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from pn_coverage import retry_disposition


def prepare(snapshot):
    cases={c['id']:c for c in snapshot['cases']};latest={};changes=[]
    for c in sorted(snapshot['coverage'],key=lambda x:x['checked_at'],reverse=True):latest.setdefault((c['scope_id'],c['dimension']),c)
    for job in snapshot['jobs']:
        if job['job_type']!='discover_case' or job['state']!='retry':continue
        case=cases[job['case_id']];coverage=latest.get((case['id']+':amendments','evidence'),{})
        d=retry_disposition(job,case,coverage,sum(a['case_id']==case['id'] for a in snapshot['amendments']))
        if d:changes.append(dict(before=job,coverage_before=coverage,disposition=d))
    if len(changes)>221:raise ValueError('Exceeds authorized existing retry scope')
    return changes


def sql(changes):
    payload=json.dumps(changes,ensure_ascii=False)
    if '$retry_input$' in payload:raise ValueError('Unsafe SQL delimiter')
    return '''BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
DO $correction$
DECLARE items jsonb := $retry_input$'''+payload+'''$retry_input$::jsonb;
 item jsonb; prior jsonb; check_before jsonb; record_audit jsonb; signatures jsonb := '{}'; signature text; t text;
BEGIN
 LOCK TABLE monitoring_private.sync_lease IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM monitoring_private.sync_lease WHERE expires_at>now()) THEN RAISE EXCEPTION 'Active writer'; END IF;
 LOCK TABLE public.psp_processing_jobs,public.psp_coverage_checks IN SHARE ROW EXCLUSIVE MODE;
 IF EXISTS(SELECT 1 FROM public.psp_processing_jobs WHERE state='running') THEN RAISE EXCEPTION 'Running processing job'; END IF;
 -- Freeze all protected application data for the short metadata-only change.
 FOR t IN SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'
           AND table_name NOT IN ('psp_processing_jobs','psp_coverage_checks') ORDER BY table_name LOOP
   EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE',t);
   EXECUTE format($fp$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY to_jsonb(r)::text),'')) FROM public.%I r$fp$,t) INTO signature;
   signatures:=signatures||jsonb_build_object(t,signature);
 END LOOP;
 IF jsonb_array_length(items)>221 THEN RAISE EXCEPTION 'Scope overflow'; END IF;
 -- Validate every input before updating shared coverage rows.
 FOR item IN SELECT value FROM jsonb_array_elements(items) LOOP
   SELECT to_jsonb(j) INTO STRICT prior FROM public.psp_processing_jobs j WHERE id=item->'before'->>'id';
   SELECT to_jsonb(c) INTO STRICT check_before FROM public.psp_coverage_checks c WHERE id=item->'coverage_before'->>'id';
   IF prior IS DISTINCT FROM item->'before' OR check_before IS DISTINCT FROM item->'coverage_before' THEN RAISE EXCEPTION 'Snapshot drift'; END IF;
   IF prior->>'job_type'<>'discover_case' OR prior->>'state'<>'retry' OR prior->>'last_error_code'<>'ValueError'
      OR item->'disposition'->>'classification' NOT IN ('DENOMINATOR_UNKNOWN','PRINT_TYPE_NOT_APPLICABLE')
      OR EXISTS(SELECT 1 FROM public.psp_amendments a WHERE a.case_id=prior->>'case_id') THEN RAISE EXCEPTION 'Ineligible correction'; END IF;
 END LOOP;
 FOR item IN SELECT value FROM jsonb_array_elements(items) LOOP
   record_audit:=jsonb_build_object('changed_at',now(),'reason','structural discovery UNKNOWN retry correction',
       'previous_job',item->'before','previous_coverage',item->'coverage_before','disposition',item->'disposition');
   UPDATE public.psp_processing_jobs SET state='completed',completed_at=now(),lease_owner=NULL,lease_until=NULL,
      payload=payload||jsonb_build_object('structural_retry_correction',record_audit)
      WHERE id=item->'before'->>'id';
   UPDATE public.psp_coverage_checks SET details=details||jsonb_build_object(
      'classification',item->'disposition'->>'classification','classification_reason',item->'disposition'->>'reason',
      'last_source_check_at',item->'disposition'->'last_source_check_at',
      'administrative_review_at',now(),'structural_retry_audit',coalesce(details->'structural_retry_audit','{}'::jsonb)||jsonb_build_object(item->'before'->>'id',record_audit))
      WHERE id=item->'coverage_before'->>'id';
 END LOOP;
 FOR t IN SELECT jsonb_object_keys(signatures) LOOP
   EXECUTE format($fp$SELECT md5(coalesce(string_agg(md5(to_jsonb(r)::text),'' ORDER BY to_jsonb(r)::text),'')) FROM public.%I r$fp$,t) INTO signature;
   IF signature IS DISTINCT FROM signatures->>t THEN RAISE EXCEPTION 'Protected data drift: %',t; END IF;
 END LOOP;
END $correction$;
COMMIT;
'''


if __name__=='__main__':
    changes=prepare(json.loads(Path(sys.argv[1]).read_text(encoding='utf8')))
    Path(sys.argv[2]).write_text(sql(changes),encoding='utf8')
    print(json.dumps(dict(proposed=len(changes),executed=False)))
