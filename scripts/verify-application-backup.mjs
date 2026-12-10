// Restore only into an in-memory Postgres. Never connects to Supabase.
import {PGlite} from '@electric-sql/pglite';
import {readFileSync,writeFileSync} from 'node:fs';
import {resolve,join} from 'node:path';
import {createHash} from 'node:crypto';
import assert from 'node:assert/strict';

const folder=resolve(process.argv[2]||'.backups/preflight-20260918');
const backup=JSON.parse(readFileSync(join(folder,'application.json'),'utf8'));
const baseline=readFileSync(join(folder,'schema.sql'),'utf8');
const migration=readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8');
const order=['events','allowed_users','category_rules','client_rules','agenda_items','legislative_prints','amendments','client_relevance','committee_documents','event_watch_state','monitor_alerts'];
const canonical=x=>Array.isArray(x)?x.map(canonical):x&&typeof x==='object'?Object.fromEntries(Object.keys(x).sort().map(k=>[k,canonical(x[k])])):x;
const rowStrings=rows=>rows.map(r=>JSON.stringify(canonical(r))).sort();
const db=new PGlite();
try{
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select nullif(current_setting('request.jwt.claim.sub',true),'')::uuid$$;
 create function auth.jwt() returns jsonb language sql stable as $$select jsonb_build_object('email',current_setting('request.jwt.claim.email',true))$$;
 grant usage on schema auth,public to anon,authenticated,service_role;
 grant execute on all functions in schema auth to anon,authenticated,service_role;`);
 await db.exec(baseline);
 for(const table of order){
  assert(Array.isArray(backup.tables[table]),'Missing application table '+table);
  // Reconstruct the exact snapshot, without replaying legacy ingestion triggers.
  await db.exec(`alter table public.${table} disable trigger user`);
  await db.query(`insert into public.${table} select * from jsonb_populate_recordset(null::public.${table},$1::jsonb)`,[JSON.stringify(backup.tables[table])]);
  await db.exec(`alter table public.${table} enable trigger user`);
  const restored=(await db.query(`select to_jsonb(t) row from public.${table} t`)).rows.map(x=>x.row);
  assert.deepEqual(rowStrings(restored),rowStrings(backup.tables[table]),'Restore content mismatch: '+table);
 }
 await db.exec(migration);await db.exec(migration);
 const counts={};
 for(const table of order){
  const restored=(await db.query(`select to_jsonb(t) row from public.${table} t`)).rows.map(x=>x.row);
  counts[table]=restored.length;
  assert.equal(restored.length,backup.tables[table].length,'Migration removed rows: '+table);
  const originalKeys=Object.keys(backup.tables[table][0]||{});
  assert.deepEqual(rowStrings(restored.map(r=>Object.fromEntries(originalKeys.map(k=>[k,r[k]])))),rowStrings(backup.tables[table]),'Migration changed existing fields: '+table);
 }
 const report={verified_at:new Date().toISOString(),scope:backup.scope,restored_rows:counts,
  source_stable:backup.source_stable,migration_twice:'passed',existing_fields_preserved:true,
  sha256:Object.fromEntries(['application.json','schema.sql'].map(name=>[name,createHash('sha256').update(readFileSync(join(folder,name))).digest('hex')]))};
 writeFileSync(join(folder,'verification.json'),JSON.stringify(report,null,2)+'\n');
 console.log(JSON.stringify(report,null,2));
}finally{await db.close()}
