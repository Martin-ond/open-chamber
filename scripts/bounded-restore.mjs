// Isolated database only. Bound transfers by rows AND UTF-8 bytes, never omit fields.
import {createHash} from 'node:crypto';
export const canonical=x=>Array.isArray(x)?x.map(canonical):x&&typeof x==='object'?Object.fromEntries(Object.keys(x).sort().map(k=>[k,canonical(x[k])])):x;
const hash=x=>createHash('sha256').update(JSON.stringify(canonical(x))).digest('hex');
const identifier=s=>{if(!/^[a-z_][a-z0-9_]*$/.test(s))throw Error('Invalid restore identifier');return '"'+s+'"'};
export function* batches(rows,{maxRows=32,maxBytes=2*1024*1024}={}){
 if(!Number.isInteger(maxRows)||maxRows<1||!Number.isInteger(maxBytes)||maxBytes<2)throw Error('Invalid restore budget');
 let batch=[],bytes=2;
 for(const row of rows){
  const json=JSON.stringify(row),size=Buffer.byteLength(json);
  if(batch.length&&(batch.length>=maxRows||bytes+1+size>maxBytes)){yield batch;batch=[];bytes=2}
  batch.push({row,json});bytes+=size+(batch.length>1?1:0);
  // A single oversized row is indivisible, isolated from every other row.
  if(bytes>=maxBytes){yield batch;batch=[];bytes=2}
 }
 if(batch.length)yield batch;
}
export async function restoreTable(db,table,rows,{progress=()=>{},...limits}={}){
 if(!Array.isArray(rows)&&!(rows&&Number.isInteger(rows.count)&&rows.count>=0&&typeof rows.read==='function'))throw Error('Missing rows');
 const read=()=>Array.isArray(rows)?rows:rows.read();
 const expectedCount=Array.isArray(rows)?rows.length:rows.count;
 const name='public.'+identifier(table);
 const keys=(await db.query(`select a.attname from pg_index i
  cross join lateral unnest(i.indkey) with ordinality k(attnum,n)
  join pg_attribute a on a.attrelid=i.indrelid and a.attnum=k.attnum
  where i.indrelid=$1::regclass and i.indisprimary order by k.n`,['public.'+table])).rows.map(x=>x.attname);
 if(!keys.length)throw Error('Restore requires primary identity');
 const identity=r=>JSON.stringify(keys.map(k=>{if(r[k]===null||r[k]===undefined)throw Error('Missing row identity');return r[k]}));
 const identities=new Set();
 await db.exec(`alter table ${name} disable trigger user`);
 let inserted=0,chunks=0;
 for await(const batch of streamBatches(read(),limits)){
  for(const {row} of batch){const id=identity(row);if(identities.has(id))throw Error('Duplicate backup identity');identities.add(id)}
  progress('insert',{completed:inserted,rows:batch.length});
  await db.query(`insert into ${name} overriding system value select * from jsonb_populate_recordset(null::${name},$1::jsonb)`,['['+batch.map(x=>x.json).join(',')+']']);
  inserted+=batch.length;chunks++;
 }
 await db.exec(`alter table ${name} enable trigger user`);
 progress('count',{completed:inserted});
 const count=Number((await db.query(`select count(*)::text n from ${name}`)).rows[0].n);
 if(count!==expectedCount)throw Error('Restored row count differs');
 const digests=[],verifiedIdentities=new Set();let verified=0;
 for await(const batch of streamBatches(read(),limits)){
  progress('compare',{completed:verified,rows:batch.length});
  const references=batch.map(({row})=>Object.fromEntries(keys.map(k=>[k,row[k]])));
  const restored=(await db.query(`select to_jsonb(t) row from ${name} t
   join jsonb_populate_recordset(null::${name},$1::jsonb) expected
   on ${keys.map(k=>`t.${identifier(k)}=expected.${identifier(k)}`).join(' and ')} limit $2`,[JSON.stringify(references),batch.length+1])).rows;
  const expected=new Map(batch.map(({row})=>[identity(row),hash(row)]));
  if(restored.length!==batch.length)throw Error('Restored identities differ');
  for(const {row} of restored){const id=identity(row),digest=hash(row);
   if(!identities.has(id)||verifiedIdentities.has(id))throw Error('Repeated or unexpected restored identity');
   verifiedIdentities.add(id);
   if(expected.get(id)!==digest)throw Error('Restored data differs');
   expected.delete(id);digests.push([id,digest]);
  }
  if(expected.size)throw Error('Incomplete restored identities');
  verified+=batch.length;
 }
 // Only compact identity/digest tuples are sorted, never whole table JSON.
 if(verified!==expectedCount||digests.length!==identities.size)throw Error('Incomplete restored rows');
 digests.sort((a,b)=>a[0]<b[0]?-1:a[0]>b[0]?1:0);
 const digest=createHash('sha256');for(const item of digests)digest.update(JSON.stringify(item)+'\n');
 progress('verified',{completed:verified});
 return {rows:verified,chunks,sha256:digest.digest('hex')};
}

async function* streamBatches(rows,{maxRows=32,maxBytes=2*1024*1024}={}){
 if(!Number.isInteger(maxRows)||maxRows<1||!Number.isInteger(maxBytes)||maxBytes<2)throw Error('Invalid restore budget');
 let batch=[],bytes=2;
 for await(const row of rows){
  const json=JSON.stringify(row),size=Buffer.byteLength(json);
  if(batch.length&&(batch.length>=maxRows||bytes+1+size>maxBytes)){yield batch;batch=[];bytes=2}
  batch.push({row,json});bytes+=size+(batch.length>1?1:0);
  if(bytes>=maxBytes){yield batch;batch=[];bytes=2}
 }
 if(batch.length)yield batch;
}
