import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';

// No secrets or external network: exercise native workerd fetch, not a Node mock.
const engine=readFileSync(new URL('../src/engine.mjs',import.meta.url),'utf8').replace(/^export /gm,'');
let calls=0;
const mf=new Miniflare(convertV4MiniflareOptions({modules:true,compatibilityDate:'2026-09-25',
outboundService:req=>{calls++;return req.url.endsWith('/redirect')
 ?new Response(null,{status:302,headers:{Location:'https://must-not-follow.test'}})
 :new Response(JSON.stringify({ok:true}));},script:engine+`
export default {async fetch(request){
 if(new URL(request.url).pathname==='/slots')return Response.json(
   ['2026-03-29T05:15:39Z','2026-03-29T06:15:39Z','2026-10-25T06:15:39Z','2026-10-25T05:15:39Z']
   .map(x=>syncSlotFor(Date.parse(x),'regular',Date.parse(x))));
 const engine=new SlotEngine({},'test-only');
 return Response.json(await engine.request('https://github.test'+new URL(request.url).pathname));
}};`}));
try {
 const slots=await (await mf.dispatchFetch('http://local.test/slots')).json();
 assert.deepEqual(slots,['sync-20260329T0715-Europe_Prague',null,'sync-20261025T0715-Europe_Prague',null]);
 const result=await (await mf.dispatchFetch('http://local.test')).json();
 assert.equal(result.status,200,JSON.stringify(result));
 assert.deepEqual(result.data,{ok:true});
 const redirect=await (await mf.dispatchFetch('http://local.test/redirect')).json();
 assert.equal(redirect.status,302);
 assert.equal(calls,2,'redirect must not issue another outbound request');
 console.log('PASS native workerd fetch receiver regression (no external network)');
} finally {await mf.dispose();}

// Exercise the actual SQLite-backed DO and its production RPC serialization.
const worker=readFileSync(new URL('../src/worker.mjs',import.meta.url),'utf8')
 .replace("import {SlotEngine,slotFor,prepareSyncSlots} from './engine.mjs';",'')
 .split('export default {')[0]
 .replace('  async alarm(){',`  async inspect(){return {state:await this.ctx.storage.get('state'),alarm:await this.ctx.storage.getAlarm()};}
  async testEarlyAlarm(){return this.alarm();}
  async alarm(){`);
const alarms=new Miniflare(convertV4MiniflareOptions({modules:true,compatibilityDate:'2026-09-25',
 durableObjects:{SLOTS:{className:'FoundationSlot',useSQLite:true}},bindings:{PSP_SYNC_MODE:'regular',MODE:'regular'},
 outboundService:()=>{throw new Error('Arming must never contact GitHub');},
 script:worker+engine+`
 export default {async fetch(request,env){
  const slots=futureSyncSlots(Date.now());
  const results=await Promise.all(slots.map(async({slot,time})=>{
   const stub=env.SLOTS.get(env.SLOTS.idFromName(slot));
   await Promise.all([stub.arm(slot,time),stub.arm(slot,time)]);
   await stub.testEarlyAlarm(); // early delivery must preserve the future alarm
   return {slot,time,...await stub.inspect()};
  }));
  return Response.json(results);
 }};`}));
try {
 const results=await (await alarms.dispatchFetch('http://local.test')).json();
 assert.ok(results.length>=1);
 for(const row of results){
  assert.equal(row.state.state,'scheduled');assert.equal(row.state.slot,row.slot);
  assert.equal(row.alarm,row.time);assert.equal(row.state.attemptedAt,undefined);
 }
 console.log('PASS native SQLite DO transactional alarm, duplicate RPC and early delivery');
} finally {await alarms.dispose();}
