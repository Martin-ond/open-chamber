import {PGlite} from '@electric-sql/pglite';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';

const migration=readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8');
async function verify(baseline){
 const db=new PGlite();
 try{
 await db.exec(`create role anon; create role authenticated; create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$ select nullif(current_setting('request.jwt.claim.sub',true),'')::uuid $$;
 create function auth.jwt() returns jsonb language sql stable as $$ select jsonb_build_object('email',current_setting('request.jwt.claim.email',true)) $$;
 grant usage on schema auth,public to authenticated,anon,service_role;grant execute on all functions in schema auth to authenticated,anon,service_role;`);
 await db.exec(readFileSync(baseline,'utf8').replace('create extension if not exists pgcrypto;',''));
 await db.exec(migration);
 await db.exec(migration); // Reapplying does not restore destructive triggers or widen access.
 await db.exec(`insert into public.events(id,source_type,title,event_date,source_url) values('event','calendar','Committee','2026-09-18','https://www.psp.cz/sqw/text/text2.sqw?idd=1');
 insert into public.allowed_users(email) values('allowed@example.test');`);
 await db.exec('set role service_role');
 await db.exec(`insert into amendments(id,institution,print_no,metadata) values
 ('summer','PSP','83','{"submitted_text":"18. 9. 2026 v 14:30:00"}'),
 ('winter','PSP','83','{"submitted_text":"18. 12. 2026 v 14:30:00"}'),
 ('invalid','PSP','83','{"submitted_text":"31. 2. 2026 v 14:30:00"}');`);
 const submitted=(await db.query("select id,to_char(submitted_at at time zone 'UTC','YYYY-MM-DD HH24:MI') stamp from amendments order by id")).rows;
 assert.deepEqual(submitted,[{id:'invalid',stamp:null},{id:'summer',stamp:'2026-09-18 12:30'},{id:'winter',stamp:'2026-12-18 13:30'}]);
 assert.equal((await db.query("select count(*)::int n from pg_proc p join pg_namespace n on n.oid=p.pronamespace where n.nspname='public' and p.proname in ('purge_removed_agenda_item','block_agenda_navigation_noise','set_amendment_submitted_at_from_metadata') and not coalesce(p.proconfig @> array['search_path=\"\"'],false)")).rows[0].n,0);
 const payload=[{id:'a',event_id:'event',position:1,title:'Taxi',categories:[],source_url:'https://www.psp.cz/'},
 {id:'b',event_id:'event',position:2,title:'Other',categories:[],source_url:'https://www.psp.cz/'}];
 const save=async(rows,complete=true)=>(await db.query('select public.reconcile_agenda($1,$2::jsonb,$3) as n',['event',JSON.stringify(rows),complete])).rows[0].n;
 assert.equal(await save(payload),2);
 await db.exec("insert into public.item_annotations(item_id,note) values('a','Human note');");
 assert.equal(await save(payload),0,'same programme makes no writes');
 assert.equal((await db.query('select count(*)::int n from monitor_alerts')).rows[0].n,0);
 await assert.rejects(save([]),/Empty\/unknown/);
 assert.equal((await db.query('select count(*)::int n from agenda_items')).rows[0].n,2);
 const reordered=[{...payload[0],position:2},{...payload[1],position:1}];
 assert.equal(await save(reordered),2);
 assert.equal((await db.query("select note from item_annotations where item_id='a'")).rows[0].note,'Human note');
 assert.equal(await save([reordered[0]],false),0,'partial parse cannot remove absent item');
 assert.equal(await save([reordered[0]],true),1);
 assert.equal((await db.query("select status from agenda_items where id='b'")).rows[0].status,'removed','soft removal survives legacy purge trigger');
 await assert.rejects(db.exec("delete from agenda_items where id='a'"),/foreign key/);
 const before=(await db.query('select count(*)::int n from monitor_alerts')).rows[0].n;
 assert.equal(await save([reordered[0]],true),0);
 assert.equal((await db.query('select count(*)::int n from monitor_alerts')).rows[0].n,before);
 assert.equal((await db.query('select count(*)::int n from monitor_alerts where occurred_at is not null')).rows[0].n,0,'observations have no invented action date');
 await assert.rejects(save([{...payload[0],event_id:'other'}]),/Invalid agenda identity/);
 const owner='00000000-0000-0000-0000-000000000001';
 assert.equal((await db.query('select acquire_sync_lease($1) ok',[owner])).rows[0].ok,true);
 assert.equal((await db.query('select acquire_sync_lease($1) ok',[owner])).rows[0].ok,false);
 await db.query('select release_sync_lease($1)',[owner]);
 assert.equal((await db.query('select acquire_sync_lease($1) ok',[owner])).rows[0].ok,true);
 await db.exec(`reset role;set role authenticated;set request.jwt.claim.sub='00000000-0000-0000-0000-000000000001';set request.jwt.claim.email='stranger@example.test';`);
 assert.equal((await db.query('select count(*)::int n from events')).rows[0].n,0);
 await db.exec("set request.jwt.claim.email='allowed@example.test'");
 assert.equal((await db.query('select count(*)::int n from events')).rows[0].n,1);
 await assert.rejects(db.exec("insert into allowed_users(email) values('stranger@example.test')"),/permission denied/);
 await assert.rejects(db.query('select reconcile_agenda($1,$2::jsonb,false)',['event',JSON.stringify(payload)]),/permission denied/);
 await db.exec("reset role;update allowed_users set active=false;set role authenticated;");
 assert.equal((await db.query('select count(*)::int n from events')).rows[0].n,0,'empty allowlist fails closed');
 console.log('PASS migration, idempotence, atomic reconciliation, annotations, lease and RLS:',baseline);
 }finally{await db.close()}
}
await verify('supabase/schema.sql');
await verify('supabase/production_schema_snapshot.sql');
