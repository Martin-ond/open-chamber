import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {SlotEngine,slotFor,syncSlotFor,MAX_CHECKS} from '../src/engine.mjs';
const time=Date.parse('2026-09-25T06:20:00Z');
const run={id:123,event:'workflow_dispatch',head_branch:'main',path:'.github/workflows/foundation.yml',status:'completed',conclusion:'success'};
class Storage {
  state=undefined;alarm=null;
  async get(){return structuredClone(this.state);}
  async put(k,v){this.state=structuredClone(v);}
  async setAlarm(t){this.alarm=t;}
  async deleteAlarm(){this.alarm=null;}
}
function fixture(responses,token='fake-test-only'){
 const storage=new Storage(),requests=[],logs=[];let now=time;
 const fetcher=async(url,opts)=>{
  requests.push({url,opts});
  const next=responses.shift();assert.ok(next,'unexpected extra HTTP request');
  if(next instanceof Error)throw next;
  return new Response(next.body===undefined?null:JSON.stringify(next.body),{status:next.status??200});
 };
 const make=()=>new SlotEngine(storage,token,{fetcher,clock:()=>now,log:x=>logs.push(x)});
 return {storage,requests,logs,make,advance:n=>{now+=n;},posts:()=>requests.filter(x=>x.opts.method==='POST')};
}
const empty={body:{workflow_runs:[]}},accepted={body:{workflow_run_id:123}};
test('slots use UTC and accept only two target times; verification allows exactly one time',()=>{
 assert.equal(slotFor(time,'regular','',time),'regular-20260925T0620Z');
 assert.ok(slotFor(time+12*3600000,'regular','',time+12*3600000));
 assert.equal(slotFor(time+60000,'regular','',time+60000),null);
 assert.equal(slotFor(time,'disabled','',time),null);
 assert.equal(slotFor(time,'regular','',time+3*3600000),null);
 assert.ok(slotFor(time,'verify',new Date(time).toISOString(),time));
 assert.equal(slotFor(time+60000,'verify',new Date(time).toISOString(),time+60000),null);
});
test('Cloudflare seconds resolve to the same UTC minute without broadening verification',()=>{
 const scheduled=Date.parse('2026-09-25T11:42:51Z');
 const target='2026-09-25T11:42:00Z';
 assert.equal(slotFor(scheduled,'verify',target,scheduled),'verify-20260925T1142Z');
 assert.equal(slotFor(scheduled+8999,'verify',target,scheduled+8999),'verify-20260925T1142Z');
 assert.equal(slotFor(scheduled+9000,'verify',target,scheduled+9000),null);
 assert.equal(slotFor(time+59999,'regular','',time+59999),'regular-20260925T0620Z');
 assert.equal(slotFor(time+60000,'regular','',time+60000),null);
});
test('one durable dispatch; restart and cron redelivery cannot repeat; run ID verified',async()=>{
 const f=fixture([empty,accepted,{body:run}]);const e=f.make();
 await e.start('slot',time);assert.equal(f.posts().length,1);
 assert.deepEqual(JSON.parse(f.posts()[0].opts.body),{ref:'main'});
 assert.equal(f.storage.state.runId,123);
 await f.make().start('slot',time);assert.equal(f.posts().length,1);
 await f.make().step();assert.equal(f.storage.state.state,'success');assert.equal(f.storage.alarm,null);
 await f.make().step();assert.equal(f.requests.length,3);
 assert.ok(f.requests.every(x=>x.url.startsWith('https://api.github.com/repos/example-org/open-chamber/')));
 assert.ok(f.requests.every(x=>x.opts.redirect==='manual'));
 assert.ok(!JSON.stringify([f.storage.state,f.logs]).includes('fake-test-only'));
});
test('existing queued foundation run defers safely',async()=>{
 const f=fixture([{body:{workflow_runs:[{id:1,status:'queued'}]}},empty,accepted]);const e=f.make();
 await e.start('slot',time);assert.equal(f.posts().length,0);
 await e.step();assert.equal(f.posts().length,1);
});
for(const response of [{status:204},{status:500},new Error('contains fake-test-only')])
test(`uncertain response ${response.status??'timeout'} reconciles but never reposts`,async()=>{
 const f=fixture([empty,response,empty,{body:{workflow_runs:[{...run,created_at:new Date(time).toISOString()}]}}]);
 await f.make().start('slot',time);await f.make().step();await f.make().step();
 assert.equal(f.posts().length,1);assert.equal(f.storage.state.state,'unknown');
 assert.deepEqual(f.storage.state.candidateRunIds,[123]);assert.equal(f.storage.state.runId,undefined);
 assert.ok(!JSON.stringify(f.logs).includes('fake-test-only'));
});
test('reservation survives crash immediately before POST; only reads after restart',async()=>{
 const f=fixture([empty]);
 f.storage.state={slot:'slot',time,createdAt:time,attemptedAt:time,attempts:1,checks:1,state:'dispatch_reserved',beforeIds:[]};
 await f.make().step();assert.equal(f.posts().length,0);assert.equal(f.storage.state.attempts,1);
});
test('failed GitHub execution terminal, no retry loop',async()=>{
 const f=fixture([empty,accepted,{body:{...run,conclusion:'failure'}}]);
 await f.make().start('slot',time);await f.make().step();await f.make().step();
 assert.equal(f.storage.state.state,'failure');assert.equal(f.posts().length,1);assert.equal(f.storage.alarm,null);
});
for(const status of [401,403,404,422])test(`dispatch ${status} is terminal`,async()=>{
 const f=fixture([empty,{status}]);await f.make().start('slot',time);await f.make().step();
 assert.equal(f.storage.state.state,'blocked');assert.equal(f.posts().length,1);
});
test('invalid history cannot be treated as empty',async()=>{
 const f=fixture([{body:{message:'invalid'}}]);await f.make().start('slot',time);
 assert.equal(f.storage.state.state,'unknown');assert.equal(f.posts().length,0);
});
test('missing token never makes a request',async()=>{
 const f=fixture([],null);await f.make().start('slot',time);
 assert.equal(f.storage.state.state,'blocked');assert.equal(f.requests.length,0);
});
test('network diagnostics expose only safe error kind, never message or token',async()=>{
 const error=new Error('fake-test-only credential must not leak');error.name='TimeoutError';
 const f=fixture([error]);await f.make().start('slot',time);
 assert.equal(f.storage.state.reason,'history_headers_TimeoutError');
 assert.equal(f.posts().length,0);
 assert.ok(!JSON.stringify([f.logs,f.storage.state]).includes('fake-test-only'));
});
test('observation limits stop alarms and all requests',async()=>{
 const f=fixture([empty,accepted]);await f.make().start('slot',time);
 f.storage.state.checks=MAX_CHECKS;await f.make().step();assert.equal(f.storage.state.state,'unknown');
 assert.equal(f.requests.length,2);assert.equal(f.storage.alarm,null);
});
test('30 minute ambiguous dispatch window expires without another POST',async()=>{
 const f=fixture([empty,{status:204},empty]);await f.make().start('slot',time);f.advance(31*60000);
 await f.make().step();assert.equal(f.storage.state.state,'unknown');assert.equal(f.posts().length,1);
});
test('unexpected run identity cannot be reported as our success',async()=>{
 const f=fixture([empty,accepted,{body:{...run,head_branch:'other'}}]);
 await f.make().start('slot',time);await f.make().step();assert.equal(f.storage.state.state,'unknown');
});
test('review configuration ships with cron and dispatch disabled while retaining the Durable Object',()=>{
 const config=JSON.parse(readFileSync(new URL('../wrangler.jsonc',import.meta.url),'utf8'));
 assert.deepEqual(config.triggers.crons,[]);
 assert.equal(config.vars.PSP_SYNC_MODE,'disabled');
 assert.equal(config.workers_dev,false);assert.equal(config.preview_urls,false);assert.equal(config.vars.MODE,'disabled');
 assert.deepEqual(config.migrations[0].new_sqlite_classes,['FoundationSlot']);
 assert.deepEqual(Object.keys(config.vars).sort(),['MODE','PSP_SYNC_MODE','VERIFY_AT']);
 assert.ok(!JSON.stringify(config).toLowerCase().includes('supabase'));
});

test('Prague morning/evening slots follow CET/CEST, including both DST transitions',()=>{
 for(const [day,utcHour] of [['2026-01-15',6],['2026-03-28',6],['2026-03-29',5],['2026-07-15',5],['2026-10-24',5],['2026-10-25',6],['2026-12-15',6]]){
  for(const hour of [utcHour,utcHour+12]){
   const t=Date.parse(`${day}T${String(hour).padStart(2,'0')}:15:00Z`);
   const expected=`sync-${day.replaceAll('-','')}T${hour<12?'07':'19'}15-Europe_Prague`;
   assert.equal(syncSlotFor(t,'regular',t),expected);
   assert.equal(syncSlotFor(t+59000,'regular',t+59000),expected);
   assert.equal(syncSlotFor(t+60000,'regular',t+60000),null);
   assert.equal(syncSlotFor(t+(utcHour===5?1:-1)*3600000,'regular',t+(utcHour===5?1:-1)*3600000),null);
   assert.equal(syncSlotFor(t,'disabled',t),null);
   assert.equal(syncSlotFor(t,'regular',t+3*3600000),null);
   assert.equal(syncSlotFor(t,'regular',t-120000),null);
  }
 }
});

test('exactly three Prague dispatch slots per day for the entire year',()=>{
 for(let day=Date.parse('2026-01-01T00:00:00Z');day<Date.parse('2027-01-01T00:00:00Z');day+=86400000){
  const slots=Array.from({length:24},(_,h)=>syncSlotFor(day+h*3600000+15*60000,'regular',day+h*3600000+15*60000)).filter(Boolean);
  assert.equal(new Set(slots).size,3,new Date(day).toISOString());
 }
});

const syncSlot='sync-20261011T0715-Europe_Prague';
const syncRun={...run,path:'.github/workflows/sync.yml',display_title:`PSP sync [${syncSlot}]`,
 created_at:'2026-10-11T05:15:03Z',run_started_at:'2026-10-11T05:15:04Z',updated_at:'2026-10-11T05:20:00Z'};
test('morning dispatch has isolated workflow identity, durable slot, collect mode and accurate terminal result',async()=>{
 const f=fixture([empty,accepted,{body:syncRun}]);
 await f.make().start(syncSlot,time,'sync');
 assert.ok(f.requests[0].url.includes('/workflows/sync.yml/runs'));
 assert.ok(f.posts()[0].url.endsWith('/workflows/sync.yml/dispatches'));
 assert.deepEqual(JSON.parse(f.posts()[0].opts.body),{ref:'main',inputs:{mode:'collect',scheduler_slot:syncSlot,with_pn_content:true}});
 await f.make().start(syncSlot,time,'sync');
 await f.make().step();await f.make().step();
 assert.equal(f.posts().length,1);assert.equal(f.storage.state.state,'success');
 assert.equal(f.storage.state.githubCreatedAt,syncRun.created_at);
 assert.equal(f.storage.state.githubUpdatedAt,syncRun.updated_at);
 await assert.rejects(f.make().start(syncSlot,time,'foundation'),/slot_workflow_mismatch/);
});
test('sync failure is terminal, never claimed as success or redispatched',async()=>{
 const f=fixture([empty,accepted,{body:{...syncRun,conclusion:'failure'}}]);
 await f.make().start(syncSlot,time,'sync');await f.make().step();await f.make().step();
 assert.equal(f.storage.state.state,'failure');assert.equal(f.posts().length,1);
 assert.equal(f.storage.alarm,null);
});
test('uncertain sync dispatch is not retried, even when a matching title appears',async()=>{
 const f=fixture([empty,{status:204},{body:{workflow_runs:[{...syncRun,created_at:new Date(time).toISOString()}]}}]);
 await f.make().start(syncSlot,time,'sync');await f.make().step();
 assert.equal(f.storage.state.state,'unknown');assert.equal(f.posts().length,1);
});
for(const patch of [{path:'.github/workflows/foundation.yml'},{head_branch:'other'},{display_title:'PSP sync [wrong-slot]'}])
test(`sync rejects wrong workflow/branch/slot: ${JSON.stringify(patch)}`,async()=>{
 const f=fixture([empty,accepted,{body:{...syncRun,...patch}}]);
 await f.make().start(syncSlot,time,'sync');await f.make().step();
 assert.equal(f.storage.state.state,'unknown');
});
test('pre-existing foundation durable states resume unchanged; unsupported targets fail closed',async()=>{
 const f=fixture([{body:run}]);
 f.storage.state={slot:'regular-old',time,createdAt:time,state:'observing',attempts:1,checks:1,runId:123};
 await f.make().step();assert.equal(f.storage.state.state,'success');
 const bad=fixture([]);await assert.rejects(bad.make().start('bad',time,'other'),/unsupported_workflow/);
 assert.equal(bad.requests.length,0);
});

test('cutover workflow fences delayed daily schedule and disabled Cloudflare dispatch while preserving watchdog/manual',()=>{
 const yaml=readFileSync(new URL('../../../.github/workflows/sync.yml',import.meta.url),'utf8');
 assert.ok(!yaml.includes("cron: '15 5,17 * * *'"));
 assert.ok(yaml.includes("cron: '45 5 * * 0'"));
 const expression=yaml.match(/    if: >-\r?\n([\s\S]*?)    runs-on:/)[1];
 const allowed=Function('github','inputs','vars',`return (${expression})`);
 const install={OPEN_CHAMBER_OPERATIONS_ENABLED:'true',OPEN_CHAMBER_INSTALLATION_REPOSITORY_ID:'123456789'};
 const cloud={...install,PSP_SYNC_ENABLED:'false',PSP_SYNC_SCHEDULER:'cloudflare'};
 const legacy={...install,PSP_SYNC_ENABLED:'true',PSP_SYNC_SCHEDULER:''};
 const disabled={...install,PSP_SYNC_ENABLED:'false',PSP_SYNC_SCHEDULER:''};
 const gh={ref:'refs/heads/main',repository_id:install.OPEN_CHAMBER_INSTALLATION_REPOSITORY_ID};
 const scheduled=cron=>({...gh,event_name:'schedule',event:{schedule:cron}});
 const dispatch={...gh,event_name:'workflow_dispatch'};
 const branchDispatch={...dispatch,ref:'refs/heads/feature'};
 assert.equal(allowed(branchDispatch,{scheduler_slot:syncSlot},cloud),false);
 assert.equal(allowed(branchDispatch,{scheduler_slot:''},disabled),false);
 for(const vars of [cloud,legacy,disabled])assert.equal(allowed(scheduled('15 5,17 * * *'),{},vars),false);
 assert.equal(allowed(dispatch,{scheduler_slot:syncSlot},cloud),true);
 assert.equal(allowed(dispatch,{scheduler_slot:syncSlot},legacy),false);
 assert.equal(allowed(dispatch,{scheduler_slot:syncSlot},disabled),false);
 assert.equal(allowed(dispatch,{scheduler_slot:''},disabled),true);
 assert.equal(allowed(scheduled('45 5 * * 0'),{},cloud),true);
 assert.equal(allowed(scheduled('45 5 * * 0'),{},legacy),true);
 assert.equal(allowed(scheduled('45 5 * * 0'),{},disabled),false);
 assert.equal(allowed(dispatch,{scheduler_slot:syncSlot},{PSP_SYNC_SCHEDULER:'cloudflare'}),false);
 assert.equal(allowed({...dispatch,repository_id:'987654321'},{scheduler_slot:syncSlot},cloud),false);
});
test('persisting dispatch result failure never causes another POST after restart',async()=>{
 const f=fixture([empty,accepted,empty]);let failed=false;
 const put=f.storage.put.bind(f.storage);
 f.storage.put=async(k,v)=>{if(v.runId&&!failed){failed=true;throw new Error('simulated process/storage failure');}await put(k,v);};
 await assert.rejects(f.make().start('slot',time));
 assert.equal(f.storage.state.attempts,1);assert.equal(f.storage.state.runId,undefined);
 await f.make().step();assert.equal(f.posts().length,1);
});


test('explicit sync verification accepts exactly one UTC minute, keeps daily slots and rejects disabled/stale requests',()=>{
 const at='2026-10-11T06:15:00Z', t=Date.parse(at);
 assert.equal(syncSlotFor(t+35000,'regular',t+35000,at),'sync-verify-'+at.replace('Z','.000Z'));
 assert.equal(syncSlotFor(t+60000,'regular',t+60000,at),null);
 assert.equal(syncSlotFor(t,'disabled',t,at),null);
 assert.equal(syncSlotFor(t,'regular',t+7200001,at),null);
 assert.equal(syncSlotFor(t,'regular',t,'invalid'),null);
 const evening=Date.parse('2026-10-11T17:15:00Z');
 assert.equal(syncSlotFor(evening,'regular',evening,at),'sync-20261011T1915-Europe_Prague');
});
