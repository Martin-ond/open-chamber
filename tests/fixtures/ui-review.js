/* Explicit non-production fixtures for the shared, unmodified application entry point.
   This script is loaded ONLY by scripts/serve-ui-review.py at /review/. */
(() => {
 'use strict';
 const source='https://www.psp.cz/sqw/historie.sqw?o=10&t=',day='2026-10-27',old='2026-10-26';
 const tables={psp_cases:[],psp_documents:[],psp_document_versions:[],psp_amendments:[],psp_parliamentary_events:[],psp_event_cases:[],psp_event_documents:[],psp_source_links:[],psp_source_references:[],psp_coverage_scopes:[],psp_coverage_checks:[]};
 const cases=[
  [321,'Vládní návrh zákona o návykových látkách','2. čtení','Nápoje a věková omezení'],
  [83,'Vládní návrh zákona, kterým se mění zákon č. 361/2000 Sb., o provozu na pozemních komunikacích','Senát','Mobilita'],
  [115,'Vládní návrh zákona o veřejných rozpočtech','3. čtení','Platby a finanční infrastruktura'],
  [98,'Vládní návrh zákona o mezinárodní spolupráci při správě daní','2. čtení','Platby a finanční infrastruktura'],
  [320,'Návrh ústavního zákona o české koruně','1. čtení','Platby a finanční infrastruktura'],
  [300,'Vládní návrh zákona o platformové práci','Výbory','Platformová práce'],
  [301,'Vládní návrh zákona o digitálních platformách','Výbory','Online obchod'],
  [8,'Návrh zákona o vzdělávání','1. čtení',''],[80,'Návrh zákona o obcích','1. čtení',''],[183,'Návrh zákona o daních','1. čtení','']
 ];
 function addDocument(no,ref,title,kind='original_print',category='new_print',summary=''){
  const id='d'+no+'-'+ref,version='v'+id,url=source+no;
  tables.psp_documents.push({id,case_id:'c'+no,document_kind:kind,category,full_reference:ref,title,published_on:old,first_detected_at:old+'T17:00:00Z',source_metadata:{source_url:url}});
  tables.psp_document_versions.push({id:version,document_id:id,extraction_state:'read',content_sha256:'fixture-only',media_type:'application/pdf',source_url:url,
   summary:summary?{state:'verified_extract',method:'extractive',limited:true,text:summary,source_url:url,version_id:version}:null,relevance:{state:'evaluated_without_match',score:0,topics:[],reasons:[]},extracted_text:summary||title});
  return id;
 }
 function event(no,type,summary,date=old,stage='unverified',documentId){
  const id='e'+tables.psp_parliamentary_events.length;
  tables.psp_parliamentary_events.push({id,change_type:type,body_id:'PSP',occurred_on:date,first_detected_at:date+'T17:00:00Z',lifecycle_stage:stage,summary:'Syntetická ukázka: '+summary,metadata:{summary:'Syntetická ukázka: '+summary,evidence:{}}});
  tables.psp_event_cases.push({event_id:id,case_id:'c'+no});
  if(documentId)tables.psp_event_documents.push({event_id:id,document_id:documentId,relationship:'publication'});
 }
 for(const [no,title,phase,topic] of cases){
  tables.psp_cases.push({id:'c'+no,period:10,print_no:String(no),title,psp_type:title.startsWith('Vládní')?'Vládní návrh zákona':'Návrh zákona',lifecycle:'open',processing_scope:'active',lifecycle_detail:{label:phase},relevance:topic?{state:'relevant',score:6,topics:[topic],reasons:[]}:{state:'unevaluated',score:null,topics:[]}});
  addDocument(no,no+'/0',title);
  event(no,'fixture','Příklad položky ve spisu, nikoliv doložený parlamentní úkon',old,'unverified');
 }
 for(const [no,sd,author,summary] of [
  [321,2012,'Michaela Šebelová','Pozměňovací návrh zachovává regulovaný distanční prodej psychomodulačních látek a stanoví podmínky ověřování věku.'],
  [321,2013,'Michaela Šebelová','Návrh upravuje elektronické ověřování věku při distančním prodeji alkoholu a ověření při doručení.'],
  [98,2042,'Michal Zuna','Návrh upravuje uchovávání a zpracování informací o kryptoaktivech při mezinárodní spolupráci ve správě daní.'],
  [115,1417,'Ukázkový předkladatel','První varianta změny rozpočtového pravidla.'],[115,1418,'Ukázkový předkladatel','Druhá, samostatná varianta změny rozpočtového pravidla.'],[115,1422,'Ukázkový předkladatel','Návrh odlišné lhůty pro plnění povinnosti.'],
  [83,1149,'Ukázkový předkladatel','Ukázka PN s různými doloženými výsledky částí.'],[83,1167,'Ukázkový předkladatel','Ukázka PN s neověřeným výsledkem.']
 ]){
  const d=addDocument(no,'SD '+sd,'Písemný pozměňovací návrh SD '+sd,'written_amendment','proposals',summary);
  tables.psp_amendments.push({id:'a'+sd,case_id:'c'+no,document_id:d,sd_no:String(sd),proposer:author,submitted_on:old,outcomes:[],outcome_state:'unverified'});
  event(no,'document_publication','Zveřejněn SD '+sd,old,'publication',d);
 }
 addDocument(83,'83/4','Usnesení hospodářského výboru k vládnímu návrhu zákona','committee_resolution','positions');
 addDocument(83,'83/1','Stanovisko vlády k návrhu zákona','government_position','positions');
 const pn=tables.psp_amendments.find(a=>a.sd_no==='1149');
 pn.outcomes=[{venue:'committee',state:'committee_recommends_adopt',link_state:'verified',label:'B',evidence:{source_url:source+83}},
  {venue:'plenary',state:'adopted',link_state:'verified',label:'B1',evidence:{vote_url:'https://www.psp.cz/sqw/hlasy.sqw?g=17'}},
  {venue:'plenary',state:'rejected',link_state:'verified',label:'B2',evidence:{vote_url:'https://www.psp.cz/sqw/hlasy.sqw?g=18'}}];
 // Every calendar record below is synthetic; no official URL is presented as its evidence.
 tables.events=[
  [0,'výbor','Hospodářský výbor','09:00'],[0,'plénum','Schůze Poslanecké sněmovny','10:00'],
  [0,'podvýbor','Podvýbor pro dopravu','11:00'],[0,'komise','Stálá komise','13:00'],
  [0,'seminář','Kybernetická bezpečnost','14:00'],[0,'kulatý stůl','Energetická transformace','16:00'],
  [0,'mezinárodní akce','Zahraniční pracovní cesta','08:00'],
  [1,'výbor','Rozpočtový výbor','09:30'],[1,'seminář','Veřejné rozpočty','14:00'],
  [2,'plénum','Jednání pléna','09:00'],[2,'podvýbor','Podvýbor pro digitalizaci','14:00'],
  [3,'výbor','Ústavně-právní výbor','10:00'],[3,'kulatý stůl','Online obchod','15:00'],
  [5,'seminář','Víkendový seminář','11:00'],[6,'komise','Komise pro kontrolu','09:00'],[6,'výbor','Organizační výbor','11:00']
 ].map(([offset,event_type,title,event_time],i)=>({id:'cal'+i,institution:'PSP',event_type,title,event_date:new Date(Date.UTC(2026,9,27+offset)).toISOString().slice(0,10),event_time,room:'Ukázková místnost',status:'active',source_url:null,agenda_items:[{id:'item'+i,title:'Syntetický bod programu — nepředstavuje skutečné projednání tisku',position:1}]}));
 tables.sync_runs=[{status:'partial',finished_at:'2026-10-27T05:30:00Z',stats:{stages:[{stage:'sync_calendar',status:'success'},{stage:'sync_plenary',status:'success'},{stage:'sync_committee_originals',status:'partial'}]}}];
 tables.client_relevance=[];tables.legislative_prints=[];
 const storage=Object.fromEntries(['pm_tok','pm_ref','pm_exp','pm_institution'].map(k=>[k,localStorage.getItem(k)]));
 localStorage.setItem('pm_tok','local-fixture-not-a-real-token');localStorage.setItem('pm_exp',String(Date.now()+86400000));localStorage.setItem('pm_institution','PSP');
 window.addEventListener('pagehide',()=>{for(const [k,v]of Object.entries(storage))v===null?localStorage.removeItem(k):localStorage.setItem(k,v);});
 window.PSP_CONFIG={FOUNDATION_UI:true,SUPABASE_URL:location.origin+'/fixture-api',SUPABASE_ANON_KEY:'local-fixture'};
 if(!location.hash)location.hash='#foundation/changes/overview?from='+day+'&days=7';
 const originalFetch=window.fetch.bind(window);
 window.fetch=async(input,init={})=>{
  const url=new URL(typeof input==='string'?input:input.url,location.href);
  if(url.origin!==location.origin)throw Error('External requests are disabled in local fixture preview');
  if(!url.pathname.startsWith('/fixture-api/'))return originalFetch(input,init);
  if(init.method&&init.method!=='GET')throw Error('Fixture preview is read-only');
  const name=url.pathname.split('/').pop().replace(/^ui_read_/,''),q=url.searchParams;
  let rows=[...(tables[name]||[])];
  for(const [k,v]of q){if(['select','order','offset','limit','or','status','message'].includes(k))continue;
   if(v.startsWith('eq.'))rows=rows.filter(r=>String(r[k])===v.slice(3));
   else if(v.startsWith('in.')){const ids=v.slice(3).replace(/^\(|\)$/g,'').split(',').map(x=>x.replace(/^"|"$/g,''));rows=rows.filter(r=>ids.includes(String(r[k])));}
  }
  const offset=Number(q.get('offset')||0),limit=Number(q.get('limit')||500);
  return new Response(JSON.stringify(rows.slice(offset,offset+limit)),{status:200,headers:{'Content-Type':'application/json'}});
 };
 document.addEventListener('DOMContentLoaded',()=>{const banner=document.createElement('div');banner.textContent='DEMO · Všechna data v tomto náhledu jsou syntetická nebo ilustrační. Nejde o ověřenou legislativní evidenci.';banner.style.cssText='background:#e9eff9;color:#345276;padding:5px 14px;font:12px system-ui;text-align:center';document.body.prepend(banner);});
})();
