import {PGlite} from '@electric-sql/pglite';
import {readFileSync,existsSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
const python=existsSync('.tools/python/python.exe')?'.tools/python/python.exe':'python3';
const scenario=JSON.parse(execFileSync(python,['-c',"import sys;sys.path[:0]=['scraper','tests'];from content_scenario import scenario;import json;print(json.dumps(scenario(release=True)))"],{encoding:'utf8',maxBuffer:5000000}));
const db=new PGlite();
try{
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select null::uuid$$;create function auth.jwt() returns jsonb language sql stable as $$select '{}'::jsonb$$;`);
 await db.exec(readFileSync('supabase/production_schema_snapshot.sql','utf8'));
 await db.exec(readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8'));
 const config=JSON.parse(readFileSync('config/foundation-schema.json'));
 for(const file of config.migrations)await db.exec(readFileSync('supabase/migrations/'+file,'utf8'));
 await db.exec('set role service_role');
 await db.query('select psp_apply_discovery($1)',[JSON.stringify(scenario.initial)]);
 for(const step of scenario.steps){
  assert.equal((await db.query('select * from psp_claim_scoped_job($1,$2,$3)',[step.p_owner,[step.p_job],['discover_case','extract_document','interpret_document']])).rows.length,1);
  await db.query('select psp_apply_processing_v2($1,$2,$3,$4)',[step.p_job,step.p_owner,JSON.stringify(step.p_payload),step.p_finish]);
 }
 assert.equal((await db.query('select count(*) n from psp_amendments')).rows[0].n,18);
 assert.equal((await db.query('select count(*) n from psp_document_versions')).rows[0].n,2);
 assert((await db.query("select count(*) n from psp_parliamentary_events where metadata ? 'registry_history'")).rows[0].n>0);
 assert((await db.query("select count(*) n from psp_processing_jobs where job_type='discover_debate' and state='pending'")).rows[0].n>0);
 assert.equal((await db.query("select count(*) n from psp_parliamentary_events where metadata ? 'date_conflict'")).rows[0].n,0);
 const frozen=async()=>Object.fromEntries(await Promise.all(Object.keys(config.tables).map(async table=>[table,(await db.query(`select to_jsonb(t) row from ${table} t order by to_jsonb(t)::text`)).rows])));
 const before=await frozen();
 for(let i=0;i<2;i++)assert.deepEqual((await db.query('select * from psp_claim_scoped_job($1,$2,$3)',[scenario.steps[0].p_owner,scenario.steps.map(s=>s.p_job),['discover_case','extract_document','interpret_document']])).rows,[]);
 assert.deepEqual(await frozen(),before);
 console.log('PASS RC v2: registry/history canonical merge, 18 PN, 2 content versions, durable debate jobs, no date conflicts, completed work immutable');
}finally{await db.close()}
