const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os');
const {createHash}=require('node:crypto'),{spawnSync}=require('node:child_process');

test('streamed export preserves rows/values and rejects incomplete, duplicated or malformed structure',async()=>{
 const {spoolBackup}=await import('../scripts/stream-backup.mjs');
 const folder=fs.mkdtempSync(path.join(os.tmpdir(),'psp-stream-test-')),file=path.join(folder,'application.json');
 const data=JSON.parse('{"format_version":1,"tables":{"sample":[{"id":"č\\n\\\"1","v":{"__proto__":{"x":1},"a":[null,true,false,1.25,-2,"[{}]\\\\"]}},{"id":"2","v":"'+'ž'.repeat(80000)+'"}],"empty":[]},"scope":"unchanged"}');
 try{
  fs.writeFileSync(file,JSON.stringify(data));const spool=await spoolBackup(file,folder);
  try{
   for(let pass=0;pass<2;pass++){
    const rows=[];for await(const row of spool.backup.tables.sample.read())rows.push(row);
    assert.deepEqual(rows,data.tables.sample);assert.equal(spool.backup.tables.sample.count,2);
   }
   assert.equal(spool.backup.tables.empty.count,0);assert.equal(spool.backup.scope,'unchanged');
  }finally{spool.close()}
  for(const text of [JSON.stringify(data).slice(0,-1),'{"tables":{"x":[],"x":[]}}','{"tables":{}}{}','{"tables":{"x":[null]}}','{"tables":{ "x": [ {"id":"1",} ] }}','{"tables":{},"tables":{}}']){
   fs.writeFileSync(file,text);await assert.rejects(spoolBackup(file,folder));
   assert.deepEqual(fs.readdirSync(folder),['application.json']);
  }
 }finally{fs.rmSync(folder,{recursive:true,force:true})}
});

test('streaming handles more than the failed 567880225-byte export under a bounded JS heap',()=>{
 const result=spawnSync(process.execPath,['--max-old-space-size=192','tests/backup-stream-capacity.mjs'],{encoding:'utf8',timeout:180000});
 assert.equal(result.status,0,result.stdout+result.stderr);
 const report=JSON.parse(result.stdout);assert.ok(report.bytes>=567880225);assert.equal(report.rows,544);
});

for(const foundationEnabled of [false,'empty',true])test(`daily archive restores annotations and identity IDs (foundation=${foundationEnabled}); corrupt bytes fail safely`,async()=>{
 const {PGlite}=await import('@electric-sql/pglite');const db=new PGlite();
 const folder=fs.mkdtempSync(path.join(os.tmpdir(),'psp-backup-test-'));
 try{
  await db.exec(`create role anon;create role authenticated;create role service_role bypassrls;
   create schema auth;create table auth.users(id uuid primary key);
   create function auth.uid() returns uuid language sql stable as $$select null::uuid$$;
   create function auth.jwt() returns jsonb language sql stable as $$select '{}'::jsonb$$;`);
  const schema=fs.readFileSync('supabase/production_schema_snapshot.sql','utf8');
  const migration=fs.readFileSync('supabase/migrations/20260917210807_safe_incremental_sync.sql','utf8');
  await db.exec(schema);await db.exec(migration);
  const foundation=JSON.parse(fs.readFileSync('config/foundation-schema.json','utf8'));
  if(foundationEnabled){
   for(const name of foundation.migrations)await db.exec(fs.readFileSync(path.join('supabase/migrations',name),'utf8'));
   if(foundationEnabled===true){
   const python=process.env.PSP_TEST_PYTHON||(fs.existsSync('.tools/python/python.exe')?path.resolve('.tools/python/python.exe'):'python3');
   const payload=spawnSync(python,['-c',`import sys,json
sys.path[:0]=['scraper','tests']
from content_scenario import scenario
print(json.dumps(scenario()))`],{encoding:'utf8'});
   assert.equal(payload.status,0,payload.stderr);
   const content=JSON.parse(payload.stdout);
   await db.query('select psp_apply_discovery($1::jsonb)',[JSON.stringify(content.initial)]);
   for(const step of content.steps){
    await db.query('select * from psp_claim_scoped_job($1,$2,$3)',[step.p_owner,[step.p_job],['discover_case','extract_document','interpret_document']]);
    await db.query('select psp_apply_processing_v2($1,$2,$3,$4)',[step.p_job,step.p_owner,JSON.stringify(step.p_payload),step.p_finish]);
   }
   await db.exec(`insert into psp_cases(id,period,print_no,title,psp_type,first_detected_at) values('case',10,'999','Title','bill',now());
    insert into psp_coverage_scopes(id,period,category,content_start,definition,first_detected_at) values('scope',10,'case','2026-09-01','{}',now());
    insert into psp_processing_jobs(id,scope_id,case_id,job_type,input_version,state,enqueued_at,available_at)
     values('job','scope','case','case_evidence','v1','blocked','2026-09-01',now());
    insert into psp_source_references(id,source_type,original_url,canonical_url,parser_version,first_detected_at)
     values('source','history','https://www.psp.cz/','https://www.psp.cz/','v1',now());
    insert into psp_source_links(id,source_id,case_id,relationship) values('link','source','case','lists');`);
   }
  }
  await db.exec(`insert into auth.users values('00000000-0000-0000-0000-000000000001');
   insert into events(id,title,event_date,source_url) values('e','Meeting','2026-09-23','https://www.psp.cz/');
   insert into agenda_items(id,event_id,title) values('a','e','Agenda');
   insert into item_annotations(item_id,note,updated_by) values('a','private-fixture-note','00000000-0000-0000-0000-000000000001');
   insert into sync_runs(status) values('success');`);
  const tables={};
  for(const {tablename} of (await db.query("select tablename from pg_tables where schemaname='public' order by tablename")).rows)
   tables[tablename]=(await db.query(`select to_jsonb(t) row from public.${tablename} t`)).rows.map(x=>x.row);
  const format=foundationEnabled===true?2:1, tableCount=(foundationEnabled?27:15)-(format===2?2:0);
  if(format===2){delete tables.client_rules;delete tables.client_relevance;}
  // The production exporter recursively sorts JSON keys. Insertion order is NOT restore order.
  const sorted=x=>Array.isArray(x)?x.map(sorted):x&&typeof x==='object'?Object.fromEntries(Object.keys(x).sort().map(k=>[k,sorted(x[k])])):x;
  fs.writeFileSync(path.join(folder,'application.json'),JSON.stringify(sorted({format_version:format,schema_version:1,tables,...(foundationEnabled?{foundation_schema:foundation}:{})})));
  fs.writeFileSync(path.join(folder,'schema.sql'),schema);fs.writeFileSync(path.join(folder,'migration.sql'),migration);
  const files=['application.json','schema.sql','migration.sql'];
  if(foundationEnabled)for(const name of foundation.migrations){fs.copyFileSync(path.join('supabase/migrations',name),path.join(folder,name));files.push(name)}
  const manifest=Object.fromEntries(files.map(n=>[n,createHash('sha256').update(fs.readFileSync(path.join(folder,n))).digest('hex')]));
  fs.writeFileSync(path.join(folder,'manifest.json'),JSON.stringify(manifest));
  const verify=()=>spawnSync(process.execPath,['scripts/verify-daily-backup.mjs',folder],{encoding:'utf8'});
  let result=verify();assert.equal(result.status,0,result.stdout+result.stderr);
  assert.equal(JSON.parse(fs.readFileSync(path.join(folder,'verification.json'))).restored_rows.item_annotations,1);
  if(foundationEnabled){
   const restored=JSON.parse(fs.readFileSync(path.join(folder,'verification.json'))).restored_rows;
   assert.equal(restored.psp_processing_jobs,foundationEnabled===true?36:0);assert.equal(restored.psp_source_links,foundationEnabled===true?97:0);
   assert.equal(restored.psp_coverage_checks,foundationEnabled===true?9:0);
   assert.equal(restored.psp_amendments,foundationEnabled===true?18:0);
   assert.equal(restored.psp_document_versions,foundationEnabled===true?2:0);
   assert.equal(restored.psp_parliamentary_events,foundationEnabled===true?26:0);
   assert.equal(Object.keys(restored).length,tableCount);
  }
  const python=process.env.PSP_TEST_PYTHON||(fs.existsSync('.tools/python/python.exe')?path.resolve('.tools/python/python.exe'):'python3');
  const archive=path.join(folder,'application-backup.zip');
  const pack=()=>spawnSync(python,['scripts/package-backup.py',folder,archive],{encoding:'utf8'});
  result=pack();assert.equal(result.status,0,result.stdout+result.stderr);
  assert.equal(JSON.parse(result.stdout.split(/\r?\n/)[0]).tables,tableCount);
  const extracted=path.join(folder,'extracted');
  result=spawnSync(python,['-c','import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])',archive,extracted],{encoding:'utf8'});
  assert.equal(result.status,0,result.stderr);
  for(const name of foundation.migrations){
   const attachment=path.join(extracted,'foundation-migrations',name),bytes=fs.readFileSync(attachment);
   assert.deepEqual(bytes,fs.readFileSync(path.join('supabase/migrations',name)));
   fs.unlinkSync(attachment);
   result=spawnSync(process.execPath,['scripts/verify-daily-backup.mjs',extracted],{encoding:'utf8'});
   assert.notEqual(result.status,0,`Restore must reject missing attachment ${name}`);
   fs.writeFileSync(attachment,bytes);
  }
  if(process.env.PSP_TEST_ARTIFACT_DIR){
   fs.mkdirSync(process.env.PSP_TEST_ARTIFACT_DIR,{recursive:true});
   fs.copyFileSync(archive,path.join(process.env.PSP_TEST_ARTIFACT_DIR,foundationEnabled?'foundation.zip':'legacy.zip'));
  }
  fs.unlinkSync(archive);
  if(foundationEnabled===true){
   // Valid checksums but invalid FK data must fail and expose the safe restore diagnostic.
   const dataFile=path.join(folder,'application.json'),manifestFile=path.join(folder,'manifest.json');
   const originalData=fs.readFileSync(dataFile),originalManifest=fs.readFileSync(manifestFile);
   const invalid=JSON.parse(originalData);invalid.tables.psp_coverage_scopes=[];
   fs.writeFileSync(dataFile,JSON.stringify(invalid));
   const invalidManifest=JSON.parse(originalManifest);
   invalidManifest['application.json']=createHash('sha256').update(fs.readFileSync(dataFile)).digest('hex');
   fs.writeFileSync(manifestFile,JSON.stringify(invalidManifest));
   result=pack();assert.notEqual(result.status,0);assert.equal(fs.existsSync(archive),false);
   const diagnostic=result.stderr.split(/\r?\n/).filter(Boolean).map(JSON.parse).find(x=>x.restore==='failed');
   assert.equal(diagnostic.stage,'psp_coverage_checks:insert');assert.equal(diagnostic.sqlstate,'23503');
   assert.equal(diagnostic.constraint,'psp_coverage_checks_scope_id_fkey');assert.ok(diagnostic.stack_frames.length);
   assert.doesNotMatch(result.stdout+result.stderr,/private-fixture-note|Key \(scope_id\)|INSERT INTO/i);
   fs.writeFileSync(dataFile,originalData);fs.writeFileSync(manifestFile,originalManifest);
  }
  if(foundationEnabled)for(const name of foundation.migrations){
   const file=path.join(folder,name),bytes=fs.readFileSync(file);fs.unlinkSync(file);
   result=pack();assert.notEqual(result.status,0,`Packaging must reject missing ${name}`);
   assert.equal(fs.existsSync(archive),false);fs.writeFileSync(file,bytes);
  }
  fs.appendFileSync(path.join(folder,'application.json'),' ');
  result=verify();assert.notEqual(result.status,0);assert.doesNotMatch(result.stdout+result.stderr,/private-fixture-note/);
  assert.equal(fs.existsSync(path.join(folder,'verification.json')),false,'failed restore must not retain a stale success report');
  // Size boundaries are tested with integer inputs in test_backup_limits.py;
  // do not allocate an artificial 100 MB database/export just to test the guard.
 }finally{
  await db.close();
  if(path.dirname(path.resolve(folder))===path.resolve(os.tmpdir())&&path.basename(folder).startsWith('psp-backup-test-'))fs.rmSync(folder,{recursive:true});
 }
});

test('bounded restore respects UTF-8 size, singleton rows, identities, hashes and completeness',async()=>{
 const {PGlite}=await import('@electric-sql/pglite');
 const {batches,restoreTable}=await import('../scripts/bounded-restore.mjs');
 const rows=Array.from({length:64},(_,i)=>({id:`pn-${i}`,source_metadata:{result_check_audit:[{text:'ž'.repeat(16000),n:i}],missing:null}}));
 rows.push({id:'large-single-pn',source_metadata:{text:'x'.repeat(12*1024*1024)}});
 const limits={maxRows:8,maxBytes:128*1024};
 for(const b of batches(rows,limits)){
  assert.ok(b.length<=limits.maxRows);
  assert.ok(b.length===1||Buffer.byteLength('['+b.map(x=>x.json).join(',')+']')<=limits.maxBytes);
 }
 const db=new PGlite();
 try{
  await db.exec('create table sample(id text primary key, source_metadata jsonb not null)');
  const a=await restoreTable(db,'sample',rows,limits);assert.equal(a.rows,65);assert.ok(a.chunks>8);
  await db.exec('truncate sample');
  const b=await restoreTable(db,'sample',rows,{maxRows:16,maxBytes:1024*1024});assert.equal(a.sha256,b.sha256);
  await db.exec('truncate sample');
  const streamed={count:rows.length,read:async function*(){for(const row of rows)yield row}};
  const c=await restoreTable(db,'sample',streamed,limits);assert.equal(a.sha256,c.sha256);
  await db.exec('truncate sample');
  await assert.rejects(restoreTable(db,'sample',{...streamed,count:rows.length+1},limits),/row count differs/);
  await db.exec('truncate sample');
  let changed=false;
  const faulty={query:async(sql,args)=>{
   if(sql.startsWith('select count')&&!changed){changed=true;await db.exec("delete from sample where id='pn-2'")}
   return db.query(sql,args);
  },exec:sql=>db.exec(sql)};
  await assert.rejects(restoreTable(faulty,'sample',rows,limits),/row count differs/);
  await db.exec('truncate sample');changed=false;
  const corrupt={query:async(sql,args)=>{
   if(sql.startsWith('select count')&&!changed){changed=true;await db.exec("update sample set source_metadata='{}' where id='pn-3'")}
   return db.query(sql,args);
  },exec:sql=>db.exec(sql)};
  await assert.rejects(restoreTable(corrupt,'sample',rows,limits),/Restored data differs/);
  await db.exec('truncate sample');
  await assert.rejects(restoreTable(db,'sample',[rows[0],rows[0]]),/Duplicate backup identity/);
 }finally{await db.close()}
});

test('workflow uploads only the exact archive validated by packaging',()=>{
 const workflow=fs.readFileSync('.github/workflows/backup.yml','utf8');
 assert.match(workflow,/run: python scripts\/package-backup.py .backups\/daily .backups\/upload\/application-backup.zip/);
 assert.match(workflow,/path: .backups\/upload\/application-backup.zip\r?\n/);
 assert.doesNotMatch(workflow,/path: \|/);
});
