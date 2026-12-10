// Real-size parser regression: no production data, no whole-file string.
import {mkdtempSync,openSync,writeSync,closeSync,statSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {spoolBackup} from '../scripts/stream-backup.mjs';
const folder=mkdtempSync(join(tmpdir(),'psp-capacity-')),file=join(folder,'application.json');
let spool;
try{
 const fd=openSync(file,'wx'),expected=createHash('sha256');
 writeSync(fd,'{"format_version":1,"tables":{"sample":[');
 for(let i=0;i<544;i++){
  const row=JSON.stringify({id:String(i),source_metadata:{audit:'x'.repeat(1024*1024),text:'český \\ " text',n:i}});
  writeSync(fd,(i?',':'')+row);expected.update(row+'\n');
 }
 writeSync(fd,']},"schema_version":1}');closeSync(fd);
 const bytes=statSync(file).size;assert.ok(bytes>=567880225);
 spool=await spoolBackup(file,folder);const digest=expected.digest('hex');
 for(let pass=0;pass<2;pass++){
  const actual=createHash('sha256');let count=0;
  for await(const row of spool.backup.tables.sample.read()){
   assert.equal(row.id,String(count++));actual.update(JSON.stringify(row)+'\n');
  }
  assert.equal(count,544);assert.equal(actual.digest('hex'),digest);
 }
 console.log(JSON.stringify({bytes,rows:544,heapLimitMB:192,passes:2}));
}finally{spool?.close();rmSync(folder,{recursive:true,force:true})}
