import {PGlite} from '@electric-sql/pglite';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
const db=new PGlite();
try {
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select null::uuid$$;
 create function auth.jwt() returns jsonb language sql stable as $$select '{}'::jsonb$$;`);
 await db.exec(readFileSync('supabase/production_schema_snapshot.sql','utf8'));
 await db.exec(readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8'));
 for(const f of JSON.parse(readFileSync('config/foundation-schema.json')).migrations)await db.exec(readFileSync('supabase/migrations/'+f,'utf8'));
 await db.exec(`insert into psp_cases(id,period,print_no,title,psp_type,first_detected_at) values('c',10,'67','Case','bill',now());
 insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at) values('d','c','print_document','67/2','Document','bill','positions',now());
 insert into psp_amendments(id,case_id,document_id,period,sd_no,source_metadata) values('a','c','d',10,'1','{"result_checks":{"state":"pending"},"result_check_audit":{"old":{"source":"preserved"}},"source_url":"https://www.psp.cz/"}');`);
 const rpc=async(known={},full=false,ids=null)=>(await db.query('select public.psp_snapshot_fingerprints($1,null,8,$2,$3,$4) as result',['psp_amendments',JSON.stringify(known),ids,full])).rows[0].result;
 const sampleText='Žluťoučký "kůň"\n\\text\t\u0001\u2028';
 await db.query("insert into psp_document_versions(id,document_id,media_type,content_sha256,first_detected_at,extracted_text) values('v','d','text/plain',repeat('a',64),now(),$1)",[sampleText]);
 for(const role of ['anon','authenticated']) {
  await db.exec(`set role ${role}`);await assert.rejects(()=>rpc(),/permission denied/);await db.exec('reset role');
 }
 await db.exec('set role service_role');
 const first=await rpc();const a=first.rows[0];
 const version=(await db.query("select psp_snapshot_fingerprints('psp_document_versions') as value")).rows[0].value.rows[0];
 assert.equal(version.text_hash,createHash('sha256').update(JSON.stringify(sampleText)).digest('hex'));
 assert.equal(first.total,1);assert.equal(first.complete,true);
 const legacy=(await db.query("select psp_snapshot_fingerprints('events') as value")).rows[0].value;
 assert.equal(legacy.kind,'table_digest');assert.equal(legacy.sha256.length,64);
 assert.equal(legacy.rows,undefined);
 assert.equal(a.projection.source_metadata.result_check_audit,undefined);
 assert.equal(a.audit_entries.old.length,64);
 const unchanged=await rpc({a:a.row_hash});
 assert.deepEqual(unchanged.rows[0],{id:'a',row_hash:a.row_hash});
 const full=await rpc({},true,['a']);assert.equal(full.rows[0].full_row.source_metadata.result_check_audit.old.source,'preserved');
 await assert.rejects(()=>rpc({},true),/Invalid bounded/);
 await assert.rejects(()=>db.query("select psp_snapshot_fingerprints('auth.users')"),/Invalid bounded/);
 await db.exec('reset role');
 for(const mutation of [
  `source_metadata=jsonb_set(source_metadata,'{result_check_audit,old,source}','"corrupt"')`,
  `source_metadata=jsonb_set(source_metadata,'{source_url}','"https://www.psp.cz/changed"')`,
  `source_metadata=jsonb_set(source_metadata,'{result_checks,state}','"changed"')`,
  `source_metadata=source_metadata||'{"new":null}'::jsonb`
 ]) {
  await db.exec('begin');await db.exec('update psp_amendments set '+mutation+" where id='a'");await db.exec('set local role service_role');
  assert.notEqual((await rpc({a:a.row_hash})).rows[0].row_hash,a.row_hash);await db.exec('rollback');
 }
 const fn=(await db.query("select provolatile,prosecdef from pg_proc where proname='psp_snapshot_fingerprints'")).rows[0];
 assert.equal(fn.provolatile,'s');assert.equal(fn.prosecdef,false);
 console.log('snapshot RPC identity, unchanged, audit/provenance/result/null changes, full read bounds and service-only security PASS');
} finally {await db.close();}
