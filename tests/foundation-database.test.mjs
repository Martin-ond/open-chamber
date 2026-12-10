// In-memory Postgres only. Never connects to Supabase.
import {PGlite} from '@electric-sql/pglite';
import {readFileSync,existsSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';

export const foundationMigration='supabase/migrations/20260924015334_psp_foundation.sql';
export async function foundationDb(baseline='supabase/production_schema_snapshot.sql') {
 const db=new PGlite();
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select nullif(current_setting('request.jwt.claim.sub',true),'')::uuid$$;
 create function auth.jwt() returns jsonb language sql stable as $$select jsonb_build_object('email',current_setting('request.jwt.claim.email',true))$$;
 grant usage on schema auth,public to authenticated,anon,service_role;
 grant execute on all functions in schema auth to authenticated,anon,service_role;`);
 await db.exec(readFileSync(baseline,'utf8').replace('create extension if not exists pgcrypto;',''));
 await db.exec(readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8'));
 return db;
}

for(const baseline of ['supabase/schema.sql','supabase/production_schema_snapshot.sql']) {
 const db=await foundationDb(baseline);
 try {
  await db.exec(`insert into public.events(id,source_type,title,event_date,source_url)
   values('legacy-event','calendar','Preserved','2026-09-01','https://www.psp.cz/');
   insert into public.agenda_items(id,event_id,position,title) values('legacy-item','legacy-event',1,'Original');
   insert into public.item_annotations(item_id,note) values('legacy-item','Human note');
   insert into public.allowed_users(email) values('allowed@example.test');`);
  const legacy=async()=>JSON.stringify((await db.query(`select 'events' t,to_jsonb(x) data from events x
   union all select 'agenda',to_jsonb(x) from agenda_items x
   union all select 'annotations',to_jsonb(x) from item_annotations x
   union all select 'alerts',to_jsonb(x) from monitor_alerts x order by 1,2`)).rows);
  const before=await legacy();
  await db.exec(readFileSync(foundationMigration,'utf8'));
  await db.exec(readFileSync('supabase/migrations/20260924020933_psp_registry_references.sql','utf8'));
  assert.equal(await legacy(),before,'migration must not change legacy data or annotations');
  const tables=(await db.query("select tablename from pg_tables where schemaname='public' and tablename like 'psp_%' order by tablename")).rows.map(r=>r.tablename);
  assert.equal(tables.length,12);
  assert.equal((await db.query("select count(*)::int n from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='public' and c.relname like 'psp_%' and c.relkind='r' and not c.relrowsecurity")).rows[0].n,0);
  for(const table of tables) {
   for(const role of ['anon','authenticated'])
    assert.equal((await db.query(`select has_table_privilege($1,$2,'INSERT,UPDATE,DELETE,TRUNCATE') yes`,[role,table])).rows[0].yes,false);
   assert.equal((await db.query(`select has_table_privilege('service_role',$1,'DELETE,TRUNCATE') yes`,[table])).rows[0].yes,false);
  }
  await db.exec(`set role service_role;
   insert into psp_cases(id,period,print_no,title,psp_type,first_detected_at)
    values('case',10,'9999','Case','bill','2026-09-24T00:00:00Z');
   insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,published_on,published_precision,first_detected_at)
    values('doc','case','print_document','9999/5','Statement','statement','positions','2026-09-18','date','2026-09-24T00:00:00Z');
   insert into psp_source_references(id,source_type,original_url,canonical_url,parser_version,first_detected_at)
    values('source','history','https://www.psp.cz/','https://www.psp.cz/','fixture','2026-09-24T00:00:00Z');
   insert into psp_source_links(id,source_id,document_id,relationship) values('link','source','doc','lists');`);
  await assert.rejects(db.exec("insert into psp_source_links(id,source_id,document_id,case_id,relationship) values('bad','source','doc','case','lists')"),/check constraint/);
  await assert.rejects(db.exec("insert into psp_source_links(id,source_id,document_id,relationship) values('bad','missing','doc','lists')"),/foreign key/);
  await assert.rejects(db.exec("insert into psp_source_links(id,source_id,document_id,relationship) values('duplicate','source','doc','lists')"),/unique constraint/);
  await assert.rejects(db.exec("update psp_documents set published_at=now() where id='doc'"),/check constraint/);
  await assert.rejects(db.exec("delete from psp_documents where id='doc'"),/permission denied/);
  await db.exec(`reset role;set role authenticated;
   set request.jwt.claim.sub='00000000-0000-0000-0000-000000000001';
   set request.jwt.claim.email='stranger@example.test';`);
  assert.equal((await db.query('select count(*)::int n from psp_cases')).rows[0].n,0);
  await db.exec("set request.jwt.claim.email='allowed@example.test'");
  assert.equal((await db.query('select count(*)::int n from psp_cases')).rows[0].n,1);
  await assert.rejects(db.exec('select * from psp_processing_jobs'),/permission denied/);
  await assert.rejects(db.exec("update psp_cases set title='bad'"),/permission denied/);
  await db.exec('reset role;set role anon');
  await assert.rejects(db.exec('select * from psp_cases'),/permission denied/);
  await db.exec('reset role');
  assert.equal(await legacy(),before,'shadow inserts must not trigger legacy alerts');
  await assert.rejects(db.exec("delete from psp_cases where id='case'"),/foreign key/);
  await db.exec(readFileSync('supabase/migrations/20260924020102_psp_processing_queue.sql','utf8'));
  await db.exec(`set role service_role;
   insert into psp_coverage_scopes(id,period,category,content_start,definition,first_detected_at)
    values('scope',10,'documents','2026-09-01','{}',now());
   insert into psp_processing_jobs(id,scope_id,document_id,job_type,input_version,enqueued_at,available_at)
    values('job','scope','doc','extract','hash1','2026-09-01',now());`);
  const owner='00000000-0000-0000-0000-000000000001', other='00000000-0000-0000-0000-000000000002';
  const claim=async(who=owner)=>(await db.query('select * from psp_claim_jobs($1,1,$2)',[who,['extract']])).rows;
  await assert.rejects(db.query('select * from psp_claim_jobs($1,null,$2)',[owner,['extract']]),/Invalid claim bounds/);
  let jobs=await claim(); assert.equal(jobs.length,1);assert.equal(jobs[0].attempts,1);
  assert.equal((await claim(other)).length,0,'live lease not reclaimed');
  const finish=async(who,state)=>(await db.query('select psp_finish_job($1,$2,$3,null) ok',['job',who,state])).rows[0].ok;
  assert.equal(await finish(other,'completed'),false,'wrong owner rejected');
  await db.exec("update psp_processing_jobs set lease_until=now()-interval '1 second' where id='job'");
  assert.equal(await finish(owner,'completed'),false,'expired owner rejected');
  jobs=await claim(other);assert.equal(jobs[0].attempts,2);
  assert.equal(await finish(owner,'completed'),false,'reclaimed job rejects old owner');
  assert.equal(await finish(other,'retry'),true);
  assert.equal((await claim()).length,0,'backoff respected');
  await db.exec("update psp_processing_jobs set available_at=now() where id='job'");
  jobs=await claim();assert.equal(jobs[0].enqueued_at.toISOString(),'2026-09-01T00:00:00.000Z');
  assert.equal(await finish(owner,'completed'),true);
  await db.exec(`insert into psp_processing_jobs(id,scope_id,document_id,job_type,input_version,enqueued_at,available_at)
    values('job','scope','doc','extract','hash1',now(),now()) on conflict(id) do nothing;`);
  assert.equal((await claim()).length,0,'same version cannot restart completed work');
  await db.exec('reset role;set role authenticated');
  await assert.rejects(claim(),/permission denied/);
  await assert.rejects(finish(owner,'retry'),/permission denied/);
  await db.exec('reset role');
  await db.exec(readFileSync('supabase/migrations/20260924022203_psp_discovery_transaction.sql','utf8'));
  await db.exec(readFileSync('supabase/migrations/20261018083253_registry_timeline_evidence.sql','utf8'));
  const python=existsSync('.tools/python/python.exe')?'.tools/python/python.exe':process.platform==='win32'?'python':'python3';
  const payload=JSON.parse(execFileSync(python,['-c',`import sys,json
from pathlib import Path
sys.path.insert(0,'scraper')
from psp_registry import parse_registry,REGISTRY_URL
from foundation_store import make_bundle,REGISTRY_SCOPE
b=Path('tests/fixtures/foundation')
r=parse_registry({n:(b/n).read_text(encoding='utf8') for n in ['tisky.unl','tisky_za.unl','druh_tisku.unl','stavy.unl','hist.unl']})
print(json.dumps(make_bundle(r['cases'],r['documents'],scope_id=REGISTRY_SCOPE,category='registry',checkpoint={'done':True},source_url=REGISTRY_URL,parser_version='test',now='2026-09-24T00:00:00Z')))`],{encoding:'utf8'}));
  await db.exec('set role service_role');
  const apply=async p=>db.query('select psp_apply_discovery($1::jsonb)',[JSON.stringify(p)]);
  await apply(payload);
  // Exact proposed queue rows must satisfy the actual RPC/table contract;
  // jsonb_populate_record does not apply SQL column defaults to missing keys.
  const historyManifest=JSON.parse(readFileSync('config/active-historical-completion-20261024.json','utf8'));
  const planned=historyManifest.conditional_source_validation_jobs.filter(s=>s.enqueue_job).map(s=>s.enqueue_job);
  assert.equal(planned.length,151);
  for(const task of planned){assert.equal(task.attempts,0);assert.equal(task.state,'pending');}
  const seedRows=planned.slice(0,8).map((task,index)=>({...task,id:'bounded-history-seed-test-'+index,
    scope_id:'psp:10:registry',case_id:task.case_id?payload.psp_cases[0].id:null,
    document_id:task.document_id?payload.psp_documents[0].id:null}));
  const seedAnswer=await apply({psp_processing_jobs:seedRows});
  assert.equal(seedAnswer.rows[0].psp_apply_discovery,8);
  await apply({psp_processing_jobs:seedRows});
  assert.equal((await db.query("select count(*)::int n from psp_processing_jobs where id like 'bounded-history-seed-test-%'")).rows[0].n,8);
  await db.exec("reset role; delete from psp_processing_jobs where id like 'bounded-history-seed-test-%'; set role service_role;");
  const count=async table=>(await db.query(`select count(*)::int n from ${table}`)).rows[0].n;
  const registryCase=structuredClone(payload.psp_cases.find(c=>c.processing_scope==='active')||payload.psp_cases[0]);
  registryCase.processing_scope='active';
  const history={id:'registry-step',date:'2026-10-15 00:00',vote_id:null,transition_id:'305'};
  registryCase.source_metadata.registry_history=[history];
  const registryRef={...payload.psp_source_references[0],source_metadata:{content_sha256:'a'.repeat(64)}};
  const registryEvent={id:'psp:event:'+createHash('sha256').update(JSON.stringify([10,'lifecycle','history:'+history.id])).digest('hex'),period:10,change_type:history.vote_id?'vote':'lifecycle',institution:'PSP',occurred_precision:'date',occurred_on:'2026-10-15',
   first_detected_at:'2026-09-24T00:00:00Z',interpretation_state:'verified',parser_version:'registry-test',
   metadata:{official_id:history.vote_id?'vote:'+history.vote_id:'history:'+history.id,
    registry_history:history,amendment_link_state:'unverified'}};
  const registryPayload={psp_cases:[registryCase],psp_registry_case_guards:[{id:registryCase.id,metadata_hash:registryCase.metadata_hash}],
   psp_parliamentary_events:[registryEvent],psp_event_cases:[{case_id:registryCase.id,event_id:registryEvent.id}],
   psp_source_references:[registryRef],psp_source_links:[{id:'guarded-registry-link',source_id:registryRef.id,event_id:registryEvent.id,
    relationship:'lists',evidence:{history_id:history.id,snapshot_sha256:'a'.repeat(64)}}]};
  await apply(registryPayload);
  assert.equal((await db.query('select count(*)::int n from psp_event_cases where event_id=$1',[registryEvent.id])).rows[0].n,1);
  await db.query("update psp_parliamentary_events set metadata=metadata||'{\"summary\":\"Richer existing evidence\"}' where id=$1",[registryEvent.id]);
  await apply(registryPayload);
  assert.equal((await db.query('select metadata from psp_parliamentary_events where id=$1',[registryEvent.id])).rows[0].metadata.summary,'Richer existing evidence');
  const stale=structuredClone(registryPayload);stale.psp_registry_case_guards[0].metadata_hash='stale';
  await assert.rejects(apply(stale),/CAS mismatch/);
  const unsupported=structuredClone(registryPayload);unsupported.psp_parliamentary_events[0].metadata.outcome='adopted';
  await assert.rejects(apply(unsupported),/infers result/);
  const wrongIdentity=structuredClone(registryPayload);wrongIdentity.psp_parliamentary_events[0].id='invented';
  await assert.rejects(apply(wrongIdentity),/infers result/);
  const unproven=structuredClone(registryPayload);unproven.psp_source_links[0].evidence.snapshot_sha256='b'.repeat(64);
  await assert.rejects(apply(unproven),/provenance missing/);
  const originalJobs=await count('psp_processing_jobs');
  await apply(payload);
  assert.equal(await count('psp_processing_jobs'),originalJobs,'repeated discovery has no duplicate jobs');
  assert.equal(await count('psp_cases'),9,'EU references inserted without collision');
  const broken=structuredClone(payload);
  broken.psp_coverage_scopes[0].checkpoint={done:'MUST_ROLL_BACK'};
  broken.psp_processing_jobs.push({...broken.psp_processing_jobs[0],id:'bad-job',case_id:'missing-case'});
  await assert.rejects(apply(broken),/foreign key/);
  assert.deepEqual((await db.query("select checkpoint from psp_coverage_scopes where id='psp:10:registry'")).rows[0].checkpoint,{done:true},'checkpoint rolls back with failed enqueue');
  const originalCase=payload.psp_cases[0];
  await apply({psp_cases:[{...originalCase,title:'Poor publication stub',source_metadata:{},first_detected_at:'2026-09-25T00:00:00Z'}]});
  const kept=(await db.query('select title,first_detected_at from psp_cases where id=$1',[originalCase.id])).rows[0];
  assert.equal(kept.title,originalCase.title);
  assert.equal(kept.first_detected_at.toISOString(),'2026-09-24T00:00:00.000Z');
  const document=payload.psp_documents.find(d=>d.published_precision==='timestamp');
  await apply({psp_documents:[{...document,published_precision:'unknown',published_on:null,published_at:null}]});
  assert.equal((await db.query('select published_precision from psp_documents where id=$1',[document.id])).rows[0].published_precision,'timestamp','partial metadata cannot erase known date');
  await assert.rejects(apply({monitor_alerts:[]}),/Unsupported discovery/);
  await db.exec('reset role;set role authenticated');
  await assert.rejects(apply(payload),/permission denied/);
  await db.exec('reset role');
  console.log('PASS foundation schema, grants, RLS, FK, timestamps, legacy isolation:',baseline);
 } catch(error) {throw new Error(error.message);} finally {await db.close();}
}
