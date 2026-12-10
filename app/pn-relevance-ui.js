(function(root){
 'use strict';
 const privacy=root.PSPRelevance||(typeof require==='function'?require('./relevance-ui.js'):null);
 const areasFor=(a,kind)=>privacy.assessment(a).areas.filter(x=>x.kind===kind);
 const esc=v=>privacy.text(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const labels={HIGH:'Přímá věcná relevance',REVIEW_REQUIRED:'Potenciální relevance · Vyžaduje přezkum',PENDING:'Čeká na vyhodnocení',UNVERIFIED:'Relevance neověřena',NO_MATCH:'Bez doložené regulatorní relevance'};
 function assessmentLabel(a){return a?.state==='REVIEW_REQUIRED'&&!areasFor(a,'potential').length?'Obsah vyžaduje přezkum; relevance neověřena':labels[a?.state]||'Neověřeno';}
 function source(p,compact=false){try{const u=new URL(p.url);if(u.protocol!=='https:'||!['www.psp.cz','psp.cz','public.psp.cz'].includes(u.hostname)||u.username)return '';return `<a href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">Oficiální dokument ↗</a>${compact?'':`<small style="overflow-wrap:anywhere">Verze ${esc(p.id)} · SHA-256 ${esc(p.sha256)}</small>`}`;}catch{return '';}}
 function assessment(rows,id){return rows.find(r=>r.alert_type==='pn_relevance_assessment'&&r.entity_id===id);}
 function day(value){const d=new Date(value||'');return Number.isNaN(+d)?null:new Intl.DateTimeFormat('en-CA',{timeZone:'Europe/Prague',year:'numeric',month:'2-digit',day:'2-digit'}).format(d);}
 function recordDate(row,basis='legislative'){const m=row.metadata||{},p=m.phase||{};return day(basis==='assessment'?m.checked_at||row.first_detected_at:row.occurred_at||p.submitted_at||p.submitted_on);}
 function order(rows,basis){return rows.sort((a,b)=>String(recordDate(b,basis)||'').localeCompare(String(recordDate(a,basis)||''))||String(a.id).localeCompare(String(b.id)));}
 function reason(a){
  if(a.model!=='thematic-v1'&&/klientsk[^.]*profil/i.test(a.reason||'')){
   const areas=privacy.assessment(a).areas;
   return [...new Set(areas.flatMap(x=>[x.topic,x.evidence]).filter(Boolean))].join(' — ')||'Historické posouzení; tematický závěr není doložen.';
  }
  return a.reason||'Tematický závěr není doložen.';
 }
 function assessmentDates(row,phase=row.metadata?.phase||{}){const m=row.metadata||{};return `<small>Podáno: ${esc(phase.submitted_at||phase.submitted_on||'neuvedeno')} · Posouzeno: ${esc(m.checked_at||'dosud neposouzeno')} · Zjištěno: ${esc(row.first_detected_at||'neuvedeno')}</small>`;}
 function card(row,current){const m=row.metadata||{},a=m.pn_relevance||{},live=current?.metadata?.pn_relevance||a,phase=current?.metadata?.phase||m.phase||{};
  const sd=String(row.entity_id).split(':').pop(),href='#foundation/print/'+encodeURIComponent(m.case_id)+'?tab=pn&pn='+encodeURIComponent(row.entity_id);
  const review=a.state==='REVIEW_REQUIRED',topics=areasFor(a,'potential').map(c=>c.topic).filter(Boolean);
  return `<article class="ia-panel"><h3><a data-route href="${esc(href)}">ST ${esc(row.print_no)} · PN ${esc(sd)}</a></h3><strong>${esc(row.alert_type==='pn_relevance_assessment'?assessmentLabel(a):row.title)}</strong><p>${esc(m.proposer||'Autor neověřen')} · ${esc(assessmentLabel(live))}</p>${current&&(live.material_hash!==a.material_hash||live.state!==a.state)?'<p class="muted">Dřívější edice; aktuální posouzení je uvedeno samostatně.</p>':''}${assessmentDates(row,phase)}<p>${esc(reason(a))}</p>${review?`<p class="muted">${esc([...new Set(topics)].join(' · ')||'Téma vyžaduje přezkum')} — nejde o potvrzenou přímou regulaci.</p><p>${source(a.source_versions?.[0]||{url:row.source_url},true)}</p>`:''}<p class="muted">Původní téma tisku: ${esc(({LOW:'nízká relevance',HIGH:'vysoká relevance',UNVERIFIED:'neověřeno'})[a.parent?.state]||'neověřeno')}. Fáze tisku: ${esc(phase.case_phase?.label||'neověřena')}. Stav evidence PN: ${esc(phase.status||'neověřen')}. Naléhavost neověřena; věcná relevance neprokazuje přijetí PN.</p><details><summary>Regulatorní oblasti a zdroje</summary>${areasFor(a,'direct').map(c=>`<p><strong>${esc(c.topic)}</strong> — ${esc([c.act_reference,c.provision].filter(Boolean).join(' / '))}</p><blockquote>${esc(c.evidence)}</blockquote>`).join('')}${areasFor(a,'potential').map(c=>`<p>${esc(c.topic)} — potenciální dopad, k přezkumu</p>${[c.act_reference,c.provision].some(Boolean)?`<p>${esc([c.act_reference,c.provision].filter(Boolean).join(' / '))}</p>`:''}${c.reason?`<p>${esc(c.reason)}</p>`:''}${c.evidence?`<blockquote>${esc(c.evidence)}</blockquote>`:''}`).join('')}${a.review_evidence?`<p>${esc(a.review_evidence.provision)}</p><blockquote>${esc(a.review_evidence.evidence)}</blockquote>`:''}${(a.source_versions||[]).map(p=>source(p)).join('')}<small>${esc(a.version)}</small>${(current?.metadata?.phase_history||m.phase_history||[]).map(h=>`<p>${esc(h.changed_at)} · předchozí stav PN: ${esc(h.phase?.status||'neověřen')}</p>`).join('')}</details></article>`;
 }
 function history(rows,{caseId=null,amendmentId=null,from=null,to=null,search='',dateBasis='legislative'}={}){
  rows=privacy.publicData(rows);
  const editionKey=r=>{const a=r.metadata?.pn_relevance||{};return [r.entity_id,a.state,a.material_hash||a.text_sha256||''].join('|');};
  const editions=rows.filter(r=>['relevant_pn','pn_review_required'].includes(r.alert_type)&&(!caseId||r.metadata?.case_id===caseId)),keys=new Set(editions.map(editionKey));
  // Compatibility with an already-stored review assessment before its first
  // durable review edition. Do not require a prior HIGH alert to discover it.
  const reviews=rows.filter(r=>r.alert_type==='pn_relevance_assessment'&&r.metadata?.pn_relevance?.state==='REVIEW_REQUIRED'&&(!caseId||r.metadata?.case_id===caseId)&&!keys.has(editionKey(r)));
  const normalize=v=>String(v||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLocaleLowerCase('cs');
  const q=normalize(search.trim()),number=q.match(/^(?:(st|sd|pn)\s*)?(\d+)$/);
  return order([...editions,...reviews].filter(r=>{
   if(amendmentId&&r.entity_id!==amendmentId)return false;
   const date=recordDate(r,dateBasis);if(from&&(!date||date<from)||to&&(!date||date>=to))return false;
   if(!q)return true;
   if(number)return number[1]==='st'?String(r.print_no)===number[2]:['sd','pn'].includes(number[1])?String(r.entity_id).split(':').pop()===number[2]:String(r.print_no)===number[2]||String(r.entity_id).split(':').pop()===number[2];
   const m=r.metadata||{},a=m.pn_relevance||{},text=normalize([r.title,m.proposer,a.reason,...[...areasFor(a,'direct'),...areasFor(a,'potential')].flatMap(c=>[c.topic])].join(' '));
   return q.split(/\s+/).every(w=>text.includes(w));
  }),dateBasis);
 }
 function render(rows,{mode='overview',caseId=null,amendmentId=null,loadState='loaded',from=null,to=null,search='',limit=null,dateBasis='legislative'}={}){
  rows=privacy.publicData(rows);
  let list=mode==='detail'?rows.filter(r=>r.alert_type==='pn_relevance_assessment'&&r.metadata?.case_id===caseId&&(!amendmentId||r.entity_id===amendmentId)):history(rows,{caseId,amendmentId,from,to,search,dateBasis});
  order(list,dateBasis);
  if(mode==='overview')list=list.filter(r=>{const live=assessment(rows,r.entity_id)?.metadata?.pn_relevance,a=r.metadata?.pn_relevance;return live&&['HIGH','REVIEW_REQUIRED'].includes(live.state)&&live.state===a?.state&&(live.material_hash||live.text_sha256)===(a?.material_hash||a?.text_sha256);});
  const pendingCount=new Set(rows.filter(r=>r.alert_type==='pn_relevance_assessment'&&r.metadata?.pn_relevance?.state==='PENDING').map(r=>r.entity_id)).size;
  if(mode==='overview'){
   const all=[...new Map(list.map(r=>[r.entity_id,r])).values()];
   const group=(state,label)=>{
    const items=all.filter(r=>r.metadata?.pn_relevance?.state===state),shown=items.slice(0,8);
    if(!items.length)return '';
    return `<div class="oc-pn-group"><h3>${label} <span class="muted">${items.length}</span></h3>${shown.map(row=>{
     const m=row.metadata||{},a=m.pn_relevance||{},topics=[...new Set((state==='HIGH'?areasFor(a,'direct'):areasFor(a,'potential')).map(c=>c.topic).filter(Boolean))];
     const href='#foundation/print/'+encodeURIComponent(m.case_id)+'?tab=pn&pn='+encodeURIComponent(row.entity_id);
     return `<article class="oc-pn-row"><a data-route href="${esc(href)}">ST ${esc(row.print_no)} · PN ${esc(String(row.entity_id).split(':').pop())}</a><small>${esc(m.proposer||'Autor neověřen')} · ${esc(assessmentLabel(a))}</small>${assessmentDates(row)}<p class="oc-pn-topic">${esc(topics.join(' · ')||'Téma neověřeno')}</p><p>${esc(reason(a))}</p>${state==='REVIEW_REQUIRED'?'<small>Nejde o potvrzenou přímou regulaci.</small>':''}${source(a.source_versions?.[0]||{url:row.source_url},true)}</article>`;
    }).join('')}${items.length>shown.length?`<small>Zobrazeno ${shown.length} z ${items.length}; další ve Změnách.</small>`:''}</div>`;
   };
   const status=loadState==='error'?'UNVERIFIED — upozornění se nepodařilo načíst; relevanci nelze ověřit.':loadState==='loading'?'Načítám upozornění PN; vyhodnocení zatím není ověřeno.':
    (!all.length?'V načtených datech je 0 potvrzených upozornění s vysokou relevancí a 0 případů k přezkumu. ':'')+'Úplnost vyhodnocení PN není doložena. '+(pendingCount?'V načtených posouzeních čeká na vyhodnocení '+pendingCount+' PN.':'Počet čekajících PN není k dispozici.');
   return `<section class="ia-panel oc-pn-panel" aria-label="Pozměňovací návrhy"><div class="ia-section-heading"><h2>Pozměňovací návrhy</h2><a data-route href="#foundation/changes/publications">Historie ve Změnách →</a></div><p class="oc-section-caption">PN podle doloženého data podání ve vybraném období. Nové posouzení není novou legislativní událostí; historické PN zůstávají ve Změnách a detailu tisku.</p>${loadState==='loaded'?group('HIGH','Vysoká relevance')+group('REVIEW_REQUIRED','PN k přezkumu'):''}<p class="muted oc-pn-status" role="status">${status}</p></section>`;
  }
  function section(title,items){
   return `<section aria-label="${title}"><h2>${title}</h2><p class="muted">Nezávisle na sledování a hlavním tématu tisku. Procesní naléhavost je oddělena od věcné relevance.</p>${items.map(r=>card(r,assessment(rows,r.entity_id))).join('')}</section>`;
  }
  if(!list.length)return mode==='detail'?'<p class="muted">Nezávislé hodnocení PN zatím není doloženo; starší tematické skóre jej nenahrazuje.</p>':'';
  return section(mode==='changes'?(dateBasis==='assessment'?'Analytická posouzení PN · nejde o legislativní události':'Historie relevantních PN a přezkumů'):'Relevantní pozměňovací návrhy',limit===null?list:list.slice(0,Math.max(0,limit)));
 }
 function apply(model,rows){rows=privacy.publicData(rows);for(const c of model?.cases||[]){
  const own=rows.find(r=>r.alert_type==='thematic_assessment'&&r.entity_type==='print'&&[c.id,'PSP:'+c.print_no,'PSP:10:'+c.print_no].includes(r.entity_id));
  if(own?.metadata?.thematic_relevance)c.relevance=privacy.project(own.metadata.thematic_relevance);
  for(const a of c.amendments||[]){
  let current=assessment(rows,a.id)?.metadata?.pn_relevance;
  if(current?.model==='thematic-v1'&&a.document){
   const ids=new Set(a.document.current_version_ids||[]),versions=a.document.versions||[];
   const pins=current.source_versions;
   if(!Array.isArray(pins)||!pins.length||pins.some(p=>!ids.has(p.id)||!versions.some(v=>v.id===p.id&&v.extraction_state==='read'&&v.content_sha256===p.sha256)))current=null;
  }
  const explain=(items,potential=false)=>items.map(x=>({reason:[x.topic,potential==='thematic'?'Pouze tematická souvislost':potential||x.state==='POTENTIAL'?'Potenciální dopad – přezkum':'Přímý dopad',x.reason||x.provision,x.evidence&&!(x.reason||x.provision||'').includes(x.evidence)?x.evidence:null].filter(Boolean).join(' · ')}));
  a.relevance=current?.state==='HIGH'?{state:'evaluated',kind:'direct',score:9,topics:areasFor(current,'direct').map(x=>x.topic),reasons:explain(areasFor(current,'direct'))}:
   current?.state==='REVIEW_REQUIRED'&&areasFor(current,'potential').length?{state:'evaluated',kind:'potential',score:6,topics:areasFor(current,'potential').map(x=>x.topic),reasons:explain(areasFor(current,'potential'),true)}:
   current?.state==='NO_MATCH'&&areasFor(current,'thematic').length?{state:'evaluated',kind:'thematic',score:2,topics:areasFor(current,'thematic').map(x=>x.topic),reasons:explain(areasFor(current,'thematic'),'thematic')}:
   current?.state==='NO_MATCH'?{state:'evaluated_without_match',score:0,topics:[],reasons:[]}:
   {state:'unevaluated',score:null,topics:[],reasons:[]};
  if(a.document?.content_state==='partial'){
   a.relevance.partial=true;
   if(a.relevance.score===0)a.relevance={state:'unevaluated',score:null,topics:[],reasons:[],partial:true};
  }
 }}}
 const api={render,history,assessment,apply};if(typeof module!=='undefined')module.exports=api;else root.PSPPNRelevance=api;
})(typeof window!=='undefined'?window:globalThis);
