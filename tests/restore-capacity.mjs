// Offline diagnostic only: synthetic evidence, no production connection or credentials.
// node tests/restore-capacity.mjs legacy|bounded
import {PGlite} from '@electric-sql/pglite';
import {restoreTable,canonical} from '../scripts/bounded-restore.mjs';
const mode=process.argv[2];
if(!['legacy','bounded'].includes(mode))throw Error('Explicit mode required');
const rows=Array.from({length:548},(_,i)=>({id:`synthetic-pn-${i}`,source_metadata:{result_check_audit:
 Array.from({length:16},(_,j)=>({id:j,previous:{source:'https://www.psp.cz/synthetic-test-only',text:('synthetic evidence '+i+' '+j+' ').padEnd(40500,'x')}}))}}));
const rawBytes=rows.reduce((n,r)=>n+Buffer.byteLength(JSON.stringify(r))+1,1);
const db=new PGlite();let stage='schema';const start=performance.now();
try{
 await db.exec('create table psp_amendments(id text primary key, source_metadata jsonb not null)');
 if(mode==='legacy'){
  stage='insert';console.log(JSON.stringify({mode,stage,rawBytes}));
  await db.query('insert into psp_amendments select * from jsonb_populate_recordset(null::psp_amendments,$1::jsonb)',[JSON.stringify(rows)]);
  stage='compare';console.log(JSON.stringify({mode,stage,seconds:(performance.now()-start)/1000}));
  const restored=(await db.query('select to_jsonb(t) row from psp_amendments t')).rows.map(x=>x.row);
  const key=a=>JSON.stringify(a.map(r=>JSON.stringify(canonical(r))).sort());
  if(key(rows)!==key(restored))throw Error('Mismatch');
 }else{
  const report=await restoreTable(db,'psp_amendments',rows,{progress:s=>{stage=s}});
  console.log(JSON.stringify({mode,report}));
 }
 console.log(JSON.stringify({mode,passed:true,rawBytes,seconds:(performance.now()-start)/1000}));
}catch(e){console.log(JSON.stringify({mode,passed:false,stage,code:e.code,rawBytes,seconds:(performance.now()-start)/1000}));process.exitCode=1}
finally{await db.close()}
