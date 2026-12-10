import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {SlotEngine,futureSyncSlots,prepareSyncSlots,syncSlotFor} from '../src/engine.mjs';
import initializer from '../ops/initialize.mjs';

test('one-off initializer only arms through existing production binding; no public production endpoint',async()=>{
 const calls=[],env={PSP_SYNC_MODE:'regular',SLOTS:{idFromName:x=>x,get:id=>({arm:async(slot,time)=>{
  calls.push({id,slot,time});return {state:'scheduled'};
 }})}};
 const origin='https://psp-slot-initialization-preview.ond-martin22.workers.dev';
 for(const url of ['https://public.example/initialize','http://localhost/initialize',
  origin+'/other',origin.replace('https:','http:')+'/initialize',
  origin.replace('ond-martin22','other-account')+'/initialize'])
  assert.equal((await initializer.fetch(new Request(url,{method:'POST'}),env)).status,404);
 assert.equal((await initializer.fetch(new Request('http://localhost/initialize'),env)).status,404);
 assert.equal(calls.length,0);
 const response=await initializer.fetch(new Request(origin+'/initialize',{method:'POST'}),env);
 assert.equal(response.status,200);assert.ok(calls.length>=1);
 for(const row of calls){assert.equal(row.id,row.slot);assert.ok(row.time>Date.now());}
 const config=JSON.parse(readFileSync(new URL('../ops/initialize.jsonc',import.meta.url),'utf8'));
 assert.equal(config.durable_objects.bindings[0].script_name,'open-chamber-review-trigger');
 assert.equal(config.vars.PSP_SYNC_MODE,'disabled');
 assert.equal(config.triggers,undefined);assert.equal(config.migrations,undefined);
});

function fixture(){
 let now=Date.parse('2026-10-11T06:20:00Z'),state,alarm=null;
 const requests=[],storage={get:async()=>structuredClone(state),put:async(k,v)=>{state=structuredClone(v);},
  setAlarm:async t=>{alarm=t;},deleteAlarm:async()=>{alarm=null;},transaction:async fn=>fn(storage)};
 const fetcher=async(url,opts)=>{requests.push({url,opts});return Response.json(url.includes('/dispatches')?{workflow_run_id:123}:
  url.includes('/runs/123')?{id:123,event:'workflow_dispatch',head_branch:'main',path:'.github/workflows/sync.yml',
   display_title:`PSP sync [${state.slot}]`,status:'completed',conclusion:'success'}:{workflow_runs:[]});};
 const make=()=>new SlotEngine(storage,'fake',{clock:()=>now,fetcher,log:()=>{}});
 return {make,storage,requests,setNow:t=>{now=t;},state:()=>state,alarm:()=>alarm,posts:()=>requests.filter(r=>r.opts.method==='POST')};
}

test('Prague future slots cover both DST transitions without fixed 12-hour arithmetic',()=>{
 for(const [now,expected] of [
  ['2026-03-28T18:20:00Z',['2026-03-29T05:15:00Z','2026-03-29T11:15:00Z','2026-03-29T17:15:00Z']],
  ['2026-10-24T18:20:00Z',['2026-10-25T06:15:00Z','2026-10-25T12:15:00Z','2026-10-25T18:15:00Z']],
  ['2026-10-11T06:20:00Z',['2026-10-11T11:15:00Z','2026-10-11T17:15:00Z','2026-10-12T05:15:00Z']]]){
  const slots=futureSyncSlots(Date.parse(now));
  assert.deepEqual(slots.map(s=>new Date(s.time).toISOString()),expected.map(t=>new Date(t).toISOString()));
  assert.equal(new Set(slots.map(s=>s.slot)).size,3);
 }
});

test('future alarm persists without dispatch; early/redelivered alarm and restart dispatch at most once',async()=>{
 const f=fixture(),{slot,time}=futureSyncSlots(Date.parse('2026-10-11T06:20:00Z'))[0];
 await f.make().arm(slot,time);assert.equal(f.state().state,'scheduled');assert.equal(f.alarm(),time);
 await f.make().arm(slot,time);await f.make().step();assert.equal(f.requests.length,0);
 f.setNow(time+35000);await f.make().step();assert.equal(f.posts().length,1);
 assert.equal(f.state().attemptedAt,time+35000);assert.equal(f.state().checks,0);
 assert.equal(JSON.parse(f.posts()[0].opts.body).inputs.scheduler_slot,slot);
 assert.equal(JSON.parse(f.posts()[0].opts.body).inputs.mode,'collect-lite');
 await f.make().step();await f.make().step();assert.equal(f.posts().length,1);
 assert.equal(f.state().state,'success');assert.equal(f.alarm(),null);
});

test('preparation re-delivery never overwrites an existing observation alarm or receipt',async()=>{
 const f=fixture(),now=Date.parse('2026-10-11T06:20:00Z'),{slot,time}=futureSyncSlots(now)[0];
 await f.make().arm(slot,time);
 await f.storage.put('state',{...f.state(),state:'observing',attempts:1,runId:123});
 await f.storage.setAlarm(time+60000);
 await f.make().arm(slot,time);assert.equal(f.alarm(),time+60000);assert.equal(f.state().runId,123);
 await assert.rejects(()=>f.make().arm('wrong',time),/invalid_future/);
 assert.equal(f.requests.length,0);
});

test('late alarm is explicit missed slot, never a catch-up dispatch',async()=>{
 const f=fixture(),{slot,time}=futureSyncSlots(Date.parse('2026-10-11T06:20:00Z'))[0];
 await f.make().arm(slot,time);f.setNow(time+2*3600000);await f.make().step();
 assert.equal(f.state().reason,'missed_sync_slot');assert.equal(f.requests.length,0);
});

test('two-hour observation clock starts at dispatch, not at overnight arming',async()=>{
 const f=fixture(),{slot,time}=futureSyncSlots(Date.parse('2026-10-11T06:20:00Z'))[0];
 await f.make().arm(slot,time);f.setNow(time);await f.make().step();
 assert.equal(f.state().state,'observing');
 f.setNow(time+2*3600000);await f.make().step();assert.equal(f.state().reason,'observation_limit');
 assert.equal(f.posts().length,1);
});

test('separate PSP objects; one preparation failure does not prevent the other slot',async()=>{
 const calls=[],env={PSP_SYNC_MODE:'regular',SLOTS:{idFromName:s=>s,get:slot=>({arm:async(s,t)=>{
  calls.push({slot:s,time:t});if(slot.includes('T1915'))throw Error('storage failure');return {state:'scheduled'};
 }})}};
 await assert.rejects(()=>prepareSyncSlots(env,Date.parse('2026-10-11T06:20Z')),/preparation_failed/);
 assert.equal(calls.length,3);assert.equal(new Set(calls.map(s=>s.slot)).size,3);
 assert.ok(calls.every(s=>syncSlotFor(s.time,'regular',s.time)===s.slot));
 env.PSP_SYNC_MODE='disabled';assert.deepEqual(await prepareSyncSlots(env),[]);
});

test('Foundation handler registers dispatch and preparation independently; direct PSP cron is ignored',async()=>{
 const src=readFileSync(new URL('../src/worker.mjs',import.meta.url),'utf8');
 const handlerCode=src.slice(src.indexOf('export default ')).replace('export default ','return ');
 const now=Date.parse('2026-10-11T06:20Z'),tasks=[],calls=[];
 const handler=new Function('slotFor','prepareSyncSlots','Date',handlerCode)(
  (time,mode)=>mode==='regular'&&time===now?'foundation-slot':null,
  async()=>{calls.push('prepare');throw Error('prepare failure');},{now:()=>now});
 const env={MODE:'regular',SLOTS:{idFromName:s=>s,get:()=>({start:async()=>{calls.push('foundation');return {};}})}};
 await handler.scheduled({scheduledTime:now},env,{waitUntil:p=>tasks.push(p)});
 const results=await Promise.allSettled(tasks);
 assert.deepEqual(calls,['foundation','prepare']);assert.equal(results[0].status,'fulfilled');assert.equal(results[1].status,'rejected');
 calls.length=0;await handler.scheduled({scheduledTime:now-65*60000},env,{waitUntil:()=>assert.fail('direct PSP cron')});
 assert.deepEqual(calls,[]);
 const config=JSON.parse(readFileSync(new URL('../wrangler.jsonc',import.meta.url),'utf8'));
 assert.deepEqual(config.triggers.crons,[]);
});
