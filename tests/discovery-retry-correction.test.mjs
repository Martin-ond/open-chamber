import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {existsSync} from 'node:fs';
import {PGlite} from '@electric-sql/pglite';
const db=new PGlite();
try {
  await db.exec(`create schema monitoring_private;
    create table monitoring_private.sync_lease(expires_at timestamptz);
    create table public.psp_amendments(id text,case_id text);
    create table public.protected_evidence(id text,body text);
    insert into protected_evidence values ('keep','official evidence');
    create table public.psp_processing_jobs(id text primary key,case_id text,job_type text,state text,last_error_code text,
      enqueued_at timestamptz,completed_at timestamptz,lease_owner text,lease_until timestamptz,payload jsonb);
    create table public.psp_coverage_checks(id text primary key,scope_id text,dimension text,status text,source_complete boolean,
      expected_count integer,checked_at timestamptz,details jsonb);
    insert into psp_processing_jobs values ('j','case','discover_case','retry','ValueError','2026-09-27',NULL,NULL,NULL,'{"state_entered_at":"2026-09-28T00:00:00Z"}');
    insert into psp_coverage_checks values ('check','case:amendments','evidence','unverified',false,NULL,'2026-09-27T23:59:59Z','{}');`);
  const jobs=(await db.query('select * from psp_processing_jobs')).rows;
  // Use server JSON text so timestamp snapshots match to_jsonb exactly.
  const snapshot=(await db.query(`select jsonb_build_object('jobs',(select jsonb_agg(to_jsonb(j)) from psp_processing_jobs j),
    'coverage',(select jsonb_agg(to_jsonb(c)) from psp_coverage_checks c),'amendments','[]'::jsonb,
    'cases',jsonb_build_array(jsonb_build_object('id','case','psp_type','Návrh zákona'))) as s`)).rows[0].s;
  const python=existsSync('.tools/python/python.exe')?'.tools/python/python.exe':'python3';
  const code="import sys,json;sys.path.insert(0,'.');from scripts.prepare_discovery_retry_correction import prepare,sql;s=json.load(sys.stdin);print(sql(prepare(s)))";
  const sql=execFileSync(python,['-X','utf8','-B','-c',code],{input:JSON.stringify(snapshot),encoding:'utf8'});
  await db.exec(sql);
  const job=(await db.query('select * from psp_processing_jobs')).rows[0];
  const coverage=(await db.query('select * from psp_coverage_checks')).rows[0];
  assert.equal(job.state,'completed');
  assert.equal(job.last_error_code,'ValueError');
  assert.equal(job.enqueued_at.toISOString(),jobs[0].enqueued_at.toISOString());
  assert.equal(job.payload.structural_retry_correction.previous_job.state,'retry');
  assert.equal(coverage.status,'unverified');assert.equal(coverage.expected_count,null);
  assert.equal(coverage.details.classification,'DENOMINATOR_UNKNOWN');
  assert.equal((await db.query('select body from protected_evidence')).rows[0].body,'official evidence');
  await assert.rejects(db.exec(sql),/Snapshot drift/);
  await db.exec('rollback');
  console.log('PASS exact-snapshot retry correction: evidence preserved, UNKNOWN retained, replay/drift rejected');
} finally {await db.close();}
