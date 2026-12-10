(function(root){
 'use strict';
 // Public vocabulary only. Internal client names, rationales, terms and excerpts
 // never become UI copy. Official document text takes a separate, faithful path.
 const vocabulary={
  'Hazard a ochrana hráčů':'Hazard a ochrana hráčů',
  'Kybernetická odolnost a digitální regulace':'Digitální regulace a kybernetická odolnost',
  'Nápoje a věková omezení':'Nápoje a věková omezení',
  'Obaly a zálohování':'Obaly a zálohování',
  'Online obchod a výrobky':'Online obchod a výrobky',
  'Platby a finanční infrastruktura':'Platby a finanční infrastruktura',
  'Platformová práce':'Platformová práce',
  'Taxislužba a mobilita':'Mobilita'
 };
 ["Taxislužba a mobilita","Platformová práce","Mikromobilita a sdílené dopravní prostředky","Platby a finanční infrastruktura","Kybernetická odolnost a digitální regulace","Hotovost, přístup k platbám a veřejné platební služby","Digitální identita a bezpečnost plateb","Online obchod a výrobky","Přeshraniční obchod, clo a daňové povinnosti","Nelegální prodej, padělky a dohled nad tržišti","Ochrana spotřebitele a odpovědnost platforem","Obaly a odpovědnost v e-commerce","Hazard a ochrana hráčů","Zdanění hazardu a licenční pravidla","Online sázení, identifikace a AML","Reklama, sponzoring a odpovědné hraní","Nápoje a věková omezení","Obaly a zálohování","Reklama, označování a složení nápojů","Prodej nápojů a věková omezení","Alkohol a regulace alkoholických nápojů","Spotřební daně, daňové značení a celní režim lihovin","Reklama, sponzoring a marketing alkoholu","Prodej, distribuce a ověřování věku","Obaly, recyklace a cirkulární hospodářství","Označování, složení a zdravotní politika","Nelegální obchod a ochrana trhu","EPBD a energetická náročnost budov","Automatizované stínění a řízení budov","Podpora renovací a stínicí techniky","Energetická účinnost a renovace veřejných budov","Stavební výrobky a veřejné zakázky","Potravinářské výrobky, složení a označování","Zdanění potravin a sladkých výrobků","Obaly, odpady a rozšířená odpovědnost výrobců","Reklama, marketing a ochrana dětí","Udržitelné suroviny a dodavatelské řetězce","Potravinová bezpečnost a kontrolní povinnosti","Bezpečnost hraček a požadavky na výrobky","Obaly, cirkularita a materiály","Ochrana dětí, reklama a digitální služby","Padělky, duševní vlastnictví a e-commerce","Chemická bezpečnost a požadavky na materiály hraček","Investiční pobídky a průmyslová politika","Elektronika, výrobní regulace a dodavatelské řetězce","Pracovní právo a zaměstnávání ve výrobě","Energetika a dekarbonizace průmyslu","Kybernetická bezpečnost a digitální průmysl","Zahraniční pracovníci a průmyslové investice"].forEach(t=>{if(!vocabulary[t])vocabulary[t]=t});
 const allowed=new Set(Object.values(vocabulary));
 function topic(value){return vocabulary[value]||(allowed.has(value)?value:null);}
 function project(raw={}){
  if(raw.model==='thematic-v1'){
   const level=raw.regulatory_level||'unverified',areas=raw.areas||[];
   return {state:level==='unverified'?'unevaluated':level==='none'?'evaluated_without_match':'evaluated',kind:level,
    score:({direct:9,potential:6,thematic:2,none:0})[level]??null,partial:level==='unverified',
    topics:[...new Set(areas.map(a=>a.topic).filter(Boolean))],reasons:areas.map(a=>({topic:a.topic,reason:a.reason,evidence:a.evidence,source_versions:a.source_versions}))};
  }
  const topics=[...new Set([...(raw.topics||[]),...(raw.reasons||[]).map(r=>r.topic)].map(topic).filter(Boolean))];
  return {state:raw.state||'unevaluated',score:Number.isFinite(raw.score)?raw.score:null,partial:!!raw.partial,topics,
   reasons:topics.map(t=>({topic:t,reason:'Tematická shoda: '+t+'.'}))};
 }
 function legacy(raw){const label=String(raw||'').split(':')[0].trim();return topic(label)||'';}
 // Presentation projection only. Database authorization must separately prevent
 // authenticated REST callers from reading the original internal records.
 const text=v=>String(v??'');
 function identities(value,out=new Set()){
  if(Array.isArray(value)){for(const v of value)identities(v,out);}
  else if(value&&typeof value==='object')for(const [k,v]of Object.entries(value)){if(['client','client_name','client_id'].includes(k)&&typeof v==='string')out.add(v);else identities(v,out);}
  else if(typeof value==='string'&&value.startsWith('{')&&value.includes('client')){try{identities(JSON.parse(value),out);}catch{}}
  return [...out];
 }
 function scrub(value,names){let s=text(value);for(const name of names)if(name)s=s.split(name).join('[interní subjekt]');return s;}
 function assessment(raw={}){
  if(raw.model==='thematic-v1')return {state:raw.state||'UNVERIFIED',model:raw.model,version:raw.version,
   regulatory_level:raw.regulatory_level||'unverified',material_hash:raw.material_hash,text_sha256:raw.text_sha256,
   reason:text(raw.reason),source_versions:raw.source_versions||[],parent:raw.parent,areas:(raw.areas||[]).map(a=>({
    topic:a.topic,kind:a.kind,reason:a.reason,evidence:a.evidence,provision:a.provision,act_reference:a.act_reference,source_versions:a.source_versions||[]}))};
  const names=identities(raw),clean=v=>scrub(v,names);
  const areas=raw.areas||[];
  const unique=[...new Map(areas.map(a=>{const x={topic:clean(a.topic),kind:a.kind,reason:clean(a.reason),evidence:clean(a.evidence),provision:clean(a.provision),act_reference:clean(a.act_reference),source_versions:a.source_versions||[]};return [JSON.stringify(x),x];})).values()];
  return {state:raw.state||'UNVERIFIED',version:raw.version,material_hash:raw.material_hash,text_sha256:raw.text_sha256,reason:clean(raw.reason),parent:raw.parent?{state:raw.parent.state}:undefined,source_versions:raw.source_versions||[],review_evidence:raw.review_evidence?{provision:clean(raw.review_evidence.provision),evidence:clean(raw.review_evidence.evidence)}:undefined,areas:unique};
 }
 function publicData(value,path='',names=identities(value)){
  if(Array.isArray(value)&&path.includes('/thematic_relevance?'))return value.filter(r=>Object.hasOwn(r,'regulatory_level')).map(r=>({entity_type:r.entity_type,entity_id:r.entity_id,score:({direct:9,potential:6,thematic:2,none:0})[r.regulatory_level]??null,level:({direct:'high',potential:'medium',thematic:'low',none:'none'})[r.regulatory_level]??null,reason:scrub(r.reason,names),
   ...(Array.isArray(r.topics)?{topics:r.topics.filter(area=>allowed.has(area?.topic)||Object.hasOwn(vocabulary,area?.topic)).map(area=>{
    const sources=Array.isArray(area.source_versions)?area.source_versions.filter(source=>source?.id):[];
    // Expose only the evidence relationship, not source-version records.
    const related=r.entity_type==='agenda_item'&&sources.length>0&&sources.every(source=>source.id!==r.entity_id);
    return {topic:area.topic,reason:scrub(area.reason,names),...(related?{basis:'related'}:{})};
   })}:{})}));
  if(Array.isArray(value))return value.map(v=>publicData(v,'',names));
  if(value&&typeof value==='object')return Object.fromEntries(Object.entries(value).filter(([k])=>!/^clients?(?:_|$)/.test(k)&&!['review_clients','low_clients'].includes(k)).map(([k,v])=>[k,k==='pn_relevance'?assessment(v):publicData(v,'',names)]));
  return typeof value==='string'?scrub(value,names):value;
 }
 // Same authenticated PostgREST transport; no raw-table fallback is permitted.
 const readTables=['agenda_items','amendments','committee_documents','event_watch_state','events','legislative_prints','monitor_alerts','psp_amendments','psp_cases','psp_coverage_checks','psp_coverage_scopes','psp_document_versions','psp_documents','psp_parliamentary_events','psp_source_links','psp_source_references','sync_runs'];
 const readViews=Object.fromEntries(readTables.map(t=>[t,'ui_read_'+t]));
 readViews.thematic_relevance='ui_read_thematic_relevance';
 // These two existing link relations contain only public legislative IDs.
 // Their authenticated SELECT is guarded by the same monitoring allowlist.
 const linkFields={psp_event_cases:'event_id,case_id',psp_event_documents:'event_id,document_id,relationship'};
 function readPath(path){
  const u=new URL(path,'http://local.invalid');
  if(!u.pathname.startsWith('/rest/v1/'))return path;
  const table=u.pathname.slice('/rest/v1/'.length);
  if(Object.hasOwn(linkFields,table)){
   if(u.searchParams.getAll('select').length!==1||u.searchParams.get('select')!==linkFields[table])throw Error('Unsupported legislative link projection');
   return u.pathname+u.search;
  }
  if(!Object.hasOwn(readViews,table))throw Error('Unsupported legislative read');
  u.pathname='/rest/v1/'+readViews[table];
  const select=u.searchParams.get('select');
  if(select)u.searchParams.set('select',select.replace(/(?:(\w+):)?(\b\w+)\(/g,(all,alias,t)=>readViews[t]?(alias||t)+':'+readViews[t]+'(':all));
  if(table==='thematic_relevance'){
   u.searchParams.set('select','entity_type,entity_id,regulatory_level,reason'+(select?.split(',').includes('topics')?',topics':''));
  }
  return u.pathname+u.search;
 }
 const api={project,legacy,topic,assessment,publicData,text,readPath,readViews};if(typeof module!=='undefined')module.exports=api;else root.PSPRelevance=api;
})(typeof window==='undefined'?globalThis:window);
