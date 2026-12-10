// Isolated restoration only. No network client or production connection.
import {PGlite} from '@electric-sql/pglite';
import {readFileSync,writeFileSync,existsSync,createReadStream,unlinkSync} from 'node:fs';
import {resolve,join} from 'node:path';
import {createHash} from 'node:crypto';
import {canonical,restoreTable} from './bounded-restore.mjs';
import {spoolBackup} from './stream-backup.mjs';

const folder=resolve(process.argv[2]||'.backups/daily');
const tables=['events','allowed_users','category_rules','agenda_items',
 'legislative_prints','amendments','committee_documents','event_watch_state',
 'monitor_alerts','people','item_annotations','item_people','sync_runs'];
// JSON object keys have no dependency semantics (the exporter sorts them).
const foundationRestoreOrder=['psp_cases','psp_documents','psp_document_versions','psp_amendments',
 'psp_parliamentary_events','psp_event_cases','psp_event_documents','psp_source_references',
 'psp_source_links','psp_coverage_scopes','psp_coverage_checks','psp_processing_jobs'];
const fileHash=async file=>{const h=createHash('sha256');for await(const chunk of createReadStream(file))h.update(chunk);return h.digest('hex')};
const check=(condition,message)=>{if(!condition)throw Error(message)};
let db,spooled,stage='manifest';
try{
 if(existsSync(join(folder,'verification.json')))unlinkSync(join(folder,'verification.json'));
 const manifest=JSON.parse(readFileSync(join(folder,'manifest.json'),'utf8'));
 for(const name of ['application.json','schema.sql','migration.sql'])
  check(await fileHash(join(folder,name))===manifest[name],'Checksum mismatch');
 spooled=await spoolBackup(join(folder,'application.json'),folder);
 const backup=spooled.backup;
 check([1,2].includes(backup.format_version)&&backup.schema_version===1,'Unsupported format');
 if(backup.format_version===1)tables.push('client_rules','client_relevance');
 const foundation=backup.foundation_schema;
 const bundledConfig=join(folder,'config/foundation-schema.json');
 if(existsSync(bundledConfig)){
  const config=JSON.parse(readFileSync(bundledConfig,'utf8'));
  const attachments=JSON.parse(readFileSync(join(folder,'migration-attachments.json'),'utf8'));
  const expected=config.migrations.map(name=>'foundation-migrations/'+name);
  check(Object.keys(attachments).sort().join()===expected.sort().join(),'Incorrect migration attachments');
  for(const name of expected){
   check(createHash('sha256').update(readFileSync(join(folder,name))).digest('hex')===attachments[name],'Attachment checksum mismatch');
   if(foundation)check(attachments[name]===manifest[name.split('/')[1]],'Attachment differs from restore SQL');
  }
 }
 if(foundation){
  const bundled=join(folder,'config/foundation-schema.json');
  const supported=JSON.parse(readFileSync(existsSync(bundled)?bundled:'config/foundation-schema.json','utf8'));
  check(foundation.version===supported.version&&JSON.stringify(canonical(foundation.tables))===JSON.stringify(canonical(supported.tables)), 'Unsupported foundation schema');
  check(Array.isArray(foundation.migrations)&&foundation.migrations.length>0&&foundation.migrations.length<=supported.migrations.length&&foundation.migrations.every((name,i)=>name===supported.migrations[i]),'Unsupported foundation migration chain');
  check(Object.keys(foundation.tables).sort().join()===foundationRestoreOrder.slice().sort().join(),'Unsupported foundation restore tables');
  tables.push(...foundationRestoreOrder);
  for(const name of foundation.migrations)
   check(createHash('sha256').update(readFileSync(join(folder,name))).digest('hex')===manifest[name],'Foundation checksum mismatch');
 }
 check(Object.keys(backup.tables).sort().join()===tables.slice().sort().join(),'Incorrect table scope');
 stage='schema';db=new PGlite();
 await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
 create schema auth;create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select null::uuid$$;
 create function auth.jwt() returns jsonb language sql stable as $$select '{}'::jsonb$$;
 grant usage on schema auth,public to anon,authenticated,service_role;
 grant execute on all functions in schema auth to anon,authenticated,service_role;`);
 await db.exec(readFileSync(join(folder,'schema.sql'),'utf8'));
 await db.exec(readFileSync(join(folder,'migration.sql'),'utf8'));
 if(foundation)for(const name of foundation.migrations)await db.exec(readFileSync(join(folder,name),'utf8'));
 // Placeholder IDs validate application FKs only; this does not restore Auth accounts.
 const users=new Set();
 for(const [table,key] of [['allowed_users','created_by'],['item_annotations','updated_by']])
  for await(const row of backup.tables[table].read())if(row[key])users.add(row[key]);
 for(const id of users)await db.query('insert into auth.users(id) values($1) on conflict do nothing',[id]);
 const counts={},tableVerification={};
 for(const table of tables){
  stage=table;
  check(backup.tables[table]&&Number.isInteger(backup.tables[table].count),'Missing rows');
  tableVerification[table]=await restoreTable(db,table,backup.tables[table],{
   progress:operation=>{stage=table+':'+operation}
  });
  counts[table]=tableVerification[table].rows;
  // Verified table is no longer needed. Keep only counts and compact hashes.
  delete backup.tables[table];
 }
 const report={verified_at:new Date().toISOString(),restore:'passed',restored_rows:counts,
  scope:backup.scope,auth_accounts_restored:false,source_consistency:backup.consistency,sha256:manifest,table_verification:tableVerification};
 writeFileSync(join(folder,'verification.json'),JSON.stringify(report,null,2)+'\n');
 console.log(JSON.stringify({restore:'passed',tables:tables.length,rows:Object.values(counts).reduce((a,b)=>a+b,0)}));
}catch(error){
 // Preserve call sites and SQLSTATE, never SQL, parameters, database detail or row values.
 const stack_frames=String(error.stack||'').split('\n').filter(line=>/^\s+at /.test(line));
 const sqlstate=/^[0-9A-Z]{5}$/.test(error.code||'')?error.code:undefined;
 const constraint=/^[a-z_][a-z0-9_]*$/.test(error.constraint||'')?error.constraint:undefined;
 console.error(JSON.stringify({restore:'failed',stage,error_type:error.name,sqlstate,constraint,stack_frames}));process.exitCode=1;
}finally{try{if(db)await db.close()}finally{spooled?.close()}}
