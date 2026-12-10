import assert from 'node:assert/strict';
import {readFileSync,existsSync,writeFileSync} from 'node:fs';
export async function verifyThematicReadModel(db){
 const sql=readFileSync('supabase/manual_migrations/thematic_read_model_prepare.sql','utf8');
 // Match observed production service-role schema access, not owner execution.
 await db.exec('grant usage on schema monitoring_private to service_role');
 // Optional catalog capture verifies the deployed definitions without PR #4.
 if(process.env.PSP_VIEW_PREIMAGES)await db.exec(readFileSync(process.env.PSP_VIEW_PREIMAGES,'utf8'));
 const dataBefore=JSON.stringify((await db.query(`select tableoid::regclass::text t,to_jsonb(x)r from psp_document_versions x union all select 'psp_amendments',to_jsonb(x)from psp_amendments x union all select 'client_relevance',to_jsonb(x)from client_relevance x union all select 'monitor_alerts',to_jsonb(x)from monitor_alerts x order by 1,2`)).rows);
 await db.exec(sql);await db.exec(sql);
 const dataAfter=JSON.stringify((await db.query(`select tableoid::regclass::text t,to_jsonb(x)r from psp_document_versions x union all select 'psp_amendments',to_jsonb(x)from psp_amendments x union all select 'client_relevance',to_jsonb(x)from client_relevance x union all select 'monitor_alerts',to_jsonb(x)from monitor_alerts x order by 1,2`)).rows);
 assert.equal(dataAfter,dataBefore,'Prepare/reapply does not rewrite a single historical source or assessment');
 assert(!sql.includes('public.client_rules'));
 const source='Společnost ClientAlpha a společnost FictionalCompany jsou doslovnou součástí zdroje.';
 const safe=(await db.query(`select monitoring_private.ui_public_json($1::jsonb)v`,[JSON.stringify({quote:source,encoded:'{"client_id":"secret","score":9}',relevance:{clients:[{client_name:'secret'}]},nested:{client_id:'secret',score:9}})])).rows[0].v;
 assert.equal(safe.quote,source,'Official company facts stay verbatim');
 const literal='{"client_name":"FictionalCompany","customer":"Company"}';
 assert.equal((await db.query('select monitoring_private.ui_public_json($1::jsonb)v',[JSON.stringify({quote:literal})])).rows[0].v.quote,literal,'A quoted official JSON example is source text, not internal metadata');
 assert(!JSON.stringify(safe).includes('secret'),'Individual nested/encoded records are not anonymous findings');
 const encoded=JSON.stringify(JSON.stringify({deep:{clientId:'private-identity',score:9},clientScores:[9]}));
 const cleaned=(await db.query('select monitoring_private.ui_public_json($1::jsonb)v',[JSON.stringify({encoded})])).rows[0].v;
 assert(!JSON.stringify(cleaned).includes('private-identity'));assert(!JSON.stringify(cleaned).includes('clientScores'));
 const outcome=(await db.query(`select monitoring_private.ui_public_outcomes('[{"sd_no":502,"body_id":1765,"evidence":"Official source quotation"}]')v`)).rows[0].v[0];
 assert.equal(outcome.sd_no,502);assert.equal(outcome.body_id,1765);assert.equal(outcome.evidence,'Official source quotation');
 await db.exec(`insert into monitor_alerts(id,alert_type,entity_type,entity_id,title,metadata) values
 ('topic-unknown','thematic_assessment','event','unknown','Unknown','{"relevance_model":"thematic-v1","thematic_relevance":{"model":"thematic-v1","regulatory_level":"unverified","areas":[],"reason":"Missing source"}}'),
 ('topic-none','thematic_assessment','event','none','No match','{"relevance_model":"thematic-v1","thematic_relevance":{"model":"thematic-v1","regulatory_level":"none","areas":[],"reason":"Checked source"}}');`);
 await db.exec("set role authenticated;set request.jwt.claim.sub='00000000-0000-0000-0000-000000000001';set request.jwt.claim.email='allowed@example.test'");
 const levels=(await db.query('select entity_id,regulatory_level from ui_read_thematic_relevance order by entity_id')).rows;
 assert.deepEqual(levels,[{entity_id:'none',regulatory_level:'none'},{entity_id:'unknown',regulatory_level:'unverified'}]);
 const official=(await db.query('select extracted_text from ui_read_psp_document_versions')).rows;
 assert(official.some(r=>r.extracted_text.includes('ClientAlpha')));
 assert((await db.query('select * from ui_read_monitor_alerts')).rows.every(r=>r.id!=='assessment'),'Legacy profile assessment not relabelled');
 await db.exec('reset role');
 const definitions=(await db.query(`select pg_get_viewdef(c.oid,true)d from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='public' and c.relname like 'ui_read_%'`)).rows;
 assert(definitions.every(r=>!r.d.includes('ui_regulatory_json')&&!r.d.includes('FROM client_rules')));
 // Exact candidate queries at useful page cardinalities. These are explicitly
 // synthetic volume fixtures, not measurements of production data or latency.
 await db.exec(`insert into psp_documents(id,case_id,document_kind,full_reference,title,psp_type,category,first_detected_at,source_metadata)
 select 'bench:doc:'||g,'case','written_amendment','bench/'||g,'Synthetic benchmark','amendment','proposals',now(),'{}'::jsonb from generate_series(1,1000)g;
 insert into psp_amendments(id,case_id,document_id,period,sd_no,source_metadata)
 select 'bench:pn:'||lpad(g::text,5,'0'),'case','bench:doc:'||g,10,(100000+g)::text,
 jsonb_build_object('audit',repeat('unchanged internal operational inventory ',500),'outcomes',jsonb_build_array(jsonb_build_object('state','submitted','link_state','unverified')))
 from generate_series(1,1000)g;
 insert into psp_document_versions(id,document_id,media_type,content_sha256,extraction_state,first_detected_at,extracted_text,metadata)
 select 'bench:version:'||lpad(g::text,5,'0'),'bench:doc:'||g,'text/plain',repeat('a',64),'read',now(),repeat('Official proposed wording. ',200),
 jsonb_build_object('audit',repeat('large retained audit ',300),'summary',jsonb_build_object('state','verified_extract','text','Source quotation.')) from generate_series(1,1000)g;
 insert into psp_coverage_scopes(id,period,category,content_start,case_id,definition,checkpoint,first_detected_at)
 select 'bench:scope:'||lpad(g::text,5,'0'),10,'proposals','2026-09-01','case','{}'::jsonb,jsonb_build_object('inventory',repeat('retained private inventory ',500),'state','ready'),now() from generate_series(1,1000)g;`);
 assert.equal((await db.query("select count(*)::int n from monitoring_private.legislative_read_projection where source_id like 'bench:%'")).rows[0].n,2000,'Atomic source triggers materialize precisely the two changed source types');
 const original=(await db.query("select to_jsonb(v) r from psp_document_versions v where id='bench:version:00001'")).rows[0].r;
 await db.exec('grant select,insert,update on psp_document_versions,psp_amendments to service_role');
 await db.exec('set role service_role;begin');
 await db.exec(`update psp_document_versions set metadata=metadata||'{"summary":{"text":"Rolled back"}}'::jsonb where id='bench:version:00001'`);
 assert.equal((await db.query("select metadata->'summary'->>'text' t from monitoring_private.legislative_read_projection where source_type='version' and source_id='bench:version:00001'")).rows[0].t,'Rolled back');
 await db.exec('rollback;reset role');
 assert.deepEqual((await db.query("select to_jsonb(v) r from psp_document_versions v where id='bench:version:00001'")).rows[0].r,original);
 assert.equal((await db.query("select metadata->'summary'->>'text' t from monitoring_private.legislative_read_projection where source_type='version' and source_id='bench:version:00001'")).rows[0].t,'Source quotation.');
 await db.exec('set role service_role');
 await db.exec(`update psp_document_versions set metadata=metadata||'{"summary":{"state":"verified_extract","text":"New source-bound summary."}}'::jsonb where id='bench:version:00001'`);
 assert.equal((await db.query("select metadata->'summary'->>'text' t from monitoring_private.legislative_read_projection where source_type='version' and source_id='bench:version:00001'")).rows[0].t,'New source-bound summary.');
 await db.exec('reset role');
 assert.equal((await db.query("select content_sha256 from psp_document_versions where id='bench:version:00001'")).rows[0].content_sha256,original.content_sha256);
 await db.exec('create table if not exists monitoring_private.sync_lease(expires_at timestamptz)');
 const fill=readFileSync('supabase/manual_migrations/thematic_source_projection_backfill.sql','utf8');await db.exec(fill);
 const cached=JSON.stringify((await db.query('select * from monitoring_private.legislative_read_projection order by source_type,source_id')).rows);
 await db.exec(fill);assert.equal(JSON.stringify((await db.query('select * from monitoring_private.legislative_read_projection order by source_type,source_id')).rows),cached,'Repeated backfill is exact noop');
 let benchmark={status:'PASS',fixture:'synthetic 1000 rows per relation; exact candidate SQL; not production timings',pages:[]};
 await db.exec("set role authenticated;set request.jwt.claim.email='allowed@example.test'");
 await assert.rejects(db.query('select * from monitoring_private.legislative_read_projection'),/permission denied/);
 for(const [name,table] of [['PN','ui_read_psp_amendments'],['coverage','ui_read_psp_coverage_scopes'],['versions','ui_read_psp_document_versions']])for(const offset of [0,500]){
  const start=performance.now();const rows=(await db.query(`select * from ${table} order by id offset ${offset} limit 500`)).rows;
  assert.equal(rows.length,500);benchmark.pages.push({name,offset,rows:rows.length,ms:performance.now()-start});
 }
 await db.exec('reset role');
 console.log('THEMATIC_BENCHMARK',JSON.stringify(benchmark));
 if(existsSync('.sync-state/thematic-model-20261124'))writeFileSync('.sync-state/thematic-model-20261124/LOCAL-BENCHMARK.json',JSON.stringify(benchmark,null,2));
 await db.exec("set role anon");await assert.rejects(db.query('select * from ui_read_thematic_relevance'),/permission denied/);await db.exec('reset role');
 await assert.rejects(db.exec(readFileSync('supabase/manual_migrations/thematic_read_model_cutover.sql','utf8')),/requires explicit approval/);
 await db.exec('rollback');
 await db.exec("set psp.client_read_boundary_cutover='B_C_THEMATIC_VERIFIED_AND_APPROVED'");
 await db.exec(readFileSync('supabase/manual_migrations/thematic_read_model_cutover.sql','utf8'));
 await db.exec("set role authenticated;set request.jwt.claim.email='allowed@example.test'");
 await assert.rejects(db.query('select * from client_relevance'),/permission denied/);
 assert.equal((await db.query('select * from ui_read_psp_amendments order by id limit 2')).rows.length,2);
 await db.exec('reset role');
 // Local rehearsal for the retired objects only. Keep the fixture schema intact.
 const protectedRows=()=>db.query(`select 'versions' as kind,to_jsonb(v) as row from psp_document_versions v
  union all select 'amendments',to_jsonb(a) from psp_amendments a
  union all select 'alerts',to_jsonb(a) from monitor_alerts a order by 1,2`);
 const beforeRetirement=(await protectedRows()).rows;
 await db.exec('begin');
 try {
  await db.exec(`drop view public.ui_read_client_relevance restrict;
   drop table public.client_relevance restrict;
   drop table public.client_rules restrict;`);
  assert.deepEqual((await protectedRows()).rows,beforeRetirement);
  await db.exec("set local role authenticated;set local request.jwt.claim.email='allowed@example.test'");
  assert.deepEqual((await db.query('select entity_id,regulatory_level from ui_read_thematic_relevance order by entity_id')).rows,levels);
  assert.deepEqual((await db.query('select extracted_text from ui_read_psp_document_versions')).rows.map(r=>r.extracted_text).filter(text=>text?.includes('ClientAlpha')),official.map(r=>r.extracted_text).filter(text=>text?.includes('ClientAlpha')));
 } finally {
  await db.exec('rollback');
 }
 console.log('PASS thematic views, immutable source conservation, source names, structured privacy, unknown != none, idempotence');
 return benchmark;
}
