// Execute the production SQL state machine in isolated PostgreSQL (PGlite).
// Only pg_cron/pg_net/Vault I/O are stubbed; no live credentials or network.
import {PGlite} from '@electric-sql/pglite';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import test from 'node:test';

const migration=readFileSync('supabase/migrations/20260925084125_foundation_cloud_scheduler.sql','utf8');
const slot='verify-20260925T1200Z';
test('void lease release has an independent service-only ownership proof',async t=>{
 const db=new PGlite();t.after(()=>db.close());
 await db.exec(`create role anon;create role authenticated;create role service_role;
 create schema monitoring_private;
 create table monitoring_private.sync_lease(name text primary key,owner uuid,expires_at timestamptz);
 create function public.release_sync_lease(p_owner uuid) returns void language sql as $$
 delete from monitoring_private.sync_lease where name='parliament' and owner=p_owner;$$;
 insert into monitoring_private.sync_lease values('parliament','00000000-0000-0000-0000-000000000001',now());`);
 await db.exec(readFileSync('supabase/migrations/20261022160000_sync_lease_release_proof.sql','utf8'));
 const owned=async owner=>(await db.query('select public.sync_lease_owned($1) owned',[owner])).rows[0].owned;
 const old='00000000-0000-0000-0000-000000000001',other='00000000-0000-0000-0000-000000000002';
 assert.equal(await owned(old),true);assert.equal(await owned(other),false);
 await db.query('select public.release_sync_lease($1)',[old]);assert.equal(await owned(old),false);
 await db.query("insert into monitoring_private.sync_lease values('parliament',$1,now())",[other]);
 await db.query('select public.release_sync_lease($1)',[old]);
 assert.equal(await owned(old),false);assert.equal(await owned(other),true);
 for(const role of ['anon','authenticated','service_role']){
  assert.equal((await db.query("select has_function_privilege($1,'public.sync_lease_owned(uuid)','execute') ok",[role])).rows[0].ok,role==='service_role');
 }
 await db.exec('set role service_role');assert.equal(await owned(other),true);
});
async function setup(){
 const db=new PGlite();
 await db.exec(`create role anon; create role authenticated; create role service_role;
 create schema vault; create table vault.decrypted_secrets(name text,decrypted_secret text);
 insert into vault.decrypted_secrets values('psp_foundation_github_token','FAKE-LOCAL-ONLY');
 create schema net; create table net.requests(id bigserial primary key,method text,url text,body jsonb);
 create table net._http_response(id bigint,status_code integer,content text,timed_out boolean,error_msg text);
 create function net.http_get(url text,params jsonb default '{}',headers jsonb default '{}',timeout_milliseconds int default 2000)
 returns bigint language sql as $$insert into net.requests(method,url,body) values('GET',url,params) returning id$$;
 create function net.http_post(url text,body jsonb default '{}',params jsonb default '{}',headers jsonb default '{}',timeout_milliseconds int default 2000)
 returns bigint language sql as $$insert into net.requests(method,url,body) values('POST',url,body) returning id$$;
 create schema cron; create table cron.job(jobid bigserial,jobname text,schedule text,command text);
 create table cron.job_run_details(jobid bigint,end_time timestamptz);
 create function cron.schedule(jobname text,schedule text,command text) returns bigint language sql as $$
 insert into cron.job(jobname,schedule,command) values(jobname,schedule,command) returning jobid$$;
 create table public.legacy(id text primary key,note text); insert into public.legacy values('id','human annotation');`);
 await db.exec(migration.replace(/^create extension if not exists (pg_cron|pg_net);$/gm,''));
 // Reproduce Supabase's permissive extension defaults, then harden the real names.
 await db.exec(`create table net.http_request_queue(id bigint,headers jsonb);
 grant select on net.http_request_queue,net._http_response to public,anon,authenticated,service_role;`);
 await db.exec(readFileSync('supabase/migrations/20260925085330_foundation_scheduler_transport_privileges.sql','utf8'));
 await db.exec(readFileSync('supabase/migrations/20260925085807_foundation_scheduler_transport_guard.sql','utf8'));
 const query=(sql,args=[])=>(db.query(sql,args));
 const row=async()=>(await query('select * from foundation_ops.scheduler_slots where slot_id=$1',[slot])).rows[0];
 const tick=async()=>{await db.exec("update foundation_ops.scheduler_slots set next_check_at=now();select foundation_ops.scheduler_tick()");};
 const response=async(status,body,error=false)=>{
  const s=await row();
  await query('insert into net._http_response values($1,$2,$3,$4,$5)',[s.request_id,status,body==null?null:JSON.stringify(body),error,error?'fixture':null]);
  await tick();
 };
 const countPost=async()=>(await query("select count(*)::int n from net.requests where method='POST'")).rows[0].n;
 await query("insert into foundation_ops.scheduler_slots(slot_id,scheduled_at) values($1,now())",[slot]);
 return {db,query,row,tick,response,countPost};
}
const run=(status='completed',conclusion='success',id=123)=>({id,display_title:`PSP foundation [${slot}]`,event:'workflow_dispatch',head_branch:'main',status,conclusion});
async function enabled(t){const s=await setup();t.after(()=>s.db.close());await s.db.exec('update foundation_ops.scheduler_config set enabled=true');return s;}

test('disabled migration; private grants, invoker security, no application writes',async t=>{
 const s=await setup();t.after(()=>s.db.close());await s.tick();assert.equal(await s.countPost(),0);
 assert.equal((await s.query('select count(*)::int n from net.requests')).rows[0].n,0);
 for(const role of ['anon','authenticated','service_role']){
  assert.equal((await s.query("select has_table_privilege($1,'net.http_request_queue','SELECT') ok",[role])).rows[0].ok,false);
  assert.equal((await s.query("select has_table_privilege($1,'net._http_response','SELECT') ok",[role])).rows[0].ok,false);
  assert.equal((await s.query("select has_schema_privilege($1,'foundation_ops','USAGE') ok",[role])).rows[0].ok,false);
  for(const f of ['scheduler_tick()','github_request(text,text,bigint)','accept_response(text,integer,text,boolean)'])
   assert.equal((await s.query('select has_function_privilege($1,$2,\'EXECUTE\') ok',[role,'foundation_ops.'+f])).rows[0].ok,false);
 }
 assert.equal((await s.query("select count(*)::int n from pg_proc p join pg_namespace n on n.oid=p.pronamespace where n.nspname='foundation_ops' and p.prosecdef")).rows[0].n,0);
 assert.deepEqual((await s.query('select * from public.legacy')).rows,[{id:'id',note:'human annotation'}]);
});
for(const dispatchStatus of [200,204,500,null])test(`dispatch ${dispatchStatus}: one POST, reconcile exact run, success, no replay`,async t=>{
 const s=await enabled(t);await s.tick();await s.response(200,{workflow_runs:[]});
 assert.equal(await s.countPost(),1);
 await s.response(dispatchStatus,dispatchStatus===200?{workflow_run_id:123}:null,dispatchStatus===null);
 await s.tick();await s.response(200,{workflow_runs:[run('in_progress',null)]});
 assert.equal((await s.row()).github_run_id,123);
 await s.tick();await s.response(200,run());
 assert.equal((await s.row()).state,'completed');assert.equal((await s.row()).dispatch_attempts,1);
 await s.tick();await s.tick();assert.equal(await s.countPost(),1);
 assert.deepEqual((await s.query('select * from public.legacy')).rows,[{id:'id',note:'human annotation'}]);
});
test('active foundation run defers dispatch; unknown status fails closed',async t=>{
 const s=await enabled(t);await s.tick();await s.response(200,{workflow_runs:[{status:'queued'}]});
 assert.equal(await s.countPost(),0);assert.equal((await s.row()).diagnostic,'existing_run_wait');
 await s.tick();await s.response(200,{workflow_runs:[]});assert.equal(await s.countPost(),1);
});
test('failed GitHub run is terminal, no automatic execution retry',async t=>{
 const s=await enabled(t);await s.tick();await s.response(200,{workflow_runs:[run('completed','failure')]});
 assert.equal((await s.row()).state,'failed');await s.tick();assert.equal(await s.countPost(),0);
});
test('uncertain dispatch not found does not resend and expires',async t=>{
 const s=await enabled(t);await s.tick();await s.response(200,{workflow_runs:[]});await s.response(null,null,true);
 await s.tick();await s.response(200,{workflow_runs:[]});assert.equal(await s.countPost(),1);
 await s.db.exec("update foundation_ops.scheduler_slots set dispatched_at=now()-interval '31 minutes'");
 await s.tick();assert.equal((await s.row()).state,'unknown');assert.equal(await s.countPost(),1);
});
test('lost pg_net response reconciles without repost',async t=>{
 const s=await enabled(t);await s.tick();await s.response(200,{workflow_runs:[]});
 await s.db.exec("update foundation_ops.scheduler_slots set request_started_at=now()-interval '3 minutes'");
 await s.tick();assert.equal((await s.row()).state,'reconciling');await s.tick();
 await s.response(200,{workflow_runs:[run()]});assert.equal((await s.row()).state,'completed');assert.equal(await s.countPost(),1);
});
for(const code of [401,403,404])test(`HTTP ${code} is logged and terminal`,async t=>{
 const s=await enabled(t);await s.tick();await s.response(code,{message:'denied'});
 assert.equal((await s.row()).state,'failed');await s.tick();assert.equal(await s.countPost(),0);
});
test('invalid JSON, missing runs array cannot be treated as empty history',async t=>{
 const s=await enabled(t);await s.tick();await s.response(200,{unexpected:[]});
 assert.equal((await s.row()).state,'unknown');assert.equal(await s.countPost(),0);
});
test('duplicate slot runs halt scheduler; slot and run identities unique',async t=>{
 const s=await enabled(t);await s.tick();await s.response(200,{workflow_runs:[run(),run('completed','success',124)]});
 assert.equal((await s.row()).diagnostic,'duplicate_slot_runs');
 assert.equal((await s.query('select enabled from foundation_ops.scheduler_config')).rows[0].enabled,false);
 await assert.rejects(s.query('insert into foundation_ops.scheduler_slots(slot_id,scheduled_at) values($1,now())',[slot]),/unique/);
});
test('UTC slots stable across ticks and timezone, activation prevents past catch-up',async t=>{
 const s=await enabled(t);await s.db.exec("set timezone='Pacific/Honolulu';update foundation_ops.scheduler_config set regular_from=now()+interval '1 day'");
 await s.tick();assert.equal((await s.query("select count(*)::int n from foundation_ops.scheduler_slots where slot_id like 'regular-%'")).rows[0].n,0);
 await s.db.exec("update foundation_ops.scheduler_config set regular_from=date_trunc('day',now() at time zone 'UTC') at time zone 'UTC'");
 await s.tick();await s.tick();
 const rows=(await s.query("select slot_id,to_char(scheduled_at at time zone 'UTC','HH24:MI') hh from foundation_ops.scheduler_slots where slot_id like 'regular-%'")).rows;
 assert.ok(rows.length<=2);assert.ok(rows.every(x=>['06:20','18:20'].includes(x.hh)));
 assert.equal(new Set(rows.map(x=>x.slot_id)).size,rows.length);
});
test('missing credential produces only sanitized error; never a dispatch',async t=>{
 const s=await enabled(t);await s.db.exec('delete from vault.decrypted_secrets');await s.tick();
 assert.equal((await s.row()).diagnostic,'scheduler_sqlstate_P0002');assert.equal(await s.countPost(),0);
});
test('retention cleans only this scheduler logs, retains other cron and application data',async t=>{
 const s=await setup();t.after(()=>s.db.close());
 await s.db.exec(`insert into cron.job_run_details values(1,now()-interval '31 days'),(999,now()-interval '31 days'),(1,now());`);
 await s.tick();assert.equal((await s.query('select count(*)::int n from cron.job_run_details')).rows[0].n,2);
 assert.equal((await s.query('select count(*)::int n from public.legacy')).rows[0].n,1);
});
test('hosted extension grants that cannot be revoked block BEFORE credential access or HTTP',async t=>{
 const s=await enabled(t);
 await s.db.exec('grant select on net.http_request_queue to public; delete from vault.decrypted_secrets;');
 await s.tick();assert.equal((await s.row()).diagnostic,'scheduler_sqlstate_42501');
 assert.equal((await s.query('select count(*)::int n from net.requests')).rows[0].n,0);
 assert.equal(await s.countPost(),0);
});
