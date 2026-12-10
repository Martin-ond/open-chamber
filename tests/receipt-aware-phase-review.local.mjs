// Existing isolated PostgreSQL + actual metadata-delta RPC; never production.
import assert from 'node:assert/strict';
import {readFileSync,writeFileSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {createRequire} from 'node:module';
const {Client}=createRequire(import.meta.url)('C:/Projects/PSP monitoring/repo/.tools/db/st173-native/client/node_modules/pg');
const cfg=JSON.parse(readFileSync('C:/Projects/PSP monitoring/repo/.tools/db/st173-native/client-config.json','utf8'));
assert.equal(cfg.host,'127.0.0.1');assert.equal(cfg.port,56473);
const base=JSON.parse(readFileSync('.sync-state/pass-c-owned-preflight-20261107/preflight-results.json','utf8')).database;
assert.match(base,/^pass_c_completion_/);
const admin=new Client(cfg);await admin.connect();const database='receipt_guard_'+Date.now();
await admin.query(`create database ${database} template ${base}`);await admin.end();
const a=new Client({...cfg,database}),b=new Client({...cfg,database});await a.connect();await b.connect();
const checks=[];const started=performance.now();
try{
 await a.query("set statement_timeout='5s';set lock_timeout='1s'");
 await b.query("set statement_timeout='5s';set lock_timeout='100ms'");
 const fixture=JSON.parse(gunzipSync(readFileSync('tests/fixtures/receipt-aware-st67.json.gz')));
 const id='psp:10:sd:1215',row=fixture.tables.psp_amendments[id];
 // Use existing schema and lease validators, changing only isolated fixture rows.
 const prior=(await a.query('select to_jsonb(a) row from psp_amendments a limit 1')).rows[0].row;
 const pn={...prior,...row,document_id:'psp:10:sd:1215:document',submitted_at:null};
 const existingCase=(await a.query('select to_jsonb(c) row from psp_cases c limit 1')).rows[0].row;
 const targetCase={...existingCase,id:row.case_id,print_no:'67'};
 await a.query('insert into psp_cases select * from jsonb_populate_record(null::psp_cases,$1::jsonb) on conflict(id) do nothing',[targetCase]);
 const doc=(await a.query('select to_jsonb(d) row from psp_documents d where id=$1',[prior.document_id])).rows[0].row;
 await a.query('insert into psp_documents select * from jsonb_populate_record(null::psp_documents,$1::jsonb) on conflict(id) do nothing',[{...doc,id:pn.document_id,case_id:row.case_id}]);
 await a.query('delete from psp_amendments where id=$1',[id]);
 await a.query('insert into psp_amendments select * from jsonb_populate_record(null::psp_amendments,$1::jsonb)',[pn]);
 const job=(await a.query("select to_jsonb(j) row from psp_processing_jobs j limit 1")).rows[0].row;
 const owner='00000000-0000-4000-8000-000000008067';
 const task={...job,id:'receipt-guard-isolated',case_id:row.case_id,document_id:null,
             completed_at:null,state:'running',lease_owner:owner,lease_until:'2099-01-01T00:00:00Z'};
 await a.query('insert into psp_processing_jobs select * from jsonb_populate_record(null::psp_processing_jobs,$1::jsonb)',[task]);
 const before=(await a.query('select source_metadata from psp_amendments where id=$1',[id])).rows[0].source_metadata;
 const otherBefore=(await a.query('select id,md5(source_metadata::text) h from psp_amendments where id<>$1 order by id',[id])).rows;
 const receiptBefore=(await a.query('select md5(coalesce(string_agg(id||details::text,\'\' order by id),\'\')) h from psp_coverage_checks')).rows[0].h;
 const guardPayload=JSON.parse(readFileSync('.sync-state/receipt-aware-fix-20261108/isolated-invalidation-payload.json','utf8'));
 const payload=structuredClone(guardPayload);payload.psp_amendment_metadata_deltas[0].expected.result_checks.value=before.result_checks;
 // Late error rolls back the successful first delta too.
 const bad=structuredClone(payload);bad.psp_amendment_metadata_deltas.push({...bad.psp_amendment_metadata_deltas[0],id:'missing-amendment'});
 await assert.rejects(()=>a.query('select psp_apply_processing_delta($1,$2,$3,false)',[task.id,owner,bad]));
 assert.deepEqual((await a.query('select source_metadata from psp_amendments where id=$1',[id])).rows[0].source_metadata,before);
 checks.push('late_failure_atomic_rollback');
 // A second independent session cannot change a row locked by this transaction.
 await a.query('begin');await a.query('select id from psp_amendments where id=$1 for update',[id]);
 await assert.rejects(()=>b.query("update psp_amendments set source_metadata=source_metadata||'{\"other_writer\":true}' where id=$1",[id]),e=>e.code==='55P03');
 await a.query('rollback');checks.push('independent_writer_row_lock');
 // Completed concurrent write must be rejected by expected JSON CAS.
 await b.query("update psp_amendments set source_metadata=jsonb_set(source_metadata,'{result_checks,committee,concurrent}', 'true') where id=$1",[id]);
 const concurrent=(await a.query('select source_metadata from psp_amendments where id=$1',[id])).rows[0].source_metadata;
 await assert.rejects(()=>a.query('select psp_apply_processing_delta($1,$2,$3,false)',[task.id,owner,payload]),/Stale amendment metadata delta/);
 assert.deepEqual((await a.query('select source_metadata from psp_amendments where id=$1',[id])).rows[0].source_metadata,concurrent);
 checks.push('concurrent_committed_cas_rejected');
 await a.query('update psp_amendments set source_metadata=$2 where id=$1',[id,before]);
 await a.query('select psp_apply_processing_delta($1,$2,$3,false)',[task.id,owner,payload]);
 const post=(await a.query('select source_metadata from psp_amendments where id=$1',[id])).rows[0].source_metadata;
 assert.equal(post.result_checks.committee.source_review_complete,false);
 assert.equal(post.result_checks.committee.certification_invalidation.reason,'certified_source_content_changed');
 assert.equal(Object.hasOwn(post,'outcomes'),false);
 for(const [k,v] of Object.entries(before))if(!['result_checks','result_check_audit'].includes(k))assert.deepEqual(post[k],v);
 assert.deepEqual(Object.fromEntries(Object.entries(post.result_check_audit).filter(([k])=>Object.hasOwn(before.result_check_audit,k))),before.result_check_audit);
 checks.push('explicit_invalidation_existing_rpc_audit_json');
 await a.query('select psp_apply_processing_delta($1,$2,$3,false)',[task.id,owner,payload]);
 assert.deepEqual((await a.query('select source_metadata from psp_amendments where id=$1',[id])).rows[0].source_metadata,post);
 checks.push('exact_idempotent_replay');
 await a.query("update psp_processing_jobs set lease_until=now()-interval '1s' where id=$1",[task.id]);
 await assert.rejects(()=>a.query('select psp_apply_processing_delta($1,$2,$3,false)',[task.id,owner,payload]));
 assert.deepEqual((await a.query('select source_metadata from psp_amendments where id=$1',[id])).rows[0].source_metadata,post);
 checks.push('expired_lease_rejected');
 assert.deepEqual((await a.query('select id,md5(source_metadata::text) h from psp_amendments where id<>$1 order by id',[id])).rows,otherBefore);
 checks.push('unrelated_amendments_unchanged');
 assert.equal((await a.query('select md5(coalesce(string_agg(id||details::text,\'\' order by id),\'\')) h from psp_coverage_checks')).rows[0].h,receiptBefore);
 checks.push('receipts_unchanged');
 const result={status:'PASS',database,checks,seconds:(performance.now()-started)/1000,production_io:false};
 writeFileSync('.sync-state/receipt-aware-fix-20261108/postgres-result.json',JSON.stringify(result,null,2));console.log(JSON.stringify(result));
}finally{await a.end();await b.end();}
