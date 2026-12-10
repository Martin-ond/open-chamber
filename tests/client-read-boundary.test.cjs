const test=require('node:test'),assert=require('node:assert/strict'),fs=require('fs');
const {readPath,readViews,publicData}=require('../app/relevance-ui.js');
test('Every protected source uses the existing REST projection with no raw fallback',()=>{
 for(const [source,view]of Object.entries(readViews)){
  const u=new URL(readPath('/rest/v1/'+source+'?select=id&order=id&offset=3&limit=500'),'http://local');assert.equal(u.pathname,'/rest/v1/'+view);assert.equal(u.searchParams.get('offset'),'3');assert.equal(u.searchParams.get('limit'),'500');
 }
 assert.throws(()=>readPath('/rest/v1/client_rules?select=*'),/Unsupported legislative read/);
 assert.equal(readPath('/auth/v1/user'),'/auth/v1/user');assert.throws(()=>readPath('/rest/v1/unknown?select=*'),/Unsupported legislative read/);
});
test('Calendar embeddings preserve aliases but use only the safe agenda relation',()=>{
 const u=new URL(readPath('/rest/v1/events?select=*,agenda_items(*),items:agenda_items(id,title)&event_date=gte.2026-11-23'),'http://local');
 assert.equal(u.searchParams.get('select'),'*,agenda_items:ui_read_agenda_items(*),items:ui_read_agenda_items(id,title)');assert.equal(u.searchParams.get('event_date'),'gte.2026-11-23');
 assert.throws(()=>readPath('/rest/v1/client_relevance?select=*'),/Unsupported legislative read/);
 const c=new URL(readPath('/rest/v1/thematic_relevance?select=*&order=entity_type,entity_id'),'http://local');assert.equal(c.searchParams.get('order'),'entity_type,entity_id');
 assert.equal(c.searchParams.get('select'),'entity_type,entity_id,regulatory_level,reason');
 const decoded=publicData([{entity_type:'event',entity_id:'e',regulatory_level:'unverified',reason:'Incomplete evidence'}],'/rest/v1/thematic_relevance?select=*');assert.equal(decoded[0].score,null);assert.equal(decoded[0].level,null);
});
test('Versioned SQL and transport agree on the complete projection contract',()=>{
 const sql=fs.readFileSync('supabase/migrations/20261123170000_client_read_boundary.sql','utf8');
 const views=[...sql.matchAll(/create or replace view public\.(ui_read_\w+)/g)].map(x=>x[1]);assert.deepEqual(views.filter(x=>x!=='ui_read_client_relevance').sort(),Object.values(readViews).filter(x=>x!=='ui_read_thematic_relevance').sort());
 const thematic=fs.readFileSync('supabase/manual_migrations/thematic_read_model_prepare.sql','utf8');
 assert.match(thematic,/create or replace view public\.ui_read_thematic_relevance/);
 assert(!thematic.includes('public.client_rules'));
 assert.equal((sql.match(/security_barrier=true,security_invoker=false/g)||[]).length,18);
 assert.equal((sql.match(/where (?:c.enabled and )?\(select monitoring_private.allowed\(\)\)/g)||[]).length,18);
 assert(!/\b(?:update|insert into|delete from|truncate)\b/i.test(sql));
});

test('Ordinary migrations prepare views only; cutover is an explicitly acknowledged manual operation',()=>{
 const prepare='supabase/migrations/20261123170000_client_read_boundary.sql';
 const cutover='supabase/manual_migrations/20261123170100_client_read_boundary_cutover.sql';
 const a=fs.readFileSync(prepare,'utf8'),d=fs.readFileSync(cutover,'utf8');
 assert(!/^revoke select(?:\(| on)/mi.test(a),'Phase A must preserve all raw SELECT grants');
 assert.deepEqual(fs.readdirSync('supabase/migrations').filter(f=>/^20261123170/.test(f)),['20261123170000_client_read_boundary.sql']);
 assert.equal((d.match(/^revoke select on public\./gm)||[]).length,19);
 assert.equal((d.match(/^revoke select\(/gm)||[]).length,19);
 assert(d.indexOf("current_setting('psp.client_read_boundary_cutover'")<d.indexOf('revoke select on'));
 assert.match(d,/B_C_VERIFIED_AND_APPROVED/);assert.match(d,/has_any_column_privilege/);assert.match(d,/pg_has_role/);
 assert(!/^grant /mi.test(d));assert(!/create (?:table|function|view)/i.test(d));
 for(const f of fs.readdirSync('.github/workflows'))assert(!fs.readFileSync('.github/workflows/'+f,'utf8').includes(cutover),'No workflow may automatically apply phase D');
 for(const f of ['supabase/rollbacks/20261123170000_client_read_boundary_prepare.sql','supabase/rollbacks/20261123170100_client_read_boundary_cutover.sql'])assert(!/^grant /mi.test(fs.readFileSync(f,'utf8')),'Rollback must never restore raw SELECT');
 assert(!/^revoke select/mi.test(fs.readFileSync('supabase/rollbacks/20261123170000_client_read_boundary_prepare.sql','utf8')));
 assert.match(fs.readFileSync('supabase/DEPLOYMENT-PLAN.md','utf8'),/manual_migrations\/20261123170100_client_read_boundary_cutover\.sql/);
});
