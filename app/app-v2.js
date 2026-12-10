const U=window.PSPUtils;
const C=window.PSP_CONFIG||{},A=document.querySelector('#app');
const workspace=C.FOUNDATION_UI===true?window.OCWorkspace?.create():null;
let tok=localStorage.getItem('pm_tok')||'',ref=localStorage.getItem('pm_ref')||'',exp=+localStorage.getItem('pm_exp')||0,email='';
const ARCHIVE_START='2026-09-01',todayISO=()=>U.dateKey();
function archiveMinimum(){return C.FOUNDATION_UI===true&&S.institution==='PSP'&&(S.view!=='calendar'||location.hash.startsWith('#foundation/print/'))?'':ARCHIVE_START;}
const defaultView=C.FOUNDATION_UI===true?'overview':'calendar';
const S={events:[],rels:[],prints:[],amends:[],alerts:[],days:7,from:todayISO(),type:'all',calendarGroup:'all',calendarType:'all',calendarWeekend:false,search:'',view:defaultView,institution:'PSP',relevantOnly:false,loading:false};
const E=s=>String(s??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
function save(x){const owner=sessionIdentity(x);if(readOwner&&owner!==readOwner){authGeneration++;load.version++;clearUserReads();}readOwner=owner;tok=x.access_token;ref=x.refresh_token||ref;exp=Date.now()+(+x.expires_in||3600)*1000;localStorage.setItem('pm_tok',tok);localStorage.setItem('pm_ref',ref);localStorage.setItem('pm_exp',exp)}
let refreshing=null,authGeneration=0;
const readCache=U.sessionReads(),sectionCache=new Map();
let readOwner=sessionIdentity({access_token:tok}),serviceBlockedUntil=0;
function sessionIdentity(session){if(session.user?.id)return session.user.id;try{if(typeof atob==='function')return JSON.parse(atob(session.access_token.split('.')[1].replace(/-/g,'+').replace(/_/g,'/'))).sub||session.access_token;}catch{}return session.access_token||'';}
function clearUserReads(){senateCache.clear();readCache.clear();sectionCache.clear();pendingLoads.clear();foundationUI?.reset();Object.assign(S,{events:[],rels:[],prints:[],amends:[],alerts:[],observations:[],health:null,loading:false,loadError:'',calendarAvailable:false,viewLoadedAt:0,refreshing:false,serviceError:''});}
function serviceError(status){const e=Error('HTTP '+status);e.status=status;return e;}
function readError(e){return e.status===402?'Datová služba je dočasně nedostupná (HTTP 402). Zkuste ji později; automatické opakování je pozastaveno.':e.message==='TIMEOUT'?'Služba neodpověděla včas. Načítání bylo ukončeno; můžete je zopakovat.':'Data se nepodařilo načíst. Zkontrolujte připojení a zkuste to znovu.';}
async function fetchJSON(url,options={}){
 const controller=typeof AbortController==='function'?new AbortController():null;let timer;
 const work=(async()=>{const response=await fetch(url,{...options,...(controller?{signal:controller.signal}:{})});let data={};
  if(response.ok||(response.headers?.get('content-type')||'').includes('application/json')){try{data=await response.json();}catch(e){if(response.ok)throw e;}}
  return {response,data};})();
 try{return typeof setTimeout==='function'?await Promise.race([work,new Promise((_,reject)=>{timer=setTimeout(()=>{controller?.abort();reject(Error('TIMEOUT'));},15000);})]):await work;}
 finally{if(timer)clearTimeout(timer);}
}
async function refresh(){if(refreshing)return refreshing;refreshing=refreshToken();try{return await refreshing}finally{refreshing=null}}
async function refreshToken(){if(!ref)return false;const generation=authGeneration;try{
 const {response:r,data:session}=await fetchJSON(C.SUPABASE_URL+'/auth/v1/token?grant_type=refresh_token',{method:'POST',headers:{apikey:C.SUPABASE_ANON_KEY,'Content-Type':'application/json'},body:JSON.stringify({refresh_token:ref})});
 if(r.status===402)throw serviceError(402);if(!r.ok)return false;if(generation!==authGeneration)return false;save(session);return true;
 }catch(e){if(e.status===402||e.message==='TIMEOUT')throw e;return false;}}
async function ok(){return tok&&Date.now()<exp-60000?true:refresh()}
async function uncachedRequest(p,range,generation,retried=false){
 const headers={apikey:C.SUPABASE_ANON_KEY,Authorization:'Bearer '+tok};if(range)headers.Range=range;
 const {response:r,data}=await fetchJSON(C.SUPABASE_URL+window.PSPRelevance.readPath(p),{headers});
 if(generation!==authGeneration)throw Error('AUTH');
 if(r.status===401&&!retried&&await refresh())return uncachedRequest(p,range,generation,true);
 if(r.status===401){logout();throw Error('AUTH');}
 if(r.status===402){serviceBlockedUntil=Date.now()+30000;throw serviceError(402);}
 if(!r.ok)throw serviceError(r.status);return window.PSPRelevance.publicData(data,p);
}
async function request(p,range){
 if(!await ok())throw Error('AUTH');const generation=authGeneration;
 return readCache.read(JSON.stringify([p,range||null]),()=>{
  if(Date.now()<serviceBlockedUntil)throw serviceError(402);
  return uncachedRequest(p,range,generation);
 });
}
async function api(p){return request(p)}
async function apiAll(p){let out=[],start=0;for(;;){let part=await request(p+'&offset='+start+'&limit=500');if(!part.length)return out;out.push(...part);start+=part.length}}
let authBusy=false;
function authError(data,status){
 const code=data?.code||data?.error_code||'';
 if(code==='over_email_send_rate_limit')return 'Limit odesílání e-mailů je vyčerpaný. Přihlaste se heslem, nebo zkuste odkaz později. Další klikání limit neobnoví.';
 if(status===402)return 'Datová služba je dočasně nedostupná (HTTP 402). Přihlášení nyní nelze ověřit. Zkuste to později.';
 if(status===429)return 'Příliš mnoho pokusů. Chvíli počkejte a zkuste to znovu.';
 if(['otp_disabled','signup_disabled','signups_not_allowed'].includes(code))return 'Pro tento e-mail nelze přihlášení odkazem použít. Zkontrolujte přesný e-mail svého povoleného účtu, případně se přihlaste heslem. Nové účty přidává správce.';
 if(code==='invalid_credentials')return 'E-mail nebo heslo není správné.';
 if(code==='email_not_confirmed')return 'E-mail účtu zatím není potvrzený. Obraťte se na správce.';
 if(code==='weak_password')return 'Heslo nesplňuje bezpečnostní požadavky. Použijte delší unikátní heslo.';
 if(code==='same_password')return 'Zadejte jiné heslo než současné.';
 if(['reauthentication_needed','reauthentication_not_valid','session_not_found','bad_jwt'].includes(code)||status===401)return 'Je potřeba čerstvé přihlášení. Přihlaste se znovu a změnu zopakujte.';
 return 'Požadavek se nepodařilo dokončit. Zkuste to později; pokud problém trvá, obraťte se na správce.';
}
async function authCall(path,body,method='POST',accessToken=''){
 const headers={apikey:C.SUPABASE_ANON_KEY,'Content-Type':'application/json'};
 if(accessToken)headers.Authorization='Bearer '+accessToken;
 return fetchJSON(C.SUPABASE_URL+'/auth/v1/'+path,{method,headers,body:JSON.stringify(body)});
}
function authMessage(message){const el=document.querySelector('#auth-message');if(el)el.textContent=message}
function authButtons(disabled){document.querySelectorAll('#login-form button').forEach(b=>b.disabled=disabled)}
function login(msg=''){
 A.innerHTML='<div class="login"><h1>Open Chamber</h1><p class="muted">Přihlášení do legislativního monitoringu</p><form id="login-form"><div class="field"><label for="em">E-mail účtu</label><input id="em" name="username" type="email" autocomplete="username" autocapitalize="none" spellcheck="false" inputmode="email" required value="'+E(email)+'"></div><div class="field"><label for="pw">Heslo</label><input id="pw" name="password" type="password" autocomplete="current-password" required></div><button class="btn active" id="sign-in" type="submit">Přihlásit se</button><details class="login-help"><summary>Nemám nebo nepamatuji si heslo</summary><p>Přihlaste se jednorázovým odkazem a v aplikaci zvolte „Heslo“. Pokud už máte aplikaci otevřenou na jiném zařízení, můžete heslo nastavit rovnou tam.</p><button class="btn" id="send" type="button">Poslat přihlašovací odkaz</button><p>Odkazy podléhají limitu odesílání e-mailů. Přístup je pouze pro účty povolené správcem.</p></details><p id="auth-message" class="statusline" role="status" aria-live="polite">'+E(msg)+'</p></form></div>';
 document.querySelector('#login-form').onsubmit=signInPassword;document.querySelector('#send').onclick=send;
}
async function signInPassword(ev){
 ev?.preventDefault();if(authBusy)return;
 const form=document.querySelector('#login-form');if(!form.reportValidity())return;
 email=document.querySelector('#em').value.trim().toLowerCase();const input=document.querySelector('#pw');let password=input.value;
 const generation=authGeneration;authBusy=true;authButtons(true);authMessage('Přihlašuji…');
 try{
   const {response,data}=await authCall('token?grant_type=password',{email,password});
   if(generation!==authGeneration)return;
   if(!response.ok){authMessage(authError(data,response.status));return;}
   if(!data.access_token||!data.refresh_token){authMessage('Server nevrátil platné přihlášení. Zkuste to později.');return;}
   save(data);await load();
 }catch{if(generation===authGeneration)authMessage('Přihlášení se nepodařilo kvůli připojení. Zkontrolujte internet a zkuste to znovu.');}
 finally{password='';input.value='';authBusy=false;authButtons(false);}
}
async function send(){
 if(authBusy)return;const input=document.querySelector('#em');if(!input.reportValidity())return;
 email=input.value.trim().toLowerCase();
 if(Date.now()<Number(localStorage.getItem('pm_email_retry_until')||0)){authMessage('Odkaz jste právě vyžádali. Počkejte alespoň minutu; při vyčerpaném e-mailovém limitu déle, nebo použijte heslo.');return;}
 const generation=authGeneration;authBusy=true;authButtons(true);authMessage('Odesílám odkaz…');
 localStorage.setItem('pm_email_retry_until',String(Date.now()+60000));
 try{
   const {response,data}=await authCall('otp?redirect_to='+encodeURIComponent(location.origin),{email,create_user:false});
   if(generation!==authGeneration)return;
   authMessage(response.ok?'Pokud je přihlášení pro tento účet dostupné, odkaz přijde do e-mailu. Otevřete jej na zařízení, kde se chcete přihlásit.':authError(data,response.status));
 }catch{if(generation===authGeneration)authMessage('Odkaz se nepodařilo vyžádat kvůli připojení. Zkontrolujte internet.');}
 finally{authBusy=false;authButtons(false);}
}
async function passwordSettings(){
 if(C.PREVIEW_READ_ONLY)return;
 try{if(!await ok())return login('Přihlášení vypršelo.');}catch(e){S.serviceError=readError(e);render();return;}closeModal();
 document.body.insertAdjacentHTML('beforeend','<div class="modalback"><div class="modal" role="dialog" aria-modal="true" aria-labelledby="password-title"><button class="btn close">Zavřít</button><h2 id="password-title">Nastavit heslo</h2><p>Stejným e-mailem a heslem se přihlásíte na počítači i telefonu bez posílání odkazu.</p><form id="password-form"><div class="field"><label for="new-password">Nové heslo (alespoň 12 znaků)</label><input id="new-password" type="password" autocomplete="new-password" minlength="12" required></div><div class="field"><label for="repeat-password">Zopakovat heslo</label><input id="repeat-password" type="password" autocomplete="new-password" minlength="12" required></div><button class="btn active" type="submit">Uložit heslo</button><p id="password-message" role="status" aria-live="polite"></p></form></div></div>');
 document.querySelector('.close').onclick=closeModal;
 document.querySelector('#password-form').onsubmit=updatePassword;
 document.onkeydown=ev=>{if(ev.key==='Escape')closeModal()};document.querySelector('#new-password').focus();
}
async function updatePassword(ev){
 ev.preventDefault();const form=ev.currentTarget;if(form.dataset.busy||!form.reportValidity())return;
 const first=form.querySelector('#new-password'),second=form.querySelector('#repeat-password'),message=form.querySelector('#password-message'),button=form.querySelector('button');
 if(first.value!==second.value){message.textContent='Hesla se neshodují.';return;}
 const generation=authGeneration;form.dataset.busy='true';button.disabled=true;message.textContent='Ukládám…';
 try{
   if(!await ok()||generation!==authGeneration){message.textContent='Přihlášení vypršelo. Přihlaste se znovu.';return;}
   const {response,data}=await authCall('user',{password:first.value},'PUT',tok);
   if(generation!==authGeneration)return;
   message.textContent=response.ok?'Heslo je uložené. Můžete se jím přihlásit i na telefonu.':authError(data,response.status);
   if(response.ok){first.value='';second.value='';}
 }catch{message.textContent='Uložení hesla se nepodařilo kvůli připojení. Zkuste to znovu.';}
 finally{delete form.dataset.busy;button.disabled=false;}
}

function d(s){return new Intl.DateTimeFormat('cs-CZ',{weekday:'short',day:'numeric',month:'numeric'}).format(new Date(s+'T12:00:00'))}
function rel(type,id){let best=null;for(let x of S.rels)if(x.entity_type===type&&x.entity_id===id&&(!best||(+x.score||0)>(+best.score||0)))best=x;return best||{level:'none',score:0,reason:''}}
function realItems(e){return U.activeItems(e)}
function items(e){return realItems(e)}
function aliasRel(type,ids){return ids.map(id=>rel(type,id)).sort((a,b)=>(+b.score||0)-(+a.score||0))[0]||rel(type,'')}
function agendaPrintKeys(event,item){
 const chamber=item.print_institution||event.institution,period=Number(item.print_period||event.period),number=String(item.print_no||'');
 if(chamber!==event.institution&&!item.print_period)return [];
 if(!/^\d+$/.test(number)||!Number.isInteger(period)||period<1)return [];
 if(chamber==='PSP')return ['psp:'+period+':print:'+number,'PSP:'+period+':'+number,...(period===10?['PSP:'+number]:[])];
 return chamber==='Senát'?['senat:'+period+':print:'+number]:[];
}
function calendarTitleRelevance(title,context){
 const topics=window.OCWorkspace.calendarTitleTopics(title);
 return topics.length?{score:0,topics:topics.map(topic=>({topic})),context}:null;
}
function itemRel(i,event){
 const own=aliasRel('agenda_item',i.source_item_ids||[i.id]);
 if(!workspace||!event)return own;
 if(own.topics?.length){
  return own.topics.every(topic=>topic.basis==='related')?{...own,context:'print'}:own;
 }
 const parent=aliasRel('print',agendaPrintKeys(event,i));
 if(parent.topics?.length)return {...parent,context:'print'};
 return calendarTitleRelevance(i.title,'item-title')||own;
}
function eventRel(e){
 const own=aliasRel('event',e.relevance_source_ids||e.source_ids||[e.id]);
 if(workspace&&own.topics?.length)return own;
 const items=realItems(e).map(i=>itemRel(i,e));
 if(workspace){
  // Committee and chamber names in regular meeting headings describe the organiser.
  const headingOnly=U.calendarKind(e).group==='parliamentary'&&/\b(?:schuze|schuzi|zasedani)\b/u.test(window.OCWorkspace.normalize(e.title));
  const named=headingOnly?null:calendarTitleRelevance(e.title,'event-title');
  const programme=items.filter(r=>r.topics?.length).sort((a,b)=>(+b.score||0)-(+a.score||0));
  if(named)return named;
  if(programme.length)return {...programme[0],context:'programme',topics:programme.flatMap(r=>r.topics)};
 }
 return [own,...items].sort((a,b)=>(+b.score||0)-(+a.score||0))[0];
}
function relevanceReason(r){
 if(['item-title','event-title','programme'].includes(r.context))return '';
 const first=r.topics?.[0],prefix=first?.topic+': ';
 const reason=first?.reason||'';
 const detail=reason.startsWith(prefix)?reason.slice(prefix.length):reason;
 return window.OCWorkspace.briefText(detail.split(' — tematický podklad')[0],205);
}
function topicNames(r){return [...new Set((r.topics||[]).map(x=>x.topic).filter(Boolean))].slice(0,3)}
function relevanceTopics(r){return topicNames(r).join(' · ')}
function calendarTopicTags(r){const topics=topicNames(r);return topics.length?'<span class="oc-calendar-topics">'+topics.map(topic=>'<span class="oc-calendar-topic">'+E(topic)+'</span>').join('')+'</span>':''}
function pf(e,i){
 const chamber=i.print_institution||e.institution;
 const period=i.print_period||(chamber===e.institution?e.period:null);
 const matches=S.prints.filter(x=>x.institution===chamber&&String(x.print_no)===String(i.print_no)&&(!workspace||period&&Number(x.period)===Number(period)));
 return matches.length===1?matches[0]:null;
}
function printByNo(n){return S.prints.find(x=>x.institution===S.institution&&String(x.print_no)===String(n))}
function af(e,i){
 const chamber=i.print_institution||e.institution,period=i.print_period||(chamber===e.institution?e.period:null);
 return S.amends.filter(x=>x.institution===chamber&&String(x.print_no)===String(i.print_no)&&(!workspace||period&&Number(x.period)===Number(period)));
}
function printLabel(p,n){let t=(p?.title||p?.summary||'').replace(/\s*[–-]?\s*\/sněmovní tisk\s+\d+\/?.*$/i,'').replace(/\s*[–-]\s*sněmovní tisk\s+\d+.*$/i,'').trim();return 'ST '+n+(t&&t.toLowerCase()!=='sněmovní tisk '+n?' · '+t:'')}
function guarantor(p){let t=p?.metadata?.page_text_excerpt||'',m=t.match(/navrhl\s+(.{2,100}?výbor)\s+jako\s+garanční/i);return m?m[1].replace(/^.*?navrhl\s+/i,'').trim():''}
function noiseEvent(e){let t=((e.title||'')+' '+(e.organ_name||'')).toLowerCase();return /\bse zúčastní\b|\bzúčastní se\b|účast poslance|účast poslankyně/.test(t)}
function visible(e){
 const chamber=workspace&&S.institution==='PSP'?(S.chamber||'all'):S.institution;
 if(e.status==='removed'||e.status==='inactive'||chamber!=='all'&&!U.institutionMatches(e.institution,chamber))return false;
 const relevance=eventRel(e);
 const topics=workspace?[...(relevance.topics||[]),...realItems(e).flatMap(item=>itemRel(item,e).topics||[])]:[];
 if(workspace&&!window.OCWorkspace.matches(workspace.topics(),topics.map(area=>area.topic)))return false;
 if(S.view==='calendar'&&(workspace||S.institution==='PSP')&&!U.calendarMatches(e,S.calendarGroup,S.calendarType))return false;
 if(!workspace&&S.institution==='Senát'&&S.view==='calendar'&&S.type!=='all'){const t=String(e.event_type||'');if(S.type==='committees'&&!/výbor|podvýbor|komise/i.test(t)||S.type==='plenary'&&!/plénum/i.test(t)||S.type==='events'&&/výbor|podvýbor|komise|plénum/i.test(t))return false;}
 if(S.relevantOnly&&(workspace?!topics.length:Number(relevance.score)<6))return false;
 const corpus=[...(e.source_records||[e]).flatMap(x=>[x.title,x.organ_name,x.event_type]),...realItems(e).flatMap(i=>[i.title,i.print_no,...(i.categories||[])])].join(' ').toLowerCase();
 return !S.search||corpus.includes(S.search.toLowerCase());
}
const pendingLoads=new Map();
async function calendarRelevance(events){
 const canonical=U.canonicalCalendar(events),ids=[...new Set([...events,...canonical].flatMap(e=>[
  e.id,...(e.relevance_source_ids||[]),...(e.source_ids||[]),
  ...(e.agenda_items||[]).flatMap(i=>[i.id,...(i.source_item_ids||[]),...agendaPrintKeys(e,i)])
 ]).filter(Boolean))];
 const chunks=[];for(let i=0;i<ids.length;i+=30)chunks.push(ids.slice(i,i+30));
 const rows=new Array(chunks.length);let next=0;
 async function worker(){for(;;){const i=next++;if(i>=chunks.length)return;
  const list='('+chunks[i].map(id=>'"'+String(id).replaceAll('\\','\\\\').replaceAll('"','\\"')+'"').join(',')+')';
  rows[i]=await apiAll('/rest/v1/thematic_relevance?select=entity_type,entity_id,score,level,reason,topics&entity_type=in.(event,agenda_item,print)&entity_id=in.'+encodeURIComponent(list)+'&order=entity_type,entity_id');
 }}
 await Promise.all(Array.from({length:Math.min(3,chunks.length)},worker));return rows.flat();
}
function sharedLoad(key,fetcher){
 if(pendingLoads.has(key))return pendingLoads.get(key);
 const promise=fetcher().finally(()=>{if(pendingLoads.get(key)===promise)pendingLoads.delete(key)});
 pendingLoads.set(key,promise);return promise;
}
const monitoringHealthPath='/rest/v1/sync_runs?select=finished_at,status'+(workspace?'':',stats')+'&message=in.(normal,collect)&order=finished_at.desc&limit=1';
async function load({force=false}={}){
 if(force){senateCache.clear();readCache.clear();sectionCache.clear();pendingLoads.clear();foundationUI?.reset();}
 if(S.institution==='Senát'&&window.OCSenate)return loadSenate();
 const version=++load.version,calendar=S.view==='calendar'?calendarWindow():U.windowFor(S.from,S.days,false),changesWindow=U.windowFor(S.from,S.days,true);
 const calendarView=S.view==='calendar'&&!location.hash.startsWith('#foundation/print/'),foundationView=!calendarView&&C.FOUNDATION_UI===true&&S.institution==='PSP';
 const briefingView=foundationView&&S.view==='overview';
 const cacheKey=[authGeneration,workspace&&briefingView?'brief-agenda':calendarView||briefingView?'calendar':'legacy',calendar.from,calendar.to].join('|'),hit=sectionCache.get(cacheKey);
 const usable=hit&&Date.now()-hit.at<300000;
 S.calendarAvailable=!!usable;S.loading=(!foundationView||briefingView)&&!usable;S.refreshing=!!usable&&Date.now()-hit.at>=60000;S.loadError='';
 if(usable)Object.assign(S,hit.value,{viewLoadedAt:hit.at});render();
 if(usable&&Date.now()-hit.at<60000)return;
 if(foundationView&&!briefingView)return;
 const key=[authGeneration,workspace&&briefingView?'brief-agenda':calendarView||briefingView?'calendar':'legacy',calendar.from,calendar.to].join('|');
 try{
 const result=await sharedLoad(key,async()=>{
 if(calendarView||briefingView){
  const generation=authGeneration;
  const projection=workspace&&briefingView?'id,institution,period,event_type,title,organ_name,meeting_no,event_date,event_time,status,source_url,calendar_observation:raw->calendar_observation,agenda_items(id,status,title,print_no,print_institution,position,source_url)':'*,agenda_items(*)';
  const events=apiAll('/rest/v1/events?select='+projection+'&status=neq.removed&event_date=gte.'+calendar.from+'&event_date=lt.'+calendar.to+'&order=event_date.asc,event_time.asc,id.asc').then(rows=>workspace&&briefingView?rows.map(({calendar_observation,...event})=>({...event,raw:{calendar_observation}})):rows);
  const primary=Promise.all([
   events,
   events.then(ev=>generation===authGeneration?calendarRelevance(ev):[]),
   workspace&&briefingView?Promise.resolve([]):apiAll('/rest/v1/legislative_prints?select=id,institution,period,print_no,title,summary,status,source_url&order=id')]);
  api(monitoringHealthPath).then(health=>{
   if(generation===authGeneration){S.health=health[0];S.serviceError='';render();}
  }).catch(e=>{if(generation===authGeneration){S.serviceError=readError(e);render();}});
  const [ev,re,pr]=await primary;return {events:ev,rels:re,prints:pr};
 }
 const [ev,re,pr,am,al,ob,health]=await Promise.all([
 apiAll('/rest/v1/events?select=*,agenda_items(*)&status=neq.removed&event_date=gte.'+calendar.from+'&event_date=lt.'+calendar.to+'&order=event_date.asc,event_time.asc,id.asc'),
 apiAll('/rest/v1/thematic_relevance?select=entity_type,entity_id,score,level,reason&order=entity_type,entity_id'),
 apiAll('/rest/v1/legislative_prints?select=id,institution,print_no,title,summary,status,source_url&order=id'),
 apiAll('/rest/v1/amendments?select=id,institution,print_no,amendment_no,title,summary,submitted_at,document_url,source_url,metadata&order=id'),
 apiAll('/rest/v1/monitor_alerts?select=*&occurred_at=gte.'+encodeURIComponent(U.midnight(changesWindow.from))+'&occurred_at=lt.'+encodeURIComponent(U.midnight(changesWindow.to))+'&status=eq.active&order=occurred_at.desc,id.asc'),
 apiAll('/rest/v1/monitor_alerts?select=*&occurred_at=is.null&first_detected_at=gte.'+encodeURIComponent(U.midnight(changesWindow.from))+'&first_detected_at=lt.'+encodeURIComponent(U.midnight(changesWindow.to))+'&status=eq.active&order=first_detected_at.desc,id.asc'),
 api(monitoringHealthPath)]);
 return {events:ev,rels:re,prints:pr,amends:am,alerts:al,observations:ob,health:health[0]};
 });
 if(version!==load.version)return;
 const at=Date.now();sectionCache.set(cacheKey,{value:result,at});while(sectionCache.size>12)sectionCache.delete(sectionCache.keys().next().value);
 Object.assign(S,result,{loading:false,loadError:'',calendarAvailable:true,refreshing:false,viewLoadedAt:at});render();
 }catch(e){if(version!==load.version)return;S.loading=false;S.refreshing=false;if(e.message==='AUTH')login('Přihlášení vypršelo.');else {S.loadError=readError(e);render();}}
}
load.version=0;
// Session-only cache. No persistence or sharing between authenticated users.
const senateCache=new Map();
async function senateRead(path){
 const key=authGeneration+'|'+path,old=senateCache.get(key);
 if(old&&Date.now()-old.at<60000)return old.promise;
 const generation=authGeneration;
 const promise=request(path).then(rows=>path.includes('/legislative_prints?')?rows.map(window.OCSenate.hydrate):rows).catch(error=>{senateCache.delete(key);throw error;});
 senateCache.set(key,{at:Date.now(),promise});
 if(senateCache.size>64)senateCache.delete(senateCache.keys().next().value);
 const result=await promise;if(generation!==authGeneration)throw Error('AUTH');return result;
}
async function loadSenate(){
 const version=++load.version,generation=authGeneration,calendar=workspace&&S.view==='calendar'?calendarWindow():U.windowFor(S.from,S.days,false);
 const key='senate|'+generation+'|'+calendar.from+'|'+calendar.to,hit=sectionCache.get(key);
 if(hit&&Date.now()-hit.at<300000){Object.assign(S,hit.value,{loading:false,calendarAvailable:true,viewLoadedAt:hit.at,loadError:''});render();if(Date.now()-hit.at<60000)return;}
 else {Object.assign(S,{events:[],prints:[],rels:[],amends:[],alerts:[],health:null,calendarAvailable:false,viewLoadedAt:0});S.loading=true;}
 S.loadError='';render();
 try{
  const eventRead=senateRead('/rest/v1/events?select=*,agenda_items(*)&institution=eq.Sen%C3%A1t&event_date=gte.'+calendar.from+'&event_date=lt.'+calendar.to+'&order=event_date.asc,event_time.asc,id.asc&limit=300');
  const [events,rels,prints]=await Promise.all([
   eventRead,
   eventRead.then(rows=>generation===authGeneration&&version===load.version&&workspace?calendarRelevance(rows):[]),
   senateRead('/rest/v1/legislative_prints?select='+window.OCSenate.printFields+'&institution=eq.Sen%C3%A1t&order=period.desc,print_no.desc&limit=100')]);
  if(version!==load.version||generation!==authGeneration)return;
  const value={events,prints,rels,amends:[],alerts:[],observations:[],health:null};sectionCache.set(key,{value,at:Date.now()});while(sectionCache.size>12)sectionCache.delete(sectionCache.keys().next().value);
  Object.assign(S,value,{loading:false,calendarAvailable:true,viewLoadedAt:Date.now()});render();
 }catch(error){
  if(version!==load.version||generation!==authGeneration)return;
  S.loading=false;
  if(error.message==='AUTH')return login('Přihlášení vypršelo.');
  S.loadError=error.message.includes('402')?'Služba je nedostupná (HTTP 402). Nová produkční data nelze ověřit.':'Senátní data se nepodařilo načíst nebo vypršel čas. Zkuste to později.';render();
 }
}
function bindSenate(){
 if(!window.OCSenate)return;
 document.querySelectorAll('[data-senate-view]').forEach(b=>b.onclick=()=>senateView(b.dataset.senateView));
 document.querySelectorAll('[data-senate-mode]').forEach(b=>b.onclick=()=>{S.senateMode=b.dataset.senateMode;render();});
 document.querySelectorAll('[data-senate-print]').forEach(button=>button.onclick=()=>{
  const p=S.prints.find(p=>p.id===button.dataset.senatePrint);if(p)detailFrame(window.OCSenate.detail(p));
 });
 const closed=document.querySelector('[data-senate-closed]');if(closed)closed.onchange=()=>{S.senateClosed=closed.checked;render();};
}
function senateView(view){closeModal();S.view=view;S.search='';S.relevantOnly=false;S.type='all';history.replaceState(null,'',location.pathname+'#senate/'+view);load();}
function senateContent(){const notice=loadingNotice();if(notice&&!S.calendarAvailable)return notice;if(workspace&&S.view==='calendar')return '<header class="oc-page-heading"><h1>Program Senátu</h1></header>'+renderCalendar(U.canonicalCalendar(S.events).filter(visible));const options={from:S.from,to:U.addDays(S.from,S.days),search:S.search,includeClosed:S.senateClosed};if(S.view==='overview')return window.OCSenate.overview(S.prints,S.events,options);if(S.view==='calendar')return window.OCSenate.programme(U.canonicalCalendar(S.events).filter(visible),{...options,days:S.days,mode:S.senateMode||'agenda',error:S.loadError});return window.OCSenate.registry(S.prints,options);}
async function mountSenatePhase(){
 const id=window.PSPInformationUI?.route().id,match=/^psp:(\d+):print:(\d+)$/.exec(id||'');
 const heading=document.querySelector('.oc-reference-heading');
 if(!match||!heading||!window.OCSenate||document.querySelector('#senate-phase-slot')||workspace&&!heading.dataset.senateRelevant)return;
 const slot=document.createElement('section');slot.id='senate-phase-slot';slot.setAttribute('aria-live','polite');
 slot.innerHTML='<p role="status">Načítám doloženou senátní fázi…</p>';heading.after(slot);
 const generation=authGeneration;
 try{
  const rows=await senateRead('/rest/v1/legislative_prints?select='+window.OCSenate.printFields+'&institution=eq.Sen%C3%A1t&related_psp_print_no=eq.'+match[2]+'&limit=20');
  if(generation!==authGeneration||!slot.isConnected)return;
  slot.innerHTML=window.OCSenate.phase(rows,{period:match[1],print_no:match[2],compact:!!workspace});
 }catch{
  if(generation===authGeneration&&slot.isConnected)slot.innerHTML='<p role="alert">Senátní fázi nyní nelze ověřit. PSP detail zůstává dostupný.</p>';
 }
}
function badge(r){let map={high:'vysoká',medium:'střední',low:'nízká',none:'nerelevantní'};let score=Number.isFinite(+r?.score)?+r.score:0;return '<span class="tag '+E(r?.level||'none')+'">'+(map[r?.level]||'nerelevantní')+' · '+score+'/10</span>'}
function changes(){
 const range=U.windowFor(S.from,S.days,true),out=[],seen=new Set();
 for(const a of S.amends){if(!a.submitted_at||!U.institutionMatches(a.institution,S.institution))continue;const date=U.dateKey(new Date(a.submitted_at)),r=rel('amendment',a.id);if(date<range.from||date>=range.to||(S.relevantOnly&&Number(r.score)<6))continue;out.push({date,kind:'Písemný pozměňovací návrh',print_no:String(a.print_no||''),pn:a.amendment_no||'',summary:a.summary||a.title,url:a.document_url||a.source_url,r});}
 for(const a of S.alerts){if(!a.occurred_at||!U.institutionMatches(a.institution||'PSP',S.institution)||(S.relevantOnly&&Number(a.relevance_score)<6)||a.status==='superseded')continue;const date=U.dateKey(new Date(a.occurred_at));if(date<range.from||date>=range.to)continue;const key=a.change_key||[a.entity_id,a.alert_type,date,a.summary].join('|');if(seen.has(key))continue;seen.add(key);out.push({date,kind:a.metadata?.generated_from==='legislative_prints.metadata.registry_process'?'Doplnění historické evidence (ZIP)':a.alert_type,print_no:a.print_no||'',pn:'',summary:a.summary||a.title,url:a.source_url,r:{level:a.relevance_level,score:a.relevance_score}});}
 return out.sort((a,b)=>b.date.localeCompare(a.date));
}
let foundationUI=null;
function foundation(){return foundationUI||(foundationUI=window.PSPInformationUI.create(path=>apiAll(path),path=>api(path)));}
function renderChanges(){
 if(S.institution==='Senát'&&window.OCSenate)return loadingNotice()||window.OCSenate.registry(S.prints,{search:S.search,view:S.view,includeClosed:S.senateClosed});
 if(C.FOUNDATION_UI!==true||S.institution!=='PSP')return renderLegacyChanges();
 if(!window.PSPInformationUI)return '<p role="alert">Modul Nových změn se nepodařilo načíst. Obnovte stránku.</p>';
 return foundation().html({...S,workspace,highlightAgenda,agendaTopic:(event,item)=>relevanceTopics(itemRel(item,event)),briefingEvents:U.canonicalCalendar(S.events).filter(visible)});
}

function renderObservations(){const xs=(S.observations||[]).filter(x=>U.meaningfulObservation(x)&&(!S.relevantOnly||Number(x.relevance_score)>=6)&&U.institutionMatches(x.institution,S.institution));return xs.length?'<section><h2>Nově zjištěné změny zdrojů</h2><p class="muted">Datum parlamentního úkonu není ověřeno. Níže je datum prvního zjištění.</p>'+xs.map(x=>'<article class="changeitem"><strong>'+E(x.title)+'</strong><p>'+E(x.summary||'Změnil se obsah oficiálního zdroje.')+'</p><div class="muted">Zjištěno '+E(new Date(x.first_detected_at).toLocaleString('cs-CZ',{timeZone:'Europe/Prague'}))+'</div><a target="_blank" href="'+E(x.source_url||'#')+'">Oficiální zdroj</a></article>').join('')+'</section>':''}
function renderLegacyChanges(){const notice=loadingNotice();if(notice)return notice;let xs=changes(),groups=[];for(let x of xs){let key=x.print_no||'other:'+x.summary,g=groups.find(y=>y.key===key);if(!g){g={key,print_no:x.print_no,items:[]};groups.push(g)}g.items.push(x)}groups.sort((a,b)=>new Date(b.items[0].date)-new Date(a.items[0].date));return '<section class="changespage"><div class="sectionhead"><div><h1>Nové změny</h1><p class="muted">Aktuální období ukazuje posledních '+S.days+' dní podle data parlamentního úkonu. Záznamy bez ověřeného data úkonu se zde nezobrazují.</p></div></div>'+(groups.length?'<div class="changelist">'+groups.map(g=>{g.items.sort((a,b)=>new Date(b.date)-new Date(a.date));let p=printByNo(g.print_no),best=g.items.reduce((a,x)=>(+x.r.score||0)>(+a.score||0)?x.r:a,{level:'none',score:0}),committee=guarantor(p);return '<article class="changeitem"><div class="change-meta">Poslední změna '+E(new Date(g.items[0].date).toLocaleDateString('cs-CZ'))+' · '+g.items.length+' '+(g.items.length===1?'změna':'změny')+' · '+badge(best)+'</div><h3>'+E(g.print_no?printLabel(p,g.print_no):'Další parlamentní změna')+'</h3>'+(g.print_no?'<button class="btn" data-print="'+E(g.print_no)+'">Detail tisku a historie</button>':'')+(committee?'<div class="muted"><strong>Garanční výbor:</strong> '+E(committee)+'</div>':'')+'<div class="change-subitems">'+g.items.map(x=>'<div class="change-subitem"><strong>'+E(x.pn?'PN '+x.pn:x.kind)+'</strong><div class="muted">'+E(new Date(x.date).toLocaleDateString('cs-CZ'))+'</div><p>'+E(x.summary||'')+'</p>'+(x.url?'<a target="_blank" href="'+E(x.url)+'">Otevřít oficiální zdroj</a>':'')+'</div>').join('')+'</div></article>'}).join('')+'</div>':'<div class="empty">V tomto období nejsou změny odpovídající zvolenému filtru.</div>')+renderObservations()+'</section>'}
function printSummary(e){let nos=[...new Set(realItems(e).map(i=>i.print_no).filter(Boolean))];return nos.length?nos.slice(0,4).map(n=>'ST '+n).join(', ')+(nos.length>4?' +'+(nos.length-4):''):'bez tisku'}
function eventTime(e){return U.eventTime(e)}
function invitationInfo(e){
 const invitation=U.eventInvitation(e),docs=e.raw?.invitation_documents||[];
 const sources=[...new Set([...(invitation.sources||[]),...docs.map(doc=>doc.url)])].map(url=>window.OCWorkspace?.official(url)).filter(Boolean);
 return (U.invitationTimeConflict(e)?'<p class="pnwarn">Čas se v oficiálních podkladech liší. Ověřte aktuální pozvánku.</p>':'')+
  (invitation.context?'<p>'+E(invitation.context)+'</p>':'')+
  (invitation.speakers?.length?'<details><summary>Řečníci a moderátoři</summary><ul>'+invitation.speakers.map(x=>'<li>'+E(x.name)+' · '+E(x.role)+'</li>').join('')+'</ul></details>':'')+
  sources.map(url=>'<p><a target="_blank" rel="noopener" href="'+E(url)+'">Oficiální pozvánka nebo program</a></p>').join('');
}
function bindPrintDetails(){document.querySelectorAll('[data-print]').forEach(x=>x.onclick=()=>printDetail(x.dataset.print,x.dataset.printInstitution||S.institution))}
function detailFrame(body){document.querySelector('.modalback')?.remove();document.body.insertAdjacentHTML('beforeend','<div class="modalback"><div class="modal" role="dialog" aria-modal="true" aria-label="Detail tisku"><button class="btn close">Zavřít</button>'+body+'</div></div>');const back=document.querySelector('.modalback');back.onclick=e=>{if(e.target===back)closeModal()};document.querySelector('.close').onclick=closeModal;document.onkeydown=e=>{if(e.key==='Escape')closeModal()}}
function printDetailHtml(p,amendments,alerts,documents){
 const meta=p.metadata||{},timeline=alerts.filter(U.meaningfulObservation).sort((a,b)=>String(b.occurred_at||b.first_detected_at||'').localeCompare(String(a.occurred_at||a.first_detected_at||'')));
 const positions=meta.committee_positions||[],votes=meta.plenary_votes||[];
 const source=url=>url?'<a target="_blank" rel="noopener" href="'+E(url)+'">Oficiální podklad</a>':'';
 return '<h2>'+E(printLabel(p,p.print_no))+'</h2><p>'+E(p.status||'')+'</p>'+badge(rel('print',p.id))+
 '<h3>Výsledky hlasování pléna</h3>'+(votes.length?votes.map(v=>'<article class="agenda-detail"><strong>'+E(v.kind==='bill'?'Návrh zákona jako celek':'PN '+v.sd+' ('+v.label+')')+' — '+E(v.result)+'</strong><p>Hlasování '+E(v.vote_no)+': '+E(v.yes)+' pro, '+E(v.no)+' proti.</p><p>'+E(v.description||amendments.find(a=>String(a.amendment_no)===String(v.sd))?.summary||'')+'</p>'+source(v.source_url)+' · '+source(v.transcript_url)+'<details><summary>Znění ve stenozáznamu</summary><p>'+E(v.evidence||'')+'</p></details></article>').join(''):'<p class="muted">Výsledky hlasování zatím nejsou doložené v načtených podkladech.</p>')+
 '<h3>Stanoviska výborů k PN</h3>'+(positions.length?positions.map(x=>'<article class="agenda-detail"><p>'+E(x.context)+'</p>'+x.recommendations.map(r=>'<p><strong>PN '+E(r.sd||r.label)+' ('+E(r.label)+'): '+E(r.position)+'</strong><br>'+E(r.description||amendments.find(a=>String(a.amendment_no)===String(r.sd))?.summary||'')+'</p>').join('')+source(x.attachment_url||x.source_url)+'</article>').join(''):'<p class="muted">Individuální stanoviska zatím nejsou doložena.</p>')+
 '<h3>Pozměňovací návrhy ('+amendments.length+')</h3>'+amendments.map(a=>'<article class="agenda-detail"><strong>'+E(a.title)+'</strong> '+badge(rel('amendment',a.id))+'<p>'+E(a.summary||'Dokument čeká na zpracování.')+'</p>'+source(a.document_url)+(a.metadata?.extraction_method==='ocr'?'<p class="muted">Text dokumentu načten pomocí OCR.</p>':'')+(a.raw_text?'<details><summary>Celý načtený text PN</summary><p class="document-text">'+E(a.raw_text)+'</p></details>':'<p class="muted">'+(a.metadata?.document_http_status===404?'PSP nyní vrací pro tento dokument chybu 404. Jeho obsah nelze ověřit; záznam zachováváme.':'Dokument je zařazen do automatické fronty zpracování.')+'</p>')+'</article>').join('')+
 '<h3>Časová osa tisku</h3>'+timeline.map(a=>'<article class="agenda-detail"><strong>'+E(a.metadata?.generated_from==='legislative_prints.metadata.registry_process'?'Doplnění historické evidence (ZIP)':a.alert_type)+'</strong><div class="muted">'+(a.occurred_at?'Datum úkonu: ':'Zjištěno: ')+E(new Date(a.occurred_at||a.first_detected_at).toLocaleDateString('cs-CZ'))+'</div><p>'+E(a.summary||a.title)+'</p>'+source(a.source_url)+'</article>').join('')+
 (documents.length?'<h3>Další výborové dokumenty</h3>'+documents.filter(U.meaningfulObservation).map(x=>'<p><strong>'+E(x.title)+'</strong><br>'+E(x.summary||'')+' '+source(x.document_url)+'</p>').join(''):'')+source(p.source_url);
}
async function printDetail(no,institution=S.institution){
 if(C.FOUNDATION_UI===true&&institution==='PSP'){
  closeModal();S.institution='PSP';
  location.hash=informationHref('#foundation/print/'+encodeURIComponent('psp:10:print:'+no))+'&return='+encodeURIComponent(informationHref('#calendar')+'&group='+encodeURIComponent(S.calendarGroup)+'&calendarType='+encodeURIComponent(S.calendarType)+'&weekends='+(S.calendarWeekend?'1':'0')+'&day='+encodeURIComponent(S.calendarDay||''));return;
 }
 closeModal();const version=detailVersion,generation=authGeneration;
 detailFrame('<h2>ST '+E(no)+'</h2><p role="status">Načítám historii a dokumenty…</p>');
 const filter='&institution=eq.'+encodeURIComponent(institution)+'&print_no=eq.'+encodeURIComponent(no);
 try{
  const [prints,amendments,alerts,documents]=await Promise.all([
   apiAll('/rest/v1/legislative_prints?select=*'+filter+'&order=id'),
   apiAll('/rest/v1/amendments?select=*'+filter+'&order=submitted_at.desc,id'),
   apiAll('/rest/v1/monitor_alerts?select=*'+filter+'&status=eq.active&order=occurred_at.desc,id'),
   apiAll('/rest/v1/committee_documents?select=id,title,summary,document_url'+filter+'&order=id')]);
  if(version!==detailVersion||generation!==authGeneration)return;
  if(institution==='Senát'&&window.OCSenate&&prints[0]?.metadata?.contract===window.OCSenate.contract){detailFrame(window.OCSenate.detail(prints[0]));return;}
  detailFrame(printDetailHtml(prints[0]||{print_no:no},amendments,alerts,documents));
  if(institution==='PSP'&&window.OCSenate){
   const p=prints[0],panel=document.querySelector('.modal');
   if(p?.period){
    try{
     const senate=await senateRead('/rest/v1/legislative_prints?select='+window.OCSenate.printFields+'&institution=eq.Sen%C3%A1t&related_psp_print_no=eq.'+encodeURIComponent(no)+'&limit=20');
     if(version===detailVersion&&generation===authGeneration&&panel?.isConnected)panel.insertAdjacentHTML('beforeend',window.OCSenate.phase(senate,p));
    }catch{if(panel?.isConnected&&generation===authGeneration)panel.insertAdjacentHTML('beforeend','<p role="alert">Senátní fázi nyní nelze ověřit.</p>');}
   }
  }
 }catch(error){if(version!==detailVersion||generation!==authGeneration)return;detailFrame('<h2>ST '+E(no)+'</h2><p role="alert">Detail se nepodařilo načíst. Zkuste jej otevřít znovu.</p>')}
}
function programSummary(e){let a=realItems(e);if(!a.length)return ['výbor','podvýbor','komise','plénum'].includes(e.event_type)?'Program zatím nenačten':'Samostatná událost';return a.length+' '+(a.length===1?'bod':a.length<5?'body':'bodů')+' programu'}
function programPeek(e,limit=3){return U.agendaPreview(e,limit)}
function dayKey(e){return e.event_date||''}
function loadingNotice(){if(S.calendarAvailable)return '';return S.loading?'<div class="empty" role="status">Načítám data…</div>':S.loadError?'<div class="empty" role="alert">'+E(S.loadError)+' <button class="btn" id="retry-load">Zkusit znovu</button></div>':''}
const calendarExpanded=new Set();
function calendarTypeInfo(e){
 const kind=U.calendarKind(e),key=String(kind.type||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
 return ({'plenum':['plenary','Plénum'],'vybor':['committee','Výbor'],'podvybor':['subcommittee','Podvýbor'],'komise':['commission','Komise'],'odborna komise':['commission','Odborná komise'],'seminar':['seminar','Seminář'],'konference':['conference','Konference'],'kulaty stul':['roundtable','Kulatý stůl']})[key]||['other',kind.label||'Ostatní'];
}
function calendarWindow(){const weekday=new Date(S.from+'T12:00:00Z').getUTCDay(),from=S.days===1?S.from:U.addDays(S.from,-((weekday+6)%7));return {from,to:U.addDays(from,S.days)};}
function calendarItem(e){
 const [kind,label]=calendarTypeInfo(e),r=eventRel(e),time=eventTime(e),cancelled=e.status==='cancelled',topics=workspace?relevanceTopics(r):'';
 return '<button type="button" class="oc-calendar-item cal-kind-'+kind+(cancelled?' is-cancelled':'')+(topics?' has-agenda-relevance':'')+'" data-event="'+E(e.id)+'" aria-label="'+E([time,label,e.title||e.organ_name,cancelled?'Zrušeno':''].filter(Boolean).join(' · '))+'"><span class="oc-calendar-item-meta"><time>'+E(time||'Čas neuveden')+'</time><span class="oc-calendar-kind">'+E(label)+'</span></span><strong>'+E(e.title||e.organ_name||label)+'</strong>'+(cancelled?'<small>Zrušeno</small>':'')+(workspace?calendarTopicTags(r):Number(r.score)>=6?'<span class="oc-calendar-match">Tematická shoda</span>':'')+'</button>';
}
function renderCalendar(evs){
 if(workspace&&S.calendarMode!=='week')return renderAgenda(evs);
 if(!workspace&&S.institution==='Senát'&&window.OCSenate)return loadingNotice()||window.OCSenate.calendar(evs);
 const notice=loadingNotice();if(notice)return notice;
 const from=calendarWindow().from,days=Array.from({length:S.days},(_,i)=>U.addDays(from,i)),current=days.includes(S.calendarDay)?S.calendarDay:days.includes(todayISO())?todayISO():from;
 evs=evs.filter(e=>days.includes(dayKey(e)));
 const groups=new Map(days.map(day=>[day,[]]));for(const e of evs)if(groups.has(dayKey(e)))groups.get(dayKey(e)).push(e);
 const dayLabel=day=>new Intl.DateTimeFormat('cs-CZ',{weekday:'short',day:'numeric',month:'numeric'}).format(new Date(day+'T12:00:00'));
 const rank=e=>U.calendarKind(e).group==='parliamentary'?0:U.calendarKind(e).group==='expert'&&U.calendarKind(e).type!=='mezinárodní akce'?1:2;
 const weekRows=[];
 for(let offset=0;offset<days.length;offset+=7){
  const week=days.slice(offset,offset+7);
  weekRows.push('<section class="oc-calendar-week '+(week.includes(current)?'has-mobile-day':'')+'" aria-label="'+E(dayLabel(week[0])+' až '+dayLabel(week.at(-1)))+'"><div class="oc-week-grid" style="--calendar-days:'+(S.calendarWeekend||S.days===1?week.length:Math.min(5,week.length))+'">'+week.map(day=>{
   const events=groups.get(day).sort((a,b)=>rank(a)-rank(b)||(a.event_time||'99:99').localeCompare(b.event_time||'99:99')||String(a.id).localeCompare(String(b.id))),key=[day,S.search,S.calendarGroup,S.calendarType,S.relevantOnly].join('|'),expanded=calendarExpanded.has(key),visible=expanded?events:events.slice(0,3);
   return '<section class="oc-week-day '+(day===current?'is-mobile-day ':'')+([0,6].includes(new Date(day+'T12:00:00Z').getUTCDay())&&S.days!==1?'is-weekend ':'')+(day===todayISO()?'is-today':'')+'" aria-label="'+E(dayLabel(day))+'"><header><h2><time datetime="'+day+'">'+E(dayLabel(day))+'</time></h2><span>'+events.length+' '+(events.length===1?'událost':events.length>1&&events.length<5?'události':'událostí')+'</span></header><div class="oc-week-items">'+visible.map(calendarItem).join('')+(!events.length?'<p class="oc-calendar-empty">Bez evidovaných událostí'+(S.search||S.relevantOnly||S.calendarType!=='all'||S.calendarGroup!=='all'?' pro tento filtr':'')+'</p>':'')+'</div>'+(events.length>3?'<button type="button" class="oc-calendar-more" data-calendar-more="'+E(key)+'" aria-expanded="'+expanded+'">'+(expanded?'Zobrazit méně':'+ '+(events.length-3)+' dalších událostí')+'</button>':'')+'</section>';
  }).join('')+'</div></section>');
 }
 return '<section class="oc-calendar-board '+(S.calendarWeekend?'show-weekends':'work-week')+'" aria-label="Parlamentní program po dnech"><header class="oc-calendar-board-heading"><div><strong>'+E(d(from))+' – '+E(d(days.at(-1)))+'</strong><span>'+evs.length+' událostí v tomto výběru</span></div><div class="oc-calendar-period-nav">'+(S.days!==1?'<button class="btn" id="calendar-weekends" title="Přepnout pracovní a celý týden" aria-pressed="'+S.calendarWeekend+'">'+(S.calendarWeekend?'Po–Ne':'Po–Pá')+' · '+evs.filter(e=>[0,6].includes(new Date(e.event_date+'T12:00:00Z').getUTCDay())).length+' o víkendu</button>':'')+'<button class="btn" id="calendar-prev" aria-label="Předchozí období">←</button><button class="btn" id="calendar-next" aria-label="Následující období">→</button></div></header><label class="oc-mobile-day-picker">Den <select class="select" id="calendar-day">'+days.map(day=>'<option value="'+day+'" '+(day===current?'selected':'')+'>'+E(dayLabel(day))+' · '+groups.get(day).length+'</option>').join('')+'</select></label>'+weekRows.join('')+'</section>';
}
function renderAgenda(events){
 const notice=loadingNotice();if(notice)return notice;
 const {from,to}=calendarWindow(),days=new Map();
 const rows=events.filter(e=>e.event_date>=from&&e.event_date<to)
  .sort((a,b)=>(a.event_date+(a.event_time||'99:99')).localeCompare(b.event_date+(b.event_time||'99:99'))||a.id.localeCompare(b.id));
 for(const event of rows){if(!days.has(event.event_date))days.set(event.event_date,[]);days.get(event.event_date).push(event);}
 return '<div class="oc-calendar-board-heading"><div><strong>'+E(d(from))+' – '+E(d(U.addDays(to,-1)))+'</strong></div>'+
  '<div class="oc-calendar-period-nav"><button class="btn" id="calendar-prev" aria-label="Předchozí období">←</button><button class="btn" id="calendar-next" aria-label="Následující období">→</button></div></div>'+
  '<div class="oc-calendar-agenda">'+([...days].map(([day,own])=>'<section><h2><time datetime="'+E(day)+'">'+E(d(day))+'</time></h2>'+own.map(eventCard).join('')+'</section>').join('')||'<p class="muted">Ve výběru nejsou doložená jednání.</p>')+'</div>';
}

// Existing workspace navigation state; no persisted product data.
const sectionLocations=new Map(),workspacePositions=new Map();let renderedLocation=null,workspaceFocus=null;
function rememberWorkspace(){
 if(!renderedLocation||document.querySelector('.oc-event-page'))return;
 const active=document.activeElement;
 workspacePositions.set(renderedLocation,{top:window.scrollY||0,open:[...document.querySelectorAll('#workspace-main details')].map((d,i)=>d.open?i:-1).filter(i=>i>=0),focus:active?.getAttribute?.('href')||null,event:active?.dataset?.event||null});
 if(!renderedLocation.includes('/print/')&&!new URLSearchParams(renderedLocation.split('?')[1]||'').has('case'))sectionLocations.set(renderedLocation.startsWith('#calendar')?'calendar':renderedLocation.startsWith('#foundation/prints')?'prints':renderedLocation.startsWith('#foundation/changes/overview')?'overview':'changes',renderedLocation);
}
function restoreWorkspace(){
 const hash=location.hash,saved=workspacePositions.get(hash);renderedLocation=hash;
 if(workspaceFocus===hash||document.querySelector('#workspace-main [role="status"]'))return;
 window.requestAnimationFrame?.(()=>{
  if(location.hash!==hash||document.activeElement?.matches?.('input,textarea,select'))return;
  if(saved){document.querySelectorAll('#workspace-main details').forEach((d,i)=>d.open=saved.open.includes(i));window.scrollTo(0,saved.top);
   const target=[...document.querySelectorAll('#workspace-main a, #workspace-main button')].find(el=>saved.focus&&el.getAttribute('href')===saved.focus||saved.event&&el.dataset.event===saved.event);target?.focus({preventScroll:true});
  }else if(workspaceFocus!==hash){window.scrollTo(0,0);}
  workspaceFocus=hash;
 });
}
function availabilityNotice(){const message=S.loadError||S.serviceError,ownStamp=C.FOUNDATION_UI!==true||S.institution!=='PSP'||S.view==='calendar';return (message?'<div class="pnwarn" role="alert">'+E(message)+(S.calendarAvailable?' Zobrazuji poslední načtený pohled; nemusí být aktuální.':'')+'</div>':'')+(ownStamp&&S.viewLoadedAt&&S.calendarAvailable?'<p class="muted oc-cache-state" role="status">Pohled uložený v této relaci · '+E(new Date(S.viewLoadedAt).toLocaleTimeString('cs-CZ'))+(S.refreshing?' · Obnovuji na pozadí…':' · Stav synchronizace ověřte v Aktuálnosti dat.')+'</p>':'');}
function workspaceIcon(view){
 const paths={overview:'M3 4h7v7H3z M14 4h7v7h-7z M3 15h7v6H3z M14 15h7v6h-7z',
  changes:'M4 5h16M4 12h16M4 19h11',prints:'M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8M8 16h8',
  amendments:'M4 19l4-1L20 6l-3-3L5 15z M14 6l3 3',calendar:'M3 6h18v15H3z M7 3v6M17 3v6M3 11h18',
  watched:'m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9z'};
 return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="'+paths[view]+'"/></svg>';
}
function render(){
 workspace?.openAccount(/^[\da-f-]{36}$/i.test(readOwner)?readOwner:'');
 const active=document.activeElement,editing=active?.matches?.('input,textarea,select')?{id:active.id,start:active.selectionStart,end:active.selectionEnd}:null;
 const evs=U.canonicalCalendar(S.events).filter(visible);
 const sections=workspace?[['overview','Briefing',''],['changes','Novinky',''],['prints','Legislativa',''],['amendments','Pozměňovací návrhy',''],['calendar','Kalendář',''],['watched','Sledované','']]:S.institution==='Senát'?[['overview','Přehled','01'],['calendar','Program','02'],['prints','Tisky','03']]:[['overview','Přehled','01'],['calendar','Kalendář','02'],['prints','Legislativa','03'],['changes','Změny','04']];
 const current=sections.find(x=>x[0]===S.view)?.[1]||'Přehled';
 const freshness=S.institution==='Senát'?'<span class="oc-freshness-indicator is-partial">Pokrytí Senátu se ověřuje po položkách</span>':freshnessIndicator();
 A.innerHTML='<a class="oc-skip-link" href="#workspace-main">Přejít na obsah</a><div class="oc-app"><aside class="oc-sidebar" aria-label="Pracovní prostor"><a class="brand" href="#foundation/changes/overview">'+(workspace?'<span class="oc-brand-symbol" aria-hidden="true">OC</span>Open Chamber':'Open<br>Chamber<span class="oc-brand-dot" aria-hidden="true">.</span><small>LEGISLATIVNÍ INTELLIGENCE</small>')+'</a><nav class="viewtabs" aria-label="Hlavní navigace">'+sections.map(([key,label,no])=>'<button class="viewtab '+(S.view===key?'active':'')+'" data-view="'+key+'" '+(S.view===key?'aria-current="page"':'')+'>'+(workspace?workspaceIcon(key):'<span aria-hidden="true">'+no+'</span>')+label+'</button>').join('')+'</nav><div class="oc-sidebar-foot"><span>Pracovní evidence</span><small>Poslanecká sněmovna a Senát</small></div></aside><div class="oc-workspace"><header class="top"><div class="oc-breadcrumb">Pracovní prostor <span aria-hidden="true">/</span> <strong>'+current+'</strong></div><div class="account-actions"><button class="btn" id="password-settings">Heslo</button><button class="btn" id="out">Odhlásit</button></div></header><main class="shell" id="workspace-main"><div class="oc-workspace-meta"><label class="oc-search"><span>Hledat v aktuální sekci</span><input class="input search" id="search" placeholder="Hledat tisk, bod, výbor…" value="'+E(S.search)+'"></label><button class="btn" id="search-legislation" title="Prohledat evidované ST, SD, názvy, témata a předkladatele">Hledat v legislativě</button>'+freshness+'</div>'+
 availabilityNotice()+'<div class="toolbar" aria-label="Filtry aktuálního pohledu"><div class="period"><button class="btn day '+(S.days===1?'active':'')+'" data-d="1">Dnes</button><button class="btn day '+(S.days===7?'active':'')+'" data-d="7">7 dní</button><button class="btn day '+(S.days===14?'active':'')+'" data-d="14">14 dní</button><button class="btn day '+(S.days===21?'active':'')+'" data-d="21">21 dní</button></div><label class="datepick">Datum <input class="input" id="from" type="date" min="'+archiveMinimum()+'" value="'+E(S.from)+'"></label><button class="btn" id="current">Aktuální období</button><select class="select" id="type"><option value="all">Vše</option><option value="committees">Výbory a komise</option><option value="plenary">Plénum</option><option value="events">Kulaté stoly a další akce</option></select></div>'+(S.institution==='Senát'&&window.OCSenate?senateContent():(S.view!=='calendar'||location.hash.startsWith('#foundation/print/'))?renderChanges():'<header class="oc-page-heading"><h1>Kalendář</h1><p class="muted">Parlamentní program a odborné akce po dnech</p></header><div class="statusline">'+evs.length+' jednání a událostí v tomto výběru</div>'+renderCalendar(evs))+'</main></div></div>';bind();compactWorkspaceHeader();if(editing?.id){const input=document.getElementById(editing.id);if(input){input.focus({preventScroll:true});if(input.setSelectionRange&&editing.start!==null)input.setSelectionRange(editing.start,editing.end);}}restoreWorkspace();
}
function eventRow(e){let r=eventRel(e),name=e.organ_name||e.title||e.event_type,peek=programPeek(e);return '<tr class="eventrow" data-event="'+E(e.id)+'"><td class="date"><strong>'+E(eventTime(e)||'—')+'</strong></td><td><strong>'+E(e.institution||'PSP')+'</strong></td><td><div class="organ">'+E(name)+'</div><div class="eventkind">'+E((e.event_type||'')+(e.status==='cancelled'?' · ZRUŠENO':''))+'</div></td><td><strong>'+E(programSummary(e))+'</strong>'+(peek?'<div class="muted programpeek">'+E(peek)+'</div>':'')+'</td><td>'+E(printSummary(e))+'</td><td class="rel">'+badge(r)+'</td></tr>'}
function highlightAgenda(event){
 return window.OCWorkspace.agendaHighlights(realItems(event),item=>{
  const relevance=itemRel(item,event);
  return relevance.topics?.length?relevance:{};
 },3);
}
function eventCard(e){
 const [kind,label]=calendarTypeInfo(e),preview=highlightAgenda(e),title=e.title||e.organ_name||label,rel=eventRel(e),topics=relevanceTopics(rel);
 const location=U.eventPlace(e);
 const refs=[...new Set(preview.filter(item=>item.print_no).map(item=>(item.print_institution||e.institution)==='Senát'?'Senát '+item.print_no:'ST '+item.print_no))];
 return '<article class="oc-meeting oc-meeting-compact cal-kind-'+kind+(topics||preview.length?' has-agenda-relevance':'')+'">'+
  '<div class="oc-meeting-time"><strong>'+E(eventTime(e)||'Čas neuveden')+'</strong></div>'+
  '<div class="oc-meeting-body"><h3><button class="oc-text-button" data-event="'+E(e.id)+'">'+E(window.OCWorkspace.briefText(title,156))+'</button></h3>'+
  '<p class="oc-meeting-meta">'+E([e.institution||'PSP',label,location.address||location.venue,location.room,
   e.status==='cancelled'?'Zrušeno':'',...refs].filter(Boolean).join(' · '))+'</p>'+
  calendarTopicTags(rel)+
  (preview.length?'<ul class="oc-meeting-highlights">'+preview.map(item=>'<li>'+E(window.OCWorkspace.briefText(item.title,132))+calendarTopicTags(itemRel(item,e))+'</li>').join('')+'</ul>':'')+'</div></article>';
}

function logout(){workspace?.openAccount('');senateCache.clear();sectionLocations.clear();workspacePositions.clear();renderedLocation=null;foundationUI?.reset();authGeneration++;load.version++;clearUserReads();readOwner='';serviceBlockedUntil=0;tok=ref='';exp=0;['pm_tok','pm_ref','pm_exp'].forEach(k=>localStorage.removeItem(k));Object.assign(S,{events:[],rels:[],prints:[],amends:[],alerts:[],observations:[],health:null,loading:false,loadError:''});closeModal();login()}
function freshnessIndicator(){
 const at=S.health?.finished_at,valid=at&&Number.isFinite(Date.parse(at)),areas=U.dataFreshness(S.health),partial=S.health?.status!=='success'||areas[0]?.status?.includes('neúplná');
 return '<span class="oc-freshness-indicator '+(partial?'is-partial':'')+'" title="Čas poslední synchronizace; úplnost dokumentů a výsledků se ověřuje samostatně."><span aria-hidden="true">●</span> '+(valid?'Poslední synchronizace '+E(new Date(at).toLocaleString('cs-CZ',{timeZone:'Europe/Prague',day:'numeric',month:'numeric',hour:'2-digit',minute:'2-digit'})):'Aktualizace neověřena')+(valid&&partial?' · neúplná':'')+'</span>';
}
function compactWorkspaceHeader(){
 const top=document.querySelector('.top'),search=document.querySelector('.oc-search');if(!top||!search)return;
 const controls=document.createElement('div');controls.className='oc-header-search';controls.appendChild(search);
 const globalSearch=document.querySelector('#search-legislation');if(globalSearch)controls.appendChild(globalSearch);
 top.insertBefore(controls,document.querySelector('.account-actions'));
 const freshness=document.querySelector('.oc-freshness-indicator');
 if(freshness){
  const button=document.createElement('button');button.type='button';button.className='oc-coverage-link';button.textContent='Pokrytí zdrojů';
  button.onclick=()=>{
   const dialog=document.createElement('dialog');dialog.className='oc-work-dialog';dialog.setAttribute('aria-labelledby','oc-coverage-heading');
   const areas=S.institution==='Senát'?[{area:'Senát',status:'Stav kontroly a oficiální zdroje jsou uvedeny u jednotlivých položek.'}]:U.dataFreshness(S.health);
   dialog.innerHTML='<header><h2 id="oc-coverage-heading">Pokrytí zdrojů</h2><button class="btn" type="button">Zavřít</button></header>'+
    '<dl>'+areas.map(area=>'<dt><strong>'+E(area.area)+'</strong></dt><dd>'+E(area.status)+'</dd>').join('')+'</dl>';
   dialog.querySelector('button').onclick=()=>dialog.close();dialog.onclose=()=>{dialog.remove();button.focus();};
   document.body.append(dialog);dialog.showModal();
  };
  document.querySelector('.oc-sidebar-foot')?.replaceChildren(freshness,button);
 }
 const meta=document.querySelector('.oc-workspace-meta');if(meta)meta.hidden=true;
}
function goHome(){
 if(S.institution==='Senát'){senateView('overview');return;}
 rememberWorkspace();S.search='';S.view='overview';S.type='all';S.relevantOnly=false;S.institution='PSP';sectionLocations.delete('overview');
 const target=informationHref('#foundation/changes/overview');if(location.hash===target)render();else location.hash=target;
}
function searchLegislation(){
 rememberWorkspace();S.search=document.querySelector('#search')?.value??S.search;
 S.institution='PSP';S.relevantOnly=false;S.type='all';
 const isPN=/^(?:PN|SD)\s*\d+$/i.test(S.search.trim());
 S.view=isPN?'amendments':'prints';
 const target=informationHref(isPN?'#foundation/amendments':'#foundation/prints')+(isPN?'&pnperiod=all':'');
 if(location.hash===target)load();else location.hash=target;
}

function bind(){
 bindSenate();
 document.body.classList.toggle('oc-workspace-release',Boolean(workspace));
 document.body.classList?.toggle?.('briefing-layout',C.FOUNDATION_UI===true&&S.institution==='PSP'&&S.view==='overview'&&!window.PSPInformationUI?.route().id&&window.PSPInformationUI?.route().q.get('inventory')!=='1');
 const skip=document.querySelector('.oc-skip-link');if(skip)skip.onclick=e=>{e.preventDefault();const main=document.querySelector('#workspace-main');main.tabIndex=-1;main.focus();};
 document.body.classList?.toggle?.('calendar-layout',(workspace||S.institution==='PSP')&&S.view==='calendar'&&!location.hash.startsWith('#foundation/print/'));document.body.classList?.add('information-layout');document.body.classList?.add('open-chamber');
 const heading=document.querySelector('.oc-page-heading');const toolbar=document.querySelector('.toolbar');if(heading)heading.after(toolbar);
 const counts=document.querySelector('.statusline');if(counts&&S.view==='calendar')counts.hidden=S.loading||!!S.loadError;
 const candidateChanges=C.FOUNDATION_UI===true&&S.institution==='PSP'&&(S.view!=='calendar'||location.hash.startsWith('#foundation/print/'));
 document.querySelector('.toolbar').hidden=S.institution==='Sen\u00e1t'&&S.view!=='calendar';document.querySelector('.oc-search').hidden=false;
 if(candidateChanges&&window.PSPInformationUI){
  const select=document.querySelector('#type');select.innerHTML='<option value="all">Vše</option><option value="committees">Výbory a komise</option><option value="plenary">Plénum</option>';
  const generation=authGeneration;
  foundation().bind(A,render);
  mountSenatePhase();
  foundation().ensure({...S,workspace}).then(changed=>{if(changed&&generation===authGeneration&&(S.view!=='calendar'||location.hash.startsWith('#foundation/print/'))&&S.institution==='PSP')render();});
 }
 const globalSearch=document.querySelector('#search-legislation');if(globalSearch){globalSearch.hidden=S.institution==='Senát';globalSearch.onclick=searchLegislation;document.querySelector('#search').onkeydown=e=>{if(e.key==='Enter'&&S.institution==='PSP'){e.preventDefault();globalSearch.click();}};}
 const retry=document.querySelector('#retry-load');if(retry)retry.onclick=()=>load({force:true});
 document.querySelector('#out').onclick=logout;document.querySelector('#password-settings').onclick=passwordSettings;
 document.querySelector('.brand').onclick=e=>{e.preventDefault();goHome();};
 document.querySelectorAll('.viewtab').forEach(b=>b.onclick=()=>{if(S.institution==='Senát'&&!['amendments','watched'].includes(b.dataset.view)){senateView(b.dataset.view==='changes'?'overview':b.dataset.view);return;}if(b.dataset.view==='overview'){goHome();return;}if(S.view===b.dataset.view&&!location.hash.includes('/print/'))return;rememberWorkspace();const view=b.dataset.view;const path=view==='calendar'?'#calendar':['prints','amendments','watched'].includes(view)?'#foundation/'+view:view==='overview'?'#foundation/changes/overview':'#foundation/changes/development';const target=sectionLocations.get(view)||path+'?'+new URLSearchParams({from:S.from,days:String(S.days),q:'',relevant:'0',type:'all'});S.view=view;if(['prints','amendments','watched'].includes(view))S.institution='PSP';if(S.institution==='PSP'){location.hash=target;return;}history.replaceState(null,'',location.pathname);load()});
 document.querySelectorAll('.day').forEach(b=>b.onclick=()=>{S.days=+b.dataset.d;if(S.days===1)S.from=todayISO();syncInformationLocation();load()});
 document.querySelector('#from').onchange=e=>{if(!e.target.value)return;const minimum=archiveMinimum();S.from=minimum&&e.target.value<minimum?minimum:e.target.value;syncInformationLocation();load()};
 document.querySelector('#current').onclick=()=>{S.from=todayISO();syncInformationLocation();load()};
 if((workspace||S.institution==='PSP')&&S.view==='calendar'&&!location.hash.startsWith('#foundation/print/')){
  const toolbar=document.querySelector('.toolbar');document.querySelector('#type').hidden=true;
  for(const b of document.querySelectorAll('.day'))b.textContent=({'1':'Dnes','7':'Týden','14':'2 týdny','21':'3 týdny'})[b.dataset.d];
  const types=[...new Map(U.canonicalCalendar(S.events).filter(e=>U.institutionMatches(e.institution,S.institution)).map(e=>{const k=U.calendarKind(e);return [k.type,k.label]})).entries()].sort((a,b)=>a[1].localeCompare(b[1],'cs'));
  const controls=document.createElement('div');controls.className='oc-calendar-filters';
  controls.innerHTML='<label>Typ <select class="select" id="calendar-type"><option value="all">Všechny události</option>'+types.map(([key,label])=>'<option value="'+E(key)+'" '+(S.calendarType===key?'selected':'')+'>'+E(label)+'</option>').join('')+'</select></label><details class="oc-calendar-secondary"><summary>Další filtry'+(S.calendarGroup!=='all'?' · aktivní':'')+'</summary><div role="group" aria-label="Skupina událostí">'+[['all','Vše'],['parliamentary','Parlamentní jednání'],['expert','Odborné akce']].map(([key,label])=>'<button class="btn '+(S.calendarGroup===key?'active':'')+'" data-calendar-group="'+key+'" aria-pressed="'+(S.calendarGroup===key)+'">'+label+'</button>').join('')+'</div></details>';
  toolbar.appendChild(controls);controls.querySelector('.oc-calendar-secondary').appendChild(document.querySelector('#current'));
  if(workspace){
   controls.insertAdjacentHTML('afterbegin','<button class="btn" id="calendar-agenda-mode" aria-pressed="'+(S.calendarMode!=='week')+'">Agenda</button><button class="btn" id="calendar-week-mode" aria-pressed="'+(S.calendarMode==='week')+'">Týdenní pohled</button>');
   controls.querySelector('#calendar-agenda-mode').onclick=()=>{S.calendarMode='agenda';syncInformationLocation();render();};
   controls.querySelector('#calendar-week-mode').onclick=()=>{S.calendarMode='week';S.days=7;syncInformationLocation();load();};
  }
  controls.querySelectorAll('[data-calendar-group]').forEach(b=>b.onclick=()=>{S.calendarGroup=b.dataset.calendarGroup;S.calendarType='all';syncInformationLocation();render()});
  controls.querySelector('#calendar-type').onchange=e=>{S.calendarType=e.target.value;syncInformationLocation();render()};
  const weekends=document.querySelector('#calendar-weekends');if(weekends)weekends.onclick=()=>{S.calendarWeekend=!S.calendarWeekend;syncInformationLocation();render();document.querySelector('#calendar-weekends')?.focus({preventScroll:true})};
  const selectedDay=document.querySelector('#calendar-day');if(selectedDay)selectedDay.onchange=e=>{S.calendarDay=e.target.value;syncInformationLocation();render()};
  document.querySelectorAll('[data-calendar-more]').forEach(b=>b.onclick=()=>{const key=b.dataset.calendarMore;calendarExpanded.has(key)?calendarExpanded.delete(key):calendarExpanded.add(key);render();[...document.querySelectorAll('[data-calendar-more]')].find(x=>x.dataset.calendarMore===key)?.focus({preventScroll:true})});
  for(const [id,direction]of [['calendar-prev',-1],['calendar-next',1]]){const button=document.getElementById(id);if(button)button.onclick=()=>{const next=U.addDays(calendarWindow().from,direction*S.days);S.from=next<ARCHIVE_START?ARCHIVE_START:next;S.calendarDay=S.from;syncInformationLocation();load()};}
 }
 document.querySelector('#type').value=S.type;document.querySelector('#type').onchange=e=>{S.type=e.target.value;syncInformationLocation();render()};
 const searchInput=document.querySelector('#search');searchInput.oninput=e=>{S.search=e.target.value;if(e.isComposing)return;syncInformationLocation();render();};searchInput.oncompositionend=e=>searchInput.oninput(e);
 document.querySelectorAll('[data-event]').forEach(x=>x.onclick=()=>eventDetail(x.dataset.event));bindPrintDetails();
 const top=document.querySelector('.top'),tabs=document.createElement('div');tabs.className='institution-switch';tabs.setAttribute('role','group');tabs.setAttribute('aria-label','Instituce');
 for(const name of ['PSP','Senát']){const b=document.createElement('button');b.className='institution-tab'+(S.institution===name?' active':'');b.textContent=name;b.setAttribute('aria-pressed',String(S.institution===name));b.onclick=()=>{closeModal();S.institution=name;S.search='';S.relevantOnly=false;S.type='all';if(name==='Senát'){senateView('overview');return;}S.view='overview';location.hash='#foundation/changes/overview';load();};tabs.appendChild(b)}top.insertBefore(tabs,document.querySelector('.account-actions'));
 {const b=document.createElement('button');b.id='relevantOnly';b.className='btn'+(S.relevantOnly?' active':'');b.textContent=S.view==='calendar'?(S.relevantOnly?'Jen relevantní':'Všechny relevance'):(S.relevantOnly?'Zobrazit vše':'Zobrazit relevantní');b.setAttribute('aria-pressed',String(S.relevantOnly));b.onclick=()=>{S.relevantOnly=!S.relevantOnly;localStorage.setItem('pm_relevant',String(S.relevantOnly));syncInformationLocation();render()};document.querySelector('.toolbar').prepend(b)}
 if(candidateChanges){
  const route=window.PSPInformationUI.route(),detail=!!route.id&&!route.panel,registry=route.registry||route.amendments;
  document.querySelector('.toolbar').hidden=detail;document.querySelector('.oc-search').hidden=detail;
  for(const selector of ['.period','.datepick','#current'])document.querySelector(selector).hidden=registry;
  document.querySelector('#type').hidden=registry||route.view!=='development';
  document.querySelector('#search').placeholder=registry?'Hledat číslo tisku, název nebo téma…':'Hledat tisk, PN nebo předkladatele…';
 }
 if(workspace)bindWorkspaceControls();
}
function bindWorkspaceControls(){
 const topics=workspace.topics(),main=document.querySelector('#workspace-main'),calendar=S.view==='calendar';
 const context=document.createElement('div');context.className='oc-w-topic-strip';
 context.innerHTML='<button class="btn" id="oc-topics">Témata'+(topics.length?' · '+topics.length:'')+'</button>'+
  topics.map(topic=>'<span class="oc-topic">'+E(topic)+'</span>').join('')+
  (S.view==='overview'||S.view==='changes'||S.view==='amendments'?'<button class="btn" id="oc-mark-checked">Označit za zkontrolované</button>'+
   (workspace.checked()?'<small>Poslední kontrola '+E(new Date(workspace.checked()).toLocaleString('cs-CZ',{timeZone:'Europe/Prague'}))+'</small>':''):'')+
  (calendar&&S.institution==='PSP'?'<label>Komora <select class="select" id="oc-calendar-chamber"><option value="all">Obě komory</option><option value="PSP">PSP</option><option value="Senát">Senát</option></select></label>':'');
 main.prepend(context);
 document.querySelector('#oc-topics').onclick=()=>workspace.topicFilter(render);
 document.querySelector('#password-settings').hidden=C.PREVIEW_READ_ONLY===true;
 document.querySelector('#oc-mark-checked')?.addEventListener('click',()=>{workspace.markChecked();render();document.querySelector('#oc-mark-checked')?.focus();});
 const chamber=document.querySelector('#oc-calendar-chamber');if(chamber){
  chamber.value=S.chamber||'all';
  chamber.onchange=event=>{S.chamber=event.target.value;syncInformationLocation();render();document.querySelector('#oc-calendar-chamber')?.focus();};
 }
}
function programmeHistory(e){return (e.programme_history||[]).map(old=>'<details class="field"><summary>Historický program a další pozvánka'+(eventTime(old)?' · '+E(eventTime(old)):'')+'</summary>'+eventSources(old)+realItems(old).map(i=>compactAgendaItem(old,i)).join('')+'</details>').join('')}
function eventSources(e){return '<div class="field"><label>Oficiální zdroje</label>'+(e.source_urls||[e.source_url]).filter(Boolean).map((url,n)=>'<p><a target="_blank" rel="noopener" href="'+E(url)+'">Zdroj PSP '+(n+1)+' ↗</a></p>').join('')+'</div>'}
function agendaVariants(i){return (i.source_items||[]).filter(v=>v.title!==i.title||v.summary&&v.summary!==i.summary).map(v=>'<details><summary>Další zdrojové znění bodu</summary><p>'+E(v.title)+'</p>'+(v.summary?'<p>'+E(v.summary)+'</p>':'')+(v.source_url?'<a target="_blank" rel="noopener" href="'+E(v.source_url)+'">Oficiální zdroj</a>':'')+'</details>').join('')}
function itemHtml(e,i,r=itemRel(i,e)){let p=pf(e,i),aa=af(e,i),bad=aa.filter(a=>!a.metadata?.document_hydrated),reg=(e.institution||'PSP')==='PSP'&&i.print_no?'https://www.psp.cz/sqw/ppn.sqw?ct='+encodeURIComponent(i.print_no)+'&o='+encodeURIComponent(i.print_period||e.period||10):'';return '<div class="agenda-detail"><div class="agenda-head"><strong>'+E(i.title)+'</strong>'+(workspace?'':badge(r))+'</div>'+(i.print_no?'<div class="muted">'+E(printLabel(p,i.print_no))+(p?.status?' · '+E(p.status):'')+(guarantor(p)?' · garanční: '+E(guarantor(p)):'')+(aa.length?' · '+aa.length+' PN':'')+'</div>':'')+(i.summary?'<p>'+E(i.summary)+'</p>':'')+(workspace&&relevanceTopics(r)&&relevanceReason(r)?'<small>'+E(relevanceReason(r))+'</small>':'')+(bad.length?'<p class="pnwarn">'+bad.length+' PN čeká na zpracování dokumentu; zbývající dokumenty se doplňují automaticky.'+(reg?' <a target="_blank" href="'+E(reg)+'">Ověřit na PSP</a>':'')+'</p>':'')+(i.print_no?'<button class="btn" data-print="'+E(i.print_no)+'" data-print-institution="'+E(i.print_institution||((e.institution||'PSP').includes('PSP')?'PSP':'Senát'))+'">Detail tisku a PN</button>':'')+(i.source_url?'<a target="_blank" href="'+E(i.source_url)+'">Otevřít bod</a>':'')+agendaVariants(i)+'</div>'}
function compactAgendaItem(e,i){const v=U.agendaDisclosure(i),r=itemRel(i,e),tags=workspace?calendarTopicTags(r):'';return '<details class="agenda-block'+(tags?' has-agenda-relevance':'')+'"><summary>'+(v.time?'<span class="agenda-time">'+E(v.time)+'</span>':'')+'<span class="agenda-heading">'+E(v.heading)+tags+'</span>'+(v.excerpt?'<span class="agenda-excerpt">'+E(v.excerpt)+'</span>':'')+'<span class="agenda-expand">Detail bodu</span></summary><div class="agenda-full" data-agenda-id="'+E(i.id)+'">'+itemHtml(e,i,r)+'</div></details>'}
let detailVersion=0;
function closeModal(){const panel=document.querySelector('.oc-event-drawer');if(panel){panel.close();panel.remove();if(calendarDetailFocus?.isConnected)calendarDetailFocus.focus({preventScroll:true});calendarDetailFocus=null;}detailVersion++;document.querySelector('.modalback')?.remove();const eventPage=document.querySelector('.oc-event-page');if(eventPage){eventPage.remove();document.querySelectorAll('[data-event-hidden]').forEach(el=>{el.hidden=false;delete el.dataset.eventHidden;});workspaceFocus=null;restoreWorkspace();}document.onkeydown=null}
// Presentation grouping uses only an explicit reading in the official title.
// Conflicting or absent labels remain in the unclassified group.
function agendaReading(item){
 const text=String(item.title||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
 const found=[...text.matchAll(/(?:^|[^\p{L}\d])(1\.?|2\.?|3\.?|prvni|druhe|treti)\s+cteni\b/gu)].map(m=>({'prvni':1,'druhe':2,'treti':3})[m[1]]||parseInt(m[1],10));
 return new Set(found).size===1?found[0]:0;
}
function agendaBody(e,items,order){
 if(order!=='reading')return items.map(i=>compactAgendaItem(e,i)).join('');
 return [[1,'První čtení'],[2,'Druhé čtení'],[3,'Třetí čtení'],[0,'Další body / čtení neuvedeno']].map(([key,label])=>{const own=items.filter(i=>agendaReading(i)===key);return own.length?'<section class="oc-reading-group"><h3>'+label+'</h3>'+own.map(i=>compactAgendaItem(e,i)).join('')+'</section>':'';}).join('');
}
let calendarDetailFocus=null;
function eventDetailHtml(e,order='official'){
 const its=realItems(e),r=eventRel(e),[kind,label]=calendarTypeInfo(e),plenary=e.event_type==='plénum',prints=[...new Map(its.filter(i=>i.print_no).map(i=>[(i.print_institution||e.institution)+'|'+i.print_no,i])).values()];
 const place=U.eventPlace(e),invitation=U.eventInvitation(e);
 const facts=[['Datum',e.event_date?d(e.event_date):''],['Čas',eventTime(e)],['Místo',place.venue],
  ['Adresa',place.address],['Místnost',place.room],['Pořadatelé',invitation.organisers?.join(', ')]].filter(([,value])=>value);
 return '<header class="oc-event-drawer-header"><span class="oc-event-kind cal-kind-'+kind+'">'+E(label)+(e.status==='cancelled'?' · zrušeno':'')+'</span><button class="btn close" aria-label="Zavřít detail události">✕</button></header><h2 id="calendar-event-title">'+E(e.title||e.organ_name||label)+'</h2>'+(e.organ_name&&e.organ_name!==e.title?'<p class="muted">'+E(e.organ_name)+'</p>':'')+'<dl class="oc-event-facts">'+facts.map(([k,v])=>'<div><dt>'+E(k)+'</dt><dd>'+E(v)+'</dd></div>').join('')+'</dl>'+(workspace&&relevanceTopics(r)?'<section class="oc-event-relevance has-agenda-relevance">'+calendarTopicTags(r)+(relevanceReason(r)?'<small>'+E(relevanceReason(r))+'</small>':'')+'</section>':!workspace&&Number(r.score)>=6?'<section class="oc-event-relevance"><small>Tematická shoda</small><p>'+badge(r)+'</p></section>':'')+'<section><h3>Program'+(its.length?' ('+its.length+')':'')+'</h3>'+(plenary&&its.length?'<label class="oc-agenda-order">Pořadí <select class="select" id="agenda-order"><option value="official" '+(order==='official'?'selected':'')+'>Oficiální pořadí</option><option value="reading" '+(order==='reading'?'selected':'')+'>Podle čtení</option></select></label>':'')+(its.length?agendaBody(e,its,order):'<p class="muted">Program není v dostupných podkladech uveden.</p>')+'</section>'+(prints.length?'<section><h3>Související tisky podle programu</h3><div class="oc-event-prints">'+prints.map(i=>'<button class="btn" data-print="'+E(i.print_no)+'" data-print-institution="'+E(i.print_institution||e.institution||'PSP')+'">ST '+E(i.print_no)+'</button>').join('')+'</div></section>':'')+programmeHistory(e)+invitationInfo(e)+((e.source_urls||[e.source_url]).some(Boolean)?eventSources(e):'')+'<!-- Reserved action area: future calendar export; no inactive Outlook control. -->';
}
function eventDetail(id,order='official'){
 const e=U.canonicalCalendar(S.events).find(x=>x.id===id||x.source_ids?.includes(id));if(!e)return;
 const focus=calendarDetailFocus||document.activeElement;closeModal();calendarDetailFocus=focus;
 document.body.insertAdjacentHTML('beforeend','<dialog class="oc-event-drawer" aria-labelledby="calendar-event-title">'+eventDetailHtml(e,order)+'</dialog>');
 const panel=document.querySelector('.oc-event-drawer');panel.showModal();panel.querySelector('.close').onclick=closeModal;panel.oncancel=ev=>{ev.preventDefault();closeModal()};panel.onclick=ev=>{if(ev.target===panel){const r=panel.getBoundingClientRect();if(ev.clientX<r.left||ev.clientX>r.right||ev.clientY<r.top||ev.clientY>r.bottom)closeModal()}};
 const ordering=panel.querySelector('#agenda-order');if(ordering)ordering.onchange=()=>{eventDetail(id,ordering.value);document.querySelector('#agenda-order')?.focus()};bindPrintDetails();
 if(workspace)bindMeetingActions(panel,e);
}
function bindMeetingActions(panel,event){
 const controls=document.createElement('div');controls.className='ia-controls';
 const displayTime=eventTime(event);
 const file=/^\d{2}:\d{2}(?:–\d{2}:\d{2})?$/.test(displayTime)?window.OCWorkspace.calendarFile({...event,event_time:displayTime.slice(0,5)}):null;
 controls.innerHTML='<button class="btn" data-preparation>Příprava na jednání</button>'+(file?'<button class="btn" data-ics>Export .ics</button>':'');
 panel.querySelector('.oc-event-facts').after(controls);
 controls.querySelector('[data-preparation]').onclick=async click=>{
  const button=click.currentTarget,all=realItems(event);
  const relevant=window.OCWorkspace.agendaHighlights(all,item=>itemRel(item,event),all.length);
  const items=[...new Set([...relevant,...all])];
  const periodOf=item=>pf(event,item)?.period||((item.print_institution||event.institution)==='PSP'?event.period:null);
  const caseId=item=>periodOf(item)&&item.print_no&&(item.print_institution||event.institution)==='PSP'?'psp:'+periodOf(item)+':print:'+item.print_no:null;
  button.disabled=true;
  const generation=authGeneration;
  let documents=[],warning='';
  try{documents=await window.PSPData.create(apiAll,api).meetingDocuments(relevant.map(caseId));}
  catch{warning='Přehled dokumentů se nepodařilo načíst.';}
  finally{button.disabled=false;}
  if(generation!==authGeneration||!button.isConnected)return;
  const programme=items.map((item,index)=>{
   const print=pf(event,item),relation=itemRel(item,event);
   return [String(index+1)+'. '+item.title,print?printLabel(print,item.print_no)+' · '+(print.status||'Stav neověřen'):null,
    ...(relation.topics||[]).map(area=>area.topic+(area.reason?' · '+area.reason:''))].filter(Boolean).join('\n');
  });
  const selectedDocuments=[...new Set(items.map(caseId).filter(Boolean))].flatMap(id=>documents.filter(doc=>doc.case_id===id).slice(0,4));
  const invitation=U.eventInvitation(event),location=U.eventPlace(event);
  const links=[...new Set([window.OCWorkspace.official(event.source_url),...(invitation.sources||[]).map(window.OCWorkspace.official),
   ...items.map(item=>window.OCWorkspace.official(item.source_url)),
   ...selectedDocuments.map(doc=>{const url=window.OCWorkspace.official(doc.document_url||doc.source_url);return url&&[doc.full_reference||doc.title,url].filter(Boolean).join(' · ');})].filter(Boolean))];
  workspace.copyDialog('Příprava na jednání',[event.title||event.organ_name,[d(event.event_date),eventTime(event)||'Čas neuveden',
   location.venue,location.address,location.room].filter(Boolean).join(' · '),invitation.organisers?.join(', '),invitation.context,
   invitation.speakers?.map(s=>s.name+' · '+s.role).join('\n'),
   event.status==='cancelled'?'Zrušeno':'Zveřejněný program',...programme,programme.length?'': 'Program zatím nebyl načten.',
   links.length?['Oficiální program a podklady',...links].join('\n'):'',warning].filter(Boolean).join('\n\n'));
 };
 controls.querySelector('[data-ics]')?.addEventListener('click',()=>{
  const url=URL.createObjectURL(new Blob([file],{type:'text/calendar;charset=utf-8'})),link=document.createElement('a');
  link.href=url;link.download='open-chamber-jednani.ics';link.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
 });
 const real=new Map(realItems(event).map(item=>[String(item.id),item]));
 for(const body of panel.querySelectorAll('[data-agenda-id]')){
  const item=real.get(body.dataset.agendaId);if(!item)continue;
  const print=pf(event,item);
  if(print?.institution==='PSP'&&print.period&&item.print_no){
   const id='psp:'+print.period+':print:'+item.print_no,hash='#foundation/print/'+encodeURIComponent(id);
   const url=tab=>hash+'?'+new URLSearchParams({tab,return:location.hash});
   body.insertAdjacentHTML('beforeend','<div class="ia-controls">'+[['pn','Pozměňovací návrhy'],['documents','Dokumenty'],['votes','Hlasování']].map(([tab,label])=>'<a href="'+E(url(tab))+'">'+label+'</a>').join('')+'</div>');
  }
 }
}

applyInformationRoute();
(async()=>{const h=new URLSearchParams(location.hash.slice(1));if(h.get('access_token')){save({access_token:h.get('access_token'),refresh_token:h.get('refresh_token'),expires_in:h.get('expires_in')});history.replaceState(null,'',location.pathname);return load()}if(!tok&&!ref)return login();try{if(!await ok())return login('Přihlášení vypršelo.');await load()}catch(e){login(readError(e))}})();

function informationHref(path){const q=new URLSearchParams({from:S.from,days:String(S.days),q:S.search,relevant:S.relevantOnly?'1':'0',type:S.type});return path+'?'+q;}
function syncInformationLocation(){
 if(S.institution!=='PSP')return;
 if(S.view==='calendar'){const q=new URLSearchParams({from:S.from,days:String(S.days),q:S.search,relevant:S.relevantOnly?'1':'0',group:S.calendarGroup,calendarType:S.calendarType,calendarMode:S.calendarMode||'agenda',chamber:S.chamber||'all',weekends:S.calendarWeekend?'1':'0',...(S.calendarDay?{day:S.calendarDay}:{})});history.replaceState(null,'','#calendar?'+q);return;}
 const r=window.PSPInformationUI.route(),path=location.hash.split('?')[0]||'#foundation/changes/overview';
 const q=new URLSearchParams(informationHref(path).split('?')[1]);
 for(const [k,v]of r.q)if(!['from','days','q','relevant','type','mode'].includes(k))q.set(k,v);
 if(r.view==='publications')q.set('mode','filtered');
 history.replaceState(null,'',path+'?'+q);
}
function applyInformationRoute(){
 if(!location.hash){S.institution='PSP';S.view=defaultView;return;}
 if(location.hash.startsWith('#senate/')){S.institution='Senát';const view=location.hash.slice(8).split('?')[0];S.view=['overview','calendar','prints'].includes(view)?view:'overview';S.relevantOnly=false;return;}
 if(location.hash.split('?')[0]==='#calendar'){S.institution='PSP';S.view='calendar';const q=new URLSearchParams(location.hash.split('?')[1]||'');if(q.has('from'))S.from=q.get('from');if([1,7,14,21].includes(Number(q.get('days'))))S.days=Number(q.get('days'));S.search=q.get('q')||'';S.relevantOnly=q.get('relevant')==='1';S.calendarGroup=q.get('group')||'all';S.calendarType=q.get('calendarType')||'all';S.calendarDay=q.get('day')||'';S.calendarWeekend=q.get('weekends')==='1';S.calendarMode=q.get('calendarMode')||'agenda';S.chamber=q.get('chamber')||'all';return;}
 if(!location.hash.startsWith('#foundation/'))return;
 const r=window.PSPInformationUI.route();
 S.institution='PSP';const origin=r.q.get('return')||'';
 if(r.amendments||origin.startsWith('#foundation/amendments'))S.view='amendments';
 else if(r.watched||origin.startsWith('#foundation/watched'))S.view='watched';
 else if(r.id&&!r.panel)S.view=origin.startsWith('#calendar')?'calendar':origin.startsWith('#foundation/changes/overview')?'overview':origin.startsWith('#foundation/changes/')?'changes':'prints';
 else S.view=r.registry?'prints':r.view==='overview'?'overview':'changes';
 if(/^\d{4}-\d{2}-\d{2}$/.test(r.q.get('from')||''))S.from=r.q.get('from');
 if([1,7,14,21].includes(Number(r.q.get('days'))))S.days=Number(r.q.get('days'));
 if(r.q.has('q'))S.search=r.q.get('q');
 S.relevantOnly=r.q.get('relevant')==='1';
 if(r.q.has('type'))S.type=r.q.get('type');
}
window.addEventListener('hashchange',()=>{rememberWorkspace();closeModal();applyInformationRoute();if(tok)load();});
window.addEventListener('keydown',event=>{
 if(!workspace||event.key!=='k'||event.ctrlKey||event.metaKey||event.altKey||event.target?.closest?.('input,textarea,select,[contenteditable],dialog'))return;
 const input=document.querySelector('#search');if(!input||input.closest('[hidden]'))return;
 event.preventDefault();input.focus();
});
