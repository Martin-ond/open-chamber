(function(root){
 'use strict';
 function date(value){return value ? (value.includes('T')?new Intl.DateTimeFormat('en-CA',{timeZone:'Europe/Prague',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(value)):value.slice(0,10)):null;}
 function within(value,now,days){const d=date(value),today=date(now);if(!d)return false;const start=new Date(today+'T12:00:00Z');start.setUTCDate(start.getUTCDate()-days+1);return d>=start.toISOString().slice(0,10)&&d<=today;}
 const searchText=v=>String(v||'').normalize('NFD').replace(/\p{Diacritic}/gu,'').toLocaleLowerCase('cs');
 function searchMatches(value,query){
  const words=text=>searchText(text).match(/[a-z0-9]+/g)||[];
  const stem=word=>word.replace(/(.{4,})(?:ami|emi|ove|ova|ovy|ou|em|im|[aeiouy])$/,'$1');
  const queryWords=words(query);
  if(!queryWords.length)return true;
  const source=words(value);
  return queryWords.every(word=>source.some(token=>token===word||
   !/^\d+$/.test(word)&&(token.includes(word)||word.length>=4&&stem(token)===stem(word))));
 }
 const relevant=x=>(x.relevance?.score||0)>=6;
 function view(model,{days=14,filter='all',onlyRelevant=false,search='',now=new Date().toISOString(),includeHistorical=false}={}){
  const matches=(c,child='')=>searchMatches(`${c?.print_no||''} ${c?.title||''} ${child}`,search);
  const cases=new Map(model.cases.map(c=>[c.id,c]));
  const documents=model.cases.flatMap(c=>c.documents.flatMap(d=>{
   const publication=(c.timeline||[]).filter(e=>e.change_type==='document_publication'&&(e.document_ids||[]).includes(d.id)&&within(e.first_detected_at,now,days))
    .sort((a,b)=>(b.first_detected_at||'').localeCompare(a.first_detected_at||''))[0];
   const published=d.published_at||d.published_on,observed=publication?.first_detected_at||d.first_detected_at;
   if(within(published,now,days))return [{...d,display_date:published,date_basis:'published'}];
   return includeHistorical&&within(observed,now,days)&&d.source_url?[{...d,display_date:observed,date_basis:'detected'}]:[];
  }));
  const publications=['new_print','proposals','positions','other'].map(category=>{
   const all=documents.filter(d=>d.category===category).sort(publicationOrder);
   return {category,total:all.length,relevant:all.filter(relevant).length,unevaluated:all.filter(d=>!d.relevance||d.relevance.state==='unevaluated').length,individualPN:all.filter(d=>d.document_kind==='written_amendment').length,
    all,visible:all.filter(d=>matches(cases.get(d.case_id),documentSearch(d,cases.get(d.case_id)))&&(!onlyRelevant||relevant(d)))};
  }).filter(c=>c.category!=='other'||c.total);
  const grouped=new Map();
  for(const c of model.cases){
   // Retain the existing pre-grouped projection contract without fabricating
   // timestamps for individual events that were not supplied by that contract.
   if(!c.timeline){
    for(const card of model.cards.filter(card=>card.case_id===c.id)){
     if(!within(card.date,now,days)||!matches(c,card.events.map(e=>e.summary).join(' '))||onlyRelevant&&card.score<6)continue;
     const events=card.events.filter(e=>filter==='all'||e.venue===filter);
     if(events.length)grouped.set(card.id||c.id+'@'+card.date,{...card,events});
    }
    continue;
   }
   const events=c.timeline;
   for(const e of events){
    const pnPublication=e.change_type==='document_publication'&&(e.document_ids||[]).some(id=>c.documents.some(d=>d.id===id&&d.document_kind==='written_amendment'));
    if(e.change_type==='document_publication'&&!pnPublication||(filter!=='all'&&e.venue!==filter))continue;
    const action=pnPublication?(e.published_at||e.published_on):e.occurred_at||e.occurred_on,actual=within(action,now,days);
    if(!actual&&!(includeHistorical&&within(e.first_detected_at,now,days)&&(e.evidence?.source_url||e.evidence?.vote_url)))continue;
    const unassessedProceeding=e.venue==='plenary'&&e.change_type!=='document_publication'&&c.relevance?.state==='unevaluated';
    if(!matches(c,e.summary)||onlyRelevant&&(c.score||0)<6&&!unassessedProceeding)continue;
    const day=date(actual?action:e.first_detected_at),basis=actual?(pnPublication?'published':'occurred'):'detected',id=c.id+'@'+day+'@'+basis;
    if(!grouped.has(id))grouped.set(id,{id,case_id:c.id,date:day,date_basis:basis,events:[],score:c.score});
    grouped.get(id).events.push(e);
   }
  }
  const cards=[...grouped.values()].sort((a,b)=>b.date.localeCompare(a.date)||a.id.localeCompare(b.id));
  return {publications:filter==='all'||filter==='publication'?publications:[],cards:filter==='publication'?[]:cards,cases};
 }
 function publicationOrder(a,b){return (b.display_date||b.published_at||b.published_on||'').localeCompare(a.display_date||a.published_at||a.published_on||'')||String(a.id).localeCompare(String(b.id));}
 function documentSearch(d,c){const a=c?.amendments?.find(a=>a.document_id===d.id);return [d.full_reference,d.title,a?.sd_no,a?.proposer,...(d.summaries||[]).map(s=>s.text)].filter(Boolean).join(' ');}
 function pnList(c,{search='',onlyRelevant=false,outcome='all',limit=30}={}){
  const q=search.trim().toLocaleLowerCase('cs');
  const all=c.amendments||[],matched=all.filter(a=>(!onlyRelevant||relevant(a))&&
   (!q||searchMatches([`PN ${a.sd_no} SD ${a.sd_no}`,a.proposer,a.document?.title,...(a.document?.summaries||[]).map(s=>s.text)].join(' '),q)));
  const filtered=matched.filter(a=>{if(outcome==='all')return true;const r=pnProcess(a,c),own=r.results.filter(o=>o.venue==='plenary'&&['adopted','rejected','withdrawn','not_voted','unvotable'].includes(o.state));return outcome==='unverified'?r.review||!own.length:!r.review&&own.some(o=>o.state===outcome);})
   .sort((a,b)=>(b.relevance?.score??-1)-(a.relevance?.score??-1)||Number(a.sd_no)-Number(b.sd_no)||String(a.id).localeCompare(String(b.id)));
  return {total:all.length,matched:filtered,visible:filtered.slice(0,Math.max(30,limit)),relevant:all.filter(relevant).length};
 }
 function verifiedOutcomes(a){return (a.outcomes||[]).filter(o=>o.link_state==='verified'&&o.evidence);}
 const pnLabels={registered:'Evidovaný PN · další stav neověřen',published:'Zveřejněný PN',submitted:'Formálně podaný PN',discussed:'Projednávaný PN',pending_vote:'Čeká na hlasování',adopted:'Přijatý PN',rejected:'Zamítnutý PN',withdrawn:'PN vzatý zpět',not_voted:'O PN nebylo hlasováno',unvotable:'Nehlasovatelný PN',unverified:'Procesní stav neověřen'};
 function officialSource(url){try{const u=new URL(url);return u.protocol==='https:'&&['psp.cz','www.psp.cz','public.psp.cz'].includes(u.hostname)&&!u.username&&!u.password&&!u.port?u:null;}catch{return null;}}
 function pnEventResults(a,c){
  if(a.case_id!==c.id||!/^\d+$/.test(String(a.sd_no||'')))return [];
  const found=[];
  for(const e of c.timeline||[]){
   if(!(e.case_ids||[]).includes(c.id)||e.time_conflict||e.body_id!=='PSP'||e.period!=null&&c.period!=null&&e.period!==c.period)continue;
   const v=e.vote||e.pn_proceeding;
   if(!v||v.amendment_link_state!=='verified'||!Array.isArray(v.links))continue;
   const links=v.links.filter(l=>String(l.sd_no)===String(a.sd_no));
   if(links.length!==1)continue;
   const l=links[0];
   if(l.case_id&&l.case_id!==c.id||l.amendment_id&&l.amendment_id!==a.id||!officialSource(l.source_url)||!(l.identity_quote||l.subject_quote))continue;
   const identity=[l.identity_quote,l.subject_quote].filter(x=>typeof x==='string').join(' ');
   const ids=[...identity.matchAll(/(?:\bSD\b|\bPN\b|sněmovn[^\s]*\s+dokument[^\s]*)\s*(\d+)\b/gi)].map(m=>m[1]);
   if(!ids.includes(String(a.sd_no)))continue;
   if(v.links.length>1&&!v.links.every(x=>x.group_vote===true))continue;
   const state=v.outcome;if(!pnLabels[state]||state==='unverified'||state==='registered'||state==='published')continue;
   let vote=null;
   if(['adopted','rejected'].includes(state)){
    const u=officialSource(v.vote_url),p=v.result;
    if(!u||u.pathname!=='/sqw/hlasy.sqw'||!/^\d+$/.test(u.searchParams.get('g')||'')||v.official_id!=='vote:'+u.searchParams.get('g')||!p)continue;
    if(p.outcome!==state||p.vote_no!==v.vote_no||p.yes!==v.yes||p.no!==v.no||![p.yes,p.no].every(n=>Number.isInteger(n)&&n>=0))continue;
    if(/zmatečn|hlasování.{0,30}zrušen/i.test(e.summary||''))continue;
    vote=Object.fromEntries(['vote_no','meeting_no','yes','no','present','abstained','not_voting'].filter(k=>Number.isInteger(p[k])&&p[k]>=0).map(k=>[k,p[k]]));
   }else if(!officialSource(e.evidence?.source_url)||!(e.evidence?.quote||e.evidence?.identity_quote))continue;
   const subject=l.subject_quote||l.identity_quote||'',explicitSD=new RegExp('(?:SD|sněmovn[^\\s]*\\s+dokument[^\\s]*)\\s*'+String(a.sd_no).replace(/[^0-9]/g,'')+'(?!\\d)','i').test(subject);
   found.push({state,venue:'plenary',label:l.label||null,whole:l.scope_kind!=='part'&&(l.scope_kind==='explicit_sd_announcement'||explicitSD)&&!/část|varianta|vyjma|s výjimkou|\bbod(?:y|u|ů)?\b/i.test(subject),
    link_state:'verified',group_vote:l.group_vote===true,canonical_event_id:e.id,occurred_on:e.occurred_at||e.occurred_on,
    evidence:{...e.evidence,vote_url:v.vote_url,procedure:l},vote});
  }
  return found;
 }
 function pnProcess(a,c,certificates=[]){
  const events=pnEventResults(a,c);
  const voteKey=url=>{try{const u=new URL(url);return officialSource(url)&&/\/hlasy\.sqw$/.test(u.pathname)&&/^\d+$/.test(u.searchParams.get('g')||'')?'psp:'+u.searchParams.get('g'):null;}catch{return null;}};
  const identity=o=>{const id=o.canonical_event_id||o.vote_id,e=(c.timeline||[]).find(e=>e.id===id);return voteKey(e?.vote?.vote_url)||voteKey(o.vote?.vote_url||o.evidence?.vote_url||o.evidence?.source_url)||id;};
  const invalid=new Set((a.outcomes||[]).filter(o=>['invalid_vote','repeated'].includes(o.state)).map(o=>o.canonical_event_id||o.vote_id).filter(Boolean));
  for(const e of c.timeline||[])if((e.case_ids||[]).includes(c.id)&&(['review_required','invalid_vote','repeated'].includes(e.vote?.outcome)||/zmatečn|hlasování.{0,30}zrušen/i.test(e.summary||'')))invalid.add(e.id);
  for(const e of c.timeline||[])if(invalid.has(e.id)){const key=voteKey(e.vote?.vote_url);if(key)invalid.add(key);}
  const evidence=verifiedOutcomes(a).filter(o=>['committee','plenary'].includes(o.venue)&&(!o.case_id||o.case_id===a.case_id)&&(!o.amendment_id||o.amendment_id===a.id)&&
   (o.venue==='committee'?['committee_recommends_adopt','committee_recommends_reject','committee_no_opinion_adopted'].includes(o.state):['adopted','rejected','withdrawn','not_voted','unvotable'].includes(o.state)&&(!o.body_id||o.body_id==='PSP'))&&
   (!o.evidence?.procedure?.sd_no||String(o.evidence.procedure.sd_no)===String(a.sd_no))&&
   (officialSource(o.evidence?.source_url)||officialSource(o.evidence?.vote_url)||officialSource(o.evidence?.procedure?.source_url)))
   .map(o=>({...o}));
  const certified=certificates.flatMap(o=>{
   const keys=new Set((o.sources||[]).map(s=>voteKey(s.url)).filter(Boolean));
   const matches=events.filter(e=>keys.has(identity(e))&&(!o.label||o.label===e.label));
   if(o.venue!=='plenary'||keys.size!==1||matches.length!==1||invalid.has(identity(matches[0]))||invalid.has(matches[0].canonical_event_id))return [];
   return [{...o,...matches[0],state:o.state}];
  });
  const revised=new Set((c.timeline||[]).filter(e=>e.evidence?.vote_revision).flatMap(e=>[e.id,voteKey(e.vote?.vote_url)]).filter(Boolean));
  const all=[...evidence.filter(o=>!revised.has(identity(o))&&!revised.has(o.canonical_event_id||o.vote_id)),
             ...events,...certified.filter(o=>!revised.has(identity(o)))];
  const results=[...new Map(all.filter(o=>!invalid.has(o.canonical_event_id||o.vote_id)&&!invalid.has(identity(o))).map(o=>[[o.venue,identity(o)||'',o.label||'',o.state].join('|'),o])).values()];
  const terminal=new Set(['adopted','rejected','withdrawn','not_voted','unvotable']);
  const decisions=results.filter(o=>o.venue==='plenary'&&terminal.has(o.state));
  const votes=new Map();for(const o of decisions){const key=identity(o);if(key){if(!votes.has(key))votes.set(key,new Set());votes.get(key).add(o.state);}}
  if([...votes.values()].some(states=>states.size>1))return {state:'unverified',label:'Rozporné výsledky hlasování · vyžaduje ověření',results,review:true};
  const parts=new Map();for(const o of decisions){const key=o.label||'';if(!parts.has(key))parts.set(key,new Set());parts.get(key).add(o.state);}
  if([...parts.values()].some(states=>states.size>1))return {state:'unverified',label:'Rozporné výsledky · vyžaduje ověření',results,review:true};
  if(decisions.length){
   const states=[...new Set(decisions.map(o=>o.state))],whole=decisions.some(o=>o.whole),knownScope=whole||decisions.every(o=>o.label);
   if(whole&&states.length>1)return {state:'unverified',label:'Rozporné výsledky · vyžaduje ověření',results,review:true};
   return {state:states.length===1?states[0]:'partial_result',scope:whole?'whole':knownScope?'parts':'unknown',label:!knownScope?'Výsledek doložen; rozsah hlasování neověřen':states.length>1?'Různé výsledky částí PN':whole?pnLabels[states[0]]:({adopted:'Přijata doložená část PN',rejected:'Zamítnuta doložená část PN',withdrawn:'Doložené zpětvzetí části PN',not_voted:'O doložené části PN nehlasováno',unvotable:'Doložená část PN nehlasovatelná'})[states[0]],partial:!whole,results};
  }
  const affected=[...(a.outcomes||[]),...certificates].some(o=>invalid.has(identity(o))||
   (o.sources||[]).some(s=>invalid.has(voteKey(s.url))))||
   (c.timeline||[]).some(e=>invalid.has(e.id)&&[...(e.vote?.links||[]),
    ...(e.evidence?.prior_vote_evidence||[]).flatMap(p=>p.amendment_links||[])].some(l=>String(l.sd_no)===String(a.sd_no)));
  if(affected)return {state:'unverified',label:'Zpochybněné nebo opakované hlasování · výsledek neověřen',results,review:true};
  const process=events.filter(o=>['submitted','discussed','pending_vote'].includes(o.state));
  const states=[...new Set(process.map(o=>o.state))];
  if(states.length)return {state:states.length===1?states[0]:'unverified',label:states.length===1?pnLabels[states[0]]:'Procesní stav vyžaduje ověření',results};
  if(results.some(o=>o.venue==='committee'))return {state:'discussed',label:'Projednáno ve výboru · výsledek pléna neověřen',results};
  const published=(a.document?.published_at||a.document?.published_on)&&officialSource(a.document?.source_url);
  return {state:published?'published':'registered',label:published?pnLabels.published:pnLabels.registered,results};
 }
 function certificateFacts(a,certificates){
  const official=url=>{try{const u=new URL(url);return ['https:','http:'].includes(u.protocol)&&['psp.cz','www.psp.cz','public.psp.cz'].includes(u.hostname)&&!u.username&&!u.password&&!u.port;}catch{return false;}};
  return certificates.filter(c=>c.state==='COMPLETE'&&c.amendment_id===a.id&&c.case_id===a.case_id&&['committee','plenary'].includes(c.venue)&&c.position_id===a.id+'/'+c.venue&&(c.venue!=='plenary'||c.body_id==='PSP')&&c.inventory_complete===true&&c.roster_complete===true&&Array.isArray(c.conflicts)&&c.conflicts.length===0)
   .flatMap(c=>{
    const sources=(c.references||[]).filter(r=>official(r.url)&&/^[a-f0-9]{64}$/.test(r.source_sha256||''));
    if(!sources.length)return [];
    const values=Array.isArray(c.individual_result)?c.individual_result:[{result:c.individual_result}];
    const allowed=c.venue==='plenary'?['adopted','rejected','unvotable','not_voted','withdrawn']:['committee_recommends_adopt','committee_recommends_reject','committee_no_opinion_adopted'];
    return values.filter(v=>allowed.includes(v.result)).map(v=>({venue:c.venue,state:v.result,label:v.part||null,occurred_on:c.occurred_on,source:'preserved_certificate',sources}));
   });
 }
 function phaseCounts(c,venue){
  const states=venue==='committee'?['committee_recommends_adopt','committee_recommends_reject']:['adopted','rejected','unvotable','withdrawn','not_voted'];
  const counts=Object.fromEntries([...states,'mixed','partial_adopted','partial_rejected','partial_other','unknown_scope'].map(s=>[s,0]));let unverified=0,undecided=0,verified=0;
  for(const a of c.amendments||[]){
   const result=pnProcess(a,c),own=result.review?[]:result.results.filter(o=>o.venue===venue);
   if(own.length){verified++;const distinct=[...new Set(own.map(o=>o.state))];if(distinct.length>1)counts.mixed++;else if(venue==='plenary'&&!own.some(o=>o.whole===true)){if(own.every(o=>o.label))counts[['adopted','rejected'].includes(distinct[0])?'partial_'+distinct[0]:'partial_other']++;else counts.unknown_scope++;}else if(states.includes(distinct[0]))counts[distinct[0]]++;else counts.mixed++;}
   else if(a.result_checks?.[venue]?.state==='NOT YET DECIDED')undecided++;
   else unverified++;
  }
  return {counts,verified,unverified,undecided,total:(c.amendments||[]).length,certified:(c.amendments||[]).filter(a=>a.result_checks?.[venue]?.certification_state==='COMPLETE').length};
 }
 function voteSubject(e,c,requireResult=false){
  const links=e.vote?.links||[];
  if(e.vote?.amendment_link_state!=='verified'||!links.length)return {verified:false,title:'Předmět hlasování neověřen',links:[]};
  const resolved=links.map(l=>({...l,amendment:(c.amendments||[]).find(a=>String(a.sd_no)===String(l.sd_no))}));
  if(resolved.some(l=>!l.amendment||!l.source_url||!(l.identity_quote||l.subject_quote)))return {verified:false,title:'Předmět hlasování neověřen',links:[]};
  if(requireResult&&resolved.some(l=>!pnEventResults(l.amendment,{...c,timeline:[e]}).length))return {verified:false,title:'Výsledek hlasování nelze přiřadit PN',links:[]};
  return {verified:true,title:(resolved.length>1?'Společné hlasování: ':'')+resolved.map(l=>'PN '+l.sd_no+(l.label?' · část '+l.label:'')).join(', '),links:resolved};
 }
 function thirdReadingEvidence(e,c){
  const index=officialSource(e.evidence?.source_url),point=officialSource(e.evidence?.debate_url);
  return String(c.period)==='10'&&e.change_type==='plenary_proceeding'&&e.body_id==='PSP'&&e.case_ids?.includes(c.id)&&
   !e.time_conflict&&timingDay(e.occurred_at||e.occurred_on)&&e.summary==='Projednávání v plénu · třetí čtení'&&
   /^(?:\/eknih\/2025ps\/stenprot\/\d{3}schuz\/)index\.htm$/.test(index?.pathname||'')&&
   point?.pathname.startsWith(index.pathname.slice(0,-'index.htm'.length))&&/\/\d+-\d+\.html$/.test(point.pathname)&&/^#q\d+$/.test(point.hash);
 }
 function activeThirdReading(c){
  if(c.lifecycle!=='open'||!/^2\. čtení(?:$| - )/.test(c.lifecycle_detail?.label||''))return null;
  const timeline=c.timeline||[],reading=timeline.find(e=>thirdReadingEvidence(e,c));
  if(!reading||timeline.some(e=>e.change_type==='lifecycle'&&!e.time_conflict&&officialSource(e.evidence?.source_url)&&
   timingDay(e.occurred_at||e.occurred_on)>timingDay(reading.occurred_at||reading.occurred_on)))return null;
  return reading;
 }
 const finalVoteLabels={adopted:'Sněmovna návrh zákona schválila',rejected:'Sněmovna návrh zákona neschválila'};
 function finalPspVote(c){
  const day=e=>timingDay(e.occurred_at||e.occurred_on);
  const votes=(c.timeline||[]).filter(e=>e.change_type==='vote'&&e.body_id==='PSP'&&e.case_ids?.includes(c.id)&&day(e));
  const key=e=>{const u=officialSource(e.evidence?.vote_url||e.vote?.vote_url),id=u&&[...u.searchParams].find(([k])=>k.toLowerCase()==='g')?.[1];return u?.pathname==='/sqw/hlasy.sqw'&&/^\d+$/.test(id||'')?id:null;};
  const candidates=votes.filter(e=>{
   const v=e.vote,p=v?.result,id=key(e);
   if(!id||e.time_conflict||!officialSource(e.evidence?.source_url)||v?.links?.length||e.evidence?.vote_revision&&e.evidence.vote_revision.outcome!==v?.outcome)return false;
   if(!p)return e.lifecycle_stage==='approved_by_psp'&&e.summary===finalVoteLabels.adopted&&!e.evidence?.vote_revision&&(!v?.outcome||v.outcome==='adopted');
   return e.summary===finalVoteLabels[v.outcome]&&v.official_id==='vote:'+id&&p.outcome===v.outcome&&p.vote_no===v.vote_no&&p.yes===v.yes&&p.no===v.no&&[p.yes,p.no].every(n=>Number.isInteger(n)&&n>=0);
  }).filter(e=>!votes.some(v=>key(v)===key(e)&&(v.time_conflict||['invalid_vote','repeated','review_required'].includes(v.vote?.outcome)||
   v!==e&&v.evidence?.vote_revision&&!v.vote?.result)));
  const dayLast=candidates.map(day).sort().at(-1),latest=candidates.filter(e=>day(e)===dayLast);
  if(new Set(latest.map(key)).size!==1||new Set(latest.map(e=>e.summary)).size!==1)return null;
  return latest[0]||null;
 }
 function legislativePhase(c,now=new Date().toISOString()){
  const label=c.lifecycle_detail?.label||'',steps={submitted:'Předloženo',first_reading:'1. čtení',second_reading:'2. čtení',third_reading:'3. čtení',committee:'Výbory',senate:'Senát',president:'Prezident',promulgated:'Sbírka zákonů'};
  const ranks={'Předloženo':0,'Přijímáno do PS':0,'Vláda':1,'1. čtení':2,'Výbory':3,'Garanční výbor':3,'2. čtení':4,'3. čtení':5,'Schváleno Sněmovnou':6,'Neschváleno Sněmovnou':6,'Senát':7,'Prezident':8,'Sbírka zákonů':9};
  const rank=s=>ranks[s]??ranks[String(s||'').match(/^[123]\. čtení/)?.[0]];
  const fallback={label:label||({open:'Projednávání',closed:'Uzavřeno'})[c.lifecycle]||'Stav neověřen'};
  if(c.lifecycle!=='open'||/vrácen|zamítnut|přerušen|konec/i.test(label))return fallback;
  const observed=(c.timeline||[]).flatMap(e=>{
   if(e.change_type!=='lifecycle'||e.time_conflict||!e.case_ids?.includes(c.id)||!officialSource(e.evidence?.source_url)||!timingDay(e.occurred_at||e.occurred_on))return [];
   const h=e.registry_history||{},stage=steps[e.lifecycle_stage]||h.to_state||e.lifecycle_stage;
   // A registry assignment may target the next phase before it actually starts.
   if(!/^(?:předložen|zahájeno|ukončeno|doručen|doručeno|postoupen|vyhlášeno|schválen)$/i.test(h.action||'')||rank(stage)==null)return [];
   return [{label:stage,event:e}];
  });
  const reading=activeThirdReading(c),final=finalPspVote(c);
  if(reading)observed.push({label:'3. čtení',event:reading});
  if(final)observed.push({label:final.summary===finalVoteLabels.adopted?'Schváleno Sněmovnou':'Neschváleno Sněmovnou',event:final});
  const today=timingDay(now),day=e=>timingDay(e.occurred_at||e.occurred_on);
  const eligible=observed.filter(({event})=>day(event)<=today);
  const newest=eligible.map(({event})=>day(event)).sort().at(-1);
  const latest=eligible.filter(({event})=>day(event)===newest).sort((a,b)=>rank(b.label)-rank(a.label));
  const first=latest[0];
  if(!first||rank(first.label)<=(rank(label)??-1)||rank(label)==null&&label||latest.some(x=>rank(x.label)===rank(first.label)&&x.label!==first.label))return fallback;
  return first;
 }
 function phase(c){return legislativePhase(c).label;}
 function registry(cases,{search='',phase:stage='',relevance='all',onlyRelevant=false}={}){
  const normalize=searchText;
  const q=normalize(search.trim()),number=q.match(/^(?:(st|sd|pn)\s*)?(\d+)$/);
  const searchable=c=>[c.title,c.short_title_verified===true?c.short_title:null,c.proposer_label,...(c.proposer_references||[]).filter(r=>r.person_name_verified===true).map(r=>r.person_name),...(c.topics||[]),...(c.amendments||[]).flatMap(a=>[a.proposer,`SD ${a.sd_no}`])].filter(Boolean).join(' ');
  const exact=number&&number[2].length>1&&number[1]!=='sd'&&number[1]!=='pn'&&cases.some(c=>String(c.print_no)===number[2]);
  const printPrefix=number&&cases.some(c=>String(c.print_no).startsWith(number[2]));
  const matches=c=>{
   if(!q)return true;
   if(!number)return searchMatches(searchable(c),q);
   if(['sd','pn'].includes(number[1])||!number[1]&&!printPrefix)return (c.amendments||[]).some(a=>String(a.sd_no)===number[2]);
   return exact?String(c.print_no)===number[2]:String(c.print_no).startsWith(number[2]);
  };
  const rank=c=>!q||number?0:normalize(c.title)===q?0:normalize(c.title).startsWith(q)?1:searchMatches(c.title,q)?2:3;
  return cases.filter(c=>matches(c)&&(!stage||phase(c)===stage)&&
   (!onlyRelevant||c.score>=6)&&(relevance==='all'||relevance==='high'&&c.score>=6||relevance==='unknown'&&!c.topics?.length&&!(c.score>0)))
   .sort((a,b)=>rank(a)-rank(b)||(number?Number(a.print_no)-Number(b.print_no):Number(b.print_no)-Number(a.print_no))||a.id.localeCompare(b.id));
 }
 function documentGroup(d){
  if(d.document_kind==='written_amendment')return 'Písemné pozměňovací návrhy';
  if(d.document_kind==='committee_resolution')return 'Výborová stanoviska a usnesení';
  if(d.document_kind==='government_position')return 'Stanoviska vlády';
  if(d.category==='new_print')return 'Původní tisk';
  if(/steno|transcript/.test(d.document_kind||''))return 'Stenozáznamy';
  if(/vote|hlasov/.test(d.document_kind||''))return 'Hlasování';
  if(d.category==='positions'){
   const type=(d.psp_type||'')+' '+(d.title||'');
   if(/(?:usnesení|stanovisko|zpráva).*výbor|výbor.*(?:usnesení|stanovisko|zpráva)/i.test(type))return 'Výborová stanoviska a usnesení';
   if(/stanovisko\s+vlád|vlád.*stanovisko/i.test(type))return 'Stanoviska vlády';
   return 'Další stanoviska a usnesení';
  }
  if(d.category==='proposals')return 'Souhrny a další návrhy';
  return 'Další dokumenty';
 }
 // Presentation order only: no new relevance score or inferred legal importance.
 function workFeed(view,publications=view,order='priority'){
  const groups=new Map();
  const get=(id,day,basis)=>{const key=id+'@'+day+'@'+basis;if(!groups.has(key))groups.set(key,{id:key,case_id:id,date:day,date_basis:basis,events:[],documents:[]});return groups.get(key);};
  for(const card of view.cards){const own=get(card.case_id,card.date,card.date_basis||'occurred');own.events.push(...card.events);}
  for(const d of publications.publications.flatMap(p=>p.visible)){
   const own=get(d.case_id,date(d.display_date||d.published_at||d.published_on),d.date_basis||'published');own.documents.push(d);
  }
  const rows=[...groups.values()];
  for(const row of rows){
   row.events=[...new Map(row.events.map(e=>[e.id,e])).values()];
   const c=view.cases.get(row.case_id);
   for(const id of row.events.filter(e=>e.change_type==='document_publication').flatMap(e=>e.document_ids||[])){
    const d=c?.documents.find(d=>d.id===id);if(d&&!row.documents.some(x=>x.id===id))row.documents.push(d);
   }
   const datedOld=row.date_basis==='detected'&&(row.events.some(e=>(e.occurred_at||e.occurred_on)&&date(e.occurred_at||e.occurred_on)<row.date)||row.documents.some(d=>(d.published_at||d.published_on)&&date(d.published_at||d.published_on)<row.date));
   row.priority=datedOld?3:row.events.some(e=>e.change_type==='vote'||e.change_type==='lifecycle'||e.change_type==='plenary_proceeding'&&(c?.amendments||[]).some(a=>pnEventResults(a,{...c,timeline:[e]}).length))?0:row.documents.some(d=>d.document_kind==='written_amendment')?1:2;
   row.score=c?.score||0;
  }
  return rows.sort((a,b)=>(order==='chronological'?0:a.priority-b.priority)||b.date.localeCompare(a.date)||b.score-a.score||a.id.localeCompare(b.id));
 }
 // Read-time derivation only: no lifecycle mutations, alerts or persistence.
 // Scope and deliberately unsupported cases: docs/LEGISLATIVE_TIMING.md.
 const timingRules={
  president:{id:'constitution-50.1',label:'Ústava čl. 50 odst. 1; Pl. ÚS 33/97',url:'https://www.psp.cz/docs/laws/constitution.html',days:15},
  senate:{id:'constitution-46.1',label:'Ústava čl. 46 odst. 1; výklad OV Senátu doložený výroční zprávou 2003; výjimky čl. 39 odst. 4, 40 a 42',url:'https://www.psp.cz/docs/laws/constitution.html',days:30,counting_source:'https://www.senat.cz/cinnost/zpravy/vyrzpr2003/cinnostov.php'},
  committee:{id:'psp-91',label:'JŘ PSP § 91 odst. 1–3 a § 21 odst. 3',url:'https://www.psp.cz/docs/laws/1995/90.html'},
  pn_submission:{id:'decision-pn',label:'Konkrétní procesní rozhodnutí; JŘ PSP § 91 odst. 5 a § 94 odst. 1 nezakládají univerzální datum',url:'https://www.psp.cz/docs/laws/1995/90.html'},
  third_reading:{id:'psp-95.1',label:'JŘ PSP § 95 odst. 1; další podmínky § 94a a § 95a',url:'https://www.psp.cz/docs/laws/1995/90.html'},
  return_senate:{id:'psp-97.3-4',label:'JŘ PSP § 97 odst. 3–4',url:'https://www.psp.cz/docs/laws/1995/90.html',days:10},
  return_president:{id:'psp-98.2',label:'JŘ PSP § 98 odst. 2',url:'https://www.psp.cz/docs/laws/1995/90.html',days:10}
 };
 const timingKinds={documented:'Doložená lhůta',calculated:'Vypočtená lhůta',earliest:'Nejdřívější přípustné datum podle uvedeného pravidla',scheduled:'Oficiální program',tentative:'Předběžný termín',cancelled:'Zrušený termín',occurred:'Uskutečněný úkon',unverified:'Termín neověřen'};
 const timingUrgencies={immediate:'Během 48 hodin',soon:'Během 7 dnů',scheduled:'Vzdálenější termín',elapsed:'Lhůta uplynula',past_meeting:'Termín jednání minul; uskutečnění neověřeno',tentative:'Předběžný termín',past_tentative:'Předběžný termín minul; uskutečnění neověřeno',cancelled:'Jednání zrušeno',eligible:'Časová dolní mez již nastala',unknown:'Termín neověřen'};
 function timingDay(value){
  if(typeof value!=='string')return null;
  if(/^\d{4}-\d{2}-\d{2}$/.test(value))return !Number.isNaN(Date.parse(value))&&new Date(value+'T12:00:00Z').toISOString().slice(0,10)===value?value:null;
  if(!/T.*(?:Z|[+-]\d{2}:\d{2})$/.test(value)||Number.isNaN(Date.parse(value)))return null;
  if(!timingDay(value.slice(0,10)))return null;
  return new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Prague',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(value));
 }
 function timingAdd(day,n){const d=new Date(day+'T12:00:00Z');d.setUTCDate(d.getUTCDate()+n);return d.toISOString().slice(0,10);}
 function timingHoliday(day){
  // 245/2000 Sb. §§ 1–3. Applies only to supported dates from 2016 onward.
  const y=Number(day.slice(0,4)),a=y%19,b=Math.floor(y/100),c=y%100,d=Math.floor(b/4),e=b%4,f=Math.floor((b+8)/25),g=Math.floor((b-f+1)/3),h=(19*a+b-d-g+15)%30,i=Math.floor(c/4),k=c%4,l=(32+2*e+2*i-h-k)%7,m=Math.floor((a+11*h+22*l)/451),month=Math.floor((h+l-7*m+114)/31),date=(h+l-7*m+114)%31+1;
  const easter=y+'-'+String(month).padStart(2,'0')+'-'+String(date).padStart(2,'0');
  return ['01-01','05-01','05-08','07-05','07-06','09-28','10-28','11-17','12-24','12-25','12-26'].includes(day.slice(5))||day===timingAdd(easter,-2)||day===timingAdd(easter,1);
 }
 function timingWorkday(day){while([0,6].includes(new Date(day+'T12:00:00Z').getUTCDay())||timingHoliday(day))day=timingAdd(day,1);return day;}
 function timingUrgency(term,now=new Date().toISOString()){
  const today=timingDay(now),day=timingDay(term.date);
  if(term.kind==='cancelled')return 'cancelled';
  if(!today||!day||['unverified','occurred'].includes(term.kind))return 'unknown';
  const past=day<today||!!term.at&&Date.parse(term.at)<Date.parse(now);
  if(term.kind==='tentative')return past?'past_tentative':'tentative';
  if(term.kind==='scheduled'&&past)return 'past_meeting';
  if(term.active===false)return 'unknown';
  if(term.kind==='earliest'&&day<=today)return 'eligible';
  if(past)return 'elapsed';
  // Use the latest possible instant for date-only evidence: do not claim that
  // an unspecified hour two dates ahead is necessarily within 48 hours.
  if(!term.at){const next=timingAdd(day,1),offset=new Intl.DateTimeFormat('en',{timeZone:'Europe/Prague',timeZoneName:'longOffset'}).formatToParts(new Date(next+'T00:00:00Z')).find(p=>p.type==='timeZoneName').value.replace('GMT','');
   const end=Date.parse(next+'T00:00:00'+offset)-1,base=Date.parse(now.length===10?now+'T00:00:00Z':now),ms=end-base;
   return ms<=48*3600000?'immediate':ms<=7*86400000?'soon':'scheduled';}
  const ms=Date.parse(term.at)-Date.parse(now);return ms<0?'elapsed':ms<=48*3600000?'immediate':ms<=7*86400000?'soon':'scheduled';
 }
 function nearestTiming(terms,now=new Date().toISOString(),{fallback=true}={}){
  const dated=terms.filter(t=>timingDay(t.date)),today=timingDay(now);
  const compare=(a,b)=>a.date.localeCompare(b.date)||(a.at&&b.at?Date.parse(a.at)-Date.parse(b.at):0)||String(a.id||'').localeCompare(String(b.id||''));
  const upcoming=dated.filter(t=>t.active!==false&&['documented','calculated','earliest','scheduled'].includes(t.kind)&&['immediate','soon','scheduled'].includes(timingUrgency(t,now))).sort(compare);
  if(upcoming.length||!fallback)return upcoming[0]||null;
  // Only after all confirmed upcoming dates have been exhausted may a
  // preliminary, elapsed, cancelled or inactive source fact be the summary.
  const tentative=dated.filter(t=>t.active!==false&&t.kind==='tentative'&&timingUrgency(t,now)==='tentative').sort(compare);
  if(tentative.length)return tentative[0];
  const past=dated.filter(t=>t.date<=today||t.at&&Date.parse(t.at)<Date.parse(now)).sort((a,b)=>compare(b,a));
  return past[0]||dated.sort(compare)[0]||null;
 }
 function processTiming(c,{now=new Date().toISOString(),programme=[],programmeLoaded=false}={}){
  const official=url=>{try{const u=new URL(url);return u.protocol==='https:'&&['psp.cz','www.psp.cz','senat.cz','www.senat.cz'].includes(u.hostname)&&!u.username&&!u.password&&!u.port;}catch{return false;}};
  const today=timingDay(now),progress=legislativePhase(c,now);
  const phase=progress.event&&timingDay(progress.event.occurred_at||progress.event.occurred_on)<=today?progress.label:c.lifecycle_detail?.label||'',terms=[],issues=[];
  const thirdReadingStarted=/^(?:3\. čtení|Schváleno Sněmovnou|Neschváleno Sněmovnou)$/.test(phase);
  const raw=(c.timeline||[]).filter(e=>(e.case_ids||[]).includes(c.id)&&official(e.evidence?.source_url)&&e.change_type!=='document_publication');
  const ids=new Map();for(const e of raw){if(ids.has(e.id)&&JSON.stringify(ids.get(e.id))!==JSON.stringify(e)){issues.push('Rozporné podklady stejné procesní události.');ids.set(e.id,{...ids.get(e.id),time_conflict:true});}else ids.set(e.id,e);}
  const events=[...ids.values()].sort((a,b)=>(timingDay(a.occurred_at||a.occurred_on)||'').localeCompare(timingDay(b.occurred_at||b.occurred_on)||'')||String(a.id).localeCompare(String(b.id)));
  const text=e=>[e.registry_history?.note,e.evidence?.quote].filter(Boolean).join(' ');
  const special=/§\s*90|§\s*100|legislativní nouz|zkrácené jednání|opakovan|přerušen|zvláštní režim|ohrožení státu|válečn|Rady bezpečnosti/i.test(phase+' '+c.psp_type+' '+events.map(e=>[e.summary,text(e)].join(' ')).join(' '));
  const law=/návrh zákona/i.test(c.psp_type||'');
  const exceptional=/ústavní|voleb|státní(?:ho|m)? rozpoč|jednacím řádu Senátu|styku obou komor/i.test((c.psp_type||'')+' '+(c.title||''));
  const active=rule=>c.lifecycle!=='closed'&&!!phase&&(rule!=='third_reading'||!thirdReadingStarted)&&(['committee','pn_submission'].includes(rule)?/výbor/i.test(phase):rule==='senate'?phase==='Senát':rule==='president'?phase==='Prezident':rule==='return_senate'?phase==='Sněmovna (Senát)':rule==='return_president'?phase==='Sněmovna (Prezident)':/2\.|3\.|Pozměňovací/.test(phase));
  const add=(e,rule,kind,date,extra={})=>terms.push({id:e.id+':'+rule,case_id:c.id,organ_id:e.body_id||null,rule:timingRules[rule]||null,kind,date,anchor:{event_id:e.id,date:timingDay(e.occurred_at||e.occurred_on),source_url:e.evidence.source_url},source_url:e.evidence.source_url,quote:text(e),active:active(rule),...extra});
  const numericDate=s=>{const m=String(s).match(/\b(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})\b/);return m?timingDay(m[3]+'-'+m[2].padStart(2,'0')+'-'+m[1].padStart(2,'0')):null;};
  for(const e of events){
   const day=e.time_conflict?null:timingDay(e.occurred_at||e.occurred_on),h=e.registry_history||{},quote=text(e);
   if(day&&day>today)continue; // a planned source fact has not happened yet
   const assigned=(c.committee_assignments||[]).filter(r=>r.history_id===h.id&&String(r.relationship)==='2');
   const rule=/termín pro (?:podávání|předkládání) PN/i.test(quote)?'pn_submission':/výbor/i.test(quote)||assigned.length?'committee':/Senát/i.test(quote)?'senate':/prezident/i.test(quote)?'president':/třetí.*čtení|3\.\s*čtení/i.test(quote)?'third_reading':null;
   // Only an explicit operative due-date clause, not dates in document titles,
   // hypotheses, proposals or an unrelated first date in a paragraph.
   const clause=quote.match(/(?:lhůta (?:pro|k) [^.!?]{1,140}?|termín pro (?:podávání|předkládání) PN[^.!?]{0,80}?)(?:stanovena |stanoven |končí |uplyne |je |byla )*(?:do |na )(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})/i);
   const decision=h.resolution_no||/výbor (?:stanovil|rozhodl)|sněmovna (?:stanovila|rozhodla)|usnesení (?:stanoví|ukládá)/i.test(quote);
   if(clause&&rule&&decision&&!e.time_conflict&&!/navrh|pokud|mohl|může|předběž|orientač/i.test(quote)){
    const date=numericDate(clause[1]);if(date){const bodies=assigned.map(r=>r.organ_id);
     if(rule==='committee'&&bodies.length>1)add(e,rule,'unverified',null,{reason:'Společný údaj nerozlišuje lhůty jednotlivých výborů.'});
     else add(e,rule,'documented',date,{organ_id:bodies[0]||e.body_id||null,modified:/zkrác|prodlouž|mění|nově/i.test(quote),label:/podávání|předkládání/i.test(clause[0])?'Doložený termín pro PN':null});
    }
   }
   const recipient=h.to_state||e.lifecycle_stage,action=h.action||'';
   const president=recipient==='Prezident'&&/^(?:postoupen|doručen|doručeno)$/.test(action);
   const senate=recipient==='Senát'&&/^(?:doručen|doručeno)$/.test(action);
   if(president||senate){const name=president?'president':'senate';
    if(!day||!law||exceptional||special||Number(day?.slice(0,4))<2016){add(e,name,'unverified',null,{reason:!day?'Počátek lhůty není doložen.':'Zvláštní nebo nedoložený právní režim; automatický výpočet se nepoužije.'});continue;}
    const base=timingAdd(day,timingRules[name].days),date=timingWorkday(base);
    add(e,name,'calculated',date,{base_date:base,calculation:timingRules[name].days+' kalendářních dnů po doloženém počátku; počáteční den se nepočítá. '+(senate?'Poslední nepracovní den se posouvá podle výkladu OV Senátu doloženého výroční zprávou 2003, který navazuje na obecné principy Pl. ÚS 33/97; nejde o přímý výrok soudu o čl. 46.':'Poslední nepracovní den se posouvá podle Pl. ÚS 33/97 pro prezidentské veto.'),counting_source:senate?timingRules.senate.counting_source:'https://nalus.usoud.cz/Search/GetText.aspx?sz=pl-33-97',counting_source_label:senate?'Výklad OV Senátu k čl. 46 – výroční zpráva 2003':'Pl. ÚS 33/97 – prezidentské veto'});
   }
   if(!special&&law&&!exceptional&&day&&/^(?:Sněmovna \(Senát\)|Sněmovna \(Prezident\))$/.test(recipient||'')){
    // Not Senate rejection/veto date: the receipt by MPs must be explicit.
    const m=quote.match(/(?:usnesení|vrácený zákon)[^.!?]{0,100}?doručen[oaý]? poslancům (?:dne )?(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})/i),start=m&&numericDate(m[1]);
    if(start&&start<=today){const name=recipient.includes('Senát')?'return_senate':'return_president';add(e,name,'earliest',timingAdd(start,10),{anchor:{event_id:e.id,date:start,source_url:e.evidence.source_url},calculation:'10 kalendářních dnů od doloženého doručení poslancům. Jde o časovou dolní mez, nikoliv datum schůze; neposouvá se na pracovní den.'});}
   }
   if(rule==='committee'&&!clause&&/přikáz|lhůt/i.test(quote+' '+action)){
    const bodies=assigned.length?assigned.map(r=>r.organ_id):[e.body_id||null];for(const organ of bodies)add(e,'committee','unverified',null,{organ_id:organ,reason:'Chybí doložený konec lhůty nebo úplné údaje o její změně a přerušení zasedání (§ 21 odst. 3).'});
   }
  }
  // Never pick a new date merely because it was ingested later. Replacement
  // needs an explicit change decision and a strictly later official action day.
  const groups=new Map();for(const t of terms){const key=(t.rule?.id||'')+'|'+(t.organ_id||'');if(!groups.has(key))groups.set(key,[]);groups.get(key).push(t);}
  const deadlines=[];for(const ts of groups.values()){
   const dated=ts.filter(t=>t.date);let current=dated[0];for(const t of dated.slice(1)){
    if(t.date===current.date)continue;
    if(t.modified&&t.anchor.date>current.anchor.date){current.active=false;t.changes=[...(current.changes||[]),current];current=t;}
    else {current={...t,kind:'unverified',date:null,reason:'Rozporné termíny bez jednoznačně doloženého nahrazení.',conflicts:dated};break;}
   }
   if(current)deadlines.push(current);else if(ts.length)deadlines.push(ts[ts.length-1]);
  }
  for(const term of deadlines)if(['committee','third_reading'].some(k=>timingRules[k].id===term.rule?.id)&&events.some(e=>/přerušen|vrácen.+novému projednání|opakování druhého/i.test([e.registry_history?.action,text(e)].join(' '))&&(!timingDay(e.occurred_at||e.occurred_on)||timingDay(e.occurred_at||e.occurred_on)>=term.anchor.date))){term.original_date=term.date;term.date=null;term.kind='unverified';term.reason='Přerušení nebo nové projednání vyžaduje doložení dalšího běhu lhůty.';}
  if(issues.length)for(const t of deadlines){t.kind='unverified';t.date=null;t.reason=issues[0];}
  const sameCase=url=>{try{const u=new URL(url),params=[...u.searchParams],values=k=>params.filter(([key])=>key.toLowerCase()===k).map(([,v])=>v),period=values('o'),number=values('t');return official(url)&&u.hostname.endsWith('psp.cz')&&period.length===1&&number.length===1&&period[0]===String(c.period)&&number[0]===String(c.print_no);}catch{return false;}};
  const programmeIds=new Map(),ambiguousProgramme=new Set();for(const e of programme){if(programmeIds.has(e.id)&&JSON.stringify(programmeIds.get(e.id))!==JSON.stringify(e))ambiguousProgramme.add(e.id);else programmeIds.set(e.id,e);}
  const uniqueProgramme=[...programmeIds.values()];
  const calendarUtils=root.PSPUtils||(typeof module!=='undefined'?require('../core.js'):null);
  const meetings=[];for(const e of calendarUtils?.canonicalCalendar?.(uniqueProgramme)||uniqueProgramme){
   if(!official(e.source_url))continue;
   const items=(e.agenda_items||[]).filter(i=>(!i.status||i.status==='active')&&(sameCase(i.detail_url)||sameCase(i.source_url)));
   if(!items.length)continue;
   const date=timingDay(e.event_date),cancelled=e.status==='cancelled',removed=e.status==='removed',conflict=ambiguousProgramme.has(e.id),tentative=/předběž|orientač/i.test(e.title||'');
   if(!date)continue;
   const time=calendarUtils?.eventTime(e)||e.event_time||'',qualified=time!==e.event_time;
   const candidates=/^\d{2}:\d{2}$/.test(time)?['+01:00','+02:00'].map(offset=>date+'T'+time+':00'+offset).filter(at=>{if(Number.isNaN(Date.parse(at)))return false;const parts=new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Prague',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(at));return parts===date+' '+time;}):[];
   meetings.push({id:e.id,case_id:c.id,kind:conflict||removed?'unverified':cancelled?'cancelled':tentative?'tentative':'scheduled',date,at:candidates.length===1?candidates[0]:null,active:!cancelled&&!removed&&!conflict,label:e.title,source_url:e.source_url,reason:conflict?'Rozporné verze stejné položky programu.':cancelled?'Jednání výslovně zrušeno v programu.':removed?'Položka odstraněna z programu; uskutečnění neověřeno.':qualified?'Čas programu je podmíněný nebo orientační.':e.event_time&&candidates.length!==1?'Přesný čas nelze jednoznačně určit v časovém pásmu Praha.':null,precision:candidates.length===1?'timestamp':'day',local_time:time||null});
  }
  for(const t of [...deadlines,...meetings])t.urgency=timingUrgency(t,now);
  const completed=events.filter(e=>!e.time_conflict&&timingDay(e.occurred_at||e.occurred_on)&&timingDay(e.occurred_at||e.occurred_on)<=today).map(e=>({id:e.id,kind:'occurred',date:timingDay(e.occurred_at||e.occurred_on),label:e.summary,source_url:e.evidence.source_url}));
  const expected=c.lifecycle==='closed'?null:(/výbor/i.test(phase)?'Projednání ve výborech a druhé čtení':/^1\./.test(phase)?'Rozhodnutí prvního čtení':/^2\.|Pozměňovací/.test(phase)?'Projednání garančním výborem a třetí čtení':/^3\./.test(phase)?'Rozhodnutí Poslanecké sněmovny':phase==='Schváleno Sněmovnou'&&law&&!exceptional?'Postoupení návrhu Senátu':phase==='Senát'?'Rozhodnutí Senátu':phase==='Prezident'?'Rozhodnutí prezidenta':/^Sněmovna \(/.test(phase)?'Opakované projednání Poslaneckou sněmovnou':null);
  return {phase,last:completed[completed.length-1]||null,deadlines,meetings,completed,nearest_deadline:nearestTiming(deadlines,now),nearest_meeting:nearestTiming(meetings,now,{fallback:false}),nearest_term:nearestTiming([...deadlines,...meetings],now),expected_step:expected,programme_loaded:programmeLoaded,issues};
 }
 const api={within,view,searchMatches,relevant,publicationOrder,documentSearch,pnList,verifiedOutcomes,certificateFacts,phaseCounts,voteSubject,pnProcess,pnEventResults,phase,legislativePhase,finalPspVote,thirdReadingEvidence,activeThirdReading,registry,documentGroup,workFeed,processTiming,nearestTiming,timingUrgency,timingDay,timingKinds,timingUrgencies,timingRules};if(typeof module!=='undefined')module.exports=api;else root.PSPFoundation=api;
})(typeof window!=='undefined'?window:globalThis);
