// Existing PGlite test stack only. No network or production connection.
import {PGlite} from '@electric-sql/pglite';
import {readFileSync,existsSync,writeFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {verifyThematicReadModel} from './thematic-read-model.mjs';
const require=createRequire(import.meta.url);
const db=new PGlite(),read=f=>readFileSync(f,'utf8');
const migration=read('supabase/migrations/20261123170000_client_read_boundary.sql');
const cutover=read('supabase/manual_migrations/20261123170100_client_read_boundary_cutover.sql');
const approveCutover=()=>db.exec("set psp.client_read_boundary_cutover='B_C_VERIFIED_AND_APPROVED'");
const clearApproval=()=>db.exec("reset psp.client_read_boundary_cutover");
const columns=JSON.parse(read('tests/fixtures/client-read-boundary-columns.json'));
const tables=[...new Set(columns.map(c=>c.table_name))];let checks=0;
const ok=(condition,message)=>{assert(condition,message);checks++;};
try{
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid()returns uuid language sql stable as $$select nullif(current_setting('request.jwt.claim.sub',true),'')::uuid$$;
 create function auth.jwt()returns jsonb language sql stable as $$select jsonb_build_object('email',current_setting('request.jwt.claim.email',true))$$;
 grant usage on schema auth,public to anon,authenticated,service_role;
 grant execute on all functions in schema auth to anon,authenticated,service_role;`);
 await db.exec(read('supabase/production_schema_snapshot.sql'));
 await db.exec(read('supabase/migrations/20260917210807_safe_incremental_sync.sql'));
 await db.exec(read('supabase/migrations/20260924015334_psp_foundation.sql'));
 await db.exec(read('supabase/migrations/20260924020102_psp_processing_queue.sql'));
 // The legacy snapshot predates later additive columns. Use current production
 // column metadata (no row data) to exercise exactly the proposed view contract.
 const existing=(await db.query("select table_name,column_name from information_schema.columns where table_schema='public'")).rows;
 for(const c of columns)if(!existing.some(x=>x.table_name===c.table_name&&x.column_name===c.column_name)){
  const type=c.data_type==='ARRAY'?'text[]':c.data_type;
  await db.exec(`alter table public."${c.table_name}" add column "${c.column_name}" ${type}`);
 }
 await db.exec(`insert into allowed_users(email)values('allowed@example.test');
 insert into client_rules(client_name,enabled)values('ClientAlpha',true),('ClientBeta',true),('HistoricalOnly',false);
 insert into client_relevance(entity_type,entity_id,client_name,score)values
 ('amendment','pn','ClientAlpha',9),('amendment','pn','ClientBeta',null),
 ('event','unknown','ClientAlpha',0),('event','unknown','ClientBeta',null),
 ('event','none','ClientAlpha',0),('event','none','ClientBeta',0),
 ('event','potential','ClientAlpha',6),('event','potential','ClientBeta',0),
 ('event','low','ClientAlpha',2),('event','low','ClientBeta',null),
 ('event','inactive','HistoricalOnly',9);
 insert into events(id,title,event_date,source_url)values('event','Committee','2026-11-23','https://www.psp.cz/');
 insert into agenda_items(id,event_id,title,suggested_relevance)values('item','event','Agenda','ClientAlpha: private match');
 insert into item_annotations(item_id,note)values('item','Preserved human note');
 insert into psp_cases(id,period,print_no,title,psp_type,first_detected_at,source_metadata)
 values('case',10,'9999','Legislative proposal','bill',now(),'{"lifecycle":{"label":"second reading"},"relevance":{"state":"relevant","score":9,"reasons":[{"client":"ClientAlpha","topic":"Payments","reason":"ClientAlpha proposed duty"}]}}');
 insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at,source_metadata)
 values('doc','case','written_amendment','9999/1','Amendment','amendment','proposals',now(),'{"source_url":"https://www.psp.cz/sqw/text/orig2.sqw?idd=1","required_parts":[]}');
 insert into psp_document_versions(id,document_id,media_type,content_sha256,extraction_state,first_detected_at,extracted_text,metadata)
 values('version','doc','text/plain',repeat('a',64),'read',now(),'Proposed source text referring to ClientAlpha.',
 '{"source_url":"https://www.psp.cz/sqw/text/orig2.sqw?idd=1","summary":{"state":"verified_extract","text":"Proposed specific amendment."},"relevance":{"state":"relevant","score":9,"reasons":[{"client":"ClientAlpha","topic":"Payments","reason":"ClientAlpha specific duty"}]},"legal_interpretation":{"state":"evidence_checked","document_version_id":"version","content_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","proposed_instructions":[{"quote":"V § 4 se doplňuje konkrétní povinnost."}],"private_nested":{"client_name":"ClientBeta","score":6}}}');
 insert into psp_amendments(id,case_id,document_id,period,sd_no,source_metadata)values('pn','case','doc',10,'1','{"outcomes":[{"state":"submitted"}],"result_checks":{"committee":{"state":"PENDING PROCESSING","content_certification":{"state":"incomplete","references":[{"source_url":"https://www.psp.cz/"}],"audit":{"client_name":"ClientAlpha"}}}}}');
 insert into monitor_alerts(id,alert_type,entity_type,entity_id,title,metadata)values('assessment','pn_relevance_assessment','amendment','pn','PN',
 '{"case_id":"case","pn_relevance":{"state":"HIGH","clients":[{"client":"ClientAlpha","topic":"Payments","score":9,"reason":"ClientAlpha must review this proposed duty.","evidence":"Exact source clause."}],"review_clients":[{"client":"ClientBeta","topic":"Digital services","score":6,"reason":"Specific conditional exposure."}]},"unknown_nested":{"client_name":"ClientAlpha","score":9},"encoded":"{\\"client_name\\":\\"ClientBeta\\",\\"score\\":6}"}');
 grant select(client_name)on client_rules to authenticated;`);
 await db.exec(`update psp_document_versions set metadata=jsonb_set(metadata,'{legal_interpretation}',metadata->'legal_interpretation'||'{"version":"pn-legal-evidence-3","source_url":"https://www.psp.cz/sqw/text/orig2.sqw?idd=1","normative_statements":[],"limitations":{"proposal_is_not_enacted_law":true}}');
 insert into psp_parliamentary_events(id,period,change_type,occurred_on,occurred_precision,first_detected_at,parser_version,metadata)values('step',10,'legislative_step','2026-11-23','date',now(),'fixture','{"summary":"Projednání návrhu","registry_history":{"action":"Projednáno"},"client_relevance":[{"client_name":"ClientAlpha","score":9}]}');
 insert into psp_event_cases(event_id,case_id)values('step','case');`);
 const before=async()=>JSON.stringify((await db.query(`select tableoid::regclass::text t,to_jsonb(x) row from client_rules x union all select 'client_relevance',to_jsonb(x)from client_relevance x union all select 'psp_document_versions',to_jsonb(x)from psp_document_versions x union all select 'psp_cases',to_jsonb(x)from psp_cases x union all select 'psp_amendments',to_jsonb(x)from psp_amendments x union all select 'monitor_alerts',to_jsonb(x)from monitor_alerts x union all select 'psp_parliamentary_events',to_jsonb(x)from psp_parliamentary_events x order by 1,2`)).rows);
 const fingerprint=await before();
 const policies=JSON.stringify((await db.query("select * from pg_policies where schemaname='public'order by tablename,policyname")).rows);
 const serviceMatrix=async()=>JSON.stringify((await db.query("select c.relname, p,has_table_privilege('service_role',c.oid,p)ok from pg_class c join pg_namespace n on n.oid=c.relnamespace cross join unnest(array['SELECT','INSERT','UPDATE','DELETE','TRUNCATE'])p where n.nspname='public'and c.relkind='r' order by c.relname,p")).rows);
 const serviceBefore=await serviceMatrix();
 const appPrivileges=async()=>JSON.stringify((await db.query("select r,c.relname,has_table_privilege(r,c.oid,'SELECT')t,has_any_column_privilege(r,c.oid,'SELECT')col from pg_class c join pg_namespace n on n.oid=c.relnamespace cross join unnest(array['anon','authenticated'])r where n.nspname='public'and c.relkind='r'order by r,c.relname")).rows);
 const appBefore=await appPrivileges();
 await approveCutover();await assert.rejects(db.exec(cutover),/phase A guarded views missing/);checks++;await db.exec('rollback');await clearApproval();
 ok(await appPrivileges()===appBefore,'Phase D before A aborts without any source grant change');
 await db.exec(migration);await db.exec(migration);
 ok(await appPrivileges()===appBefore,'Phase A alone and reapply preserve ALL original source/column grants');
 ok(await before()===fingerprint,'Phase A alone preserves source rows');
 await db.exec("set role authenticated;set request.jwt.claim.sub='00000000-0000-0000-0000-000000000001';set request.jwt.claim.email='allowed@example.test'");
 ok((await db.query('select count(*)::int n from client_rules')).rows[0].n===3,'Old frontend sources remain readable before the separately approved cutover');
 ok((await db.query('select count(*)::int n from ui_read_events')).rows[0].n===1,'New frontend reads can be accepted before source revocation');
 ok(!/ClientAlpha|ClientBeta|client_name/.test(JSON.stringify((await db.query('select * from ui_read_client_relevance')).rows)),'Phase B projection privacy can be tested before D');
 await db.exec('reset role');
 await db.exec(read('supabase/rollbacks/20261123170000_client_read_boundary_prepare.sql'));
 await db.exec(read('supabase/rollbacks/20261123170000_client_read_boundary_prepare.sql'));
 ok(await appPrivileges()===appBefore,'Pre-cutover rollback is idempotent and never grants/revokes raw SELECT');
 ok(await before()===fingerprint,'Pre-cutover rollback preserves historical data');
 await db.exec(migration);
 await assert.rejects(db.exec(cutover),/explicit approval/);checks++;await db.exec('rollback');
 ok(await appPrivileges()===appBefore,'Unapproved manual cutover fails closed before revocations');
 await db.exec('create role unexpected_reader;grant select on client_rules to unexpected_reader;grant unexpected_reader to authenticated');
 await approveCutover();await assert.rejects(db.exec(cutover),/effective source SELECT remains/);checks++;await db.exec('rollback');
 ok(await appPrivileges()===appBefore,'Inherited-grant STOP rolls back every partial revocation');
 await db.exec('revoke unexpected_reader from authenticated;grant unexpected_reader to authenticated with inherit false');
 await assert.rejects(db.exec(cutover),/inherited or SET ROLE/);checks++;await db.exec('rollback');
 await db.exec('revoke unexpected_reader from authenticated;drop owned by unexpected_reader;drop role unexpected_reader');
 await db.exec('create view ui_read_unexpected as select client_name from client_rules;grant select on ui_read_unexpected to authenticated');
 await assert.rejects(db.exec(cutover),/alternative exposed source view/);checks++;await db.exec('rollback');
 await db.exec('drop view ui_read_unexpected');
 await db.exec("create function public.unexpected_client_rpc()returns text language sql security definer as $$select client_name from public.client_rules limit 1$$");
 await assert.rejects(db.exec(cutover),/unexpected user-executable SECURITY DEFINER/);checks++;await db.exec('rollback');
 await db.exec('drop function public.unexpected_client_rpc()');
 await db.exec(cutover);await db.exec(cutover);await clearApproval();
 ok(await before()===fingerprint,'No source rows/hashes changed, including separated A/D reapply');
 ok(JSON.stringify((await db.query("select * from pg_policies where schemaname='public'order by tablename,policyname")).rows)===policies,'All original RLS policies unchanged');
 ok(await serviceMatrix()===serviceBefore,'Every original service table privilege unchanged');
 ok((await db.query("select pg_has_role('authenticated','service_role','MEMBER')m")).rows[0].m===false,'Application role does not inherit the service role');
 for(const role of ['anon','authenticated']){
  await db.exec(`set role ${role}`);
  for(const table of tables)await assert.rejects(db.query(`select * from public."${table}"limit 1`),/permission denied/);
  checks+=tables.length;
  await assert.rejects(db.query('select client_name from client_rules'),/permission denied/);checks++;
  await assert.rejects(db.query('select public.monitor_schema_version()'),/permission denied/);checks++;
  await assert.rejects(db.query("select public.acquire_sync_lease('00000000-0000-0000-0000-000000000001'::uuid)"),/permission denied/);checks++;
  await assert.rejects(db.query("select public.psp_claim_jobs('00000000-0000-0000-0000-000000000001'::uuid,1,array['extract'])"),/permission denied/);checks++;
  await db.exec('reset role');
 }
 await db.exec('set role anon');await assert.rejects(db.query('select * from ui_read_events'),/permission denied/);checks++;await db.exec('reset role');
 await db.exec("set role authenticated;set request.jwt.claim.sub='00000000-0000-0000-0000-000000000001';set request.jwt.claim.email='stranger@example.test'");
 ok((await db.query('select count(*)::int n from ui_read_psp_cases')).rows[0].n===0,'Non-allowed account fails closed');
 await db.exec("set request.jwt.claim.sub='';set request.jwt.claim.email='allowed@example.test'");
 ok((await db.query('select count(*)::int n from ui_read_psp_cases')).rows[0].n===0,'Email without authenticated subject fails closed');
 await db.exec("set request.jwt.claim.sub='00000000-0000-0000-0000-000000000001'");
 await db.exec("set request.jwt.claim.email='allowed@example.test'");
 for(const table of tables.filter(t=>!['client_rules','client_relevance'].includes(t))){await db.query(`select * from ui_read_${table} limit 1`);checks++;}
 const scores=(await db.query('select entity_id,regulatory_level from ui_read_client_relevance order by entity_id')).rows;
 ok(scores.find(r=>r.entity_id==='pn').regulatory_level==='direct','Aggregate direct relevance');
 ok(scores.find(r=>r.entity_id==='unknown').regulatory_level==='unverified','Unknown plus zero is still unknown');
 ok(scores.find(r=>r.entity_id==='none').regulatory_level==='none','Actual negative is distinct');
 ok(scores.find(r=>r.entity_id==='low').regulatory_level==='thematic','Thematic remains thematic');
 ok(scores.find(r=>r.entity_id==='potential').regulatory_level==='potential','Potential remains potential');
 ok(!scores.some(r=>r.entity_id==='inactive'),'Inactive historical-only client omitted');
 await assert.rejects(db.query('select client_name from ui_read_client_relevance'),/does not exist/);checks++;
 await assert.rejects(db.query('select score from ui_read_client_relevance'),/does not exist/);checks++;
 await assert.rejects(db.query('select input_hash from ui_read_client_relevance'),/does not exist/);checks++;
 const response=(await db.query(`select jsonb_build_object('alerts',(select jsonb_agg(to_jsonb(x))from ui_read_monitor_alerts x),'versions',(select jsonb_agg(to_jsonb(x))from ui_read_psp_document_versions x),'documents',(select jsonb_agg(to_jsonb(x))from ui_read_psp_documents x),'events',(select jsonb_agg(to_jsonb(x))from ui_read_psp_parliamentary_events x),'cases',(select jsonb_agg(to_jsonb(x))from ui_read_psp_cases x),'PN',(select jsonb_agg(to_jsonb(x))from ui_read_psp_amendments x),'agenda',(select jsonb_agg(to_jsonb(x))from ui_read_agenda_items x),'relevance',(select jsonb_agg(to_jsonb(x))from ui_read_client_relevance x))body`)).rows[0].body;
 ok(!/ClientAlpha|ClientBeta|HistoricalOnly|client_name|client_id|client_classification|review_clients|low_clients|"clients"/.test(JSON.stringify(response)),'No identities or individual records in user JSON');
 ok(response.alerts[0].metadata.pn_relevance.areas.length===2,'Public areas replace client dimensions');
 ok(!response.versions[0].extracted_text.includes('ClientAlpha'),'Raw-text user projection cannot reveal private names');
 ok(response.versions[0].metadata.legal_interpretation.proposed_instructions[0].quote.includes('konkrétní povinnost'),'Legal content remains available');
 ok(response.PN[0].source_metadata.result_checks.committee.content_certification.references.length===1,'Certificate evidence remains available');
 const projected=require('../app/foundation/project.js').project({psp_cases:response.cases,psp_documents:response.documents,psp_document_versions:response.versions,psp_amendments:response.PN,psp_parliamentary_events:response.events,psp_event_cases:[{event_id:'step',case_id:'case'}]});
 require('../app/pn-relevance-ui.js').apply(projected,response.alerts);
 ok(projected.cases[0].amendments[0].relevance.kind==='direct','Actual SQL JSON reaches the existing PN read model');
 ok(projected.cases[0].documents[0].legal_interpretations.length===1,'Source-version legal reading survives the boundary');
 ok(projected.cases[0].timeline[0].summary==='Projednání návrhu','Process history survives the boundary');
 ok((await db.query("select count(*)::int n from ui_read_monitor_alerts where metadata->'pn_relevance'->'clients'is not null")).rows[0].n===0,'JSON aliases and filters cannot recover the private client array');
 const pure=(await db.query("select monitoring_private.ui_regulatory_json('{\"client_name\":\"OwnInput\",\"score\":9}',array['OwnInput'])j")).rows[0].j;
 ok(pure===null,'Helper only transforms caller input, never queries private identities');
 await assert.rejects(db.exec('drop view ui_read_monitor_alerts'),/must be owner/);checks++;
 const embedded=(await db.query(`select e.id,(select jsonb_agg(to_jsonb(a))from ui_read_agenda_items a where a.event_id=e.id)agenda_items from ui_read_events e`)).rows;
 ok(embedded[0].agenda_items[0].id==='item','Calendar FK join contract still works');
 await db.exec("update item_annotations set note='User annotation still works'where item_id='item'");
 ok((await db.query("select note from item_annotations where item_id='item'")).rows[0].note==='User annotation still works','User annotations unchanged by boundary');
 await db.exec('reset role;set role service_role');
 ok((await db.query('select count(*)::int n from client_rules')).rows[0].n===3,'Service retains identities including historical inactive');
 ok((await db.query('select count(*)::int n from client_relevance')).rows[0].n===11,'All historical individual rows preserved');
 await db.exec('reset role');ok(await before()===fingerprint,'Source data unchanged after all read tests');
 await db.exec("update allowed_users set active=false;set role authenticated");
 ok((await db.query('select count(*)::int n from ui_read_events')).rows[0].n===0,'Revoked application account also loses view access');
 await db.exec('reset role;update allowed_users set active=true');
 const guarded=(await db.query("select count(*)::int n from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='public'and c.relname like 'ui_read_%'and c.reloptions @>array['security_barrier=true','security_invoker=false']")).rows[0].n;
 ok(guarded===18,'All read views explicitly guarded');
 await assert.rejects(db.exec(read('supabase/rollbacks/20261123170000_client_read_boundary_prepare.sql')),/fail-closed post-cutover rollback/);checks++;await db.exec('rollback');
 await db.exec(read('supabase/rollbacks/20261123170100_client_read_boundary_cutover.sql'));
 await db.exec(read('supabase/rollbacks/20261123170100_client_read_boundary_cutover.sql'));
 await db.exec('set role authenticated');
 await assert.rejects(db.query('select client_name from client_rules'),/permission denied/);checks++;
 await assert.rejects(db.query('select * from ui_read_events'),/does not exist/);checks++;
 await db.exec('reset role');
 ok(await before()===fingerprint,'Fail-closed rollback preserves source rows');
 await db.exec(migration);
 ok((await db.query("select has_table_privilege('authenticated','public.client_rules','SELECT')p")).rows[0].p===false,'Reapplying phase A after D never restores source SELECT');
 await approveCutover();await db.exec(cutover);await clearApproval();
 ok(await before()===fingerprint,'Reinstallation after rollback also preserves source rows');
 const result={result:'PASS',checks,views:guarded,private_source_tables_denied:tables.length,separated_A_D:true,manual_cutover_guard:true,pre_and_post_cutover_rollbacks:true,source_rows_unchanged:true,RLS_policies_unchanged:true,service_grants_unchanged:true,PostgREST_live_HTTP:'NOT_RUN - no local PostgREST binary; SQL roles and REST path/FK contracts tested'};
 const output='.sync-state/client-read-boundary-local-20261123/DATABASE-RESULT.json';if(existsSync('.sync-state/client-read-boundary-local-20261123'))writeFileSync(output,JSON.stringify(result,null,2));console.log(result);
 await verifyThematicReadModel(db);
}finally{await db.close()}
