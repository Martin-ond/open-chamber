import {PGlite} from '@electric-sql/pglite';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
const db=new PGlite();
try {
 // Evaluate a future null-handling expression only; no RPC replacement/migration.
 const incoming={yes:null,no:null,present:null,vote_no:null};
 const prior={yes:42,note:'preserved'};
 const merge=async old=>(await db.query('select $1::jsonb || jsonb_strip_nulls($2::jsonb) as metadata',[JSON.stringify(old),JSON.stringify(incoming)])).rows[0].metadata;
 assert.deepEqual(await merge(prior),prior);
 assert.deepEqual(await merge(await merge(prior)),prior);
 assert.deepEqual(await merge({}),{});
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select null::uuid$$;
 create function auth.jwt() returns jsonb language sql stable as $$select '{}'::jsonb$$;`);
 await db.exec(readFileSync('supabase/production_schema_snapshot.sql','utf8'));
 await db.exec(readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8'));
 for(const f of JSON.parse(readFileSync('config/foundation-schema.json')).migrations)await db.exec(readFileSync('supabase/migrations/'+f,'utf8'));
 await db.exec(`insert into psp_cases(id,period,print_no,title,psp_type,first_detected_at) values('c',10,'76','Case','bill',now());
 insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at) values('d','c','print_document','76/2','Document','bill','positions',now());
 insert into psp_amendments(id,case_id,document_id,period,sd_no,source_metadata) values('a','c','d',10,'1','{"result_checks":{"state":"pending"},"result_check_audit":{"old":{"source":"preserved"}},"source_url":"https://www.psp.cz/"}');
 insert into psp_coverage_scopes(id,period,category,content_start,definition,first_detected_at) values('s',10,'documents','2026-09-01','{}',now());
 insert into psp_processing_jobs(id,scope_id,document_id,job_type,input_version,enqueued_at,available_at) values('j','s','d','interpret_document','v',now(),now());`);
 const owner='00000000-0000-4000-8000-000000000123';
 await db.exec('set role service_role');
 await db.query('select * from psp_claim_jobs($1,1,$2)',[owner,['interpret_document']]);
 const delta={id:'a',changes:{result_checks:{state:'review'}},expected:{result_checks:{present:true,value:{state:'pending'}}},audit_append:{new:{previous:{state:'pending'},source:'https://www.psp.cz/'}}};
 const apply=(ds,finish=false,extra={})=>db.query('select psp_apply_processing_delta($1,$2,$3,$4)',['j',owner,JSON.stringify({...extra,psp_amendment_metadata_deltas:ds}),finish]);
 const read=async()=>(await db.query("select source_metadata,xmin::text revision from psp_amendments where id='a'")).rows[0];
 await apply([delta]);const first=await read();await apply([delta]);assert.deepEqual(await read(),first,'identical replay must not update tuple');
 assert.deepEqual(first.source_metadata.result_check_audit,{old:{source:'preserved'},new:delta.audit_append.new});
 assert.equal(first.source_metadata.source_url,'https://www.psp.cz/');
 const stale={...delta,changes:{result_checks:{state:'wrong'}}};
 await assert.rejects(()=>apply([stale],true),/Stale/);assert.deepEqual(await read(),first);
 await assert.rejects(()=>apply([{...delta,audit_append:{old:{source:'overwritten'}}}]),/Audit entry conflict/);
 await assert.rejects(()=>apply([{...delta,id:'absent'}]),/scope conflict/);
 await assert.rejects(()=>apply([{...delta,changes:{result_check_audit:{}},expected:{result_check_audit:{present:true,value:{}}}}]),/Invalid amendment metadata patch/);
 // A late failure rolls back earlier deltas and original v2 discovery writes.
 const change={...delta,changes:{note:'new'},expected:{note:{present:false,value:null}},audit_append:{}};
 await assert.rejects(()=>apply([change,stale],true),/Stale amendment metadata delta/);
 await assert.rejects(()=>apply([stale],true,{psp_source_references:[{id:'rolled-back',source_type:'document',original_url:'https://www.psp.cz/test',canonical_url:'https://www.psp.cz/test',parser_version:'test',source_metadata:{},first_detected_at:'2026-09-28T00:00:00Z',last_verified_at:'2026-09-28T00:00:00Z'}]}),/Stale amendment metadata delta/);
 assert.deepEqual(await read(),first);
 assert.equal((await db.query("select count(*) n from psp_source_references where id='rolled-back'")).rows[0].n,0);
 assert.equal((await db.query("select state from psp_processing_jobs where id='j'")).rows[0].state,'running');
 await apply([delta],true);
 await assert.rejects(()=>apply([delta]),/lease lost/);
 // >150 independent PN: earlier committed chunks survive a later failed chunk;
 // replay is a physical no-op and job completion remains the final transaction.
 await db.query("insert into psp_processing_jobs(id,scope_id,document_id,job_type,input_version,enqueued_at,available_at) values('large','s','d','interpret_document','large',now(),now())");
 await db.query('select * from psp_claim_jobs($1,1,$2)',[owner,['interpret_document']]);
 for(let n=0;n<152;n++){
  await db.query("insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at) values($1,'c','written_amendment',$1,'PN','PN','proposals',now())",['large-doc'+n]);
  await db.query("insert into psp_amendments(id,case_id,document_id,period,sd_no,source_metadata) values($1,'c',$2,10,$3,$4)",['large'+n,'large-doc'+n,String(n+100),JSON.stringify({result_checks:{state:'pending'},result_check_audit:{old:{source:'preserved'}},source_url:'https://www.psp.cz/'})]);
 }
 const large=Array.from({length:152},(_,n)=>({...delta,id:'large'+n}));
 const batch=(ds,finish=false)=>db.query('select psp_apply_processing_delta($1,$2,$3,$4)',['large',owner,JSON.stringify({psp_amendment_metadata_deltas:ds}),finish]);
 const state=async()=>(await db.query("select id,source_metadata,xmin::text revision from psp_amendments where id like 'large%' order by id")).rows;
 await batch(large.slice(0,8));const partial=await state();
 await assert.rejects(()=>batch([...large.slice(8,15),{...large[15],id:'absent'}]),/scope conflict/);
 assert.deepEqual(await state(),partial,'failed chunk must be atomic without undoing earlier chunks');
 await batch(large.slice(0,8));assert.deepEqual(await state(),partial,'replay must not append audit or rewrite rows');
 assert.equal((await db.query("select state from psp_processing_jobs where id='large'")).rows[0].state,'running');
 for(let i=8;i<152;i+=8)await batch(large.slice(i,i+8));
 for(const a of await state())assert.deepEqual(a.source_metadata.result_check_audit,{old:{source:'preserved'},new:delta.audit_append.new});
 await db.query("insert into psp_document_versions(id,document_id,content_sha256,media_type,parser_version,extraction_state,extracted_text,metadata,first_detected_at,last_verified_at) values('large-v','d',$1,'application/pdf','test','read','Official original text',$2,now(),now())",['a'.repeat(64),JSON.stringify({source_url:'https://www.psp.cz/'})]);
 const versionBefore=(await db.query("select * from psp_document_versions where id='large-v'")).rows[0];
 // Final marker and completed job are atomic; immutable identity fields are
 // present, but the previously acquired text need not be retransmitted.
 await db.query('select psp_apply_processing_v2($1,$2,$3,true)',['large',owner,JSON.stringify({psp_document_versions:[{id:'large-v',document_id:'d',content_sha256:'a'.repeat(64),media_type:'application/pdf',metadata:{interpreter_version:'test'}}]})]);
 const versionAfter=(await db.query("select * from psp_document_versions where id='large-v'")).rows[0];
 assert.deepEqual({...versionAfter,metadata:versionBefore.metadata},versionBefore);
 assert.deepEqual(versionAfter.metadata,{...versionBefore.metadata,interpreter_version:'test'});
 assert.equal((await db.query("select state from psp_processing_jobs where id='large'")).rows[0].state,'completed');
 await assert.rejects(()=>batch(large.slice(0,8)),/lease lost/);
 // PASS C uses the SAME delta/CAS RPC. Evidence precedes PN projections;
 // a partial result batch must not mark its parent job completed.
 await db.query("insert into psp_processing_jobs(id,scope_id,document_id,job_type,input_version,enqueued_at,available_at) values('results','s','d','reconstruct_result_document','results',now(),now())");
 await db.query('select * from psp_claim_jobs($1,1,$2)',[owner,['reconstruct_result_document']]);
 const resultApply=(payload,finish=false)=>db.query('select psp_apply_processing_delta($1,$2,$3,$4)',['results',owner,JSON.stringify(payload),finish]);
 const event={id:'decision',period:10,change_type:'resolution',institution:'PSP',body_id:'committee',occurred_on:'2026-09-28',occurred_precision:'date',first_detected_at:'2026-09-28T00:00:00Z',interpretation_state:'verified',parser_version:'test',metadata:{evidence:{source_url:'https://www.psp.cz/official',quote:'explicit condition'}}};
 await db.query('select psp_apply_processing_v2($1,$2,$3,false)',['results',owner,JSON.stringify({psp_parliamentary_events:[event],psp_event_cases:[{event_id:'decision',case_id:'c'}]})]);
 const resultDeltas=large.map(d=>({id:d.id,changes:{outcomes:[{venue:'committee',state:'not_votable',canonical_event_id:'decision',evidence:{condition:'A accepted'}}]},expected:{outcomes:{present:false,value:null}},audit_append:{result:{source:'decision'}}}));
 await resultApply({psp_amendment_metadata_deltas:resultDeltas.slice(0,8)});
 const resultPartial=await state();
 await assert.rejects(()=>resultApply({psp_amendment_metadata_deltas:[...resultDeltas.slice(8,15),{...resultDeltas[15],id:'absent'}]}),/scope conflict/);
 assert.deepEqual(await state(),resultPartial);
 await resultApply({psp_amendment_metadata_deltas:resultDeltas.slice(0,8)});
 assert.deepEqual(await state(),resultPartial,'result replay is a physical no-op');
 assert.equal((await db.query("select state from psp_processing_jobs where id='results'")).rows[0].state,'running');
 for(let i=8;i<152;i+=8)await resultApply({psp_amendment_metadata_deltas:resultDeltas.slice(i,i+8)});
 assert.equal((await db.query("select count(*) n from psp_amendments where source_metadata ? 'outcomes'")).rows[0].n,152);
 await db.query('select psp_apply_processing_v2($1,$2,$3,true)',['results',owner,JSON.stringify({psp_document_versions:[{id:'large-v',document_id:'d',content_sha256:'a'.repeat(64),media_type:'application/pdf',metadata:{result_reconstruction_deferred:false,result_processing:{version:'test'}}}]})]);
 const resultVersion=(await db.query("select * from psp_document_versions where id='large-v'")).rows[0];
 assert.equal(resultVersion.metadata.interpreter_version,'test');assert.equal(resultVersion.extracted_text,'Official original text');
 for(const a of await state())assert.deepEqual(a.source_metadata.result_check_audit,{old:{source:'preserved'},new:delta.audit_append.new,result:{source:'decision'}});
 await db.exec('reset role');
 for(const role of ['anon','authenticated'])assert.equal((await db.query("select has_function_privilege($1,'psp_apply_processing_delta(text,uuid,jsonb,boolean)','execute') allowed",[role])).rows[0].allowed,false);
 console.log('PASS metadata delta: complete audit, CAS, replay no-write, atomic rollback, lease, service-only');
}finally{await db.close()}
await import('./provenance-repair.test.mjs');
