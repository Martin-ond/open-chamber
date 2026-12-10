import {PGlite} from '@electric-sql/pglite';
import {readFileSync,existsSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
const python=process.env.PYTHON||(existsSync('.tools/python/python.exe')?'.tools/python/python.exe':'python3');
const scenario=JSON.parse(execFileSync(python,['-c',"import sys;sys.path[:0]=['scraper','tests'];from content_scenario import scenario;import json;print(json.dumps(scenario()))"],{encoding:'utf8',maxBuffer:4000000}));
const db=new PGlite();
try{
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select null::uuid$$;create function auth.jwt() returns jsonb language sql stable as $$select '{}'::jsonb$$;`);
 await db.exec(readFileSync('supabase/production_schema_snapshot.sql','utf8'));
 await db.exec(readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8'));
 const config=JSON.parse(readFileSync('config/foundation-schema.json'));
 for(const f of config.migrations)await db.exec(readFileSync('supabase/migrations/'+f,'utf8'));
 await db.exec('set role service_role');
 await db.query('select psp_apply_discovery($1)',[JSON.stringify(scenario.initial)]);
 for(const step of scenario.steps){
  const jobs=(await db.query('select * from psp_claim_scoped_job($1,$2,$3)',[step.p_owner,[step.p_job],['discover_case','extract_document','interpret_document']])).rows;
  assert.equal(jobs.length,1,'Only explicitly approved job claimed');
  await db.query('select psp_apply_processing($1,$2,$3,$4)',[step.p_job,step.p_owner,JSON.stringify(step.p_payload),step.p_finish]);
  assert.equal((await db.query('select * from psp_claim_scoped_job($1,$2,$3)',[step.p_owner,[step.p_job],['discover_case','extract_document','interpret_document']])).rows.length,0,'Completed job never reclaimed');
 }
 const counts={};for(const table of Object.keys(config.tables))counts[table]=(await db.query(`select count(*) n from ${table}`)).rows[0].n;
 assert.equal(counts.psp_amendments,18);assert.equal(counts.psp_document_versions,2);
 const jobs=(await db.query('select state,count(*) n from psp_processing_jobs group by state')).rows;
 assert.equal(jobs.find(j=>j.state==='completed').n,5);assert.equal(jobs.find(j=>j.state==='pending').n,30);
 const coverage=(await db.query("select dimension,expected_count,actual_count,status from psp_coverage_checks where scope_id='psp:10:print:145:amendments'")).rows;
 assert.equal(coverage.find(c=>c.dimension==='evidence').actual_count,18);
 assert.equal(coverage.find(c=>c.dimension==='content').actual_count,2);
 assert.equal(coverage.find(c=>c.dimension==='interpretation').status,'unverified');
 const versions=(await db.query('select metadata from psp_document_versions')).rows;
 assert.ok(versions.every(v=>v.metadata.relevance.state!=='unevaluated'&&v.metadata.interpretation_state==='pending'));
 const frozen=async()=>Object.fromEntries(await Promise.all(Object.keys(config.tables).map(async table=>
  [table,(await db.query(`select to_jsonb(t) row from ${table} t order by to_jsonb(t)::text`)).rows])));
 const beforeVerification=await frozen();
 for(let repeat=0;repeat<2;repeat++)assert.deepEqual((await db.query('select * from psp_claim_scoped_job($1,$2,$3)',
  [scenario.steps[0].p_owner,scenario.steps.map(s=>s.p_job),['discover_case','extract_document','interpret_document']])).rows,[]);
 assert.deepEqual(await frozen(),beforeVerification,'Existing-state verification preserves all rows and timestamps');
 console.log('PASS real content scenario: '+JSON.stringify({counts,jobs,coverage}));
}finally{await db.close()}
