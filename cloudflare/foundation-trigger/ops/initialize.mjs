// One-off Wrangler remote preview ONLY. Never deploy this entrypoint.
// No GitHub credential or dispatch: the deployed DO only arms future slots.
// Remote Wrangler rewrites localhost to this account's preview host and supplies
// cf-workers-preview-token. Cloudflare validates that session before invoking us.
// Host matching is an additional routing guard, not a substitute for that auth.
import {prepareSyncSlots} from '../src/engine.mjs';
export default {
 async fetch(request,env){
  const url=new URL(request.url);
  if(request.method!=='POST'||url.pathname!=='/initialize'||
     url.origin!=='https://psp-slot-initialization-preview.ond-martin22.workers.dev'){
   console.log(JSON.stringify({event:'initializer_request_rejected',hostname:url.hostname,method:request.method}));
   return new Response('Not found',{status:404});
  }
  return Response.json(await prepareSyncSlots(env));
 }
};
