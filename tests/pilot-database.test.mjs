// End-to-end fixture payload -> real discovery RPC -> exact readback -> replay.
// Isolated PGlite only, no production connections.
import {PGlite} from '@electric-sql/pglite';
import {readFileSync,existsSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
const python=process.env.PYTHON || (existsSync('.tools/python/python.exe')?'.tools/python/python.exe':'python3');
const payload=JSON.parse(execFileSync(python,['-c',`import sys,json
sys.path[:0]=['scraper','tests']
from test_foundation_pilot import fixture_fetch,NOW
from foundation_pilot import prepare,bundle
print(json.dumps(bundle(prepare(fixture_fetch,NOW.isoformat()),NOW.isoformat())))`],{encoding:'utf8'}));
const db=new PGlite();
try{
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select null::uuid$$;
 create function auth.jwt() returns jsonb language sql stable as $$select '{}'::jsonb$$;`);
 await db.exec(readFileSync('supabase/production_schema_snapshot.sql','utf8'));
 await db.exec(readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8'));
 for(const name of JSON.parse(readFileSync('config/foundation-schema.json')).migrations)
  await db.exec(readFileSync('supabase/migrations/'+name,'utf8'));
 await db.exec(`insert into events(id,title,event_date,source_url) values('legacy','Legacy calendar','2026-09-24','https://www.psp.cz/');
 insert into agenda_items(id,event_id,title) values('legacy-item','legacy','Human annotated agenda');
 insert into item_annotations(item_id,note) values('legacy-item','Must survive pilot');`);
 const legacyTables=(await db.query("select tablename from pg_tables where schemaname='public' and tablename not like 'psp_%' order by tablename")).rows;
 const snapshot=async tables=>Object.fromEntries(await Promise.all(tables.map(async t=>[t,(await db.query(`select to_jsonb(t) row from public.${t} t order by to_jsonb(t)::text`)).rows.map(x=>x.row)])));
 const before=await snapshot(legacyTables.map(x=>x.tablename));
 await db.exec('set role service_role');
 const apply=()=>db.query('select psp_apply_discovery($1::jsonb)',[JSON.stringify(payload)]);
 await apply();
 const first=await snapshot(Object.keys(payload));
 execFileSync(python,['-c',`import sys,json
sys.path.insert(0,'scraper')
from foundation_pilot import verify
data=json.load(sys.stdin)
verify(lambda q:data['rows'][q.split('?')[0]],data['payload'])`],{input:JSON.stringify({payload,rows:first}),encoding:'utf8'});
 await apply();
 assert.deepEqual(await snapshot(Object.keys(payload)),first,'Identical replay changes no data');
 assert.equal(first.psp_processing_jobs.length,15);
 assert.ok(first.psp_processing_jobs.every(x=>x.state==='pending'));
 assert.equal(first.psp_source_references.length,4);
 assert.equal(first.psp_source_links.length,30);
 assert.equal(first.psp_coverage_checks.filter(x=>x.dimension==='evidence'&&x.status==='verified').length,4);
 assert.equal(first.psp_coverage_checks.filter(x=>x.status==='unverified').length,2);
 await db.exec('reset role');
 assert.deepEqual(await snapshot(legacyTables.map(x=>x.tablename)),before,'All legacy tables untouched');
 console.log('PASS Pilot C fixture: 3 cases, 12 documents, 15 pending jobs, 2 sources per document; exact replay and legacy isolation');
}finally{await db.close()}
