import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {existsSync} from 'node:fs';
import {PGlite} from '@electric-sql/pglite';
const db=new PGlite();
try {
 await db.exec(`create schema monitoring_private;create table monitoring_private.sync_lease(expires_at timestamptz);
 create table psp_processing_jobs(id text,state text);create table psp_amendments(id text primary key,case_id text,source_metadata jsonb,submitted_on date);
 create table psp_cases(id text,lifecycle text,source_metadata jsonb);
 insert into psp_amendments values ('pn','case','{"outcomes":[{"verified":true}],"result_checks":{"committee":{"state":"VERIFIED RESULT","source_inventory_complete":true,"source_review_complete":true}}}','2026-01-01');`);
 const before=(await db.query('select source_metadata from psp_amendments')).rows[0].source_metadata;
 const inventories=Object.fromEntries(['committee','plenary'].map(venue=>[venue,{state:'unknown',case_id:'case',amendment_id:'pn',venue}]));
 const python=existsSync('.tools/python/python.exe')?'.tools/python/python.exe':'python3';
 const sql=execFileSync(python,['-X','utf8','-B','-c',"import sys,json;sys.path.insert(0,'.');from scripts.prepare_inventory_observations import sql;print(sql(json.load(sys.stdin),'2026-09-28'))"],{input:JSON.stringify([{id:'pn',inventories}]),encoding:'utf8'});
 await db.exec(sql);
 const after=(await db.query('select source_metadata from psp_amendments')).rows[0].source_metadata;
 assert.deepEqual(after.outcomes,before.outcomes);
 assert.equal(after.result_checks.committee.state,'VERIFIED RESULT');
 assert.equal(after.result_checks.committee.source_review_complete,false);
 assert.equal(after.result_check_audit['metadata-inventory-committee'].previous_source_review_complete,true);
 assert.equal(after.result_checks.plenary.state,undefined);
 assert.equal(after.result_checks.plenary.result_source_inventory.state,'unknown');
 await assert.rejects(db.exec(sql),/Inventory exists/);await db.exec('rollback');
 await db.exec(`insert into psp_cases values ('future-case','open','{"lifecycle":{"state_id":"1109"},"registry_history":[{"to_state":"guarantor"}]}');
 insert into psp_amendments values ('future-pn','future-case','{"result_checks":{"plenary":{"state":"PENDING PROCESSING"}}}','2026-01-01');`);
 const instant=(await db.query('select now()::text as at')).rows[0].at;
 const evidence={venue:'plenary',amendment_id:'future-pn',fact:'phase_not_started',verified:true,
  source_url:'https://www.psp.cz/eknih/cdrom/opendata/tisky.zip',rule:'completed_second_reading_current_guarantor_no_third_reading',
  registry_state_id:'1109',history:[{to_state:'guarantor'}],as_of:instant};
 const futureInventories=Object.fromEntries(['committee','plenary'].map(venue=>[venue,{state:'unknown',case_id:'future-case',amendment_id:'future-pn',venue}]));
 const futureSQL=execFileSync(python,['-X','utf8','-B','-c',"import sys,json;sys.path.insert(0,'.');from scripts.prepare_inventory_observations import sql;print(sql(json.load(sys.stdin),'2026-09-28'))"],{input:JSON.stringify([{id:'future-pn',inventories:futureInventories,future_phases:{plenary:evidence}}]),encoding:'utf8'});
 await db.exec(futureSQL);
 const future=(await db.query("select source_metadata from psp_amendments where id='future-pn'")).rows[0].source_metadata;
 assert.equal(future.result_checks.plenary.state,'NOT YET DECIDED');
 assert.equal(future.result_check_audit['metadata-future-plenary'].previous.state,'PENDING PROCESSING');
 assert.equal(future.result_checks.plenary.result_source_inventory.state,'unknown');
 console.log('PASS inventory observation is additive, unknown not a phase result, previous results preserved, replay rejected');
} finally {await db.close();}
