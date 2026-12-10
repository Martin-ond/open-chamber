(function(root){
'use strict';
const M=root.PSPFoundation;
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const categories={new_print:'Nové tisky',proposals:'Individuální PN',positions:'Stanoviska a usnesení',other:'Další dokumenty'};
const tabs={overview:'Přehled',schedule:'Harmonogram',pn:'Pozměňovací návrhy',documents:'Dokumenty',resolutions:'Usnesení',related:'Související tisky',timeline:'Legislativní vývoj'};
const views={overview:'Přehled',publications:'Nově zveřejněno',development:'Legislativní vývoj'};
const outcomes={committee_recommends_adopt:'Doporučeno ke schválení',committee_recommends_reject:'Nedoporučeno ke schválení',adopted:'Přijato',rejected:'Zamítnuto',unvotable:'Nehlasovatelné',withdrawn:'Staženo',not_voted:'Nehlasováno',repeated:'Opakované hlasování',invalid_vote:'Zmatečné hlasování',review_required:'Vyžaduje ověření'};
const uniq=xs=>[...new Set(xs)];
function route(hash=location.hash){
 const [path,query='']=hash.split('?'),q=new URLSearchParams(query);
 let id=null;try{if(path.startsWith('#foundation/print/'))id=decodeURIComponent(path.slice(18));}catch{}
 const amendments=path==='#foundation/amendments',watched=path==='#foundation/watched';
 const registry=path==='#foundation/prints'||watched;
 const panel=(path.startsWith('#foundation/changes/')||registry||amendments)&&!!q.get('case');
 if(panel)id=q.get('case');
 return {id,panel,registry,amendments,watched,view:views[path.split('/')[2]]?path.split('/')[2]:'overview',
  tab:q.get('tab')==='votes'?'votes':tabs[q.get('tab')]?q.get('tab'):'overview',q};
}
function date(v){if(!v)return 'Datum neověřeno';const d=new Date(String(v).includes('T')?v:v+'T12:00:00Z');return Number.isNaN(+d)?'Datum neověřeno':new Intl.DateTimeFormat('cs-CZ',{timeZone:'Europe/Prague',day:'numeric',month:'numeric',year:'numeric'}).format(d);}
function external(url,label='Zdroj PSP',hosts=['www.psp.cz','psp.cz','public.psp.cz']){try{const u=new URL(url);if(!['https:','http:'].includes(u.protocol)||!hosts.includes(u.hostname)||u.username||u.password)return '';return `<a href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">${esc(label)} ↗</a>`;}catch{return '';}}
function timingExternal(url,label){try{const u=new URL(url);if(u.protocol!=='https:'||u.port)return '';return external(url,label,['www.psp.cz','psp.cz','public.psp.cz','www.senat.cz','senat.cz','nalus.usoud.cz']);}catch{return '';}}
const badge=r=>(r?.score||0)>=6?`<span class="tag ${r.score>=8?'high':'medium'}">${r.kind==='direct'?'Přímá relevance':r.kind==='potential'?'Potenciální relevance – přezkum':'Tematická shoda'}</span>${r.partial?'<small class="muted">Neúplné vstupy</small>':''}`:r?.kind==='thematic'?'<span class="muted">Pouze tematická souvislost – regulatorní dopad nedoložen</span>':r?.state==='unevaluated'?'<span class="muted ia-unknown">Dosud nevyhodnoceno</span>':r?.state==='evaluated_without_match'?`<span class="muted">${r.partial?'V posouzené části bez tematické shody; vstupy neúplné':'Vyhodnoceno bez tematické shody'}</span>`:'';
function structuredContent(document){
 const content=document?.pn_content||{},readings=(content.readings||[]).slice(0,3);
 const missing=content.revision_uncertain?'Aktuální revizi nelze určit; podklady zůstávají v historii dokumentu.':document?.content_state==='partial'?'Chybí úplné zpracování jedné nebo více příloh.':document?.extraction_state!=='read'?'Dokument dosud není přečten.':!readings.length?'Konkrétní shrnutí zatím není k dispozici.':'';
 const sourceUrls=uniq([document?.source_url,...readings.map(r=>r.source_url)].filter(Boolean));
 const labels={source_extract:'Zdrojový výtah',source_reading:'Doložené analytické čtení'};
 const texts=readings.map(r=>{
  if(readings[0].kind==='source_reading'&&r.kind==='source_extract')return `<details><summary>${labels.source_extract}</summary><p>${esc(r.text)}</p>${external(r.source_url,'Oficiální dokument')}</details>`;
  const excerpt=r.kind==='source_reading'?root.OCWorkspace?.operativeExcerpt(r.text,420):root.OCWorkspace?.briefText(r.text,420);
  return `<p>${esc(excerpt||r.text)}</p><small class="muted">${labels[r.kind]||'Zdrojový podklad'}${r.review?' · vyžaduje kontrolu':''}</small>${excerpt&&excerpt!==r.text?`<details><summary>Úplný obsah podkladu</summary><blockquote>${esc(r.text)}</blockquote></details>`:''}`;
 }).join('');
 const kinds={obligation:'Navrhovaná povinnost',prohibition:'Navrhované omezení',permission:'Navrhované oprávnění',right:'Navrhovaný nárok',condition_or_exception:'Podmínka nebo výjimka',amount_or_budget:'Navrhovaná částka'};
 const effects=(content.effects||[]).slice(0,2).map(e=>{const label=uniq(e.kinds.map(k=>kinds[k]).filter(Boolean)).join(' · ');return label?`<p><strong>${esc(label)}</strong>: ${esc(e.text)}</p>`:'';}).join('');
 const citations=(content.citations||[]).filter(q=>!readings.some(r=>r.text===q.quote)).slice(0,4);
 const evidence=readings.length||citations.length?`<details><summary>Podklad a citace</summary>${citations.map(q=>`<blockquote>${esc(q.quote)}</blockquote>${external(q.source_url,'Zdroj citace')}`).join('')}${sourceUrls.map(url=>external(url,'Oficiální dokument')).join(' · ')}</details>`:'';
 const history=(document?.pn_history||[]).length?`<details><summary>Další obsahové podklady</summary>${document.pn_history.map(h=>`${h.detected_at?`<p class="muted">Zachyceno ${date(h.detected_at)}</p>`:''}${h.readings.map(r=>`<p>${esc(r.text)}</p>${external(r.source_url,'Zdroj historického podkladu')}`).join('')}`).join('')}</details>`:'';
 return `<section class="ia-panel oc-pn-content"><h3>Co PN navrhuje</h3>${texts}${missing?`<p class="ia-note">${missing}</p>`:''}${sourceUrls.map(url=>external(url,'Oficiální dokument')).join(' · ')}${effects?`<section><h3>Praktický dopad</h3>${effects}<small class="muted">Doložené navrhované znění; účinek závisí na přijetí.</small></section>`:''}${evidence}${history}</section>`;
}

function caseRelevanceLabel(c){if(c.processing_scope==='metadata_only')return 'Pouze evidence mimo aktivní monitoring';if(c.processing_scope==='needs_verification')return 'Rozsah monitoringu není ověřen';return c.relevance?.state==='evaluated_without_match'?(c.relevance.partial?'V posouzené části bez tematické shody; obsah neúplný':'Vyhodnoceno bez tematické shody'):c.relevance?.partial?'Neúplný obsah; témata dosud nevyhodnocena':'Témata dosud nevyhodnocena';}
function currentState(c){const p=M.legislativePhase(c);return p.event&&M.thirdReadingEvidence(p.event,c)?'3. čtení · doloženo stenozáznamem':({'Senát':'v Senátu','Prezident':'u prezidenta republiky','Sbírka zákonů':'fáze vyhlášení ve Sbírce zákonů','KONEC':'ukončeno dle registru PSP'})[p.label]||p.label;}
// Registry phases use Czech labels; they are evidence of a step, never completion.
function processStage(label){
 if(['submitted','government','first_reading','committee','second_reading','third_reading','senate','president','promulgated'].includes(label))return label;
 if(/^(?:START|Přijímáno do PS|Předloženo)$/i.test(label||''))return 'submitted';
 if(label==='Vláda')return 'government';
 const reading=String(label||'').match(/^([123])\. čtení(?:$|[ (\-])/);
 if(reading)return ['first_reading','second_reading','third_reading'][Number(reading[1])-1];
 return ({'Výbory':'committee','Věcně příslušný výbor':'committee','Garanční výbor':'committee','Senát':'senate','Prezident':'president','Sbírka zákonů':'promulgated'})[label]||null;
}
function referenceName(ref,kind,period){return kind==='person'?(ref.person_name_verified===true&&ref.person_name?ref.person_name:''):(ref.organ_name_verified===true&&ref.organ_name?ref.organ_name:root.OCWorkspace?.committeeName?.(period,ref.organ_id)||'Výbor bez ověřeného názvu');}
function eventSummary(e){
 const text=e.summary||'',parts=text.split(' · ').map(x=>x.trim()),stage=parts[0],action=parts[1];
 if(stage==='START'&&action==='předložen')return 'Předložení návrhu';
 if(parts[2]==='Vláda'&&action==='rozeslán')return 'Rozesláno vládě';
 if(parts[2]==='Vláda'&&action==='doručen')return 'Doručeno vládě';
 const readings={'1. čtení':'první','2. čtení':'druhé','3. čtení':'třetí'};
 if(readings[stage]&&action==='zahájeno'&&(parts.length===2||parts.length===3&&parts[2]===stage))return `Zahájeno ${readings[stage]} čtení.`;
 if(stage==='2. čtení'&&parts.length===3&&action==='podrobná rozprava'&&parts[2]==='ukončena')return 'Ukončena podrobná rozprava ve druhém čtení.';
 if(stage==='Sbírka zákonů'&&action==='odeslán'&&(parts.length===2||parts.length===3&&parts[2]==='KONEC'))return 'Zákon odeslán k vyhlášení ve Sbírce zákonů.';
 return text==='Odesíláno do Senátu · doručen · Senát'?'Návrh byl doručen Senátu':({lifecycle:'Zaznamenán procesní úkon; bližší popis není doložen',document_publication:'Zveřejnění dokumentu',vote:'Hlasování PSP'})[text]||text||'Popis úkonu není doložen';
}
function briefTitle(c){
 const title=String(c.short_title_verified===true&&c.short_title||c.title||'Název neověřen').replace(/^Návrh poslanců[\s\S]*?na vydání (?:ústavního )?zákona,?\s*/i,'').replace(/^Vládní návrh (?:ústavního )?zákona, kterým se (?:mění|doplňuje)\s*/i,'').replace(/^kterým se (?:mění|doplňuje)\s*/i,'').replace(/^zákon č\.\s*[\d/]+ Sb\.,?\s*/i,'').replace(/,\s*ve znění pozdějších předpisů[\s\S]*$/i,'').trim();
 return title.length>110?title.slice(0,107).replace(/\s+\S*$/,'')+'…':title.charAt(0).toLocaleUpperCase('cs')+title.slice(1);
}
function briefDate(v){return v?date(v).replace(/\s*\d{4}$/,'').trim():'neověřeno';}
function agendaGroups(events){
 const groups=[],known=new Map();
 for(const e of events){
  // Group records of one official publication, not presumed physical events.
  const link=/^https:\/\/(?:public|www)\.psp\.cz\/zprava\/\d+\/?$/.test(e.source_url||'');
  const key=link?JSON.stringify([e.source_url,e.title,e.institution,e.status,e.room||e.raw?.room||'',e.location||e.raw?.location||'']):null;
  if(key&&known.has(key)){known.get(key).occurrences.push(e);continue;}
  const g={e,occurrences:[e]};groups.push(g);if(key)known.set(key,g);
 }
 return groups;
}
function venue(e){return e.venue==='plenary'?'PLÉNUM PSP':e.venue==='committee'?(e.body_name||'VÝBOR — NÁZEV NEOVĚŘEN'):e.venue==='publication'?'ZVEŘEJNĚNÍ DOKUMENTU':e.body_name||'LEGISLATIVNÍ POSTUP';}
function create(read,readSlice){
 const briefCache=new Map(),feedBriefCache=new Map(),briefInFlight=new Set();
 let pnFilter=null,pnObserver=null;
 const source=root.PSPData.create(read,readSlice),cache=new Map(),cacheTimes=new Map(),previews=new Map(),inflight=new Map(),limits=new Map(),scrolls=new Map();
 let epoch=0,pending=null,loaded=null,failure=null,model=null,panelModel=null,options={},lastHash=null,renderedHash=null;
 let pnAlerts=[],pnFailure=false,pnLoaded=false;const certificateCache=new Map(),certificateReviews=new Map();let certificateFailure=false;
 let programmeRows=[],programmeLoaded=false,signalFailure=false;
 const surfaces=new Map(),documentGroups=new Map();let renderContainer=null,focusOrigin=null,notify=null;
 function masterHash(hash=location.hash){const [path='#foundation/changes/overview',qs='']=(hash||'#foundation/changes/overview').split('?'),q=new URLSearchParams(qs);for(const k of ['case','tab','pn','pnq','pnrel','doc','event','publications'])q.delete(k);return path+(q.size?'?'+q:'');}
 function baseKey(o,r=route()){return r.id&&!r.panel?'case:'+r.id:r.amendments?'amendments':r.registry?'registry':'feed:'+o.from+':'+o.days;}
 function key(o){const r=route();return baseKey(o,r)+(r.panel?'|panel:'+r.id:'')+(source.certificateFacts&&r.q.get('pn')?'|certificate:'+r.q.get('pn'):'');}
 function remember(){if(!renderContainer||!renderedHash)return;const master=renderContainer.querySelector('.ia-master'),drawer=renderContainer.querySelector('.ia-drawer');
  const scope=master||renderContainer.querySelector('.foundation-next');if(!scope)return;
  if(!master||master.getClientRects().length)surfaces.set(masterHash(renderedHash),{top:master?.scrollTop||0,open:[...scope.querySelectorAll('details')].map((d,i)=>d.open?i:-1).filter(i=>i>=0)});
  scrolls.set(renderedHash,{page:root.scrollY||0,drawer:drawer?.scrollTop||0,agenda:renderContainer.querySelector('.oc-agenda-scroll')?.scrollTop||0});
 }
 function reset(){epoch++;pnFilter=null;pnObserver?.disconnect();briefCache.clear();feedBriefCache.clear();briefInFlight.clear();cache.clear();cacheTimes.clear();previews.clear();inflight.clear();limits.clear();scrolls.clear();surfaces.clear();documentGroups.clear();certificateCache.clear();certificateReviews.clear();certificateFailure=false;pending=loaded=failure=model=panelModel=null;renderedHash=lastHash=null;pnAlerts=[];pnFailure=false;pnLoaded=false;programmeRows=[];programmeLoaded=false;signalFailure=false;}
 function available(k){const value=cache.get(k);if(value&&Date.now()-cacheTimes.get(k)>300000){cache.delete(k);cacheTimes.delete(k);return null;}return value;}
 async function cached(k,fetcher){
  const hit=available(k);if(hit&&Date.now()-cacheTimes.get(k)<60000)return hit;
  const version=epoch;if(!inflight.has(k))inflight.set(k,fetcher());const work=inflight.get(k);
  try{const value=await work;if(version===epoch){cache.delete(k);cache.set(k,value);cacheTimes.set(k,Date.now());previews.delete(k);
    while(cache.size>12){const oldest=cache.keys().next().value;cache.delete(oldest);cacheTimes.delete(oldest);}}
   return value;
  }finally{if(inflight.get(k)===work)inflight.delete(k);}
 }
 async function ensure(o){options={...o};const k=key(o),r=route(),bk=baseKey(o,r),hit=available(bk);
  if(pending===k||loaded===k&&(failure||hit&&Date.now()-cacheTimes.get(bk)<60000))return false;
  const version=epoch;pending=k;failure=null;panelModel=null;
  if(o.workspace&&source.publicationSignals&&!r.registry&&!r.amendments&&(!r.id||r.panel)){
   cached('publication-signals',source.publicationSignals).then(()=>{if(version===epoch){signalFailure=false;notify?.();}})
    .catch(()=>{if(version===epoch){signalFailure=true;notify?.();}});
  }
  if(source.programme&&(r.registry||r.id)&&!r.amendments)cached('programme:'+M.timingDay(new Date().toISOString()),()=>source.programme()).then(rows=>{if(version===epoch){programmeRows=rows;programmeLoaded=true;notify?.();}}).catch(()=>{if(version===epoch){programmeRows=[];programmeLoaded=false;notify?.();}});
  // Independent, shared per-session request. Never hold the first useful feed
  // or dossier render behind the alert history request.
  pnLoaded=false;pnFailure=false;
  const loadPNAlerts=r.id||!r.amendments&&!r.registry&&(r.view==='development'||!options.workspace&&r.view==='overview');
  if(loadPNAlerts&&source.pnAlerts)cached('pn-alerts:'+(r.id||'all'),()=>source.pnAlerts(r.id||null)).then(rows=>{
   if(version!==epoch||pending!==k&&loaded!==k)return;
   pnAlerts=rows;pnFailure=false;pnLoaded=true;
   root.PSPPNRelevance?.apply(r.panel?panelModel:model,rows);notify?.();
  }).catch(()=>{if(version===epoch){pnAlerts=[];pnFailure=true;pnLoaded=false;notify?.();}});
  const progress=tables=>{if(version===epoch&&pending===k&&!available(bk)){
    previews.set(bk,root.PSPProject.project(tables));while(previews.size>12)previews.delete(previews.keys().next().value);notify?.();}};
  try{
   const main=cached(bk,async()=>{if(r.id&&!r.panel)return root.PSPProject.project(await source.print(r.id,{onPreview:progress}));
    if(r.registry||r.amendments)return root.PSPProject.project(await source.registry({amendmentResults:r.amendments}));
    const range=root.PSPUtils.windowFor(o.from,o.days,true);
    const {tables,index=[]}=await source.feed(new Date(root.PSPUtils.addDays(range.to,-1)+'T12:00:00Z'),o.days,{light:true});
    return {...root.PSPProject.project(tables),printTitles:new Map(index.filter(c=>c.title).map(c=>[c.id,c.title]))};
   }).then(base=>{if(version===epoch&&pending===k){model=base;if(r.panel)notify?.();}return base;});
   // A drawer dossier does not depend on completion of the master feed.
   const selected=r.panel?cached('case:'+r.id,async()=>root.PSPProject.project(await source.print(r.id))):Promise.resolve(null);
   const [base,detailModel]=await Promise.all([main,selected]);
   if(version!==epoch||pending!==k)return false;model=base;panelModel=detailModel;
   const amendment=(detailModel||base).cases.flatMap(c=>c.amendments).find(a=>a.id===r.q.get('pn'));certificateFailure=false;
   if(amendment&&source.certificateFacts&&Object.values(amendment.result_checks||{}).some(c=>c.certification_state==='COMPLETE')){
    try{const facts=await cached('certificate:'+amendment.id,()=>source.certificateFacts(amendment.id));if(version===epoch&&pending===k){
     certificateCache.set(amendment.id,M.certificateFacts(amendment,facts));
     certificateReviews.set(amendment.id,new Set(facts.filter(c=>c.state==='COMPLETE'&&c.individual_result!=null&&!M.certificateFacts(amendment,[c]).length).map(c=>['committee','plenary'].includes(c.venue)?c.venue:'*')));
    }}catch{if(version===epoch&&pending===k)certificateFailure=true;}
   }
   if(version!==epoch||pending!==k)return false;
   if(loadPNAlerts&&source.pnAlerts)root.PSPPNRelevance?.apply(r.panel?detailModel:base,pnAlerts);
   loaded=k;return true;
  }catch(e){if(version!==epoch||pending!==k)return false;
   failure=e.message==='AUTH'?'Přihlášení vypršelo.':e.status===402?'Datová služba je dočasně nedostupná (HTTP 402). Automatické opakování je pozastaveno.':e.message==='TIMEOUT'?'Služba neodpověděla včas. Načítání bylo ukončeno.':'Data se nepodařilo načíst. Zkuste načtení zopakovat.';
   loaded=k;panelModel=null;if(!available(bk))model=null;return true;
  }finally{if(version===epoch&&pending===k)pending=null;}
 }

 function href(path,params={}){const q=new URLSearchParams();q.set('from',options.from||root.PSPUtils.dateKey());q.set('days',options.days||14);q.set('q',options.search||'');q.set('relevant',options.relevantOnly?'1':'0');q.set('type',options.type||'all');for(const [k,v]of Object.entries(params)){if(v===null||v===undefined||(v===''&&!['q','type'].includes(k)))q.delete(k);else q.set(k,String(v));}return path+'?'+q;}
 const anchor=(text,url,cls='')=>`<a class="${cls}" data-route ${cls==='active'?'aria-current="page"':''} href="${esc(url)}">${text}</a>`;
 function returnHash(){const value=route().q.get('return')||'';return /^#(?:calendar|foundation\/(?:prints|amendments|watched|changes\/(?:overview|publications|development)))(?:\?|$)/.test(value)?value:href(options.view==='prints'?'#foundation/prints':'#foundation/changes/overview');}
 function printHref(c,tab='overview',extra={}){const r=route();return href('#foundation/print/'+encodeURIComponent(c.id),{tab,return:r.id?returnHash():location.hash||href('#foundation/changes/overview'),...extra});}
 function caseTitle(c){const title=c.title||'Název neověřen';const excerpt=title.replace(/^Návrh poslanců[\s\S]*?na vydání zákona,\s*/i,'');return excerpt.charAt(0).toLocaleUpperCase('cs')+excerpt.slice(1);}
 const caseLink=(c,number=true)=>anchor(`${number?'ST '+esc(c.print_no)+' · ':''}${esc(briefTitle(c))}`,printHref(c),'ia-case-link');
 function tabLink(c,tab,label,extra={}){return anchor(label,printHref(c,tab,extra),'ia-count');}
 function quickHref(c,tab='overview',extra={}){
  const [path]=masterHash().split('?'),q=route().q;
  for(const key of ['case','tab','pn','doc','event'])q.delete(key);
  for(const [key,value]of Object.entries({case:c.id,tab,...extra}))if(value!=null)q.set(key,value);
  return path+'?'+q;
 }
 const matchesTopics=topics=>root.OCWorkspace?.matches(options.workspace?.topics()||[],topics)||!root.OCWorkspace;
 const watchButton=c=>options.workspace?`<button class="btn oc-watch" data-watch-case="${esc(c.id)}" aria-pressed="${options.workspace.watched(c.id)}">${options.workspace.watched(c.id)?'Sledováno':'Sledovat tisk'}</button>`:'';
 const reportItems=new Map();
 function reportButton(id,title,text,url){
  if(!options.workspace)return '';
  reportItems.set(id,[title,text,root.OCWorkspace.official(url)].filter(Boolean).join('\n'));
  return `<label class="oc-report-item"><input type="checkbox" data-report-item="${esc(id)}" ${options.workspace.reported(id)?'checked':''}> Do briefingu</label>`;
 }
 function pnFilterSpec(){
  const outcome=route().q.get('outcome')||'all',topics=options.workspace?.topics()||[];
  return {outcome,topic:Boolean(topics.length||options.relevantOnly),key:masterHash()+'|'+[...topics].sort().join('|')+'|'+Number(options.relevantOnly)};
 }
 function hasCertificate(a){return Object.values(a.result_checks||{}).some(c=>c.certification_state==='COMPLETE');}
 function withTopics(a,rows){
  const item={...a};
  if(rows.length)root.PSPPNRelevance?.apply({cases:[{id:a.case_id,amendments:[item]}]},rows);
  return item.relevance;
 }
 async function loadPNFilters(redraw){
  const spec=pnFilterSpec();
  if(!spec.topic&&spec.outcome==='all'||!source.pnBriefTopics||pnFilter?.key===spec.key)return;
  const scan={...spec,pending:true,topics:new Map(),certificates:new Map()};
  pnFilter=scan;
  const version=epoch;
  try{
   const candidates=amendmentRows(true);
   for(let i=0;i<candidates.length;i+=80){
    if(version!==epoch||pnFilterSpec().key!==spec.key||!route().amendments)return;
    const batch=candidates.slice(i,i+80).map(({a})=>a);
    const [topics,certificates]=await Promise.all([
     spec.topic?source.pnBriefTopics(batch.map(a=>a.id)):[],
     spec.outcome!=='all'?source.certificateFactsBatch(batch.filter(hasCertificate).map(a=>a.id)):new Map()
    ]);
    const byId=new Map();
    for(const row of topics){if(!byId.has(row.entity_id))byId.set(row.entity_id,[]);byId.get(row.entity_id).push(row);}
    for(const a of batch){
     if(spec.topic)scan.topics.set(a.id,withTopics(a,byId.get(a.id)||[]));
     if(certificates.has(a.id))scan.certificates.set(a.id,M.certificateFacts(a,certificates.get(a.id)));
    }
   }
  }catch{scan.failed=true;}
  finally{
   scan.pending=false;
   if(version===epoch&&pnFilter===scan&&route().amendments&&pnFilterSpec().key===scan.key){remember();redraw();}
   else if(pnFilter===scan)pnFilter=null;
  }
 }
 function amendmentRows(ignoreEvidence=false){
  const q=route().q,period=q.get('pnperiod')||(options.workspace?.checked()?'since':'7d'),author=q.get('author')||'',print=q.get('print')||'',state=q.get('pnstate')||'',outcome=q.get('outcome')||'all';
  const timestamp=a=>a.document?.published_at||a.document?.published_on||'';
  const search=String(options.search||'').trim(),printSearch=search.match(/^ST\s*(\d+)$/i),exactPN=search.match(/^(?:PN|SD)\s*(\d+)$/i);
  const {key,topic}=pnFilterSpec(),scan=pnFilter?.key===key?pnFilter:null;
  if(!ignoreEvidence&&(topic||outcome!=='all')&&source.pnBriefTopics&&(!scan||scan.pending||scan.failed))return [];
  return model.cases.map(c=>({c,rows:(print&&c.id!==print||printSearch&&String(c.print_no)!==printSearch[1]||q.get('pnwatch')==='1'&&!options.workspace.watched(c.id))?[]:M.pnList(c,{search:printSearch||exactPN?'':search}).matched
   .filter(a=>{
    if(exactPN&&String(a.sd_no)!==exactPN[1])return false;
    if(!ignoreEvidence){
     const relevance=scan?.topics.get(a.id)||a.relevance;
     if(!matchesTopics(relevance?.topics)||options.relevantOnly&&!M.relevant({...a,relevance}))return false;
     if(outcome!=='all'){
      const result=M.pnProcess(a,c,scan?.certificates.get(a.id)||[]);
      const own=result.results.filter(o=>o.venue==='plenary'&&['adopted','rejected','withdrawn','not_voted','unvotable'].includes(o.state));
      if(outcome==='unverified'?(!result.review&&own.length):(result.review||!own.some(o=>o.state===outcome)))return false;
     }
    }
    return (!author||a.proposer===author)&&
     (!state||(state==='published')===!!(a.document?.published_at||a.document?.published_on))&&
     root.OCWorkspace.publicationWindow(timestamp(a),period,{checked:options.workspace?.checked(),from:q.get('pnfrom'),to:q.get('pnto')});
   }).sort((a,b)=>timestamp(b).localeCompare(timestamp(a)))})).filter(group=>group.rows.length)
   .sort((a,b)=>timestamp(b.rows[0]).localeCompare(timestamp(a.rows[0])))
   .flatMap(({c,rows})=>rows.map(a=>({a,c})));
 }
 function adjacentPN(id){
  if(!route().amendments)return '';
  const all=amendmentRows(),i=all.findIndex(row=>row.a.id===id);
  if(i<0)return '';
  return `<nav class="oc-pn-adjacent" aria-label="Pohyb ve výběru PN">${all[i-1]?anchor('← Předchozí',quickHref(all[i-1].c,'pn',{pn:all[i-1].a.id})):''}<small>${i+1} z ${all.length}</small>${all[i+1]?anchor('Další →',quickHref(all[i+1].c,'pn',{pn:all[i+1].a.id})):''}</nav>`;
 }
 function amendments(){
  const q=route().q,rows=amendmentRows(),key='amendments:'+masterHash();
  const select=(key,label,entries,fallback='')=>`<label>${label}<select class="select" data-ia-input="${key}">${entries.map(([value,name])=>`<option value="${esc(value)}" ${(q.get(key)||fallback)===value?'selected':''}>${esc(name)}</option>`).join('')}</select></label>`;
  const periods=[['7d','Posledních 7 dní'],['24h','Posledních 24 hodin'],...(options.workspace?.checked()?[['since','Od poslední kontroly']]:[]),['custom','Vlastní období'],['all','Celý archiv PN']];
  const prints=[['','Všechny tisky'],...model.cases.filter(c=>c.amendments.length).map(c=>[c.id,'ST '+c.print_no+' · '+briefTitle(c)])];
  const authors=[['','Všichni'],...uniq(model.cases.flatMap(c=>c.amendments.map(a=>a.proposer).filter(Boolean))).sort((a,b)=>a.localeCompare(b,'cs')).map(a=>[a,a])];
  const evidence=[['','Vše'],['published','S datem publikace'],['undated','Bez ověřeného data publikace']];
  const results=[['all','Všechny výsledky'],['adopted','Přijetí doloženo'],['rejected','Zamítnutí doloženo'],['withdrawn','Staženo'],['unvotable','Nehlasovatelné'],['not_voted','Nehlasováno'],['unverified','Bez doloženého výsledku']];
  const labels={pnperiod:periods,print:prints,author:authors,pnstate:evidence,outcome:results,pnwatch:[['1','Sledované tisky']],pnfrom:[],pnto:[]};
  const chips=Object.entries(labels).filter(([field])=>q.get(field)&&q.get(field)!=='all'||field==='pnperiod'&&q.get(field)==='all')
   .map(([field,entries])=>`<button class="btn oc-filter-chip" data-filter-clear="${field}" aria-label="Odebrat filtr">${esc(entries.find(([value])=>value===q.get(field))?.[1]||q.get(field))} ×</button>`).join('');
  const spec=pnFilterSpec(),scan=pnFilter?.key===spec.key?pnFilter:null;
  const waiting=(spec.topic||spec.outcome!=='all')&&source.pnBriefTopics&&(!scan||scan.pending);
  const byCase=new Map();
  for(const {a,c} of rows){
   if(!byCase.has(c.id))byCase.set(c.id,{c,rows:[]});
   byCase.get(c.id).rows.push(a);
  }
  const shown=[...byCase.values()].slice(0,limits.get(key)||8);
  const card=(a,c)=>{
   const publication=a.document?.published_at||a.document?.published_on,detected=a.document?.first_detected_at;
   const content=briefCache.get(a.id)?.content;
   const result=pnListOutcome(a,c),relevance=briefCache.get(a.id)?.relevance||a.relevance;
   return `<article class="ia-pn-row" data-pn-row="${esc(a.id)}"><div class="ia-row">${anchor('PN '+esc(a.sd_no),quickHref(c,'pn',{pn:a.id}))}
    <small>${esc(a.proposer||'Předkladatel nedoložen')} · ${publication?'Zveřejněno '+date(publication):detected?'První detekce '+date(detected):'Datum publikace nedoloženo'}</small></div>
    <div class="oc-pn-excerpt">${pnSummary(a,c,content)}</div>${content?.effects?.length?`<p class="oc-pn-effect"><strong>Dopad návrhu</strong> ${esc(root.OCWorkspace.briefText(content.effects[0].text,180))}</p>`:''}
    <div class="oc-pn-meta">${result?`<span>${esc(result)}</span>`:''}${(relevance?.topics||[]).length?`<small>${relevance.topics.slice(0,2).map(esc).join(' · ')}</small>`:relevance?.state==='evaluated_without_match'?'':'<small>Tematicky nevyhodnoceno</small>'}</div></article>`;
  };
  return `<header class="oc-page-heading"><h1>Pozměňovací návrhy</h1></header>
   <div class="oc-pn-toolbar">${select('pnperiod','Období',periods,options.workspace?.checked()?'since':'7d')}
   <label><input type="checkbox" data-ia-input="pnwatch" ${q.get('pnwatch')==='1'?'checked':''}> Sledované tisky</label>
   <details data-doc-group="pn-filters"><summary>Další filtry</summary><div class="ia-controls oc-pn-filters">${select('print','Tisk',prints)}${select('author','Předkladatel',authors)}${select('pnstate','Publikace',evidence)}${select('outcome','Plénum',results,'all')}</div></details>
   ${q.get('pnperiod')==='custom'?['pnfrom','pnto'].map((field,i)=>`<label>${i?'Do':'Od'} <input class="input" type="date" data-ia-input="${field}" value="${esc(q.get(field))}"></label>`).join(''):''}</div>
   ${chips?`<div class="oc-active-filters" aria-label="Aktivní filtry">${chips}</div>`:''}
   ${waiting?'<p role="status">Ověřuji vybrané filtry…</p>':scan?.failed?'<p role="status">Výběr se nepodařilo ověřit. <button class="btn" data-pn-filter-retry>Opakovat načtení</button></p>':`<p class="muted">${rows.length} odpovídajících PN v ${byCase.size} tiscích</p>`}${observationPanel()}
   ${shown.map(({c,rows})=>`<section class="oc-pn-group"><header><h2>${anchor('ST '+esc(c.print_no)+' · '+esc(briefTitle(c)),quickHref(c))}</h2><small>${rows.length} ve výběru z ${c.pn_total} evidovaných</small></header>
    ${rows.slice(0,2).map(a=>card(a,c)).join('')}
    ${rows.length>2?`<details data-doc-group="pn-group-${esc(c.id)}"><summary>Další PN · ${rows.length-2}</summary>${rows.slice(2,limits.get('pn-group:'+c.id)||14).map(a=>card(a,c)).join('')}${more('pn-group:'+c.id,Math.min(rows.length,limits.get('pn-group:'+c.id)||14),rows.length)}</details>`:''}</section>`).join('')||(waiting||scan?.failed?'':'<p class="empty">V tomto období nejsou doložené publikace odpovídající výběru.</p>')}${more(key,shown.length,byCase.size)}`;
 }

 function observationPanel(){
  const rows=available('pn-observations'),canonical=new Set(model.cases.flatMap(c=>c.amendments.map(a=>a.id)));
  const observed=new Map();
  for(const row of rows||[]){
   if(!row.id||observed.has(row.id)||canonical.has(row.id))continue;
   observed.set(row.id,row);
  }
  const body=[...observed.values()].slice(0,30).map(row=>{
   const summary=row.kind==='amendment_summary';
   const label=summary?'Souhrn PN v RSS':row.verification==='export_only'?'Kandidát ze ZIP · čeká na ověření':'Zjištěno v registru · čeká na kanonickou evidenci';
   return `<p><strong>ST ${esc(row.print_no)}${summary?'':' · SD '+esc(row.sd_no)}</strong> · ${label} · ${date(row.published_at||row.observed_at)} ${external(root.OCWorkspace.official(row.source_url||row.url),'Oficiální zdroj')}</p>`;
  }).join('');
  return `<details class="oc-observations" data-doc-group="pn-observations"><summary>Předběžná pozorování</summary><p class="muted">Samostatný výpis z posledních krátkých kontrol. Do počtu evidovaných PN se nezapočítává.</p>
  ${rows?body||'<p class="muted">V dostupném vzorku nejsou další položky.</p>':'<button class="btn" data-pn-observations>Načíst výpis</button>'}</details>`;
 }
 function nav(entries,active,c){return `<nav class="ia-tabs" aria-label="${c?'Detail tisku':'Pohledy nových změn'}">${Object.entries(entries).map(([v,label])=>anchor(label,c?printHref(c,v):href('#foundation/changes/'+v),v===active?'active':'')).join('')}</nav>`;}
 function proof(e){const ref=e.evidence||{},quote=ref.quote||ref.identity_quote;return `<details class="ia-proof"><summary>Podklad a oficiální zdroje</summary>${external(ref.source_url,'Oficiální podklad')} ${external(ref.debate_url,'Stenozáznam bodu')} ${external(ref.vote_url,'Hlasování PSP')}${quote?`<blockquote>${esc(quote)}</blockquote>`:''}${!ref.source_url&&!ref.vote_url?'<p class="muted">Přímý podklad zde není dostupný; úplný seznam zdrojů je v záložce Dokumenty a zdroje.</p>':''}</details>`;}
 function caseTitleTopics(c){return root.OCWorkspace?.agendaTitleTopics(c?.title)||[];}
 function caseTopics(c){return uniq([...(c?.topics||[]),...caseTitleTopics(c)]);}
 function caseTopicLabel(c,reason=false){
  if(c.own_topics?.length){
   const relevance=c.relevance?.topics?.length?c.relevance:{topics:c.own_topics};
   const why=reason&&relevance.reasons?.find(r=>r.reason)?.reason;
   return entityTopics(relevance)+(why?`<p>${esc(why)}</p>`:'');
  }
  const titles=caseTitleTopics(c);
  if(titles.length)return `<small class="oc-agenda-topic">${reason?'Výslovně uvedeno v názvu tisku':'Téma v názvu'} · ${titles.map(esc).join(' · ')}</small>`;
  return entityTopics(null,(c.topics||[]).slice(0,3),'Souvisící téma');
 }
 function entityTopics(own,related=[],contextLabel='Téma souvisejícího tisku'){
  const topics=(own?.topics?.length?own.topics:related).slice(0,3);
  return topics.length?`<small class="oc-agenda-topic">${own?.topics?.length?(own.kind==='direct'?'Přímá relevance':'Tematická souvislost'):contextLabel} · ${topics.map(esc).join(' · ')}</small>`:'';
 }
 function doc(d,c){return `<article class="ia-document"><div class="ia-row"><strong>${esc(d.full_reference||d.title||'Dokument')}</strong>${badge(d.relevance)}</div><p>${esc(d.title)}</p>${options.workspace?entityTopics(d.relevance,d.document_kind==='written_amendment'?[]:c.own_topics):''}<p class="muted">${caseLink(c)} · Zveřejněno ${date(d.published_at||d.published_on)}${d.date_basis==='detected'?` · Zjištěno ${date(d.display_date)}`:''}</p><p class="muted">${d.content_state==='partial'?'Přečtena pouze část dokumentu; úplnost příloh není doložena':d.extraction_state==='read'?'Obsah přečten':'Obsah čeká na zpracování'}</p>${external(d.source_url,'Dokument PSP')}${(d.required_parts||[]).length?`<details><summary>Všechny přílohy (${d.required_parts.length})</summary><ul>${d.required_parts.map(p=>`<li>${external(p.url,p.label||'Příloha')}</li>`).join('')}</ul></details>`:''}${(d.versions||[]).length?`<details><summary>Verze a formáty (${d.versions.length})</summary>${d.versions.map(v=>`<p>${esc(v.media_type)} · ${esc(v.extraction_state)}<br><code>${esc(v.content_sha256)}</code>${v.extraction_state==='read'?`<br><button class="btn" data-ia-text="${esc(v.id)}">Načíst veřejný text</button>`:''}</p>`).join('')}</details>`:''}</article>`;}
 function pnSummary(a,c,content=a.document?.pn_content){
  const reading=content?.readings?.[0];
  const fallback=a.document?.pn_content?.readings?.find(r=>r.kind==='source_extract');
  const chosen=reading||fallback;
  if(!chosen)return `<p class="muted">${content?.revision_uncertain?'Aktuální verze neověřena.':a.document?.extraction_state==='read'?'Věcné shrnutí zatím nedoloženo.':'Obsah čeká na zpracování.'}</p>`;
  const text=root.OCWorkspace?(chosen.kind==='source_reading'?root.OCWorkspace.operativeExcerpt(chosen.text):root.OCWorkspace.briefText(chosen.text,220)):chosen.text;
  return `<p>${esc(text)}</p><small class="muted">${chosen.kind==='source_extract'?'Zdrojový výtah':'Doložené analytické čtení'}${chosen.review?' · k ověření':''} ${external(chosen.source_url,'Podklad')}</small>`;
 }
 function pnListOutcome(a,c){
  const scoped=pnFilter?.key===pnFilterSpec().key?pnFilter.certificates.get(a.id):null;
  const result=M.pnProcess(a,c,scoped||briefCache.get(a.id)?.certificates||[]);
  const committee=uniq(result.results.filter(o=>o.venue==='committee').map(o=>outcomes[o.state]));
  if(result.review||['adopted','rejected','withdrawn','not_voted','unvotable','partial_result','pending_vote'].includes(result.state))return result.label;
  if(committee.length)return 'Výbor · '+committee.join(' · ');
  const facts=scoped||briefCache.get(a.id)?.certificates||[];
  const storedCommittee=uniq(facts.filter(o=>o.venue==='committee').map(o=>outcomes[o.state]).filter(Boolean));
  if(storedCommittee.length)return 'Výbor · uložený podklad · '+storedCommittee.join(' · ');
  const check=a.result_checks?.plenary?.state;
  if(check==='NOT YET DECIDED')return 'Plénum dosud nerozhodlo';
  if(check)return 'Výsledek pléna neověřen';
  return '';
 }

 function thematicDetail(a){
  const r=a.relevance||{},topics=uniq(r.topics||[]),reasons=uniq((r.reasons||[]).map(x=>x.reason).filter(Boolean));
  if(r.state==='unevaluated'||r.score==null)return '';
  if(!topics.length&&!reasons.length)return '';
  const extra=reasons.slice(3);
  return `<section class="ia-note"><h3>Tematická relevance</h3>${topics.length?`<p>${topics.map(esc).join(' · ')}</p>`:''}${reasons.slice(0,3).map(r=>`<p>${esc(r)}</p>`).join('')}${extra.length?`<details><summary>Další tematické souvislosti (${extra.length})</summary>${extra.map(r=>`<p>${esc(r)}</p>`).join('')}</details>`:''}</section>`;
 }
 function pnBadge(r){return r?.state==='unevaluated'||r?.score==null?'<span class="muted ia-unknown">Tematicky nevyhodnoceno</span>':badge(r);}

 function phaseCheck(a,phase){
  const check=a.result_checks?.[phase]||{},labels={'VERIFIED RESULT':'Doložený výsledek','PENDING PROCESSING':'Čeká na zpracování','REVIEW REQUIRED':'Vyžaduje kontrolu','BLOCKED':'Zpracování blokováno','NOT YET DECIDED':'Dosud nerozhodnuto','CHECKED / UNVERIFIABLE':'Prověřeno, výsledek nelze doložit'};
  const reasons={exhaustive_phase_inventory_or_explicit_scope_not_proven:'Není doloženo úplné prověření všech relevantních zdrojů.',source_processing_blocked:'Zpracování potřebného zdroje je blokováno.',phase_source_scope_unverified:'Rozsah zdrojů pro tuto fázi není ověřen.'};
  const explanation={'VERIFIED RESULT':'Doložené výsledky jednotlivých částí jsou uvedeny níže.','PENDING PROCESSING':'Zpracování výsledkových podkladů není dokončeno.','REVIEW REQUIRED':'Dostupné podklady vyžadují další ověření.','BLOCKED':'Ověření nelze dokončit kvůli evidované překážce.','NOT YET DECIDED':'Podle evidované procesní fáze dosud nebylo rozhodnuto.','CHECKED / UNVERIFIABLE':'Zdroje byly prověřeny, ale výsledek nelze doložit.'};
  const review=certificateReviews.get(a.id),issue=review&&(review.has(phase)||review.has('*'));
  if(issue)return '<div class="ia-note"><strong>Vyžaduje kontrolu</strong><p>Vazba nebo podklad uloženého certifikovaného záznamu má nesoulad. Výsledek nezobrazujeme jako potvrzený.</p></div>';
  const completeness=check.certification_state==='COMPLETE'?'Úplnost fáze certifikována.':'Úplnost fáze dosud necertifikována. Jednotlivé doložené údaje zůstávají dostupné.';
  return `<div class="ia-note"><strong>Stav kontroly: ${esc(labels[check.state]||'Stav není doložen')}</strong><p>${esc(explanation[check.state]||'Stav výsledkové kontroly chybí.')} ${esc(reasons[check.reason]||check.reason||'')}</p><p class="muted">${esc(completeness)}</p><p class="muted">${check.checked_at?'Kontrola: '+date(check.checked_at):'Čerstvost výsledkové kontroly není doložena.'}</p>${check.state!=='VERIFIED RESULT'?'<p class="muted">Nejde o doložené přijetí ani zamítnutí PN.</p>':''}${check.state!=='VERIFIED RESULT'&&a.document?.source_url?external(a.document.source_url,'Dokument PN (není důkazem rozhodnutí)'):''}</div>`;
 }
 function certificateDisplay(a,venue,legacy){
  const facts=(certificateCache.get(a.id)||[]).filter(f=>f.venue===venue&&!legacy.some(o=>o.state===f.state&&(o.label||null)===f.label));
  const labels={...outcomes,committee_no_opinion_adopted:'Stanovisko výboru nebylo přijato'};
  return (certificateFailure?'<p class="muted">Podklady certifikovaného záznamu se nepodařilo načíst. Uložené údaje zůstávají dostupné.</p>':'')+facts.map(f=>`<section class="ia-note"><strong>${esc(labels[f.state])}</strong>${f.label?' · část '+esc(f.label):''}<p class="muted">Historický certifikovaný podklad; aktuální platnost se ověřuje samostatně · ${date(f.occurred_on)}. ${f.state==='unvotable'?'Nehlasovatelnost není zamítnutí.':''}</p>${legacy.some(o=>o.state!==f.state&&(o.label||null)===f.label)?'<p class="muted">Odlišné uložené výsledky vyžadují kontrolu; žádný záznam nebyl nahrazen.</p>':''}<details><summary>Oficiální podklady záznamu</summary>${[...new Map(f.sources.map(r=>[r.url,r])).values()].map(r=>`<p>${external(r.url,'Zdroj PSP')}</p>`).join('')}</details></section>`).join('');
 }
 function pnOutcomes(a,c){const os=M.pnProcess(a,c).results;return ['committee','plenary'].map(v=>{
   const own=os.filter(o=>o.venue===v);return `<section class="ia-outcome"><h3>${v==='plenary'?'Poslanecká sněmovna':'Výbory'}</h3>${phaseCheck(a,v)}${certificateDisplay(a,v,own)}${own.length?own.map(o=>`<div><strong>${esc(outcomes[o.state]||'Výsledek neověřen')}</strong>${o.label?' · část '+esc(o.label):''}${o.group_vote?' · společné hlasování':''}<p class="muted">${esc(o.body_name||'')} · ${date(o.occurred_on||o.occurred_at)} · doložená vazba na PN</p>${o.state==='unvotable'?`<p>Nehlasováno${o.dependency_label?' v důsledku přijetí '+esc(o.dependency_label):''}; nejde o zamítnutí.</p>`:''}${external(o.evidence.vote_url||o.evidence.source_url,o.vote_no?'Hlasování č. '+o.vote_no:'Oficiální rozhodnutí')}${o.evidence.procedure?` · ${external(o.evidence.procedure.source_url,'Procedura / vazba PN')}<details><summary>Důkaz přiřazení</summary><p>${esc(o.evidence.procedure.identity_quote||o.evidence.procedure.subject_quote||'')}</p></details>`:''}</div>`).join(''):`<p class="muted">${(certificateCache.get(a.id)||[]).some(f=>f.venue===v)?'Samostatný výsledkový záznam mimo certifikát není uložen.':`${v==='plenary'?'Výsledek pléna':'Stanovisko výboru'} neověřen`}</p>`}</section>`;
  }).join('')+(os.length?'<p class="muted">Výsledky platí pouze pro uvedené části PN; neprokazují výsledek celého dokumentu.</p>':'')+pnOutcomeHistory(a,c);}
 function pnOutcomeHistory(a,c){
  const key=o=>[o.venue,o.canonical_event_id||o.vote_id||'',o.label||'',o.state].join('|');
  const current=new Set(M.pnProcess(a,c).results.map(key)),old=M.verifiedOutcomes(a).filter(o=>!current.has(key(o)));
  return old.length?`<details><summary>Historické a neaktuální výsledkové podklady (${old.length})</summary><p class="muted">Nejsou aktuálním potvrzeným výsledkem PN.</p>${old.map(o=>`<p>${esc(outcomes[o.state]||'Záznam vyžadující ověření')}${o.label?' · '+esc(o.label):''} · ${date(o.occurred_on||o.occurred_at)} ${external(o.evidence?.vote_url||o.evidence?.source_url,'Zachovaný podklad')}</p>`).join('')}</details>`:'';
 }
 function phaseSummary(a,phase,c){const check=a.result_checks?.[phase]||{},labels={'VERIFIED RESULT':'Doložený výsledek','PENDING PROCESSING':'Čeká na zpracování','REVIEW REQUIRED':'Vyžaduje kontrolu','BLOCKED':'Zpracování blokováno','NOT YET DECIDED':'Dosud nerozhodnuto','CHECKED / UNVERIFIABLE':'Výsledek nelze doložit'};
  const own=M.pnProcess(a,c).results.filter(o=>o.venue===phase),values=uniq(own.map(o=>outcomes[o.state]||'Výsledek neověřen'));
  return `<div class="oc-phase"><small>${phase==='committee'?'VÝBOR':'PLÉNUM'}</small><strong>${esc(labels[check.state]||'Stav není doložen')}</strong><span>${esc(values.join(' / ')||'Výsledek neověřen')}${values.length?' · pouze doložené části':''}</span>${uniq(own.map(o=>o.evidence.vote_url||o.evidence.source_url).filter(Boolean)).map(url=>external(url,'Důkaz')).join(' ')}</div>`;
 }
 function pnProcessDetails(a,c,compact=false){
  const process=M.pnProcess(a,c,certificateCache.get(a.id)||[]),review=certificateReviews.get(a.id);
  const label=review&&(review.has('plenary')||review.has('*'))?'RESULT_REVIEW':process.label;
  if(compact)return `<p class="muted oc-pn-process">${esc(label==='RESULT_REVIEW'?'Výsledkové podklady vyžadují kontrolu':label)}</p>`;
  const phases=[['committee','Výbor'],['plenary','Plénum PSP']];
  return `<section class="ia-note oc-pn-process"><h3>Výsledek projednání</h3>${process.review?`<p>${esc(process.label)}</p>`:''}${phases.map(([venue,name])=>{
   const rows=process.results.filter(o=>o.venue===venue&&!['invalid_vote','repeated'].includes(o.state));
   const needsReview=review&&(review.has(venue)||review.has('*'))||venue==='plenary'&&process.review;
   const pending=a.result_checks?.[venue]?.state==='NOT YET DECIDED'||venue==='plenary'&&process.state==='pending_vote';
   return `<div class="oc-pn-result"><h4>${name}</h4>${needsReview?'<p>Výsledkové podklady vyžadují kontrolu.</p>':rows.length?rows.map(o=>{
    const v=o.vote,stats=v?[[v.yes,'pro'],[v.no,'proti']].filter(([n])=>Number.isInteger(n)).map(([n,l])=>`${n} ${l}`).join(' · '):'';
    const ref=o.evidence||{},scope=o.label?' · část '+o.label:venue==='plenary'&&process.partial?' · dílčí výsledek':venue==='plenary'&&process.state==='unverified'?' · rozsah neověřen':'';
    return `<p><strong>${esc(outcomes[o.state]||process.label)}</strong>${esc(scope)}${o.group_vote?' · společné hlasování':''}${stats?' · '+esc(stats):''} ${ref.vote_url?external(ref.vote_url,'Oficiální hlasování'):external(ref.source_url,'Oficiální zdroj')}</p>`;
   }).join(''):`<p>${pending?'Dosud nerozhodnuto':'Výsledek neověřen'}</p>`}</div>`;
  }).join('')}</section>`;
 }

 function pnDetail(a,c){return `<aside class="ia-panel ia-pn-detail">${route().panel?'':tabLink(c,'pn','← Seznam PN',{pnq:route().q.get('pnq'),pnrel:route().q.get('pnrel'),outcome:route().q.get('outcome')})}<h2>PN ${esc(a.sd_no)}</h2>${adjacentPN(a.id)}<p class="muted">${tabLink(c,'overview','ST '+esc(c.print_no))} · individuální pozměňovací návrh</p><p>${esc(a.proposer||'Předkladatel neověřen')}${a.document?.published_at||a.document?.published_on?' · Zveřejněno '+date(a.document.published_at||a.document.published_on):''}</p>${structuredContent(a.document)}${thematicDetail(a)||((a.relevance?.state==='unevaluated'||a.relevance?.score==null)?pnBadge(a.relevance):'')}${pnProcessDetails(a,c)}<details><summary>Podklady k projednání</summary>${pnOutcomes(a,c)}<p class="muted">Výsledky nejsou důkazem účinnosti zákona.</p></details>${a.document?`<details><summary>Dokument, text a přílohy</summary>${doc(a.document,c)}</details>`:''}</aside>`;}
 function pnPhaseOverview(c){
  const phases=['committee','plenary'].map(venue=>{const x=M.phaseCounts(c,venue);
   const counts=Object.entries(x.counts).filter(([,n])=>n).map(([s,n])=>`<span class="oc-result-count"><strong>${n}</strong> ${esc(({mixed:'Různé výsledky částí',partial_adopted:'Přijaty doložené části',partial_rejected:'Zamítnuty doložené části',partial_other:'Výsledek doložených částí',unknown_scope:'Neověřený rozsah hlasování'})[s]||outcomes[s]||s)}</span>`).join('');
   if(options.workspace)return counts?`<section class="oc-result-phase"><h3>${venue==='committee'?'Doporučení výborů':'Doložené výsledky pléna'}</h3><div class="oc-result-counts">${counts}</div></section>`:'';
   return `<section class="oc-result-phase"><h3>${venue==='committee'?'Výborová doporučení':'Plénum PSP — individuální PN'}</h3><div class="oc-result-counts">${counts}${x.unverified?`<span class="oc-result-count is-unknown"><strong>${x.unverified}</strong> Bez samostatného výsledkového záznamu</span>`:''}${x.undecided?`<span class="oc-result-count"><strong>${x.undecided}</strong> Dosud nerozhodnuto</span>`:''}${!counts&&!x.unverified&&!x.undecided?'<span class="muted">Žádné doložené výsledky</span>':''}</div><p class="muted">Certifikát úplnosti: <strong>${x.certified}</strong>. Výsledky uložené pouze v certifikátu jsou dostupné v detailu PN.</p></section>`;}).join('');
  if(options.workspace)return phases?`<details class="oc-results"><summary>Doložené výsledky PN</summary>${phases}</details>`:'';
  const approved=M.finalPspVote(c);
  return `<div class="ia-panel oc-results"><h2>PN a výsledky PSP fáze</h2><div class="oc-legislative-result"><strong>${approved?esc(eventSummary(approved)):'Konečné hlasování o tisku není doloženo'}</strong><span>Aktuální fáze: ${esc(currentState(c))}</span>${approved?proof(approved):''}</div>${phases}<details class="oc-data-note"><summary>Jak číst výsledky</summary><p>Výborové doporučení není rozhodnutím pléna. Počty rozlišují celé PN a různé výsledky jejich částí. Přijetí části neprokazuje přijetí celého PN. Neověřený výsledek neznamená, že dosud nebylo rozhodnuto.</p></details><p>${tabLink(c,'timeline','Celý legislativní průběh a hlasování →')}</p></div>`;
 }

 function pnView(c){const q=route().q,search=q.get('pnq')||'',only=q.get('pnrel')==='1',outcome=q.get('outcome')||'all',limitKey=c.id+':pn:'+search+':'+only+':'+outcome;
  const list=M.pnList(c,{search,onlyRelevant:only,outcome,limit:limits.get(limitKey)||30});const selected=c.amendments.find(a=>a.id===q.get('pn'));
  if(selected&&route().panel)return pnDetail(selected,c);
  return `${pnPhaseOverview(c)}<h2>Pozměňovací návrhy</h2><div class="ia-controls"><input class="input" data-ia-input="pnq" aria-label="Hledat PN nebo předkladatele" placeholder="PN, předkladatel nebo obsah…" value="${esc(search)}"><label><input type="checkbox" data-ia-input="pnrel" ${only?'checked':''}> Jen relevantní</label><label>Plénum <select class="select" data-ia-input="outcome">${[['all','Vše'],['adopted','Doloženo přijetí části'],['rejected','Doloženo zamítnutí části'],['unvotable','Nehlasovatelné'],['withdrawn','Staženo'],['not_voted','Nehlasováno'],['unverified','Bez ověřeného výsledku']].map(([v,l])=>`<option value="${v}" ${outcome===v?'selected':''}>${l}</option>`).join('')}</select></label></div>
  <p>${tabLink(c,'pn',`${list.total} PN celkem`)} · ${tabLink(c,'pn',`${list.relevant} relevantních`,{pnrel:'1'})} · zobrazeno ${list.visible.length} z ${list.matched.length} odpovídajících filtru</p>${pnCoverage(c)}
  <div class="ia-pn-layout ${selected?'has-selection':''}"><div class="ia-pn-list">${list.visible.map(a=>`<article class="ia-pn-row ${selected?.id===a.id?'selected':''}"><div class="ia-row">${tabLink(c,'pn',`PN ${esc(a.sd_no)}`,{pn:a.id,pnq:search,pnrel:only?'1':null,outcome})}${badge(a.relevance)}</div><p class="muted">ST ${esc(c.print_no)} · ${esc(a.proposer||'Předkladatel neověřen')} · ${date(a.submitted_at||a.submitted_on)}</p><div class="ia-clamp">${pnSummary(a,c)}</div>${pnProcessDetails(a,c,true)}<div class="oc-phases">${phaseSummary(a,'committee',c)}${phaseSummary(a,'plenary',c)}</div></article>`).join('')||'<p class="empty">Žádné PN neodpovídají filtru. Úplná evidence je dostupná přes „PN celkem“.</p>'}${more(limitKey,list.visible.length,list.matched.length)}</div>${selected?pnDetail(selected,c):'<aside class="ia-panel muted">Vyberte PN pro shrnutí, výsledky výboru a pléna a jejich podklady.</aside>'}</div>`;
 }
 function pnCoverage(c){const x=c.pn_coverage;return !x||!x.source_complete||x.expected_count===null||x.status!=='verified'?'<details class="oc-data-note"><summary>Úplnost evidence PN neověřena</summary><p>Zobrazeny jsou všechny evidované PN. Srovnání s úplným seznamem PSP zatím není potvrzené.</p></details>':`<details><summary>Evidence PN vůči PSP: ${x.actual_count}/${x.expected_count}</summary><p>Ověřeno ${date(x.checked_at)}. Extrakce a výsledky jsou samostatné stavy.</p></details>`;}
 function event(e,c){const subject=e.vote?M.voteSubject(e,c,true):null,final=e===M.finalPspVote(c);return `<article class="ia-event"><h3>${esc(subject?.verified?subject.title:eventSummary(e))}</h3><p class="muted">${tabLink(c,'overview','ST '+esc(c.print_no))} · ${date(e.change_type==='document_publication'?e.published_at||e.published_on:e.occurred_at||e.occurred_on)}${e.late_discovery?' · Zjištěno '+date(e.first_detected_at):''}${e.time_conflict?' · rozpor v datu':''}</p>${e.vote?`<p><strong>${esc(outcomes[e.vote.outcome]||'Výsledek hlasování neověřen')}</strong></p><p class="muted">Hlasování ${esc(e.vote.vote_no??'číslo neověřeno')} · ${esc(e.vote.yes??'?')} pro / ${esc(e.vote.no??'?')} proti${final?' · hlasování o celém tisku':' · vazba na PN '+(subject.verified?'doložená':'neověřená')}</p>${final&&e.evidence?.transcript_tally?`<p class="muted">Počty podle oficiálního hlasování. Stenozáznam uvádí ${esc(e.evidence.transcript_tally.yes??'?')} pro a ${esc(e.evidence.transcript_tally.no??'?')} proti.</p>`:final?'':subject.verified?subject.links.map(l=>`<p>${tabLink(c,'pn',`PN ${esc(l.sd_no)} · část ${esc(l.label||'neoznačena')}`,{pn:l.amendment.id})}</p>${l.subject_quote?`<blockquote>${esc(l.subject_quote)}</blockquote>`:''}${external(l.source_url,'Hlasovací procedura')}`).join(''):'<p class="muted">Známý výsledek hlasování nelze automaticky přiřadit jednotlivým PN.</p>'}`:''}${options.workspace?entityTopics(null,c.own_topics):''}${registryDetails(e)}${proof(e)}${(e.document_ids||[]).length?`<p>Související dokumenty: ${e.document_ids.map(id=>c.documents.find(d=>d.id===id)).filter(Boolean).map(d=>tabLink(c,'documents',esc(d.full_reference),{doc:d.id})).join(' · ')}</p>`:''}</article>`;}
 function more(k,shown,total){return shown<total?`<button class="btn" data-ia-more="${esc(k)}" data-ia-shown="${shown}">Zobrazit dalších ${Math.min(30,total-shown)} (${total-shown} zbývá)</button>`:'';}
 function voteRow(e,c){const subject=M.voteSubject(e,c,true),descriptions=uniq(subject.links.flatMap(l=>(l.amendment.document?.summaries||[]).map(x=>x.text)));return `<details class="ia-vote-row"><summary><span class="ia-row"><strong>${esc(e===M.finalPspVote(c)?eventSummary(e):subject.title)}</strong><span class="tag">${esc(outcomes[e.vote?.outcome]||'Výsledek neověřen')}</span></span>${descriptions.length?`<span class="ia-vote-excerpt">Obsah dotčeného PN: ${esc(descriptions[0])}</span>`:''}<span class="muted">ST ${esc(c.print_no)} · ${date(e.occurred_at||e.occurred_on)} · hlasování ${esc(e.vote?.vote_no??'neověřeno')} · ${esc(e.vote?.yes??'?')} pro / ${esc(e.vote?.no??'?')} proti</span></summary>${descriptions.length?'<p class="muted">Shrnutí popisuje celý dotčený PN; přesnou hlasovanou část určuje procedura níže.</p>':''}${event(e,c)}</details>`;}
 function timeline(c,votes=false){const q=route().q,publication=q.get('publications')==='1';let all=c.timeline.filter(e=>votes?e.change_type==='vote':publication||e.change_type!=='document_publication');
  if(!votes&&q.get('stage'))all=all.filter(e=>(M.thirdReadingEvidence(e,c)?'third_reading':processStage(e.lifecycle_stage))===q.get('stage'));
  const chosen=!votes&&q.get('event')?all.find(e=>e.id===q.get('event')):null;
  if(chosen)return `<div class="ia-selected-event">${tabLink(c,'timeline','← Celý vývoj tisku')}${event(chosen,c)}</div>`;
  if(votes){const k=c.id+':votes',shown=all.slice(0,limits.get(k)||30);return `<h2>Hlasování</h2><p>${all.length} evidovaných hlasování · všechny mají kontext ST ${esc(c.print_no)}</p>${shown.map(e=>voteRow(e,c)).join('')||'<p class="empty">V evidenci nejsou doložená hlasování. Neznamená to, že žádná neproběhla.</p>'}${more(k,shown.length,all.length)}`;}
  const groups=new Map();for(const e of all){const key=e.proceeding_id?'scope:'+e.proceeding_id:'day:'+(e.occurred_at?root.PSPUtils.dateKey(new Date(e.occurred_at)):e.occurred_on||'unknown');if(!groups.has(key))groups.set(key,[]);groups.get(key).push(e);}
  const k=c.id+':timeline:'+publication,visible=[...groups].slice(0,limits.get(k)||30);
  return `<div class="ia-row"><h2>Legislativní průběh</h2>${q.get('stage')?tabLink(c,'timeline','Všechny fáze →'):''}${tabLink(c,'votes','Jen hlasování →')}<label><input type="checkbox" data-ia-input="publications" ${publication?'checked':''}> Včetně publikací</label></div><div class="ia-timeline">${visible.map(([key,es])=>`<div class="ia-time"><h3>${date(es[0].occurred_at||es[0].occurred_on)}</h3><small class="eyebrow">${uniq(es.map(e=>({'approved_by_psp':'Schváleno Poslaneckou sněmovnou','committee':'Projednání ve výboru','first_reading':'První čtení','second_reading':'Druhé čtení','third_reading':'Třetí čtení'})[e.lifecycle_stage]||null).filter(Boolean)).map(esc).join(' · ')||esc(venue(es[0]))}</small><p>${esc(es.find(e=>e.change_type==='lifecycle')?.summary||es.find(e=>e.change_type!=='vote')?.summary||'Hlasování a další doložené úkony')}</p><details><summary>Zobrazit všech ${es.length} událostí ${key.startsWith('day:')?'tohoto dne':'projednání'}</summary>${key.startsWith('day:')?'<p class="muted">Seskupení podle dne; samo o sobě nedokládá společné projednání.</p>':''}${es.map(e=>event(e,c)).join('')}</details></div>`).join('')||'<p class="empty">Žádné doložené úkony v evidenci.</p>'}</div>${more(k,visible.length,groups.size)}`;
 }
 function coverage(c){return `<details><summary>Podrobnosti pokrytí a ověření</summary><p class="muted">Datum kontroly pokrytí není potvrzením aktuálnosti výsledků PN.</p><ul>${(c.coverage||[]).map(x=>`<li>${x.scope_id.endsWith(':amendments')?'PN':'Dokumenty'} · ${esc({evidence:'Evidence',content:'Extrakce',interpretation:'Interpretace'}[x.dimension]||x.dimension)}: ${x.source_complete&&x.expected_count!==null?`${x.actual_count}/${x.expected_count}`:'neověřeno'} · ${esc(x.status)} · ${x.checked_at?'Kontrola '+date(x.checked_at):'Čas kontroly nedoložen'}</li>`).join('')||'<li>Úplnost dosud neověřena.</li>'}</ul></details>`;}
 function registryDetails(e){const h=e.registry_history;if(!h)return '';
  const labels={resolution_no:'Usnesení č.',meeting_no:'Schůze č.',vote_id:'ID hlasování PSP',agenda_id:'ID bodu pořadu',orgv_id_posl:'Zpravodaj – ID poslance PSP',zaver_sb_cislo:'Číslo ve Sbírce dle registru',zaver_sb_castka:'Částka Sbírky dle registru',ps_id_posl:'Zpravodaj PS – ID poslance PSP',orgv_p_usn:'Usnesení organizačního výboru č.',zaver_publik:'Publikace dle registru',note:'Poznámka zdroje'};
  const items=Object.entries(labels).filter(([key])=>h[key]!==null&&h[key]!==undefined&&h[key]!=='');
  return items.length?`<dl>${items.map(([key,label])=>`<dt>${esc(label)}</dt><dd>${esc(h[key])}</dd>`).join('')}</dl>`:'';
 }
 function officialEvents(c){return c.timeline.filter(e=>!e.time_conflict&&external(e.evidence?.source_url||e.evidence?.vote_url));}
 function milestoneList(c){const es=officialEvents(c).filter(e=>e.change_type!=='document_publication').slice(0,6).reverse();return `<ol class="oc-milestones">${es.map(e=>`<li><time>${date(e.occurred_at||e.occurred_on)}</time><div><strong>${esc(eventSummary(e))}</strong><small>${esc(venue(e))}</small>${tabLink(c,'timeline','Podrobnosti a důkaz →',{event:e.id})}</div></li>`).join('')||'<li class="muted">Doložené procesní milníky v načtených datech chybějí.</li>'}</ol>`;}
 function senateRelevant(c){
  return /Senát|Prezident|Sbírka|Sněmovna \(Senát\)/i.test(c.lifecycle_detail?.label||'')||officialEvents(c).some(e=>
   /^(?:odesíláno do senátu · (?:doručen|odeslán)|návrh byl doručen senátu)/i.test(e.summary||'')||processStage(e.lifecycle_stage)==='senate');
 }
 function proposers(c){
  if(/^Vládní/i.test(c.psp_type||'')&&c.proposer_label)return esc(c.proposer_label);
  const names=uniq((c.proposer_references||[]).map(r=>referenceName(r,'person')).filter(Boolean));
  if(!names.length)return esc(c.proposer_label||'Předkladatel nedoložen');
  if(names.length<=2)return names.map(esc).join(' · ');
  return `<details><summary>${esc(names[0])} a další</summary><ul>${names.map(name=>`<li>${esc(name)}</li>`).join('')}</ul></details>`;
 }
 function processCoverage(c){
  if(!/^[123]\. čtení/.test(M.phase(c))||options.health?.status!=='partial')return '';
  return '<p class="oc-process-proof muted">Poslední synchronizace byla neúplná. Novější procesní úkon může v evidenci chybět.</p>';
 }
 function processStrip(c){
  const law=/zákon/i.test(c.psp_type||c.title||'')&&!/interpelac|smlouv|rozpočt/i.test(c.psp_type||c.title||'');
  if(!law)return `<p class="oc-process-state">${esc(currentState(c))}</p>`;
  const final=M.finalPspVote(c),phase=M.phase(c);
  const events=officialEvents(c).filter(e=>e.change_type==='lifecycle'||e===final||M.thirdReadingEvidence(e,c));
  const current=/^(?:Ne)?schváleno Sněmovnou$/i.test(phase)?'third_reading':processStage(phase);
  const closed=c.lifecycle==='closed'||c.lifecycle_detail?.label==='KONEC'||phase==='Neschváleno Sněmovnou';
  const stages=[['submitted','Předložení'],...(current==='government'||events.some(e=>processStage(e.lifecycle_stage)==='government')?[['government','Stanovisko vlády']]:[]),['first_reading','1. čtení'],['committee','Výbory'],['second_reading','2. čtení'],['third_reading','3. čtení'],['senate','Senát'],['president','Prezident'],['promulgated','Vyhlášení']];
  const index=stages.findIndex(([key])=>key===current);
  const special=/vrácen|zamítnut|přerušen|zkrácen/i.test(c.lifecycle_detail?.label||'');
  return `<section class="oc-process oc-process-compact" aria-label="Legislativní postup"><ol class="${stages.length===9?'has-government':''}">${stages.map(([key,label],i)=>{
   const rows=events.filter(e=>(e===final||M.thirdReadingEvidence(e,c)?'third_reading':processStage(e.lifecycle_stage))===key||key==='submitted'&&e.metadata?.registry_history?.action==='předložen');
   const last=rows[0],active=key===current,assignment=key==='committee'&&(c.committee_assignments||[]).length>0,finished=rows.some(e=>/ukončen|schválen|projednán|doručen|předložen|vyhlášen/i.test(e.registry_history?.action||e.summary||''));
   const state=key==='third_reading'&&final?'finished':active?'current':finished?'finished':last||assignment?'recorded':!closed&&!special&&index>=0&&i>index?'future':'unverified';
   const hint=({current:'Aktuální fáze',finished:'Doložen přechod nebo ukončení',recorded:'Doložený úkon',future:'Možný další krok',unverified:'Stav neověřen'})[state];
   return `<li class="is-${state}">${last?anchor(esc(label),printHref(c,'timeline',{event:last.id}),'oc-step-link'):`<span>${esc(label)}</span>`}<small>${hint}</small></li>`;
  }).join('')}</ol></section>`;
 }

 function committees(c){
  const groups=new Map(),assignments=c.committee_assignments||[];
  const group=(key,name)=>{if(!groups.has(key))groups.set(key,{name,guarantor:false,registry:false,events:[]});return groups.get(key);};
  for(const [index,r] of assignments.entries()){
   const row=group(r.organ_id?'organ:'+r.organ_id:'assignment:'+index,referenceName(r,'organ',c.period));
   row.registry=true;row.guarantor ||= String(r.guarantor)==='1';
  }
  for(const e of officialEvents(c).filter(e=>e.venue==='committee')){
   const assignment=e.registry_history?.id!=null&&assignments.find(r=>r.history_id===e.registry_history.id);
   const id=assignment?.organ_id||e.registry_history?.orgv_id_posl;
   const row=group(id?'organ:'+id:e.body_id?'body:'+e.body_id:e.id,e.body_name||'Výbor bez ověřeného názvu');
   row.events.push(e);
  }
  return `<section class="ia-panel"><h2>Projednávání ve výborech</h2>${[...groups.values()].map(({name,guarantor,registry,events})=>`<article class="oc-committee-row"><strong>${esc(name)}</strong>${guarantor?'<small>Role: garanční výbor</small>':''}${events[0]?`<p>${date(events[0].occurred_at||events[0].occurred_on)} · ${esc(eventSummary(events[0]))}</p>${tabLink(c,'timeline','Procesní historie →',{event:events[0].id})}`:registry?external(c.process_source_url,'Přikázání dle PSP'):''}</article>`).join('')}</section>`;
 }
 function overview(c){
  const recent=c.timeline.filter(e=>!e.time_conflict&&e.change_type!=='document_publication'&&(e.occurred_at||e.occurred_on)).slice(0,6);
  return `<div class="ia-overview oc-reference-overview"><section>
   ${c.summary?`<section class="ia-panel"><h2>Podstata návrhu</h2><p>${esc(c.summary.text)}</p><small>${c.summary.method==='extractive'||c.summary.state==='verified_extract'?'Zdrojový výtah':'Doložené shrnutí'} · ${external(c.summary.source_url)}</small></section>`:''}
   <section class="ia-panel"><header class="ia-section-heading"><h2>Legislativní vývoj</h2>${tabLink(c,'timeline','Celý průběh →',{publications:'1'})}</header>
   ${recent.map(e=>`<article class="oc-recent-event"><time>${date(e.occurred_at||e.occurred_on)}</time><div><strong>${esc(eventSummary(e))}</strong> ${external(e.evidence?.source_url||e.evidence?.vote_url,'Zdroj')}</div></article>`).join('')||'<p class="muted">Doložené události zatím nejsou dostupné.</p>'}</section>
   ${c.pn_total?`<section class="ia-panel"><div class="ia-section-heading"><h2>Pozměňovací návrhy</h2>${tabLink(c,'pn',`${c.pn_total} PN →`)}</div>${recentPN(c)}</section>`:''}</section>
   <aside>${(c.committee_assignments||[]).length||officialEvents(c).some(e=>e.venue==='committee')?committees(c):''}<section class="ia-panel"><h2>Témata</h2>${caseTopicLabel(c,true)||topicChips(c)}${coverage(c)}${c.pn_total?pnCoverage(c):''}</section></aside></div>`;
 }

 function timing(c){return M.processTiming(c,{now:options.now||new Date().toISOString(),programme:programmeLoaded?programmeRows:options.events||[],programmeLoaded:programmeLoaded||options.calendarAvailable===true});}
 function nextStep(c,unknown=false){
  const t=timing(c),term=t.nearest_term;
  if(term?.active!==false&&term?.date&&['immediate','soon','scheduled'].includes(term.urgency)&&['documented','calculated','scheduled','earliest'].includes(term.kind)){
   const label=({scheduled:'V programu',earliest:'Nejdřívější přípustný termín',documented:'Doložená lhůta',calculated:'Vypočtená lhůta'})[term.kind];
   return `<p class="oc-next-step"><strong>${label}</strong> · ${date(term.date)}${term.label?' · '+esc(term.label):''} ${timingExternal(term.source_url,'Zdroj')}</p>`;
  }
  return t.expected_step?`<p class="oc-next-step"><strong>Očekávaný krok</strong> · ${esc(t.expected_step)} · termín neověřen</p>`:unknown?'<p class="muted">Další termín neověřen.</p>':'';
 }
 function timingSummary(c){const t=timing(c),nearest=t.nearest_term;return nearest?`<small class="oc-process-time">${date(nearest.date)} · ${esc(M.timingKinds[nearest.kind])} · ${esc(M.timingUrgencies[nearest.urgency])}${nearest.active===false?' · neaktivní údaj':''}${nearest.kind==='earliest'?' · není termínem jednání':''}</small>`:'';}
 function timingStatus(term){return ' · '+esc(M.timingUrgencies[term.urgency])+(term.active===false&&term.kind!=='cancelled'?' · neaktivní údaj':'');}
 function timingPanel(c,compact=false){const t=timing(c),rows=compact?[t.nearest_term,t.nearest_deadline,t.nearest_meeting].filter((term,i,all)=>term&&all.findIndex(other=>other?.id===term.id)===i):[...t.deadlines,...t.meetings].sort((a,b)=>(b.id===t.nearest_term?.id)-(a.id===t.nearest_term?.id));
  return `<section class="ia-panel oc-process-time"><h2>Nejbližší procesní kroky</h2>${!compact&&t.last?`<p>Poslední doložený úkon: ${date(t.last.date)} · ${esc(t.last.label)} ${timingExternal(t.last.source_url,'Zdroj')}</p>`:''}${rows.map(term=>`<article><strong>${esc(term.label||({president:'Lhůta prezidenta pro vrácení zákona',senate:'Lhůta pro projednání v Senátu',committee:'Výborová lhůta',third_reading:'Třetí čtení',return_senate:'Opětovné projednání po vrácení ze Senátu',return_president:'Opětovné projednání po vrácení prezidentem'})[Object.keys(M.timingRules).find(k=>M.timingRules[k].id===term.rule?.id)]||'Procesní termín')}</strong><p>${term.date?date(term.date):'Termín neověřen'}${term.local_time?' · '+esc(term.local_time):''} · ${esc(M.timingKinds[term.kind])}${timingStatus(term)}</p>${term.reason?`<p class="muted">${esc(term.reason)}</p>`:''}${term.kind==='earliest'?'<p class="muted">Časová dolní mez; skutečné jednání není potvrzeno.</p>':''}${term.kind==='scheduled'?'<small class="muted">Zařazení na program není důkazem projednání.</small>':''}<details class="ia-proof"><summary>Právní základ a podklad</summary>${term.rule?timingExternal(term.rule.url,term.rule.label):''}${timingExternal(term.source_url,'Oficiální zdroj')}${term.anchor?`<p>Počátek: ${date(term.anchor.date)} · ${esc(term.anchor.event_id)}</p>`:''}${term.calculation?`<p>${esc(term.calculation)}</p>`:''}${term.counting_source?timingExternal(term.counting_source,term.counting_source_label||'Způsob počítání času'):''}${term.quote?`<blockquote>${esc(term.quote)}</blockquote>`:''}${(term.changes||[]).map(old=>`<p>Původní termín: ${date(old.date)} ${timingExternal(old.source_url,'Původní rozhodnutí')}</p>`).join('')}</details></article>`).join('')||'<p class="muted">Nejbližší termín není doložen.</p>'}${t.expected_step?`<p>Očekávaný krok: ${esc(t.expected_step)} · bez potvrzeného termínu.</p>`:''}<small class="muted">${compact?'':t.programme_loaded?'Pouze doložené termíny a program.':'Úplnost programu neověřena.'}</small></section>`;
 }
 function schedule(c){return `${timingPanel(c)}<section class="ia-panel"><h2>Uskutečněné milníky</h2>${milestoneList(c)}${anchor('Program a plánovaná jednání v kalendáři →',href('#calendar'))}</section>`;}
 function resolutions(c){const ds=c.documents.filter(d=>/usnesení/i.test(d.title||'')||d.document_kind==='committee_resolution');return `<section class="ia-panel"><h2>Usnesení</h2><p class="muted">Evidence dokumentů nepředstavuje individuální výsledek PN. ${tabLink(c,'pn','Výborová a plenární rozhodnutí o PN →')}</p>${ds.map(d=>doc(d,c)).join('')||'<p>Samostatná usnesení nejsou v načtených dokumentech evidována.</p>'}</section>`;}
 function related(c){return `<section class="ia-panel"><h2>Související tisky</h2><p class="muted">Ověřené vazby mezi samostatnými tisky nejsou v současné projekci dostupné. Podobný název nebo téma není důkazem souvislosti.</p>${anchor('Vyhledat v Legislativě →',href('#foundation/prints'))}</section>`;}

 function documents(c){const q=route().q,selected=c.documents.find(d=>d.id===q.get('doc')),all=[...c.documents].sort(M.publicationOrder),groups=new Map();
  for(const d of all){const name=M.documentGroup(d);if(!groups.has(name))groups.set(name,[]);groups.get(name).push(d);}
  const order=['Původní tisk','Souhrny a další návrhy','Výborová stanoviska a usnesení','Stanoviska vlády','Další stanoviska a usnesení','Stenozáznamy','Hlasování','Písemné pozměňovací návrhy','Další dokumenty'];
  return `<h2>Dokumenty a zdroje</h2>${selected?`<div class="ia-panel">${tabLink(c,'documents','← Všechny dokumenty')}${doc(selected,c)}</div>`:`<p class="muted">${all.length} evidovaných dokumentů. Verze a přílohy zůstávají u původního dokumentu. Skupiny vycházejí z evidovaného typu, nikoliv z domnělého výsledku.</p>${order.filter(name=>groups.has(name)).map(name=>{const ds=groups.get(name),k=c.id+':docs:'+name,shown=ds.slice(0,limits.get(k)||30);return `<details class="oc-document-group" data-doc-group="${esc(name)}" ${name==='Původní tisk'?'open':''}><summary><h3>${esc(name)}</h3><span>${ds.length} dokumentů</span><span class="oc-disclosure" aria-hidden="true">+</span></summary><div class="oc-document-items">${shown.map(d=>`<details class="ia-document-list"><summary><strong>${esc(d.full_reference||d.title)}</strong><span>${esc(d.title)}</span><time>${date(d.published_at||d.published_on)}</time></summary>${doc(d,c)}</details>`).join('')}${more(k,shown.length,ds.length)}</div></details>`;}).join('')}`}<details class="ia-proof"><summary>Všechny oficiální zdroje tisku (${c.sources.length})</summary><ul>${c.sources.map(s=>`<li>${external(s.original_url,sourceLabel(s.original_url,s.source_type))}</li>`).join('')}</ul></details>`;
 }
 function sourceLabel(url,type){
  let path='';try{path=new URL(url).pathname.toLowerCase();}catch{}
  if(path.endsWith('/historie.sqw'))return 'Historie sněmovního tisku';
  if(path.endsWith('/ppn.sqw'))return 'Registr pozměňovacích návrhů';
  if(path.endsWith('/hlasy.sqw'))return 'Výsledek hlasování PSP';
  if(path.includes('/stenprot/'))return 'Stenozáznam schůze';
  if(path.endsWith('/tisky.zip'))return 'Otevřený export tisků PSP';
  if(path.includes('/sqw/text/'))return 'Dokument PSP';
  return ({registry:'Registr tisků PSP',publications:'Přehled publikací PSP',document_content:'Dokument PSP',transcript:'Stenozáznam schůze',vote:'Výsledek hlasování PSP'})[type]||'Oficiální zdroj PSP';
 }
 function detail(c){const tab=route().tab,final=M.finalPspVote(c),result=final?.vote?.result;
  const links=new Map(c.sources.map(s=>[s.original_url,sourceLabel(s.original_url,s.source_type)]));
  if(c.process_source_url&&!links.has(c.process_source_url))links.set(c.process_source_url,sourceLabel(c.process_source_url));
  for(const d of c.documents)if(d.source_url&&!links.has(d.source_url))links.set(d.source_url,sourceLabel(d.source_url));
  const types=new Set(),sourceLinks=[];
  for(const [url,label] of links){const link=external(url,label);if(link&&!types.has(label)){types.add(label);sourceLinks.push(link);}}
  const body=tab==='pn'?pnView(c):tab==='votes'?timeline(c,true):tab==='timeline'?timeline(c):tab==='schedule'?schedule(c):tab==='resolutions'?resolutions(c):tab==='related'?related(c):tab==='documents'?documents(c):overview(c);
  return `<div class="oc-case-file oc-reference-file">${route().panel?'':anchor('← Zpět na '+(returnHash().startsWith('#calendar')?'Kalendář':returnHash().startsWith('#foundation/prints')?'Legislativu':returnHash().startsWith('#foundation/changes/overview')?'Přehled':'Změny'),returnHash(),'ia-back')}<header class="oc-reference-heading" ${senateRelevant(c)?'data-senate-relevant="1"':''}><div><div class="oc-reference-identity"><strong>ST ${esc(c.print_no)}</strong><span class="oc-stage-pill">${esc(currentState(c))}</span>${watchButton(c)}</div><h1>${esc(briefTitle(c))}</h1>${c.title&&briefTitle(c)!==c.title?`<details class="oc-official-title"><summary>Úplný úřední název</summary><p>${esc(c.title)}</p></details>`:''}<p class="muted">${esc(c.psp_type||'Typ tisku neověřen')} · ${esc(c.period)}. volební období</p>${processStrip(c)}${final?`<p class="oc-process-proof"><strong>${esc(eventSummary(final))}</strong>${result?` · ${result.yes} pro · ${result.no} proti`:''} · ${external(final.evidence.vote_url,'Oficiální hlasování')}</p>`:''}${tab==='overview'?nextStep(c,true):''}<dl class="oc-reference-facts"><div><dt>Předkladatel</dt><dd>${proposers(c)}</dd></div><div><dt>${c.submitted_on?'Předloženo':'Doručeno do PSP'}</dt><dd>${c.submitted_on?date(c.submitted_on):'Neověřeno'}</dd></div><div><dt>Gestor</dt><dd>${esc(uniq((c.committee_assignments||[]).filter(r=>String(r.guarantor)==='1').map(r=>referenceName(r,'organ',c.period))).join(' · ')||'Neověřen')}</dd></div></dl></div><aside class="ia-panel oc-quick-links"><h2>Rychlé odkazy</h2>${sourceLinks.length?sourceLinks.slice(0,3).map(l=>`<p>${l}</p>`).join(''):'<p class="muted">Přímý oficiální odkaz není v podkladech dostupný.</p>'}<p>${tabLink(c,'documents','Všechny dokumenty a zdroje →')}</p><p>${tabLink(c,'schedule','Harmonogram →')}</p></aside></header>${route().panel?'':processCoverage(c)}<div class="oc-case-body"><aside class="oc-case-nav">${nav(Object.fromEntries(Object.entries(tabs).map(([key,label])=>[key,label+(key==='pn'?' ('+c.pn_total+')':key==='documents'?' ('+c.documents.length+')':key==='resolutions'?' ('+c.documents.filter(d=>/usnesení/i.test(d.title||'')||d.document_kind==='committee_resolution').length+')':'')])),tab==='votes'?'timeline':tab,c)}</aside><section class="ia-view ${tab==='pn'&&route().q.get('pn')?'ia-pn-selected':''}" aria-label="${tabs[tab]||'Hlasování'}">${body}</section></div></div>`;
 }

 function publicationURL(category,mode='all'){const current=route(),path='#foundation/changes/'+(current.view==='overview'?'overview':'publications');return href(path,{category,mode,inventory:'1'});}
 function buckets(v){const all=v.publications.flatMap(p=>p.all);return Object.keys(categories).map(category=>{const rows=all.filter(d=>category==='proposals'?d.document_kind==='written_amendment':category==='other'?d.category==='other'||d.category==='proposals'&&d.document_kind!=='written_amendment':d.category===category&&d.document_kind!=='written_amendment');return {category,all:rows.sort(M.publicationOrder),total:rows.length,relevant:rows.filter(M.relevant).length,unevaluated:rows.filter(d=>!d.relevance||d.relevance.state==='unevaluated').length};}).filter(p=>p.category!=='other'||p.total);}
 function publicationGroups(v){const q=route().q,category=q.get('category')||'all',mode=q.get('mode')||'filtered',categoriesData=buckets(v),cats=categoriesData.filter(p=>category==='all'||p.category===category);
  const visible=new Set(v.publications.flatMap(p=>p.visible).map(d=>d.id));let rows=cats.flatMap(p=>p.all).filter(d=>mode==='all'||mode==='relevant'&&M.relevant(d)||mode==='unevaluated'&&(!d.relevance||d.relevance.state==='unevaluated')||mode==='filtered'&&visible.has(d.id));
  rows.sort(M.publicationOrder);const groups=new Map();for(const d of rows){if(!groups.has(d.case_id))groups.set(d.case_id,[]);groups.get(d.case_id).push(d);}
  const total=cats.reduce((sum,p)=>sum+p.total,0);
  return `<div class="ia-inventory-heading"><h2>${categories[category]||'Všechny publikace'}</h2><p class="muted">${rows.length} z ${total} položek · ${mode==='all'?'úplný seznam bez filtru relevance a hledání':mode==='relevant'?'relevantní položky':mode==='unevaluated'?'dosud nevyhodnocené položky':'podle horních filtrů'} · nejnovější první</p></div><div class="ia-publication-categories">${anchor('Vše',publicationURL('all','filtered'),category==='all'?'active':'')}${categoriesData.map(p=>anchor(categories[p.category],publicationURL(p.category,'filtered'),category===p.category?'active':'')).join('')}</div>${[...groups].map(([id,docs])=>{const c=v.cases.get(id);return `<section class="ia-publication-group"><header><span class="eyebrow">ST ${esc(c.print_no)}</span><h3>${caseLink(c)}</h3></header>${docs.map(d=>{const a=d.document_kind==='written_amendment'?c.amendments.find(a=>a.document_id===d.id):null;const link=d.category==='new_print'?printHref(c):a?printHref(c,'pn',{pn:a.id}):printHref(c,'documents',{doc:d.id});return `<article class="ia-publication ${route().id===c.id&&(!route().q.get('pn')&&!route().q.get('doc')||route().q.get('pn')===a?.id||route().q.get('doc')===d.id)?'ia-selected':''}" data-item="${esc(d.id)}"><div class="ia-row">${anchor(esc(a?'PN '+a.sd_no:d.full_reference||d.title),link,'ia-item-link')}${badge(d.relevance)}</div><p class="ia-publication-excerpt">${esc(a?(a.document?.summaries?.[0]?.text||d.title):d.title)}</p><div class="ia-row muted"><small>ST ${esc(c.print_no)} · ${a?esc(a.proposer||'Předkladatel neověřen')+' · ':''}${date(d.published_at||d.published_on)}</small>${anchor('Otevřít →',link,'ia-open-item')}</div></article>`;}).join('')}</section>`;}).join('')||'<p class="empty">Žádné publikace v tomto výběru.</p>'}`;
 }
 function metrics(v){return `<div class="oc-publication-links">${buckets(v).map(p=>`<div class="ia-stat ${route().q.get('category')===p.category?'active':''}">${anchor(`<span>${categories[p.category]}</span> <small>${p.total}</small>`,publicationURL(p.category),'ia-stat-main')}${anchor(`${p.relevant} relevantních`,publicationURL(p.category,'relevant'),'ia-stat-sub')}${p.unevaluated?anchor(`${p.unevaluated} dosud nevyhodnoceno`,publicationURL(p.category,'unevaluated'),'ia-stat-sub'):''}</div>`).join('')}</div>`;}
 function development(v,compact=false){const cards=compact?v.cards.slice(0,4):v.cards,k='feed:'+options.from+':'+options.days+':'+options.type+':'+options.search+':'+options.relevantOnly,shown=compact?cards:cards.slice(0,limits.get(k)||30);
  return shown.map(card=>{const c=v.cases.get(card.case_id);return `<article class="ia-development-card"><div class="ia-row"><small class="muted">${card.date_basis==='detected'?'Zjištěno':card.date_basis==='published'?'Zveřejněno':'Úkon'} ${date(card.date)}</small>${badge({score:card.score})}</div><div class="oc-change-content">${pnPublicationHeading(card,c)}${card.events.map(e=>`<div class="ia-action-row"><small class="eyebrow">${esc(venue(e))}</small><h3>${anchor(esc(e.vote&&M.voteSubject(e,c,true).verified?M.voteSubject(e,c,true).title:eventSummary(e)),printHref(c,'timeline',{event:e.id}),'ia-item-link')}</h3>${card.date_basis==='detected'?`<p class="muted">Úkon: ${date(e.occurred_at||e.occurred_on)} · datum zjištění není datem úkonu.</p>`:''}${e.late_discovery?`<p class="muted oc-detected">Zjištěno ${date(e.first_detected_at)} · dodatečně doplněný úkon</p>`:''}<div class="oc-evidence-links">${external(e.evidence?.vote_url||e.evidence?.source_url,'Oficiální podklad')}${anchor('Souvislosti a důkazy →',printHref(c,'timeline',{event:e.id}))}</div></div>`).join('')}<div class="oc-change-context">${caseLink(c)}<p>${esc(currentState(c))}</p>${c.topics.length?`<p class="oc-relevance-context">Automaticky vyhodnocená témata tisku: ${c.topics.map(esc).join(' · ')}</p>`:''}</div>${card.events.length>1?'<small class="muted">Seskupeno podle dne; jednotlivé úkony jsou oddělené.</small>':''}</div></article>`;}).join('')+(compact?'':more(k,shown.length,cards.length))||'<p class="empty">V tomto období nejsou doložené změny odpovídající filtru.</p>';
 }

 function pnPublicationHeading(card,c){
  const ids=uniq(card.events.filter(e=>e.change_type==='document_publication').flatMap(e=>e.document_ids||[]));
  const ds=c.documents.filter(d=>ids.includes(d.id)&&d.document_kind==='written_amendment');
  return ds.length?`<h3>${ds.length} evidované PN k ST ${esc(c.print_no)}</h3>${ds.map(d=>publicationContext(c,d)).join('')}`:'';
 }
 function publicationContext(c,d){
  const a=c.amendments.find(a=>a.document_id===d.id),summary=d.summaries?.[0];
  return `<p>${esc(summary?.text||d.title)}</p>${summary?'<small class="muted">Omezený citovaný výňatek; nejde o úplnou právní analýzu.</small>':''}<p class="muted">ST ${esc(c.print_no)}${a?' · '+esc(a.proposer||'Předkladatel neověřen'):''} · ${esc(d.content_state==='complete'?'Text dostupný':d.content_state==='partial'?'Text částečný':'Obsah čeká na zpracování')}</p>`;
 }
 function recentPN(c){
  const ds=c.documents.filter(d=>d.document_kind==='written_amendment').sort(M.publicationOrder).slice(0,3);
  return ds.length?`<div class="oc-recent-pn"><h3>Poslední evidované PN</h3>${ds.map(d=>{const a=c.amendments.find(a=>a.document_id===d.id);return `<article>${tabLink(c,'pn',esc(d.full_reference),{pn:a?.id})}<small> · Zveřejněno ${date(d.published_at||d.published_on)}</small>${publicationContext(c,d)}${external(d.source_url)}</article>`;}).join('')}</div>`:'';
 }
 function topicChips(c){
  const topics=uniq(c.topics||[]).sort((a,b)=>a.localeCompare(b,'cs')),tag=t=>`<span class="oc-topic">${esc(t)}</span>`;
  return `<div class="oc-topic-list" aria-label="Automatická tematická shoda">${topics.slice(0,3).map(tag).join('')}${topics.length>3?`<details><summary>+${topics.length-3} další</summary>${topics.slice(3).map(tag).join('')}</details>`:''}${!topics.length?`<small class="muted">${c.relevance?.state==='unevaluated'?'Témata nevyhodnocena':'Bez doložené tematické shody'}</small>`:''}${c.relevance?.partial?'<small class="muted">Posouzena část obsahu</small>':''}</div>`;
 }
 function agendaPanel(events,range){
  if(options.workspace){
   const day=root.PSPUtils.dateKey(),available=events.filter(event=>event.event_date>=day&&event.status!=='cancelled');
   const plenary=available.filter(event=>event.event_date===day&&event.institution==='PSP'&&root.PSPUtils.calendarCategory(event)==='plenary');
   const upcoming=agendaGroups(available.filter(event=>!plenary.includes(event))).slice(0,5);
   const days=new Map();
   for(const {e} of upcoming){if(!days.has(e.event_date))days.set(e.event_date,[]);days.get(e.event_date).push(e);}
   const sessions=plenary.map(event=>{
    const prints=new Map();
    for(const item of root.PSPUtils.activeItems(event)){
     const number=String(item.print_no||'');
     if(/^\d+$/.test(number)&&(item.print_institution||event.institution)==='PSP'&&!prints.has(number))prints.set(number,item);
    }
    const items=[...prints],renderPrint=([number,item])=>{
     const label=String(item.title||'').replace(/\s+Písemné přihlášky do rozpravy.*$/i,'').replace(/\s*\/sněmovní tisk \d+\//i,'');
     const title=esc('ST '+number+' · '+root.OCWorkspace.briefText(label||'Sněmovní tisk',115));
     const topic=options.agendaTopic?.(event,item);
     return '<li>'+(/^\d+$/.test(String(event.period||''))?anchor(title,printHref({id:'psp:'+event.period+':print:'+number})):title)+(topic?'<small>'+esc(topic)+'</small>':'')+'</li>';
    };
    return `<section class="oc-brief-plenary">
     <h3><button class="oc-text-button" data-event="${esc(event.id)}">${esc(event.title||'Schůze Poslanecké sněmovny')}</button></h3>
     <small>${esc(root.PSPUtils.eventTime(event)||'Čas neuveden')} · Body programu</small>
     ${items.length?`<ul>${items.slice(0,3).map(renderPrint).join('')}</ul>`:''}
     ${items.length>3?`<details><summary>Další tisky · ${items.length-3}</summary><ul>${items.slice(3).map(renderPrint).join('')}</ul></details>`:''}
     ${external(event.source_url,'Oficiální pořad')}
    </section>`;
   }).join('');
   return `<aside class="oc-brief-agenda">
   ${sessions?`<header><h2>Dnes na plénu</h2></header>${sessions}`:''}
   <header><h2>${sessions?'Další jednání':'Nejbližší jednání'}</h2>${anchor('Celý kalendář →',href('#calendar'))}</header>
   ${[...days].map(([day,own])=>`<section class="oc-brief-day"><h3>${date(day)}</h3>${own.map(event=>`<article>
    <time>${esc(root.PSPUtils.eventTime(event)||'Čas neuveden')}</time><div><button class="oc-text-button" data-event="${esc(event.id)}">${esc(root.OCWorkspace.briefText(event.title||event.organ_name||event.event_type,110))}</button>
    <small>${esc([event.institution,event.event_type].filter(Boolean).join(' · '))}</small>${(options.highlightAgenda?.(event)||[]).slice(0,2).map(item=>`<p>${esc(root.OCWorkspace.briefText(item.title,100))}</p>`).join('')}</div>
   </article>`).join('')}</section>`).join('')||'<p class="muted">Ve výběru nejsou doložená jednání.</p>'}
   </aside>`;
  }
  const days=new Map(),groups=agendaGroups(events);groups.forEach(({e,occurrences},i)=>{if(!days.has(e.event_date))days.set(e.event_date,[]);days.get(e.event_date).push({e,i,occurrences});});
  const hrefCalendar=href('#calendar',{group:'all',calendarType:'all'});
  const body=options.loading?'<p role="status">Načítám kalendář…</p>':options.loadError?'<p role="alert">Kalendář se nepodařilo načíst. <button class="btn" id="retry-load">Opakovat</button></p>':events.length?[...days].map(([day,items])=>`<section class="oc-agenda-day ${items[0].i>=3?'oc-agenda-day-extra':''}"><h3>${date(day)}</h3>${items.map(({e,i,occurrences})=>{const kind=root.PSPUtils.calendarKind(e),organ=e.organ_name&&e.organ_name!==e.title?e.organ_name:'';return `<article class="oc-agenda-entry ${i>=3?'oc-agenda-extra':''}"><div><time>${esc(root.PSPUtils.eventTime(e)||'Čas neuveden')}</time><span class="oc-event-kind kind-${esc(root.PSPUtils.calendarCategory(e))}">${esc(kind.group==='expert'?'Odborné a doprovodné akce':kind.group==='parliamentary'?'Parlamentní jednání':'Další události · typ neupřesněn')}</span></div><h4><button class="oc-text-button" data-event="${esc(e.id)}">${esc(e.title||e.organ_name||e.event_type)}</button></h4>${organ?`<small>${esc(organ)}</small>`:''}<p>${esc((e.agenda_items||[]).filter(i=>!i.is_placeholder).slice(0,1).map(i=>i.title).join(''))}</p>${occurrences.length>1?`<details class="oc-agenda-dates"><summary>${occurrences.length} termínů ke stejnému podkladu</summary>${occurrences.map(other=>`<p><button class="oc-text-button" data-event="${esc(other.id)}">${date(other.event_date)} · ${esc(root.PSPUtils.eventTime(other)||'Čas neuveden')}</button></p>`).join('')}</details>`:''}${external(e.source_url,'Oficiální program')}</article>`;}).join('')}</section>`).join(''):'<p class="muted">V tomto výběru nejsou evidovaná jednání. Nejde o potvrzení úplnosti programu.</p>';
  return `<aside class="oc-brief-agenda" aria-labelledby="brief-agenda-heading"><header><h2 id="brief-agenda-heading">Na programu</h2><small>${events.length} událostí · ${briefDate(range.from)}–${briefDate(root.PSPUtils.addDays(range.to,-1))}</small></header><p class="oc-agenda-scroll-hint" id="brief-agenda-help">↕ Další program</p><div class="oc-agenda-scroll" role="region" aria-label="Program vybraného období po dnech" aria-describedby="brief-agenda-help" tabindex="0">${body}</div><footer>${groups.length>3?`<small class="oc-agenda-mobile-count">První 3 z ${groups.length} položek programu.</small>`:''}${anchor('Otevřít celý kalendář →',hrefCalendar)}</footer></aside>`;
 }
 function briefing(v,pubs){
  const range=root.PSPUtils.windowFor(options.from,options.days,false),events=root.PSPUtils.canonicalCalendar(options.briefingEvents||options.events||[]).filter(e=>(options.workspace||e.institution!=='Senát')&&e.status!=='removed'&&e.event_date>=range.from&&e.event_date<range.to).sort((a,b)=>(a.event_date+(a.event_time||'99')).localeCompare(b.event_date+(b.event_time||'99'))||String(a.id).localeCompare(String(b.id)));
  const rows=M.workFeed(v,pubs),activeIds=new Set(rows.map(row=>row.case_id));
  const cases=[...activeIds].map(id=>v.cases.get(id)).filter(Boolean).slice(0,6);
  return `<div class="oc-briefing"><div class="oc-brief-main"><section class="oc-brief-lead"><div class="ia-section-heading"><h2>${options.workspace?'Vyžaduje pozornost':'Co se změnilo'}</h2>${anchor('Úplná evidence změn →',href('#foundation/changes/development'))}</div>${options.workspace?groupedFeed(v,pubs,true):compactFeed(v,pubs)}</section>${!options.workspace?(root.PSPPNRelevance?.render(pnAlerts,{from:range.from,to:range.to,loadState:pnFailure?'error':pnLoaded?'loaded':'loading'})||''):''}<section class="oc-brief-cases"><div class="ia-section-heading"><h2>Tisky v tomto období</h2>${anchor('Celá legislativa →',href('#foundation/prints'))}</div><p class="oc-section-caption">Tisky s evidovanou změnou ve vybraném období</p><div class="oc-case-watchlist">${cases.map(c=>{const own=rows.filter(r=>r.case_id===c.id),last=own[0]?.events.find(e=>e.change_type!=='document_publication'),pn=uniq(own.flatMap(r=>r.documents.filter(d=>d.document_kind==='written_amendment').map(d=>d.id)));return `<article><small>ST ${esc(c.print_no)}</small><h3>${anchor(esc(briefTitle(c)),printHref(c))}</h3><p>${esc(currentState(c))}</p>${last?`<p class="oc-case-last">${esc(eventSummary(last))}</p>`:own.length?'<p class="muted">Evidován podklad v tomto období.</p>':''}${pn.length?`<small>${pn.length} PN ve vybraném období</small>`:''}${topicChips(c)}</article>`;}).join('')||'<p class="muted">Žádné tisky neodpovídají výběru.</p>'}</div></section></div>${agendaPanel(events,range)}</div>`;
 }
 function contentPreview(d,c){
  const a=c.amendments.find(a=>a.document_id===d.id);
  const reading=(a&&(briefCache.get(a.id)?.content||feedBriefCache.get(a.id)?.content)||d.pn_content)?.readings?.[0];
  const summary=reading|| (d.summaries||[]).find(s=>s.text&&s.source_url&&s.version_id);
  return `<article class="oc-feed-document"${a?` data-pn-row="${esc(a.id)}"`:''}>${anchor(esc(d.full_reference||d.title||'Dokument'),a?printHref(c,'pn',{pn:a.id}):printHref(c,'documents',{doc:d.id}),'ia-item-link')}${summary?`<p class="oc-card-summary">${esc(root.OCWorkspace?.briefText(summary.text,310)||summary.text)}</p><small class="muted">${reading?.kind==='source_reading'?'Doložené analytické čtení':reading?.kind==='source_extract'||summary.state==='verified_extract'||summary.limited||summary.method==='extractive'?'Omezený citovaný výňatek':'Ověřené shrnutí dokumentu'} · ${external(summary.source_url,'Citovaný zdroj')}</small>`:`<p>${esc(d.title||'Věcný obsah není dostupný.')}</p><small class="muted">${d.content_state==='complete'?'Text dostupný; věcné shrnutí není doloženo.':d.content_state==='partial'?'Text částečný; věcné shrnutí není doloženo.':'Obsah čeká na zpracování; věcné shrnutí není doloženo.'}</small>`}${!summary?external(d.source_url,'Dokument PSP'):''}${a?`<small class="oc-feed-author">${esc(a.proposer||'Předkladatel neověřen')}</small>`:''}</article>`;
 }
 function feedFilters(){const value=route().q.get('content')||'all';return `<label><input type="checkbox" data-ia-input="history" ${route().q.get('history')==='1'?'checked':''}> Včetně dodatečně zjištěné historie a posouzení</label><label class="oc-content-filter">Zobrazit <select class="select" data-ia-input="content">${[['all','Všechny změny'],['prints','Nové tisky'],['pn','Pozměňovací návrhy'],['documents','Další dokumenty'],['events','Legislativní události']].map(([key,label])=>`<option value="${key}" ${key===value?'selected':''}>${label}</option>`).join('')}</select></label>`;}
 function feedSignals(v,period,filter,recent){
  if(filter==='events'||options.type&&options.type!=='all')return [];
  const signals=available('publication-signals')?.signals||[],known=new Set(),confirmed=new Set(signals.filter(s=>s.kind==='register').map(s=>s.id));
  for(const c of model.cases){
   for(const a of c.amendments)known.add(a.id);
   for(const d of c.documents)if(d.document_kind==='print_document'&&d.full_reference)known.add(`psp:${c.period}:print:${String(d.full_reference).trim().replace(/\s*\/\s*/g,'/')}`);
  }
  const pending=[],seen=new Set(),q=route().q;
  for(const signal of [...signals].sort((a,b)=>Date.parse(b.date)-Date.parse(a.date)||a.id.localeCompare(b.id))){
   const day=M.timingDay(signal.date),id='psp:10:print:'+signal.print_no,c=v.cases.get(id);
   const kind=['archive','register'].includes(signal.kind)?'pn':signal.reference.endsWith('/0')?'prints':'documents';
   const title=c?.title||model.printTitles?.get(id)||signal.print_title;
   if(!day||day<period.from||day>=period.to||day>root.PSPUtils.dateKey()||!recent(signal.date)||known.has(signal.id)||seen.has(signal.id)||signal.kind==='archive'&&confirmed.has(signal.id)||
    filter!=='all'&&filter!==kind||options.relevantOnly&&(c?.score||0)<6||!matchesTopics(caseTopics(c))||q.get('onlywatched')==='1'&&!options.workspace.watched(id))continue;
   if(options.search&&!M.searchMatches(`ST ${signal.print_no} ${signal.reference} ${title||''}`,options.search))continue;
   seen.add(signal.id);
   pending.push({...signal,case_id:id,day,c,title});
  }
  return pending;
 }
 function signalRow(signal){
  const [label,source]=({rss:['Oficiální publikace','RSS PSP'],summary:['Publikovaný souhrn PN','RSS PSP'],archive:['Předběžný záchyt · export PSP','export PSP'],register:['Individuální PN v registru','Registr PSP']})[signal.kind];
  return `<li><strong>${esc(label)}</strong> · ${external(signal.source_url,signal.reference+' · '+source)} <small>${signal.kind==='archive'||signal.kind==='register'?'Zjištěno ':''}${date(signal.date)}${signal.kind==='archive'?' · datum zveřejnění neověřeno':''} · čeká na zařazení do evidence</small></li>`;
 }
 function signalCard(group){
  const {c,print_no:print,title}=group.signals[0];
  const heading='ST '+esc(print)+(title?' · '+esc(briefTitle(c?.title?c:{title})):'');
  return `<article class="oc-case-digest oc-feed-signal"><h3>${c?anchor(heading,quickHref(c)):heading}</h3>${c?caseTopicLabel(c):''}<ul>${group.signals.map(signalRow).join('')}</ul></article>`;
 }
 function groupedFeed(v,pubs,brief=false){
  if(!root.OCWorkspace)return brief?compactFeed(v,pubs):changeLog(v,pubs);
  const q=route().q,filter=q.get('content')||'all',since=q.get('since')==='1',checked=options.workspace?.checked(),events=options.briefingEvents||[];
  const upcoming=new Set(events.filter(e=>e.status!=='cancelled'&&e.event_date>=root.PSPUtils.dateKey()&&e.event_date<=root.PSPUtils.addDays(root.PSPUtils.dateKey(),2))
   .flatMap(e=>(e.agenda_items||[]).filter(i=>!i.is_placeholder&&(i.print_institution||e.institution)==='PSP').map(i=>String(i.print_no))));
  const recent=value=>!since||!checked||root.OCWorkspace.publicationWindow(value,'since',{checked});
  const rows=M.workFeed(v,pubs,'chronological').filter(row=>recent(row.date))
   .map(row=>{
    const c=v.cases.get(row.case_id);
    if(!c||q.get('onlywatched')==='1'&&!options.workspace.watched(c.id))return null;
    return {...row,documents:row.documents.filter(d=>recent(d.display_date||d.published_at||d.published_on)&&matchesTopics((c.amendments.find(a=>a.document_id===d.id)?.relevance||d.relevance)?.topics)),
     events:row.events.filter(e=>e.change_type!=='document_publication'&&recent(row.date_basis==='detected'?e.first_detected_at:e.occurred_at||e.occurred_on)&&matchesTopics(caseTopics(c)))};
   }).filter(row=>row&&(row.documents.length||row.events.length));
  const categories=[['all','Vše'],['prints','Nové tisky'],['pn','Nové PN'],['documents','Dokumenty'],['events','Procesní změny']];
  const category=d=>d.document_kind==='written_amendment'?'pn':d.category==='new_print'?'prints':'documents';
  const counts={all:0,prints:0,pn:0,documents:0,events:0},seen=new Set();
  for(const row of rows.filter(row=>row.date_basis!=='detected')){
   for(const [kind,id]of [...row.documents.map(d=>[category(d),d.id]),...row.events.map(e=>['events',e.id])]){
    const key=kind+'|'+id;if(seen.has(key))continue;seen.add(key);counts[kind]++;counts.all++;
   }
  }
  const filtered=rows.map(row=>({...row,documents:row.documents.filter(d=>filter==='all'||category(d)===filter),events:row.events.filter(()=>filter==='all'||filter==='events')}))
   .filter(row=>row.documents.length||row.events.length);
  const rank=g=>[Number(g.events.some(e=>e.venue==='plenary')),Number(upcoming.has(String(v.cases.get(g.case_id).print_no))),Number(g.documents.some(d=>d.relevance?.kind==='direct'||d.relevance?.score>=9)),
   Number(options.workspace.watched(g.case_id)),Number(g.events.length>0)];
  const byCase=root.OCWorkspace.groupByCase(filtered).filter(g=>g.documents.length||g.events.length||q.get('history')==='1');
  if(brief)byCase.sort((a,b)=>{const x=rank(a),y=rank(b);return y[0]-x[0]||y[1]-x[1]||y[2]-x[2]||y[3]-x[3]||b.date.localeCompare(a.date);});
  const key='grouped:'+location.hash;
  const linkChoices=categories.map(([kind,label])=>anchor(esc(label)+' <strong>'+counts[kind]+'</strong>',href('#foundation/changes/development',{content:kind,since:q.get('since'),onlywatched:q.get('onlywatched'),history:q.get('history')}),filter===kind?'active':'')).join('');
  const renderEvent=(e,c)=>`<div class="oc-feed-entry"><small>${e.change_type==='vote'?'Hlasování':e.change_type==='lifecycle'||e.change_type==='plenary_proceeding'?'Procesní událost':'Doložená změna'} · ${date(e.occurred_at||e.occurred_on)}</small>${event(e,c)}
   ${reportButton(e.id,'ST '+c.print_no+' · '+eventSummary(e),date(e.occurred_at||e.occurred_on),e.evidence?.vote_url||e.evidence?.source_url)}</div>`;
  const renderDoc=(d,c)=>`<div class="oc-feed-entry"><small>Zveřejněno · ${date(d.published_at||d.published_on)}</small>${contentPreview(d,c)}${entityTopics(d.relevance,caseTopics(c))}
   ${reportButton(d.id,'ST '+c.print_no+' · '+(d.full_reference||d.title),d.summaries?.find(s=>s.source_url&&s.version_id)?.text,d.source_url)}</div>`;
  const period=root.PSPUtils.windowFor(options.from,options.days,true);
  const signals=feedSignals(v,period,filter,recent),days=new Map();
  if(!brief){
   const byDay=new Map(),sameDay=(day,id)=>{
    if(!byDay.has(day))byDay.set(day,new Map());
    const cases=byDay.get(day);
    if(!cases.has(id))cases.set(id,{case_id:id,date:day,documents:[],events:[],history:[],signals:[]});
    return cases.get(id);
   };
   for(const row of filtered){
    if(row.date_basis==='detected'&&q.get('history')!=='1')continue;
    const day=M.timingDay(row.date);if(!day)continue;
    const g=sameDay(day,row.case_id);
    if(row.date_basis==='detected')g.history.push(row);
    else {
     const add=(target,entries)=>{const ids=new Set(target.map(item=>item.id));target.push(...entries.filter(item=>!ids.has(item.id)));};
     add(g.documents,row.documents.filter(d=>M.timingDay(d.published_at||d.published_on)===day));add(g.events,row.events);
    }
   }
   for(const signal of signals)sameDay(signal.day,signal.case_id).signals.push(signal);
   for(const [day,cases] of [...byDay].sort(([a],[b])=>b.localeCompare(a)))days.set(day,[...cases.values()].filter(g=>g.documents.length||g.events.length||g.history.length||g.signals.length));
  }
  const groups=brief?byCase:[...days.values()].flat(),shown=groups.slice(0,limits.get(key)||(brief?6:30));
  const latest=[options.health,available('publication-signals')].filter(row=>Number.isFinite(Date.parse(row?.finished_at))).sort((a,b)=>Date.parse(b.finished_at)-Date.parse(a.finished_at))[0];
  const empty=`<p class="empty">V tomto výběru nejsou potvrzené změny. ${latest?`Poslední uložená kontrola ${date(latest.finished_at)}${latest.status==='partial'?' byla neúplná.':'.'}`:'Úplnost pokrytí není ověřena.'} ${anchor('Posledních 14 dní →',href('#foundation/changes/'+(brief?'overview':'development'),{from:root.PSPUtils.dateKey(),days:14,content:'all',relevant:'0',type:'all',q:'',since:'0',onlywatched:'0'}))}</p>`;
  const controls=`<p class="oc-feed-counts"><span>Potvrzené změny <strong>${counts[filter]??counts.all}</strong></span><span>Čeká na potvrzení <strong>${signals.length}</strong></span></p><nav class="oc-feed-choices" aria-label="Typy potvrzených změn">${linkChoices}</nav>${brief?'':`<div class="ia-controls oc-feed-controls">
   <label><input type="checkbox" data-ia-input="since" ${since?'checked':''}> Od poslední kontroly</label>
   <label><input type="checkbox" data-ia-input="onlywatched" ${q.get('onlywatched')==='1'?'checked':''}> Sledované tisky</label>
   <label><input type="checkbox" data-ia-input="history" ${q.get('history')==='1'?'checked':''}> Dodatečně zjištěná historie</label>
   <button class="btn" data-report-open>Připravit briefing · ${options.workspace.reportSize()}</button></div>`}
   ${since?`<p class="muted">${checked?'Poslední kontrola '+date(checked)+' · datum bez času může zahrnovat celý den.':'První návštěva, zobrazeno celé vybrané období.'}</p>`:''}
   `;
  const renderGroup=group=>{
    const c=v.cases.get(group.case_id);if(!c||!group.documents.length&&!group.events.length&&!group.history.length)return signalCard(group);
    const r=rank(group),lead=group.events[0]||officialEvents(c).find(e=>e.change_type!=='document_publication'&&(e.occurred_at||e.occurred_on)),pns=group.documents.filter(d=>category(d)==='pn'),others=group.documents.filter(d=>category(d)!=='pn');
    const parts=[pns.length+' PN',others.length+' dokumentů',group.events.length+' procesních změn'];
    const pnLink=href('#foundation/amendments',{print:c.id,pnperiod:'custom',pnfrom:brief?period.from:group.date,pnto:brief?root.PSPUtils.addDays(period.to,-1):group.date});
    const ownActive=r[1]?events.find(e=>e.status!=='cancelled'&&e.event_date>=root.PSPUtils.dateKey()&&e.event_date<=root.PSPUtils.addDays(root.PSPUtils.dateKey(),2)&&(e.agenda_items||[]).some(i=>String(i.print_no)===String(c.print_no)&&(i.print_institution||e.institution)==='PSP')):null;
    return `<article class="oc-case-digest"><header><h3>${anchor('ST '+esc(c.print_no)+' · '+esc(briefTitle(c)),quickHref(c),'ia-case-link')}</h3>${watchButton(c)}</header>
     <p class="muted">${esc(parts.filter(part=>!part.startsWith('0 ')).join(' · ')||'Dodatečně zjištěná historie')} · ${esc(currentState(c))}</p>
     ${brief&&lead?`<p><strong>Poslední vývoj</strong> · ${date(lead.occurred_at||lead.occurred_on)} · ${esc(eventSummary(lead))} ${external(lead.evidence?.vote_url||lead.evidence?.source_url,'Zdroj')}</p>`:''}
     ${brief?nextStep(c):''}
     ${brief?(others.filter(d=>d.summaries?.length).slice(0,1).map(d=>contentPreview(d,c)).join('')||(!pns.length&&c.summary?.text&&c.summary.source_url?`<p>${esc(root.OCWorkspace.briefText(c.summary.text,260))} ${external(c.summary.source_url,'Podstata návrhu')}</p>`:'')):''}
     ${pns.length?`<p>${anchor(pns.length+' PN · otevřít výběr',pnLink)} ${brief?'':reportButton(c.id+':pn:'+period.from,'ST '+c.print_no,pns.length+' publikovaných PN',c.process_source_url||pns[0]?.source_url)}</p>`:''}
     ${caseTopicLabel(c)}
     ${brief?pns.filter(d=>d.extraction_state==='read'||d.content_state==='partial'||d.pn_content?.readings?.length||d.summaries?.some(s=>s.text&&s.source_url&&s.version_id)).slice(0,2).map(d=>contentPreview(d,c)).join(''):''}
     ${group.signals?.length?`<ul class="oc-signal-items">${group.signals.map(signalRow).join('')}</ul>`:''}
     ${ownActive?`<p><button class="oc-text-button" data-event="${esc(ownActive.id)}">${date(ownActive.event_date)} · ${esc(ownActive.title||ownActive.organ_name)}</button></p>`:''}
     ${group.events.length||others.length?`<details ${brief?'':'open'}><summary>Podklady a události</summary>${group.events.map(e=>renderEvent(e,c)).join('')}${others.map(d=>renderDoc(d,c)).join('')}</details>`:''}
     ${q.get('history')==='1'&&group.history.length?`<details><summary>Dodatečně zjištěná historie · ${group.history.length}</summary>${group.history.map(row=>`<p><small>Poprvé zjištěno ${date(row.date)}</small></p>${row.events.map(e=>renderEvent(e,c)).join('')}${row.documents.filter(d=>category(d)!=='pn').map(d=>renderDoc(d,c)).join('')}${row.documents.some(d=>category(d)==='pn')?anchor('Evidované PN tisku',href('#foundation/amendments',{print:c.id,pnperiod:'all'})):''}`).join('')}</details>`:''}</article>`;
  };
  const briefSignals=before=>{
   const oldest=shown.reduce((day,g)=>!day||g.date<day?g.date:day,'');
   const pending=signals.filter(s=>(s.day>=oldest)===before);
   if(!pending.length)return '';
   const grouped=new Map();
   for(const signal of pending){
    if(!grouped.has(signal.case_id))grouped.set(signal.case_id,{signals:[]});
    grouped.get(signal.case_id).signals.push(signal);
   }
   const entries=[...grouped.values()],visible=before?entries.slice(0,3):entries,rest=before?entries.slice(3):[];
   return `<section class="oc-feed-signals"><h3>${before?'Nejnovější publikace a záchyty':'Další publikace a záchyty'}</h3>${visible.map(signalCard).join('')}${rest.length?`<details><summary>Další tisky s publikací nebo záchytem (${rest.length})</summary>${rest.map(signalCard).join('')}</details>`:''}</section>`;
  };
  const warning=signalFailure&&!available('publication-signals')?'<p class="muted" role="status">Předběžné publikace se nepodařilo načíst.</p>':'';
  const visible=new Set(shown);
  const items=brief?briefSignals(true)+shown.map(renderGroup).join('')+briefSignals(false):[...days].map(([day,dayGroups])=>{
   const selected=dayGroups.filter(g=>visible.has(g));
   return selected.length?`<section class="oc-feed-day"><h2><time datetime="${esc(day)}">${date(day)}</time></h2>${selected.map(renderGroup).join('')}</section>`:'';
  }).join('');
  return controls+(items||empty)+more(key,shown.length,groups.length)+warning;
 }
 function feedRows(v,pubs,order){const kind=route().q.get('content')||'all',rows=M.workFeed(v,pubs,order);if(kind==='all')return rows;return rows.map(row=>{const docs=row.documents.filter(d=>kind==='pn'?d.document_kind==='written_amendment':kind==='prints'?d.category==='new_print':kind==='documents'?d.document_kind!=='written_amendment':false);return {...row,documents:docs,events:kind==='events'?row.events.filter(e=>e.change_type!=='document_publication'):row.events.filter(e=>e.change_type==='document_publication'?e.document_ids?.some(id=>docs.some(d=>d.id===id)):kind==='pn'&&(v.cases.get(row.case_id)?.amendments||[]).some(a=>M.pnEventResults(a,{...v.cases.get(row.case_id),timeline:[e]}).length))};}).filter(row=>row.documents.length||row.events.length);}
 function changeLog(v,pubs){
  const rows=feedRows(v,pubs,'chronological'),k='log:'+location.hash,shown=rows.slice(0,limits.get(k)||30);
  return `<div class="oc-change-log">${feedFilters()}<p class="muted">Úplná chronologická evidence · ${rows.length} skupin · nejnovější první</p>${shown.map(row=>{const c=v.cases.get(row.case_id);return `<section class="oc-log-group"><header><strong>${row.date_basis==='detected'?'Dodatečně zjištěno (datum úkonu nebo zveřejnění níže)':row.date_basis==='published'?'Zveřejněno':'Úkon'} ${date(row.date)}</strong> · ${caseLink(c)}</header>${row.events.filter(e=>e.change_type!=='document_publication').map(e=>event(e,c)).join('')}${row.documents.map(d=>`<article class="ia-publication"><span class="eyebrow">Publikace</span> ${anchor(esc(d.full_reference||d.title),printHref(c,d.document_kind==='written_amendment'?'pn':'documents',d.document_kind==='written_amendment'?{pn:c.amendments.find(a=>a.document_id===d.id)?.id}:{doc:d.id}))}<div class="ia-publication-excerpt">${contentPreview(d,c)}</div><small>Zveřejněno ${date(d.published_at||d.published_on)}${row.date_basis==='detected'?' · Zjištěno '+date(row.date):''}</small> ${external(d.source_url)}${row.events.filter(e=>e.change_type==='document_publication'&&e.document_ids.includes(d.id)).map(proof).join('')}</article>`).join('')}</section>`;}).join('')||'<p class="empty">V tomto výběru nejsou doložené záznamy.</p>'}${more(k,shown.length,rows.length)}</div>`;
 }
 function compactFeed(v,pubs){
  const order=route().q.get('order')==='chronological'?'chronological':'priority',rows=feedRows(v,pubs,order),k='brief:'+location.hash,limit=limits.get(k)||(order==='chronological'?20:3),shown=rows.slice(0,limit);
  return `${feedFilters()}<div class="ia-controls oc-feed-controls"><label>Řazení <select class="select" data-ia-input="order"><option value="priority" ${order==='priority'?'selected':''}>Procesní úkony, PN, další podklady</option><option value="chronological" ${order==='chronological'?'selected':''}>Úplná chronologie</option></select></label><small>${shown.length} z ${rows.length} skupin</small></div>${shown.map(row=>{
   const c=v.cases.get(row.case_id),pn=row.documents.filter(d=>d.document_kind==='written_amendment'),actions=row.events.filter(e=>e.change_type!=='document_publication'),primary=actions[0];
   const heading=primary?(primary.vote?M.voteSubject(primary,c).title:eventSummary(primary)):pn.length?`${pn.length} ${row.date_basis==='published'?'zveřejněné':'dodatečně evidované'} PN k ST ${c.print_no}`:'Nový podklad: '+(row.documents[0]?.full_reference||'dokument');
   const actual=primary?.occurred_at||primary?.occurred_on,publication=row.documents[0]?.published_at||row.documents[0]?.published_on;
   const when=row.date_basis==='detected'?(primary?`${actual?'Úkon '+briefDate(actual):'Datum úkonu neověřeno'} · Zjištěno ${briefDate(row.date)}`:`${publication?'Zveřejněno '+briefDate(publication):'Datum zveřejnění neověřeno'} · Zjištěno ${briefDate(row.date)}`):`${row.date_basis==='published'?'Zveřejněno ':''}${briefDate(row.date)}`;
   return `<article class="ia-development-card oc-feed-card"><div class="ia-row oc-card-meta"><span>${row.date_basis==='detected'?'Dodatečně zjištěná evidence':actions.length?'Legislativní změna':pn.length?'Pozměňovací návrhy':'Dokument'}</span><small>${esc(when)}</small></div><h3 class="oc-card-case">${anchor('ST '+esc(c.print_no)+' · '+esc(briefTitle(c)),printHref(c))}</h3><p class="oc-card-action"><strong>${anchor(esc(heading),primary?printHref(c,'timeline',{event:primary.id}):printHref(c))}</strong></p>${row.documents.slice(0,2).map(d=>contentPreview(d,c)).join('')}<div class="oc-card-footer"><small>${esc(currentState(c))}</small>${primary?external(primary.evidence?.vote_url||primary.evidence?.source_url,'Oficiální podklad'):external(row.documents[0]?.source_url,'Dokument PSP')}${anchor('Detail →',printHref(c))}</div>${topicChips(c)}<details class="ia-proof oc-card-details"><summary>Úplný název a zdroje</summary><p>${esc(c.title)}</p>${row.documents.map(d=>`<p>${esc(d.full_reference||d.title)} · Zveřejněno ${date(d.published_at||d.published_on)}</p>`).join('')}${row.events.map(e=>`<p class="muted">${e.occurred_at||e.occurred_on?'Úkon '+date(e.occurred_at||e.occurred_on):'Datum úkonu neověřeno'}${e.first_detected_at?' · Zjištěno '+date(e.first_detected_at):''}</p>${proof(e)}`).join('')}${row.documents.slice(2).map(d=>contentPreview(d,c)).join('')}</details></article>`;
  }).join('')||'<p class="empty">V načtených datech nejsou pro toto období doložené položky odpovídající filtru.</p>'}${more(k,shown.length,rows.length)}<details class="oc-inventory-menu"><summary>Všechny podklady podle typu</summary>${metrics(pubs)}</details>`;
 }
 function pnHistory(caseId=null){
  if(!root.PSPPNRelevance?.history||!caseId&&route().q.get('history')!=='1')return '';
  if(pnFailure)return '<p class="muted">Nezávislé hodnocení PN se nepodařilo načíst. Hlavní evidence zůstává dostupná.</p>';
  const range=root.PSPUtils.windowFor(options.from,options.days,true),scope={caseId,amendmentId:caseId?route().q.get('pn'):null,...(caseId?{}:{from:range.from,to:range.to,search:options.search,dateBasis:'assessment'})};
  const rows=caseId?pnAlerts.filter(r=>r.alert_type==='pn_relevance_assessment'&&r.metadata?.case_id===caseId&&(!scope.amendmentId||r.entity_id===scope.amendmentId)):root.PSPPNRelevance.history(pnAlerts,scope),k='pn-history:'+location.hash,limit=limits.get(k)||10;
  if(!rows.length)return '';
  const content=root.PSPPNRelevance.render(pnAlerts,{...scope,mode:caseId?'detail':'changes',limit});
  return `<details class="ia-panel oc-pn-history"><summary>Hodnocení relevance PN · ${rows.length} záznamů</summary><p class="muted">${caseId?'Pouze pro tento tisk a zvolený PN.':'Podle hledání a vybraného období.'} Řazeno podle data posouzení. Analytické zpracování není novou legislativní událostí.</p>${content}${more(k,Math.min(limit,rows.length),rows.length)}</details>`;
 }
 function changes(){const r=route(),range=root.PSPUtils.windowFor(options.from,options.days,true),now=root.PSPUtils.addDays(range.to,-1)+'T12:00:00Z';
  const v=M.view(model,{includeHistorical:r.q.get('history')==='1',days:options.days,onlyRelevant:options.relevantOnly,search:options.search,filter:({committees:'committee',plenary:'plenary'})[options.type]||'all',now});
  const pubs=M.view(model,{includeHistorical:r.q.get('history')==='1',days:options.days,onlyRelevant:options.relevantOnly,search:options.search,now});
  const inventory=r.view==='publications'||r.q.get('inventory')==='1',c=panelModel?.cases.find(c=>c.id===r.id),isBrief=r.view==='overview'&&!inventory;
  const master=inventory?publicationGroups(pubs):isBrief?briefing(v,pubs):options.workspace?groupedFeed(v,pubs):changeLog(v,pubs);
  const error=`<p role="alert">${failure||'Tisk nebyl nalezen.'} <button class="btn" data-ia-retry>Opakovat</button></p>`;
  return `<header class="oc-page-heading"><p class="eyebrow">${isBrief?'PRACOVNÍ BRIEFING':'LEGISLATIVNÍ EVIDENCE'}</p><h1>${isBrief?'Legislativní briefing':options.workspace?'Novinky a změny':'Změny'}</h1><p class="muted">${date(range.from)} – ${date(root.PSPUtils.addDays(range.to,-1))}</p></header>${isBrief?'':nav({development:'Všechny změny',publications:'Jen publikace'},r.view)}<div class="ia-workspace ${r.panel?'is-open':''}"><div class="ia-master" tabindex="-1" aria-label="Seznam změn">${master}${isBrief?'':pnHistory()}</div>${r.panel?`<aside class="ia-drawer" aria-label="Detail tisku${c?' ST '+esc(c.print_no):''}" tabindex="-1"><div class="ia-drawer-bar">${anchor('← Zpět do seznamu',masterHash(),'ia-close-panel')}${c&&options.workspace?anchor('Úplný detail',printHref(c,r.tab,{return:masterHash(),pn:r.q.get('pn')})):''}</div>${failure?error:pending===key(options)||!c?'<p role="status">Načítám detail…</p>':detail(c)+pnHistory(c.id)}</aside>`:''}</div>`;
 }

 function watchPublications(c){
  const {from,to}=root.PSPUtils.windowFor(options.from,options.days,true);
  const recent=c.amendments.filter(a=>{
   const day=M.timingDay(a.document?.published_at||a.document?.published_on);
   return day&&day>=from&&day<to;
  }).length;
  return recent?`<small>${anchor(recent+' zveřejněných v období',href('#foundation/amendments',{print:c.id,pnperiod:'custom',pnfrom:from,pnto:root.PSPUtils.addDays(to,-1)}))}</small>`:'';
 }
 function registry(){const q=route().q,stage=q.get('phase')||'',relevance=q.get('relevance')||'all',rows=M.registry(model.cases,{search:options.search,phase:stage,relevance,onlyRelevant:options.relevantOnly}).filter(c=>matchesTopics(caseTopics(c))&&(!route().watched||options.workspace?.watched(c.id)));const k='registry:'+options.search+':'+options.relevantOnly+':'+stage+':'+relevance,shown=rows.slice(0,limits.get(k)||30);
  const phases=uniq(model.cases.map(M.phase)).sort((a,b)=>a.localeCompare(b,'cs'));
  return `<header class="oc-page-heading"><p class="eyebrow">LEGISLATIVA / POSLANECKÁ SNĚMOVNA</p><h1>${route().watched?'Sledované tisky':options.workspace?'Legislativa':'Sněmovní tisky'}</h1></header><div class="ia-controls oc-registry-filters"><label>Legislativní fáze<select class="select" data-ia-input="phase"><option value="">Všechny fáze</option>${phases.map(x=>`<option value="${esc(x)}" ${x===stage?'selected':''}>${esc(x)}</option>`).join('')}</select></label><label>Tematická relevance<select class="select" data-ia-input="relevance">${[['all','Všechny tisky'],['high','Střední a vysoká'],['unknown','Bez identifikovaného tématu']].map(([v,l])=>`<option value="${v}" ${v===relevance?'selected':''}>${l}</option>`).join('')}</select></label><p class="muted">${rows.length} odpovídá výběru · ${anchor(`${model.cases.length} tisků celkem`,href('#foundation/prints',{q:'',relevant:'0',phase:'',relevance:'all'}))}</p></div><div class="oc-registry"><div class="oc-registry-labels"><span>Tisk</span><span>Návrh a téma</span><span>Fáze / poslední změna</span><span>PN / relevance</span></div>${shown.map(c=>`<article class="ia-registry-row"><div class="oc-registry-number">${anchor(esc(c.print_no),options.workspace?quickHref(c):printHref(c))}<small>ST</small></div><div><small class="eyebrow">${esc(c.psp_type||'Typ neověřen')}</small><h2>${options.workspace?anchor(esc(briefTitle(c)),quickHref(c)):caseLink(c,false)}</h2><p class="muted">${caseTopicLabel(c)||caseRelevanceLabel(c)}</p></div><div class="oc-stage">${esc(currentState(c))}${route().watched?nextStep(c):timingSummary(c)}${c.timeline?.[0]?`<small>${date(c.timeline[0].occurred_at||c.timeline[0].occurred_on)} · ${esc(eventSummary(c.timeline[0]))}</small>`:c.documents.length?`<small>Poslední publikace: ${date([...c.documents].sort(M.publicationOrder)[0].published_at||[...c.documents].sort(M.publicationOrder)[0].published_on)}</small>`:''}</div><div>${tabLink(c,'pn',`${c.pn_total} PN`)} ${route().watched?watchPublications(c):''} ${watchButton(c)}<br>${badge(c.relevance)||''}</div></article>`).join('')||(route().watched&&!model.cases.some(c=>options.workspace?.watched(c.id))?'<p class="empty">Zatím nesledujete žádné tisky. Přidáte je tlačítkem Sledovat v seznamu nebo v detailu tisku.</p>':'<p class="empty">Žádný tisk neodpovídá filtru. Změňte hledání nebo vyberte všechny fáze.</p>')}</div>${more(k,shown.length,rows.length)}`;
 }
 function splitRegistry(r,master){
  const c=panelModel?.cases.find(row=>row.id===r.id),a=c?.amendments.find(row=>row.id===r.q.get('pn'));
  return `<div class="ia-workspace is-open"><div class="ia-master" tabindex="-1">${master}</div><aside class="ia-drawer" aria-label="Rychlý detail">
   <div class="ia-drawer-bar">${anchor('Zpět do seznamu',masterHash(),'ia-close-panel')}
   ${c?anchor('Úplný detail',printHref(c,a?'pn':'overview',{return:masterHash(),pn:a?.id})):''}</div>
   ${failure?'<p role="alert">'+esc(failure)+'</p>':!c?'<p role="status">Načítám detail…</p>':a?pnDetail(a,c):detail(c)}</aside></div>`;
 }
 function html(o){options={...o};reportItems.clear();const r=route(),k=key(o),bk=baseKey(o,r),base=available(bk),preview=previews.get(bk),isLoading=!base&&!preview&&(pending===k||loaded!==k);
  if(loaded!==k)failure=null;if(base)model=base;
  const notice=failure?`<div class="pnwarn" role="alert">${esc(failure)} ${base?'Zobrazuji poslední načtený pohled; nemusí být aktuální.':''} <button class="btn" data-ia-retry>Opakovat</button></div>`:'';
  const stamp=base?`<p class="muted oc-cache-state" role="status">Pohled uložený v této relaci · ${esc(new Date(cacheTimes.get(bk)).toLocaleTimeString('cs-CZ'))}${pending===k?' · Obnovuji na pozadí…':''}</p>`:'';
  if(r.panel&&base&&(r.registry||r.amendments)){model=base;return `<section class="foundation foundation-next">${notice}${splitRegistry(r,r.amendments?amendments():registry())}</section>`;}
  if(r.panel&&base){model=base;return `<section class="foundation foundation-next">${notice}${stamp}${changes()}</section>`;}
  const first=preview?.cases.find(c=>c.id===r.id);
  const previewHTML=first?`<header class="oc-page-heading"><p class="eyebrow">SNĚMOVNÍ TISK ${esc(first.print_no)}</p><h1>${esc(caseTitle(first))}</h1><p>Fáze dle registru: ${esc(currentState(first))}</p></header><p role="status">${failure?'Podrobnosti nejsou dostupné.': 'Načítám dokumenty, PN a zdroje…'} Počty a výsledky zatím nejsou načtené.</p>`:'';
  return `<section class="foundation foundation-next">${notice}${stamp}${isLoading?'<p role="status">Načítám produkční data…</p>':!base&&preview?previewHTML:!base&&failure?'':r.id?(model?.cases.find(c=>c.id===r.id)?detail(model.cases.find(c=>c.id===r.id))+pnHistory(r.id):'<p class="empty">Tisk nebyl v evidenci nalezen.</p>'):r.amendments?amendments():r.registry?registry():changes()}</section>`;
 }

 function navigate(hash,replace=false){remember();if(replace){history.replaceState(null,'',hash);root.dispatchEvent(new Event('hashchange'));}else location.hash=hash;}
 async function enrichVisiblePN(container,redraw){
  if(!source.pnBriefs||!model)return;
  const list=route().amendments,results=list?briefCache:feedBriefCache;
  const rows=new Map(model.cases.flatMap(c=>c.amendments.map(a=>[a.id,a])));
  const candidates=[...container.querySelectorAll('[data-pn-row]')].filter(el=>{
   const rect=el.getBoundingClientRect();return rect.height&&rect.bottom>=0&&rect.top<root.innerHeight+280;
  })
   .map(el=>rows.get(el.dataset.pnRow)).filter(a=>a&&!results.has(a.id)&&!briefInFlight.has(a.id)).slice(0,12);
  if(!candidates.length)return;
  const version=epoch,hash=location.hash;
  candidates.forEach(a=>briefInFlight.add(a.id));
  try{
   const [versionRead,certificateRead,topicRead]=await Promise.allSettled([
    source.pnBriefs(candidates.filter(a=>a.document?.extraction_state==='read'||a.document?.content_state==='partial').map(a=>a.document_id)),
    list?source.certificateFactsBatch(candidates.filter(a=>hasCertificate(a)&&!pnFilter?.certificates.has(a.id)).map(a=>a.id)):null,
    list?source.pnBriefTopics(candidates.filter(a=>!pnFilter?.topics.has(a.id)).map(a=>a.id)):null
   ]);
   if(version!==epoch)return;
   const versions=versionRead.value||[],certificates=certificateRead.value||new Map(),topics=topicRead.value||[];
   const byDocument=new Map();
   for(const v of versions){if(!byDocument.has(v.document_id))byDocument.set(v.document_id,[]);byDocument.get(v.document_id).push(v);}
   for(const a of candidates){
    const related=byDocument.get(a.document_id);
    const relevance=pnFilter?.topics.get(a.id)||withTopics(a,topics.filter(t=>t.entity_id===a.id));
    results.set(a.id,{content:related?root.PSPProject.briefContent(a.document,related):null,certificates:pnFilter?.certificates.get(a.id)||M.certificateFacts(a,certificates.get(a.id)||[]),relevance});
   }
   while(results.size>100)results.delete(results.keys().next().value);
   if(location.hash===hash){remember();redraw();}
  }catch{
   if(version===epoch)for(const a of candidates)results.set(a.id,{});
  }finally{if(version===epoch)for(const a of candidates)briefInFlight.delete(a.id);}
 }
 function bind(container,redraw){
  renderContainer=container;notify=redraw;
  pnObserver?.disconnect();
  if(options.workspace&&model&&route().view==='overview'&&!route().id&&!route().registry&&!route().amendments)root.requestAnimationFrame?.(()=>enrichVisiblePN(container,redraw));
  if(route().amendments&&model){
   root.requestAnimationFrame?.(()=>{loadPNFilters(redraw);enrichVisiblePN(container,redraw);});
   if(root.IntersectionObserver){
    pnObserver=new root.IntersectionObserver(entries=>{
     if(entries.some(entry=>entry.isIntersecting))enrichVisiblePN(container,redraw);
    },{rootMargin:'0px 0px 280px 0px'});
    container.querySelectorAll('[data-pn-row]').forEach(row=>pnObserver.observe(row));
   }
   const retry=container.querySelector('[data-pn-filter-retry]');
   if(retry)retry.onclick=()=>{pnFilter=null;redraw();};
   container.querySelectorAll('details[data-doc-group^=pn-group-]').forEach(details=>details.addEventListener('toggle',()=>{if(details.open)enrichVisiblePN(container,redraw);}));
  }
  for(const button of container.querySelectorAll('[data-pn-observations]'))button.onclick=async()=>{
   const version=epoch;button.disabled=true;
   try{await cached('pn-observations',source.pnObservations);if(version===epoch&&button.isConnected){documentGroups.set(route().id+':pn-observations',true);redraw();}}
   catch{if(button.isConnected){button.disabled=false;button.textContent='Výpis se nepodařilo načíst · opakovat';}}
  };
  container.querySelectorAll('[data-watch-case]').forEach(button=>button.onclick=()=>{remember();options.workspace.watch(button.dataset.watchCase);redraw();[...container.querySelectorAll('[data-watch-case]')].find(x=>x.dataset.watchCase===button.dataset.watchCase)?.focus({preventScroll:true});});
  container.querySelectorAll('[data-report-item]').forEach(box=>box.onchange=()=>{options.workspace.toggleReport(box.dataset.reportItem,reportItems.get(box.dataset.reportItem));const button=container.querySelector('[data-report-open]');if(button)button.textContent='Připravit briefing · '+options.workspace.reportSize();});
  container.querySelectorAll('[data-report-open]').forEach(button=>button.onclick=()=>options.workspace.report());
  container.querySelectorAll('[data-doc-group]').forEach(el=>{const k=route().id+':'+el.dataset.docGroup;if(documentGroups.has(k))el.open=documentGroups.get(k);el.addEventListener('toggle',()=>documentGroups.set(k,el.open));});
  container.querySelectorAll('a[data-route]').forEach(a=>a.onclick=e=>{if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;e.preventDefault();if(!route().id)focusOrigin=a.getAttribute('href');navigate(a.getAttribute('href'));});
  container.onkeydown=e=>{if(e.key==='Escape'&&route().panel){e.preventDefault();navigate(masterHash());}};
  container.querySelectorAll('[data-ia-more]').forEach(b=>b.onclick=()=>{remember();limits.set(b.dataset.iaMore,Number(b.dataset.iaShown||30)+30);redraw();});
  container.querySelectorAll('[data-ia-retry]').forEach(b=>b.onclick=()=>{const target=route().panel?'case:'+route().id:baseKey(options);cache.delete(target);cacheTimes.delete(target);loaded=null;failure=null;redraw();});
  container.querySelectorAll('[data-filter-clear]').forEach(button=>button.onclick=()=>{const q=route().q;q.delete(button.dataset.filterClear);q.delete('pn');navigate(location.hash.split('?')[0]+'?'+q,true);});
  container.querySelectorAll('[data-ia-input]').forEach(el=>{const update=()=>{const r=route(),q=r.q,key=el.dataset.iaInput;q.delete('pn');q.set(key,el.type==='checkbox'?(el.checked?'1':'0'):el.value);navigate(location.hash.split('?')[0]+'?'+q,true);};el.onchange=update;});
  container.querySelectorAll('[data-ia-text]').forEach(b=>b.onclick=async()=>{const version=epoch;b.disabled=true;try{const text=await source.text(b.dataset.iaText);if(version!==epoch||!b.isConnected)return;const pre=document.createElement('pre');pre.className='document-text';pre.textContent=text||'Text není k dispozici.';b.replaceWith(pre);}catch{if(version!==epoch)return;b.disabled=false;b.textContent='Načtení selhalo — opakovat';}});
  const master=container.querySelector('.ia-master'),drawer=container.querySelector('.ia-drawer'),saved=surfaces.get(masterHash()),changed=lastHash!==location.hash;let inventoryFocus=null;
  if(master&&saved){master.scrollTop=saved.top;[...master.querySelectorAll('details')].forEach((d,i)=>d.open=saved.open.includes(i));}
  if(master&&!saved&&!route().panel&&route().q.get('inventory')==='1'){inventoryFocus=master.querySelector('.ia-inventory-heading');if(inventoryFocus){inventoryFocus.tabIndex=-1;master.scrollTop+=inventoryFocus.getBoundingClientRect().top-master.getBoundingClientRect().top;}}
  if(drawer)drawer.scrollTop=scrolls.get(location.hash)?.drawer||0;
  const agenda=container.querySelector('.oc-agenda-scroll');if(agenda){agenda.scrollTop=scrolls.get(location.hash)?.agenda||0;agenda.onscroll=remember;}
  if(master)master.onscroll=remember;if(drawer)drawer.onscroll=remember;
  renderedHash=location.hash;
  if(!pending&&loaded===key(options)&&changed){lastHash=location.hash;root.requestAnimationFrame?.(()=>{if(root.document?.activeElement?.matches?.('input,textarea,select'))return;root.scrollTo?.(0,scrolls.get(location.hash)?.page||0);if(drawer)drawer.querySelector('.ia-close-panel')?.focus({preventScroll:true});else if(inventoryFocus)inventoryFocus.focus({preventScroll:true});else if(route().id){container.querySelector('.oc-case-nav a.active')?.focus({preventScroll:true});}else if(focusOrigin){[...container.querySelectorAll('a[data-route]')].find(a=>a.getAttribute('href')===focusOrigin)?.focus({preventScroll:true});}});}
  container.querySelectorAll('.foundation-next details').forEach(d=>d.addEventListener('toggle',remember));
 }
 root.addEventListener?.('hashchange',remember,true);
 return {html,ensure,bind,reset};
}
root.PSPInformationUI={create,route,eventSummary,briefTitle,agendaGroups,structuredContent};
})(typeof window==='undefined'?globalThis:window);
