(function(root){
 'use strict';
 const safe=typeof module!=='undefined'?require('../relevance-ui.js'):root.PSPRelevance;
 const unknown=()=>({state:'unevaluated',score:null,topics:[],reasons:[]});
 const byId=rows=>new Map(rows.map(row=>[row.id,row]));
 function group(rows,key){const out=new Map();for(const row of rows){const id=row[key];if(!out.has(id))out.set(id,[]);out.get(id).push(row);}return out;}
 const fields=(row,keys)=>Object.fromEntries(keys.map(key=>[key,row[key]??null]));
 function contentAnalysis(v){
  const a=v.metadata?.content_analysis;
  if(v.extraction_state!=='read'||a?.state!=='draft_source_extract'||a.method!=='extractive_not_legal_opinion'
   ||a.document_version_id!==v.id||a.sources?.length!==1||a.sources[0]?.version_id!==v.id||a.sources[0]?.content_sha256!==v.content_sha256)return null;
  if(!['proposed_changes','affected_subjects','financial_impacts','regulatory_impacts','effectiveness'].every(key=>Array.isArray(a[key]?.statements)&&a[key].statements.every(q=>q&&typeof q.quote==='string'&&['proposal','rationale'].includes(q.section))))return null;
  try{const u=new URL(a.sources[0].url);if(u.protocol!=='https:'||!['www.psp.cz','psp.cz','public.psp.cz'].includes(u.hostname)||u.username||u.password)return null;}catch{return null;}
  return a;
 }
 function legalInterpretation(v){
  const a=v.metadata?.legal_interpretation;
  if(v.extraction_state!=='read'||!['evidence_checked','review_required'].includes(a?.state)||a.document_version_id!==v.id||a.content_sha256!==v.content_sha256||!a.limitations?.proposal_is_not_enacted_law)return null;
  if(!Array.isArray(a.proposed_instructions)||!Array.isArray(a.normative_statements)
    ||![...a.proposed_instructions,...a.normative_statements].every(q=>q&&typeof q.quote==='string'))return null;
  try{const u=new URL(a.source_url);if(u.protocol!=='https:'||!['www.psp.cz','psp.cz','public.psp.cz'].includes(u.hostname)||u.username||u.password)return null;}catch{return null;}
  return a;
 }
 // Presentation selects a source revision, never a new analytical conclusion.
 function currentPNVersions(all,d){
  const urls=[...(d.source_metadata?.required_parts||[]).map(p=>p.url),...(d.source_metadata?.formats||[]).map(p=>p.url),d.source_metadata?.document_url,d.source_metadata?.source_url].filter(Boolean);
  const groups=new Map();
  for(const v of all){
   const origin=v.metadata?.source_url||v.metadata?.source_urls?.[0]||v.metadata?.summary?.source_url||v.metadata?.content_analysis?.sources?.[0]?.url||v.metadata?.legal_interpretation?.source_url;
   const origins=v.metadata?.source_urls||[origin];
   if(urls.length&&origin&&!origins.some(u=>urls.includes(u)))continue;
   const key=(origin||'unknown')+'|'+(v.media_type||'');
   if(!groups.has(key))groups.set(key,[]);groups.get(key).push(v);
  }
  let uncertain=all.length>0&&groups.size===0;const rows=[];
  if(groups.size>1&&!urls.length)uncertain=true; // Unknown parts versus replaced origin.
  for(const group of groups.values()){
   if(group.length===1){rows.push(group[0]);continue;}
   // Detection/verification time is not proof of the active content hash:
   // a historical import can be observed after a newer source revision.
   // The public view does not expose a canonical input-version pin.
   if(new Set(group.map(v=>v.content_sha256)).size!==1){uncertain=true;continue;}
   const dates=group.map(v=>Date.parse(v.first_detected_at||''));
   if(dates.some(Number.isNaN)){uncertain=true;continue;}
   const latest=group.filter((v,i)=>dates[i]===Math.max(...dates));
   if(new Set(latest.map(v=>v.content_sha256)).size!==1){uncertain=true;continue;}
   rows.push([...latest].sort((a,b)=>a.id.localeCompare(b.id))[0]);
  }
  return {rows,uncertain};
 }
 function pnContent(versions,uncertain){
  const readings=[],effects=[],citations=[];
  const official=url=>{try{const u=new URL(url);return u.protocol==='https:'&&['www.psp.cz','psp.cz','public.psp.cz'].includes(u.hostname)&&!u.username&&!u.password;}catch{return false;}};
  const add=(text,kind,url,quotes=[],review=false)=>{
   text=typeof text==='string'?text.trim():'';
   if(text.length<45||text.length+readings.reduce((n,r)=>n+r.text.length,0)>1600||readings.length>=3||!official(url)||readings.some(r=>r.text===text))return false;
   readings.push({text,kind,source_url:url,review});
   citations.push(...quotes.filter(q=>typeof q.quote==='string').map(q=>({quote:q.quote,start:q.start,end:q.end,source_url:url})));
   return true;
  };
  if(uncertain)return {readings,effects,citations,revision_uncertain:true};
  for(const v of versions.filter(v=>v.extraction_state==='read')){
   const legal=legalInterpretation(v),extract=contentAnalysis(v);let chosen=false;
   const summary=(a,url,review=false)=>a?.state==='verified_extract'&&(!a.version_id||a.version_id===v.id)
    &&(!a.source_url||!url||a.source_url===url)
    &&(!a.quotes||Array.isArray(a.quotes)&&a.quotes.every(q=>typeof q==='string')&&a.quotes.join(' ').replace(/\s+/g,' ').trim()===String(a.text||'').replace(/\s+/g,' ').trim())
    &&add(a.text,'source_extract',a.source_url||url,(a.quotes||[]).map(quote=>({quote})),review);
   if(legal){
    if(legal.state==='evidence_checked')for(const q of legal.proposed_instructions){
     if(add(q.quote,'source_reading',legal.source_url,[q])){chosen=true;break;}
    }
    chosen=summary(legal.summary,legal.source_url,legal.state==='review_required')||chosen;
   }
   if(!chosen&&extract)chosen=summary(extract.summary,extract.sources[0].url);
   if(!chosen)summary(v.metadata?.summary,v.metadata?.source_url);
   // Only existing source-linked normative observations, never sector keywords
   // or the generic significance.reason, supply practical effects.
   if(legal?.state==='evidence_checked'&&legal.practical_regulatory_significance?.state==='conditional_on_adoption'){
    for(const o of Array.isArray(legal.practical_regulatory_significance.observations)?legal.practical_regulatory_significance.observations:[]){
     if(!o||typeof o.quote!=='string')continue;
     const q=legal.normative_statements.find(q=>q.quote===o.quote&&q.start===o.start&&q.end===o.end);
     if(!q||!q.quote||q.quote.length>800||!Array.isArray(q.kinds)||!q.kinds.length)continue;
     if(effects.some(e=>e.text===q.quote))continue;
     effects.push({text:q.quote,kinds:q.kinds,source_url:legal.source_url});
     citations.push({quote:q.quote,start:q.start,end:q.end,source_url:legal.source_url});
    }
   }
  }
  readings.sort((a,b)=>Number(b.kind==='source_reading')-Number(a.kind==='source_reading'));
  return {readings,effects:effects.filter(e=>!readings.some(r=>r.text.includes(e.text))),
   citations:[...new Map(citations.map(q=>[q.source_url+'|'+q.quote,q])).values()],revision_uncertain:false};
 }
 const date=value=>value?(value.includes('T')?new Intl.DateTimeFormat('en-CA',{timeZone:'Europe/Prague',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(value)):value.slice(0,10)):null;
 function project(tables,now=new Date().toISOString()){
  tables=safe.publicData(tables);
  const rows=name=>tables['psp_'+name]||[];
  const versions=group(rows('document_versions'),'document_id');
  const documents=rows('documents').map(d=>{
   const allVersions=versions.get(d.id)||[],current=d.document_kind==='written_amendment'?currentPNVersions(allVersions,d):{rows:allVersions,uncertain:false};
   const vs=current.rows;
   const parts=d.source_metadata?.required_parts||[];
   const readUrls=new Set(vs.filter(v=>v.extraction_state==='read').flatMap(v=>v.metadata?.source_urls||[v.metadata?.source_url]));
   const formatGroups=new Map();
   for(const f of d.source_metadata?.formats||[]){
    const match=(f.label||'').trim().toLowerCase().match(/^(.+)\.(?:docx|doc|pdf)$/);
    if(match&&f.url){if(!formatGroups.has(match[1]))formatGroups.set(match[1],[]);formatGroups.get(match[1]).push(f.url);}
   }
   const hasRead=vs.some(v=>v.extraction_state==='read');
   const complete=hasRead&&!current.uncertain&&(parts.length?parts.every(p=>readUrls.has(p.url)):
    formatGroups.size>1?[...formatGroups.values()].every(urls=>urls.some(url=>readUrls.has(url))):true);
   const evaluated=vs.filter(v=>v.extraction_state==='read'&&v.metadata?.relevance?.state&&v.metadata.relevance.state!=='unevaluated')
    .map(v=>({...v,metadata:{...v.metadata,relevance:safe.project(v.metadata.relevance)}}))
    .sort((a,b)=>(b.last_verified_at||b.first_detected_at||'').localeCompare(a.last_verified_at||a.first_detected_at||''));
   let relevance=evaluated[0]?.metadata.relevance||unknown();
   if(parts.length){
    const perPart=parts.map(p=>evaluated.find(v=>(v.metadata?.source_urls||[v.metadata?.source_url]).includes(p.url))?.metadata.relevance||unknown());
    relevance={...[...perPart].sort((a,b)=>(b.score||0)-(a.score||0))[0],
     topics:[...new Set(perPart.flatMap(r=>r.topics||[]))].sort(),reasons:perPart.flatMap(r=>r.reasons||[]),partial:perPart.some(r=>r.state==='unevaluated')};
    if(relevance.partial&&(relevance.score||0)<6)relevance.state='unevaluated';
   }
   if(hasRead&&!complete){
    relevance={...relevance,partial:true};
    if((relevance.score||0)<6)relevance.state='unevaluated';
   }
   return {...fields(d,['id','case_id','document_kind','full_reference','title','psp_type','category','published_on','published_at','first_detected_at']),
    relevance:safe.project(relevance),
    summaries:vs.filter(v=>v.extraction_state==='read'&&v.metadata?.summary?.state==='verified_extract').map(v=>v.metadata.summary),
    content_analyses:allVersions.map(contentAnalysis).filter(Boolean),
    legal_interpretations:allVersions.map(legalInterpretation).filter(Boolean),
    pn_content:pnContent(vs,current.uncertain),
    current_version_ids:current.uncertain?[]:vs.map(v=>v.id),
    pn_history:allVersions.filter(v=>current.uncertain||!vs.includes(v)).map(v=>({version_id:v.id,detected_at:v.first_detected_at,...pnContent([v],false)})).filter(h=>h.readings.length),
    content_analysis_unprocessed_revisions:vs.filter(v=>v.extraction_state==='read'&&!contentAnalysis(v)&&!legalInterpretation(v)).length,
    source_url:d.source_metadata?.document_url||d.source_metadata?.source_url,
    formats:d.source_metadata?.formats||[],
    required_parts:parts,
    content_state:complete?'complete':hasRead?'partial':'unread',
    extraction_state:complete?'read':'pending',
    versions:allVersions.map(v=>fields(v,['id','media_type','content_sha256','extraction_state']))};
  });
  const docs=byId(documents), docsByCase=group(documents,'case_id');
  const amendments=rows('amendments').map(a=>({...fields(a,['id','case_id','document_id','sd_no','proposer','submitted_on','submitted_at']),
   document:docs.get(a.document_id),relevance:docs.get(a.document_id)?.relevance||unknown(),
   outcomes:a.source_metadata?.outcomes||[],outcome_state:a.source_metadata?.outcome_state||'unverified',
   result_checks:Object.fromEntries(['committee','plenary'].map(phase=>{const check=a.source_metadata?.result_checks?.[phase]||{};return [phase,{...fields(check,['state','reason','checked_at']),certification_state:check.content_certification?.state||null}];}))}));
  const pnByCase=group(amendments,'case_id');
  const eventCases=group(rows('event_cases'),'event_id'),eventDocs=group(rows('event_documents'),'event_id');
  const events=rows('parliamentary_events').map(original=>{
   const e=original.metadata?.date_conflict?{...original,occurred_on:null,occurred_at:null}:original;
   const meta=e.metadata||{},occurred=e.occurred_at||e.occurred_on;
   const late=occurred&&e.first_detected_at&&Date.parse(date(e.first_detected_at))-Date.parse(date(occurred))>86400000;
   return {...fields(e,['id','period','change_type','body_id','body_name','occurred_on','occurred_at','first_detected_at','lifecycle_stage','interpretation_state']),
    summary:meta.summary||e.change_type,evidence:meta.evidence||{},registry_history:meta.registry_history?fields(meta.registry_history,['id','action','from_state','to_state','meeting_no','resolution_no','vote_id','agenda_id','orgv_id_posl','zaver_sb_cislo','zaver_sb_castka','ps_id_posl','orgv_p_usn','zaver_publik','note']):null,published_on:meta.published_on,published_at:meta.published_at,time_conflict:!!meta.date_conflict,
    case_ids:(eventCases.get(e.id)||[]).map(l=>l.case_id),document_ids:(eventDocs.get(e.id)||[]).map(l=>l.document_id),
    venue:e.body_id==='PSP'?'plenary':e.body_id?'committee':e.change_type==='document_publication'?'publication':'unknown',
    vote:e.change_type==='vote'?{...fields(meta,['vote_url','yes','no','outcome','vote_no','official_id','amendment_link_state','procedure_approval']),
     ...(meta.evidence?.vote_revision&&!meta.vote_result?{yes:null,no:null}:{}),
     result:meta.vote_result||null,
     links:meta.amendment_link_state==='verified'?(meta.amendment_links||[]):[]}:null,
    pn_proceeding:e.change_type==='plenary_proceeding'?{outcome:meta.outcome,amendment_link_state:meta.amendment_link_state,links:meta.amendment_links||[]}:null,
    // An explicit source scope may group actions. Date/body alone are not proof
    // that several actions form one parliamentary proceeding.
    proceeding_id:meta.proceeding_id||null,late_discovery:!!late};
  });
  const eventMap=byId(events),linksByCase=group(rows('event_cases'),'case_id');
  const checks=[...rows('coverage_checks')].sort((a,b)=>(b.checked_at||'').localeCompare(a.checked_at||''));
  const cards=[];
  const cases=rows('cases').map(c=>{
   const children=docsByCase.get(c.id)||[],pn=(pnByCase.get(c.id)||[]).sort((a,b)=>(b.relevance.score||0)-(a.relevance.score||0)||Number(a.sd_no)-Number(b.sd_no));
   const timeline=(linksByCase.get(c.id)||[]).map(l=>eventMap.get(l.event_id)).filter(Boolean)
    .sort((a,b)=>(b.occurred_at||b.occurred_on||'').localeCompare(a.occurred_at||a.occurred_on||''));
   const own=safe.project(c.source_metadata?.relevance||unknown());
   const score=Math.max(own.score||0,...children.map(d=>d.relevance.score||0));
   const evaluated=[own,...children.map(d=>d.relevance)].some(r=>r.state!=='unevaluated');
   const partial=children.some(d=>d.content_state!=='complete'||d.relevance.state==='unevaluated');
   const relevance={state:score>=6?'relevant':evaluated?'evaluated_without_match':'unevaluated',score:evaluated?score:null,partial};
   const childIds=new Set(children.map(d=>d.id)),eventIds=new Set(timeline.map(e=>e.id)),pnIds=new Set(pn.map(a=>a.id));
   const versionIds=new Set(children.flatMap(d=>d.versions.map(v=>v.id)));
   const sourceIds=new Set(rows('source_links').filter(l=>l.case_id===c.id||childIds.has(l.document_id)||eventIds.has(l.event_id)||pnIds.has(l.amendment_id)||versionIds.has(l.version_id)).map(l=>l.source_id));
   const days=new Map();
   for(const e of timeline){const day=date(e.occurred_at||e.occurred_on);if(!day||e.change_type==='document_publication')continue;if(!days.has(day))days.set(day,[]);days.get(day).push(e);}
   for(const [day,items] of days)cards.push({id:c.id+'@'+day,case_id:c.id,date:day,events:items,score});
   const relevant=children.filter(d=>(d.relevance.score||0)>=6);
   return {...fields(c,['id','period','print_no','title','psp_type','lifecycle','processing_scope']),documents:children,amendments:pn,timeline,score,relevance,
    pn_total:pn.length,pn_relevant:pn.filter(a=>(a.relevance.score||0)>=6).length,pn_unevaluated:pn.filter(a=>a.relevance.state==='unevaluated').length,
    pn_coverage:checks.find(x=>x.scope_id===c.id+':amendments'&&x.dimension==='evidence')||{status:'unverified',expected_count:null},
    coverage:checks.filter(x=>x.scope_id.startsWith(c.id+':')).filter((x,i,all)=>all.findIndex(y=>y.scope_id===x.scope_id&&y.dimension===x.dimension)===i),
    own_topics:own.topics||[],
    topics:[...new Set([...(own.topics||[]),...relevant.flatMap(d=>d.relevance.topics||[])])],
    reasons:[...(own.reasons||[]),...relevant.flatMap(d=>d.relevance.reasons||[])],
    sources:rows('source_references').filter(s=>sourceIds.has(s.id)),
    lifecycle_detail:c.source_metadata?.lifecycle||null,detail_loaded:!!tables.detail_loaded,
    proposer_label:c.source_metadata?.registry_proposer||c.source_metadata?.registry_row?.[9]||null,
    submitted_on:c.source_metadata?.created_on||null,
    proposer_references:c.source_metadata?.verified_proposers||c.source_metadata?.registry_process?.facts?.proposer_references||[],
    committee_assignments:c.source_metadata?.registry_process?.facts?.committee_assignments||[],
    process_source_url:c.source_metadata?.registry_process?.source_url||null,
    summary:children.find(d=>d.category==='new_print')?.summaries?.[0]||null};
  });
  return {generated_at:now,cases,cards:cards.sort((a,b)=>b.date.localeCompare(a.date)||a.id.localeCompare(b.id)),coverage:checks};
 }
 function briefContent(document,versions){
  const current=currentPNVersions(versions,{source_metadata:{source_url:document.source_url,formats:document.formats,required_parts:document.required_parts}});
  return pnContent(current.rows,current.uncertain);
 }
 const api={project,briefContent};if(typeof module!=='undefined')module.exports=api;else root.PSPProject=api;
})(typeof window!=='undefined'?window:globalThis);
