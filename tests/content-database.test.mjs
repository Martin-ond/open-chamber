import {PGlite} from '@electric-sql/pglite';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
const db=new PGlite();
try {
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select null::uuid$$;
 create function auth.jwt() returns jsonb language sql stable as $$select '{}'::jsonb$$;`);
 await db.exec(readFileSync('supabase/production_schema_snapshot.sql','utf8'));
 await db.exec(readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8'));
 for(const file of JSON.parse(readFileSync('config/foundation-schema.json')).migrations)
  await db.exec(readFileSync('supabase/migrations/'+file,'utf8'));
 await db.exec(`insert into psp_cases(id,period,print_no,title,psp_type,first_detected_at) values('c',10,'145','Case','bill',now());
 insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at) values('d','c','print_document','145/0','Document','bill','new_print',now());
 insert into psp_coverage_scopes(id,period,category,content_start,definition,first_detected_at) values('s',10,'documents','2026-09-01','{}',now());
 insert into psp_processing_jobs(id,scope_id,document_id,job_type,input_version,enqueued_at,available_at) values('j','s','d','extract_document','v',now(),now());`);
 const owner='00000000-0000-4000-8000-000000000123';
 await db.exec('set role service_role');
 await db.query('select * from psp_claim_jobs($1,1,$2)',[owner,['extract_document']]);
 const version={id:'v',document_id:'d',media_type:'application/pdf',content_sha256:'a'.repeat(64),extraction_state:'read',parser_version:'test',extracted_text:'Complete authoritative document',first_detected_at:'2026-09-24T00:00:00Z',metadata:{}};
 const apply=(payload,finish=true)=>db.query('select psp_apply_processing($1,$2,$3,$4)',['j',owner,JSON.stringify(payload),finish]);
 await assert.rejects(()=>apply({events:[]}),/Unsupported discovery/);
 assert.equal((await db.query('select count(*) n from psp_document_versions')).rows[0].n,0);
 await apply({psp_document_versions:[version]},false);
 await apply({psp_document_versions:[{...version,extraction_state:'partial',extracted_text:'poor'}]},false);
 assert.equal((await db.query('select extracted_text from psp_document_versions')).rows[0].extracted_text,version.extracted_text);
 await assert.rejects(()=>apply({psp_document_versions:[{...version,content_sha256:'b'.repeat(64)}]},false),/Immutable/);
 const scan={...version,id:'scan',content_sha256:'c'.repeat(64),extraction_state:'pending',extracted_text:null,metadata:{ocr_attempted:true}};
 await apply({psp_document_versions:[scan]},false);
 await assert.rejects(()=>apply({psp_document_versions:[scan]},false),/OCR already reserved/);
 await apply({});
 assert.equal((await db.query('select state from psp_processing_jobs')).rows[0].state,'completed');
 await assert.rejects(()=>apply({}),/lease lost/);
 await db.exec("insert into psp_processing_jobs(id,scope_id,document_id,job_type,input_version,enqueued_at,available_at) values('failed','s','d','extract_document','later',now()-interval '2 days',now())");
 await db.query('select * from psp_claim_scoped_job($1,$2,$3)',[owner,['failed'],['extract_document']]);
 await db.query('select psp_fail_processing($1,$2,$3,$4)',['failed',owner,'retry','HTTPError']);
 const failed=(await db.query("select state,payload,extract(epoch from now()-enqueued_at) age from psp_processing_jobs where id='failed'")).rows[0];
 assert.equal(failed.state,'retry');assert.ok(failed.payload.first_retry_at);assert.ok(Number(failed.age)>=172800);
 await db.exec('reset role');
 const perms=(await db.query("select has_function_privilege('anon','psp_apply_processing(text,uuid,jsonb,boolean)','execute') anon,has_function_privilege('authenticated','psp_apply_processing(text,uuid,jsonb,boolean)','execute') authenticated")).rows[0];
 assert.deepEqual(perms,{anon:false,authenticated:false});
 for(const fn of ['psp_claim_scoped_job(uuid,text[],text[])','psp_fail_processing(text,uuid,text,text)']){
  const grant=(await db.query("select has_function_privilege('authenticated',$1,'execute') allowed",[fn])).rows[0];assert.equal(grant.allowed,false);
 }
 console.log('PASS additive content RPC: lease fencing, atomic failure, immutable version, rich text preservation, service-only');
} finally {await db.close()}
