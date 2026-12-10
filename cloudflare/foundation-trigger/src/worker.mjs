import {DurableObject} from 'cloudflare:workers';
import {SlotEngine,slotFor,prepareSyncSlots} from './engine.mjs';

export class FoundationSlot extends DurableObject {
  constructor(ctx,env){super(ctx,env);this.engine=new SlotEngine(ctx.storage,env.GITHUB_TOKEN);this.serial=Promise.resolve();}
  enqueue(operation){
    const next=this.serial.then(operation);
    this.serial=next.catch(()=>{});
    return next;
  }
  async start(slot,time,target='foundation'){
    return this.enqueue(()=>this.engine.start(slot,time,target));
  }
  async arm(slot,time){
    if(this.env.PSP_SYNC_MODE!=='regular')throw new Error('sync_disabled');
    return this.enqueue(()=>this.engine.arm(slot,time));
  }
  async alarm(){
    const state=await this.ctx.storage.get('state');
    const mode=state?.target==='sync'?(this.env.PSP_SYNC_MODE??'disabled'):this.env.MODE;
    if(mode==='disabled'){await this.ctx.storage.deleteAlarm();return;}
    await this.enqueue(()=>this.engine.step());
  }
}
export default {
  async scheduled(event,env,ctx){
    const foundationSlot=slotFor(event.scheduledTime,env.MODE,env.VERIFY_AT);
    const slot=foundationSlot,target='foundation';
    if(!slot){console.log(JSON.stringify({event:'cron_ignored',mode:env.MODE}));return;}
    console.log(JSON.stringify({event:'cron_fired',slot,target,scheduled_time:event.scheduledTime}));
    const id=env.SLOTS.idFromName(slot);
    ctx.waitUntil(env.SLOTS.get(id).start(slot,event.scheduledTime,target));
    // Register separately: neither operation depends on the other's success.
    if(env.MODE==='regular')ctx.waitUntil(prepareSyncSlots(env));
  },
  fetch(){return new Response('Not found',{status:404});}
};
