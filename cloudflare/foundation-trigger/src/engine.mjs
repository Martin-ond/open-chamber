const ROOT='https://api.github.com/repos/example-org/open-chamber';
const WORKFLOWS={foundation:'foundation.yml',sync:'sync.yml'};
const TERMINAL=new Set(['success','failure','unknown','blocked']);
export const MAX_CHECKS=60;
export function slotFor(time,mode,verifyAt,now=Date.now()) {
  if(!Number.isFinite(time)||time>now+60000||now-time>2*3600000)return null;
  // Cloudflare scheduledTime can contain seconds (observed 11:42:51).
  // Cron and deduplication operate on UTC minutes, not exact millisecond epochs.
  const minute=Math.floor(time/60000)*60000;
  const d=new Date(minute);
  if(mode==='verify'){
    if(minute!==Date.parse(verifyAt))return null;
  }else if(mode!=='regular'||d.getUTCMinutes()!==20||![6,18].includes(d.getUTCHours()))return null;
  return `${mode}-${d.toISOString().slice(0,16).replace(/[-:]/g,'')}Z`;
}

// Candidate UTC hours cover both CET and CEST; only Prague wall-clock slots
// dispatch. Identity is independent of duplicate cron delivery and UTC offset.
export function syncSlotFor(time,mode,now=Date.now(),verifyAt="") {
  if(mode!=='regular'||!Number.isFinite(time)||time>now+60000||now-time>2*3600000)return null;
  const minute=Math.floor(time/60000)*60000;
  if(verifyAt&&minute===Date.parse(verifyAt))
    return `sync-verify-${new Date(minute).toISOString()}`;
  const parts=Object.fromEntries(new Intl.DateTimeFormat('en-GB',{timeZone:'Europe/Prague',
    year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'})
    .formatToParts(new Date(time)).map(p=>[p.type,p.value]));
  if(parts.minute!=='15'||!['07','13','19'].includes(parts.hour))return null;
  return `sync-${parts.year}${parts.month}${parts.day}T${parts.hour}15-Europe_Prague`;
}

// Enumerate UTC candidates and validate Prague wall time, including DST days.
// Each preparation arms the next Prague daily slots. Each Foundation
// delivery repeats this idempotent preparation; there is no recurring PSP cron.
export function futureSyncSlots(now) {
  if(!Number.isFinite(now))throw new Error('invalid_planning_time');
  const slots=[];
  const hour=3600000;
  for(let time=Math.floor(now/hour)*hour+15*60000;time<=now+24*hour;time+=hour){
    if(time<=now)continue;
    const slot=syncSlotFor(time,'regular',time);
    if(slot)slots.push({slot,time});
  }
  return slots;
}

export async function prepareSyncSlots(env,now=Date.now()) {
  if(env.PSP_SYNC_MODE!=='regular')return [];
  // Independent objects: never overwrite Foundation's observation alarm.
  const results=await Promise.allSettled(futureSyncSlots(now).map(async({slot,time})=>{
    const result=await env.SLOTS.get(env.SLOTS.idFromName(slot)).arm(slot,time);
    console.log(JSON.stringify({event:'psp_slot_prepared',slot,scheduled_time:time,state:result.state}));
    return {slot,time,state:result.state};
  }));
  if(results.some(r=>r.status==='rejected'))throw new Error('psp_slot_preparation_failed');
  return results.map(r=>r.value);
}

// I/O is injected for tests. Only GitHub Actions metadata is fetched. Token is
// never stored, returned, logged, or passed to a redirect/other host.
export class SlotEngine {
  constructor(storage,token,{fetcher=(...args)=>fetch(...args),clock=Date.now,log=x=>console.log(JSON.stringify(x))}={}){
    Object.assign(this,{storage,token,fetcher,clock,log});
  }
  async save(s){await this.storage.put('state',s);this.log({slot:s.slot,state:s.state,attempts:s.attempts,
    target:s.target??'foundation',run_id:s.runId??null,scheduled_time:s.time,dispatch_at:s.attemptedAt??null,
    github_created_at:s.githubCreatedAt??null,github_started_at:s.githubStartedAt??null,github_updated_at:s.githubUpdatedAt??null,http_status:s.httpStatus??null,reason:s.reason??null,checks:s.checks});}
  async end(s,state,reason){s.state=state;s.reason=reason;s.finishedAt=this.clock();await this.save(s);await this.storage.deleteAlarm();return s;}
  async request(path,body){
    let stage='headers';
    try{
      const response=await this.fetcher(path,{method:body?'POST':'GET',redirect:'manual',
        headers:{Authorization:`Bearer ${this.token}`,Accept:'application/vnd.github+json',
          'X-GitHub-Api-Version':'2026-03-10','User-Agent':'psp-foundation-cloud-trigger',
          ...(body?{'Content-Type':'application/json'}:{})},
        ...(body?{body:JSON.stringify(body)}:{}),signal:AbortSignal.timeout(8000)});
      stage='body';
      const text=await response.text();let data=null;
      if(text){try{data=JSON.parse(text);}catch{/* sanitized schema validation below */}}
      return {status:response.status,data};
    }catch(error){
      const kind=['TimeoutError','AbortError','TypeError'].includes(error?.name)?error.name:'network_error';
      return {status:null,data:null,errorKind:`${stage}_${kind}`};
    }
  }
  async start(slot,time,target='foundation'){
    if(!Object.hasOwn(WORKFLOWS,target))throw new Error('unsupported_workflow');
    let s=await this.storage.get('state');
    if(s){
      if((s.target??'foundation')!==target)throw new Error('slot_workflow_mismatch');
      return s; // Duplicate delivery never resets or retries a slot.
    }
    s={slot,time,target,state:'pending',attempts:0,checks:0,createdAt:this.clock()};
    await this.storage.setAlarm(this.clock()+60000);
    await this.save(s);
    return this.step();
  }
  async arm(slot,time){
    const now=this.clock();
    if(!futureSyncSlots(now).some(x=>x.slot===slot&&x.time===time))throw new Error('invalid_future_sync_slot');
    let s=await this.storage.get('state');
    if(s){
      if(s.slot!==slot||s.time!==time||s.target!=='sync')throw new Error('slot_identity_mismatch');
      // Re-delivery must not reset dispatch or overwrite observation alarms.
      if(s.state==='scheduled')await this.storage.setAlarm(time);
      return s;
    }
    s={slot,time,target:'sync',state:'scheduled',attempts:0,checks:0,createdAt:now,armedAt:now};
    await this.storage.transaction(async tx=>{
      await tx.put('state',s);
      await tx.setAlarm(time);
    });
    this.log({event:'psp_slot_armed',slot,scheduled_time:time,armed_at:now});
    return s;
  }
  async step(){
    const s=await this.storage.get('state');
    if(!s||TERMINAL.has(s.state)){await this.storage.deleteAlarm();return s;}
    const target=s.target??'foundation';
    if(!Object.hasOwn(WORKFLOWS,target))return this.end(s,'blocked','unsupported_workflow');
    if(s.state==='scheduled'){
      if(target!=='sync'||syncSlotFor(s.time,'regular',s.time)!==s.slot)
        return this.end(s,'blocked','invalid_scheduled_slot');
      if(this.clock()<s.time){await this.storage.setAlarm(s.time);return s;}
      if(this.clock()-s.time>=2*3600000)return this.end(s,'blocked','missed_sync_slot');
      s.state='pending';s.createdAt=this.clock();s.alarmDeliveredAt=this.clock();
      await this.save(s);
      this.log({event:'psp_alarm_fired',slot:s.slot,scheduled_time:s.time,alarm_delivered_at:s.alarmDeliveredAt});
    }
    const workflow=WORKFLOWS[target],workflowUrl=`${ROOT}/actions/workflows/${workflow}`;
    if(!this.token)return this.end(s,'blocked','credential_missing');
    const observedSince=s.armedAt!==undefined?(s.attemptedAt??s.time):s.createdAt;
    if(s.checks>=MAX_CHECKS||this.clock()-observedSince>=2*3600000)return this.end(s,'unknown','observation_limit');
    s.checks++;
    // Arm next observation before network I/O, including process termination.
    await this.storage.setAlarm(this.clock()+60000);await this.save(s);
    if(s.runId){
      const r=await this.request(`${ROOT}/actions/runs/${s.runId}`);s.httpStatus=r.status;
      if(r.status!==200){
        if([401,403,404].includes(r.status))return this.end(s,'blocked','run_read_denied');
        await this.save(s);return s;
      }
      const run=r.data;
      if(run?.id!==s.runId||run.event!=='workflow_dispatch'||run.head_branch!=='main'||run.path!==`.github/workflows/${workflow}`
        ||(target==='sync'&&run.display_title!==`PSP sync [${s.slot}]`))
        return this.end(s,'unknown','run_identity_mismatch');
      s.githubStatus=run.status;s.conclusion=run.conclusion;
      s.githubCreatedAt=run.created_at;s.githubStartedAt=run.run_started_at;s.githubUpdatedAt=run.updated_at;
      if(run.status==='completed')return this.end(s,run.conclusion==='success'?'success':'failure','github_run_finished');
      await this.save(s);return s;
    }
    const r=await this.request(`${workflowUrl}/runs?branch=main&per_page=100`);s.httpStatus=r.status;
    if(r.status!==200){
      if([401,403,404].includes(r.status))return this.end(s,'blocked','history_read_denied');
      s.reason=r.errorKind?`history_${r.errorKind}`:'history_http_error';
      await this.save(s);return s;
    }
    if(!Array.isArray(r.data?.workflow_runs))return this.end(s,'unknown','invalid_history');
    const runs=r.data.workflow_runs;
    if(s.attempts){
      // Foundation has no correlation input; a sync slot title is not a returned run ID.
      // Without the API's returned run ID, history is evidence, not certainty:
      // a simultaneous human dispatch cannot be attributed unambiguously.
      s.candidateRunIds=runs.filter(x=>x.event==='workflow_dispatch'&&x.head_branch==='main'
        &&!s.beforeIds.includes(x.id)&&Date.parse(x.created_at)>=s.attemptedAt-1000).map(x=>x.id);
      s.reason=s.candidateRunIds.length?'unattributed_dispatch_candidates':'awaiting_dispatch_evidence';
      if(s.candidateRunIds.length||this.clock()-s.attemptedAt>=30*60000)
        return this.end(s,'unknown',s.reason);
      await this.save(s);return s; // NEVER POST again, even if no run found.
    }
    if(runs.some(x=>x.status!=='completed')){s.reason=`existing_${target}_run`;await this.save(s);return s;}
    s.beforeIds=runs.map(x=>x.id);s.attempts=1;s.attemptedAt=this.clock();s.state='dispatch_reserved';
    if(s.armedAt!==undefined)s.checks=0;
    // Durable reservation BEFORE POST. A crash may omit one run, never repeat it.
    await this.save(s);
    const hour=/^sync-\d{8}T(07|13|19)15-Europe_Prague$/.exec(s.slot)?.[1];
    const mode=hour==='07'?'collect':hour?'collect-lite':'normal';
    const inputs={mode,scheduler_slot:s.slot,...(hour==='07'?{with_pn_content:true}:{})};
    const dispatch=await this.request(`${workflowUrl}/dispatches`,target==='sync'?{ref:'main',inputs}:{ref:'main'});
    s.httpStatus=dispatch.status;s.dispatchHttpStatus=dispatch.status;
    if([400,401,403,404,422].includes(dispatch.status))return this.end(s,'blocked','dispatch_rejected');
    if(dispatch.status===200&&Number.isSafeInteger(dispatch.data?.workflow_run_id)&&dispatch.data.workflow_run_id>0){
      s.runId=dispatch.data.workflow_run_id;s.state='observing';s.reason='dispatch_accepted';
    }else{s.state='reconciling';s.reason='dispatch_uncertain';}
    await this.save(s);return s;
  }
}
