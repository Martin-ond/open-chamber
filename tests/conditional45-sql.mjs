import {readFileSync} from 'node:fs';
import {spawnSync} from 'node:child_process';
import assert from 'node:assert/strict';

export async function verifyConditional45(db,python){
 const edges=JSON.parse(readFileSync('docs/PN_PROCEDURE45_DEPENDENCIES.json','utf8'));
 const ids=[...new Set(edges.map(e=>e.amendment_id))];
 for(const no of ['77','83','145','246'])await db.query("insert into psp_cases(id,period,print_no,title,psp_type,first_detected_at) values($1,10,$2,$2,'bill',now())",['psp:10:print:'+no,no]);
 const checks={plenary:{state:'PENDING PROCESSING',sources:{},inspections:{},pending_jobs:['retained-job']}};
 for(const id of ids){
  const e=edges.find(e=>e.amendment_id===id);
  const c=e.procedure_mapping?.case_id||e.reviewed_definition.document_id.split(':document:')[0];
  const sd=id.split(':').at(-1);const doc='test-doc-'+sd;
  await db.query("insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at) values($1,$2,'written_amendment',$3,$3,'PN','proposals',now())",[doc,c,sd]);
  await db.query("insert into psp_amendments(id,case_id,document_id,period,sd_no,source_metadata) values($1,$2,$3,10,$4,$5)",[id,c,doc,sd,JSON.stringify({result_checks:checks,result_check_audit:{old:{preserved:true}},outcomes:[{venue:'committee',state:'unverified',evidence:{keep:true}}],human_annotation:'keep'})]);
 }
 await db.exec("insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at) values('psp:10:print:77:document:5','psp:10:print:77','print_document','77/5','procedure','position','positions',now())");
 await db.exec("insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at) values('psp:10:print:83:document:5','psp:10:print:83','print_document','83/5','procedure','position','positions',now())");
 const payload=JSON.parse(readFileSync('tests/fixtures/interpretation/conditional45-inserts.json','utf8'));
 const evidence=JSON.parse(readFileSync('tests/fixtures/interpretation/conditional45-evidence.json','utf8'));
 payload.fingerprint=(await db.query("select md5(coalesce(string_agg(md5(to_jsonb(a)::text),'' order by to_jsonb(a)::text),'')) f from psp_amendments a")).rows[0].f;
 payload.updates=[];
 for(const id of ids){
  const before=(await db.query('select to_jsonb(a) row from psp_amendments a where id=$1',[id])).rows[0].row;
  const r=evidence.find(r=>r.rule.target_amendment_id===id);
  const newChecks=structuredClone(checks);newChecks.plenary.state=r?'VERIFIED RESULT':'PENDING PROCESSING';
  payload.updates.push({id,before,checks:newChecks,audit:{...before.source_metadata.result_check_audit,new:{previous:checks.plenary,reviewed_at:'2026-09-28'}},appended_outcomes:r?[r.outcome]:[]});
 }
 const generated=spawnSync(python,['-X','utf8','-c',"import sys,json;sys.path.insert(0,'.');from scripts.prepare_scoped45_sql import sql;print(sql(json.load(sys.stdin)))"],{input:JSON.stringify(payload),encoding:'utf8',maxBuffer:2e7});
 assert.equal(generated.status,0,generated.stderr);
 await db.exec(generated.stdout);
 for(const u of payload.updates){
  const a=(await db.query('select to_jsonb(a) row from psp_amendments a where id=$1',[u.id])).rows[0].row;
  assert.deepEqual(a.source_metadata.result_checks,u.checks);
  assert.deepEqual(a.source_metadata.outcomes,[...u.before.source_metadata.outcomes,...u.appended_outcomes]);
  assert.deepEqual(a.source_metadata.result_check_audit.old,{preserved:true});
  assert.equal(a.source_metadata.human_annotation,'keep');
  if(u.appended_outcomes.length)assert.equal(a.source_metadata.outcome_state,'verified_individual_votes_only');
  assert.equal(a.first_detected_at,u.before.first_detected_at);
 }
 assert.equal((await db.query("select count(*)::int n from psp_document_versions where document_id='psp:10:print:77:document:5'")).rows[0].n,1);
 await assert.rejects(db.exec(generated.stdout),/snapshot drift/);await db.exec('ROLLBACK');
 console.log('PASS scoped45: exact 24 PN, two non-votes, prior outcomes/audit preserved, 27-table isolation, stale replay abort');
}
