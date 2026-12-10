const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const R=require('../app/relevance-ui.js'),M=require('../app/foundation/model.js'),{project}=require('../app/foundation/project.js');

test('Changes PN filter separates ST124 historical import from genuine current publication',async()=>{
 const tables={psp_cases:[{id:'c',print_no:'124'}],psp_documents:['1023','1037','1038'].map(sd=>({id:'d'+sd,case_id:'c',document_kind:'written_amendment',category:'proposals',full_reference:'SD '+sd,published_at:'2026-05-05T12:55:55Z',first_detected_at:'2026-09-24T12:00:00Z',source_metadata:{source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=269961'}})),psp_amendments:['1023','1037','1038'].map(sd=>({id:'pn'+sd,case_id:'c',document_id:'d'+sd,sd_no:sd}))};
 const h=harness({feed:async()=>({tables})});h.context.location.hash='#foundation/changes/development?content=pn';await h.ui.ensure(options);
 const recent=h.ui.html(options);assert.doesNotMatch(recent,/class="ia-publication"/);assert.match(recent,/Včetně dodatečně zjištěné historie/);
 h.context.location.hash='#foundation/changes/development?content=pn&history=1';const historical=h.ui.html(options);
 for(const sd of ['1023','1037','1038'])assert.match(historical,new RegExp('tab=pn[^\"]*pn=pn'+sd));
 assert.match(historical,/Dodatečně zjištěno/);assert.match(historical,/5\. 5\. 2026/);assert.equal((historical.match(/class="ia-publication"/g)||[]).length,3);
});

test('ST35 presents recorded proposer and committee references without inventing names',async()=>{
 const tables={psp_cases:[{id:'c',print_no:'35',title:'Návrh poslanců',source_metadata:{registry_row:Array.from({length:10},(_,i)=>i===9?'Babiš A. a další':''),created_on:'2025-11-20',registry_process:{source_url:'https://www.psp.cz/eknih/cdrom/opendata/tisky.zip',facts:{proposer_references:[{person_id:'6150',person_name_verified:false},{person_id:'6105',person_name_verified:false},{person_id:'7022',person_name_verified:false}],committee_assignments:[{history_id:'210603',organ_id:'1772',guarantor:'1',organ_name_verified:false},{history_id:'212215',organ_id:'1762',rapporteur_mp_id:'2068',organ_name_verified:false}]}}}}],psp_parliamentary_events:[{id:'step',change_type:'lifecycle',occurred_on:'2025-12-17',metadata:{summary:'Organizační výbor · doporučen · 1. čtení',registry_history:{id:'210603',resolution_no:'14',orgv_id_posl:'2125'},evidence:{source_url:'https://www.psp.cz/eknih/cdrom/opendata/tisky.zip'}}}],psp_event_cases:[{event_id:'step',case_id:'c'}]};
 const h=harness({print:async()=>tables});h.context.location.hash='#foundation/print/c';await h.ui.ensure(options);let html=h.ui.html(options);
 for(const value of ['Babiš A. a další','Výbor bez ověřeného názvu','garanční výbor','Předloženo','20. 11. 2025'])assert(html.includes(value),value);
 assert.doesNotMatch(html,/V načtených podkladech nejsou doložené výborové úkony|Osoba PSP|6150|2068|Orgán PSP/);
 h.context.location.hash='#foundation/print/c?tab=timeline&event=step';html=h.ui.html(options);assert.match(html,/Usnesení č\./);assert.match(html,/2125/);
 assert.equal(project(tables).cases[0].committee_assignments.length,2);
});

test('ST90 strip recognizes Czech registry phases but not arbitrary steps or future phases',async()=>{
 const phases=['1. čtení (§ 90, odst. 2) - ob. rozprava','Garanční výbor','2. čtení - obecná rozprava','3. čtení','Senát','Prezident','Sbírka zákonů','Organizační výbor','Odesíláno do Senátu','KONEC'];
 const events=phases.map((phase,i)=>({id:'e'+i,change_type:'lifecycle',lifecycle_stage:phase,occurred_on:'2026-08-27',metadata:{summary:phase,evidence:{source_url:'https://www.psp.cz/eknih/cdrom/opendata/tisky.zip'}}}));
 events.push({id:'bad',change_type:'document_publication',lifecycle_stage:'third_reading',metadata:{summary:'Dokument',evidence:{source_url:'https://www.psp.cz/'}}});
 const tables={psp_cases:[{id:'c',print_no:'90',psp_type:'Vládní návrh zákona',lifecycle:'closed',source_metadata:{lifecycle:{label:'KONEC'}}}],psp_parliamentary_events:events,psp_event_cases:events.map(e=>({event_id:e.id,case_id:'c'}))};
 const h=harness({print:async()=>tables});h.context.location.hash='#foundation/print/c';await h.ui.ensure(options);const html=h.ui.html(options),strip=html.split('class="oc-process oc-process-compact"')[1].split('</section>')[0];
 assert.equal((strip.match(/class="is-recorded"/g)||[]).length,7);assert.doesNotMatch(strip,/is-finished|is-current|is-future/);assert.match(strip,/Předložení/);
 h.context.location.hash='#foundation/print/c?tab=timeline&stage=first_reading';const history=h.ui.html(options).split('aria-label="Legislativní vývoj"')[1];assert.match(history,/§ 90/);assert.doesNotMatch(history,/Odesíláno do Senátu/);
 const subset=project({...tables,psp_parliamentary_events:events.filter(e=>['e7','e8','e9','bad'].includes(e.id))});assert.equal(subset.cases[0].lifecycle,'closed');
 const empty=harness({print:async()=>({...tables,psp_parliamentary_events:events.filter(e=>['e7','e8','e9','bad'].includes(e.id))})});empty.context.location.hash='#foundation/print/c';await empty.ui.ensure(options);const unproven=empty.ui.html(options).split('class="oc-process oc-process-compact"')[1].split('</section>')[0];assert.equal((unproven.match(/Stav neověřen/g)||[]).length,8);
});

test('ST300 and ST301 resolve official committee IDs and prefer actual third-reading evidence',async()=>{
 const data=require('./fixtures/plenary-december9.json');
 const workspace=require('../app/workspace.js');
 for(const [print,organs] of [['300',['1764']],['301',['1764','1761']]]){
  const id='psp:10:print:'+print,source='https://www.psp.cz/sqw/historie.sqw?o=10&t='+print;
  const tables={...data,psp_cases:[{id,period:10,print_no:print,psp_type:'Vládní návrh zákona',lifecycle:'open',
   source_metadata:{lifecycle:{label:'2. čtení - obecná rozprava'},registry_process:{source_url:source,
    facts:{committee_assignments:organs.map((organ_id,i)=>({organ_id,guarantor:i===0?'1':null,organ_name_verified:false}))}}}}]};
  const h=harness({print:async()=>tables});h.context.OCWorkspace=workspace;
  h.context.location.hash='#foundation/print/'+encodeURIComponent(id);await h.ui.ensure(options);
  const html=h.ui.html(options);
  assert.match(html,/3\. čtení · doloženo stenozáznamem/);
  assert.match(html,/Gestor<\/dt><dd>Výbor pro sociální politiku/);
  if(print==='301')assert.match(html,/Hospodářský výbor/);
  const c=project(tables).cases[0];
  assert.deepEqual(M.registry([c],{phase:'3. čtení'}),[c]);
  assert.equal(M.processTiming(c,{now:'2026-12-10T09:00:00Z'}).expected_step,'Rozhodnutí Poslanecké sněmovny');
  assert.equal(M.phase({...c,timeline:[]}),'2. čtení - obecná rozprava');
  assert.equal(M.phase({...c,timeline:c.timeline.map(e=>({...e,time_conflict:true}))}),'2. čtení - obecná rozprava');
  assert.equal(M.phase({...c,timeline:c.timeline.map(e=>({...e,case_ids:['other']}))}),'2. čtení - obecná rozprava');
  assert.equal(M.phase({...c,lifecycle_detail:{label:'Senát'}}),'Senát');
  assert.equal(workspace.committeeName(9,'1764'),null);
 }
});

test('Historical step details preserve recorded values and do not manufacture dates',async()=>{
 const tables={psp_cases:[{id:'c',print_no:'90'}],psp_parliamentary_events:[{id:'e',change_type:'lifecycle',metadata:{summary:'Procesní krok',registry_history:{id:'211224',resolution_no:'151',meeting_no:'17',orgv_id_posl:'2150',ps_id_posl:'2040',orgv_p_usn:'47',zaver_sb_cislo:'7',zaver_sb_castka:'2',zaver_publik:'19.11.2026',note:'<script>unsafe</script>',date:'2026-04-15 00:00'}}}],psp_event_cases:[{event_id:'e',case_id:'c'}]};
 const h=harness({print:async()=>tables});h.context.location.hash='#foundation/print/c?tab=timeline&event=e';await h.ui.ensure(options);const html=h.ui.html(options);
 for(const value of ['151','2150','2040','Publikace dle registru','19.11.2026','Částka Sbírky','&lt;script&gt;'])assert(html.includes(value),value);
 assert.doesNotMatch(html,/<script>|15\. 4\. 2026/);assert.match(html,/Datum neověřeno/);
});

test('ST370 chronology and ST94/ST300 unread PN inventories survive metadata mapping',async()=>{
 const events=['2026-11-16','2026-11-20','2026-11-18'].map((day,i)=>({id:'e'+i,change_type:'lifecycle',occurred_on:day,metadata:{summary:'Krok '+day}}));
 const c=project({psp_cases:[{id:'c',print_no:'370'}],psp_parliamentary_events:events,psp_event_cases:events.map(e=>({event_id:e.id,case_id:'c'}))}).cases[0];
 assert.deepEqual(c.timeline.map(e=>e.occurred_on),['2026-11-20','2026-11-18','2026-11-16']);
 const history=harness({print:async()=>({psp_cases:[{id:'c',print_no:'370'}],psp_parliamentary_events:events,psp_event_cases:events.map(e=>({event_id:e.id,case_id:'c'}))})});history.context.location.hash='#foundation/print/c?tab=timeline';await history.ui.ensure(options);const historyHTML=history.ui.html(options).split('aria-label="Legislativní vývoj"')[1];assert(historyHTML.indexOf('20. 11. 2026')<historyHTML.indexOf('18. 11. 2026'));assert(historyHTML.indexOf('18. 11. 2026')<historyHTML.indexOf('16. 11. 2026'));
 for(const [print,count] of [['94',126],['300',13]]){
  const docs=Array.from({length:count},(_,i)=>({id:'d'+i,case_id:'c',document_kind:'written_amendment',category:'proposals',source_metadata:{}})),pn=docs.map((d,i)=>({id:'a'+i,case_id:'c',document_id:d.id,sd_no:String(i+1),proposer:'Doložený autor'}));
  const versions=print==='300'?[0,1].map(i=>({id:'v'+i,document_id:'d'+i,extraction_state:'read',metadata:{}})):[];
  const tables={psp_cases:[{id:'c',print_no:print}],psp_documents:docs,psp_document_versions:versions,psp_amendments:pn},h=harness({print:async()=>tables});h.context.location.hash='#foundation/print/c?tab=pn';await h.ui.ensure(options);const html=h.ui.html(options);
  const model=project(tables).cases[0];assert.equal(model.pn_total,count);assert.equal(model.documents.filter(d=>d.content_state==='complete').length,versions.length);assert(html.includes(`Pozměňovací návrhy (${count})`));assert.match(html,/Obsah čeká na zpracování/);assert.match(html,/Dosud nevyhodnoceno/);if(print==='94')assert.doesNotMatch(html,/Obsah přečten/);
 }
});

test('Document completeness distinguishes annexes from alternative formats',()=>{
 const document={id:'d',case_id:'c',source_metadata:{formats:[
  {label:'t032600.pdf',url:'main'},{label:'t032600.doc',url:'main-doc'},
  {label:'t0326a0.pdf',url:'annex'}]}};
 const tables={psp_cases:[{id:'c'}],psp_documents:[document],psp_document_versions:[
  {id:'v',document_id:'d',extraction_state:'read',metadata:{source_url:'main'}}]};
 let d=project(tables).cases[0].documents[0];
 assert.equal(d.extraction_state,'pending');assert.equal(d.content_state,'partial');
 assert.equal(d.relevance.partial,true);assert.equal(d.relevance.state,'unevaluated');
 tables.psp_document_versions.push({id:'a',document_id:'d',extraction_state:'read',metadata:{source_url:'annex'}});
 d=project(tables).cases[0].documents[0];assert.equal(d.content_state,'complete');
 document.source_metadata.formats.pop();tables.psp_document_versions.pop();
 assert.equal(project(tables).cases[0].documents[0].content_state,'complete');
});
test('Public projection hides client identities while original source data stays immutable',()=>{
 const privateName='Internal Customer XYZ';
 const raw={score:9,state:'relevant',topics:['Platby a finanční infrastruktura',privateName],reasons:[{client:privateName,topic:'Platby a finanční infrastruktura',reason:privateName,terms:[privateName]}]};
 const safe=R.project(raw);assert(!JSON.stringify(safe).includes(privateName));assert.match(safe.reasons[0].reason,/Platby/);assert.deepEqual(R.project(safe),safe);
 assert.equal(R.legacy('Platby a finanční infrastruktura: '+privateName),'Platby a finanční infrastruktura');assert.equal(R.legacy(privateName+': mobile'),'');
 const source={psp_cases:[{id:'c',title:privateName,source_metadata:{relevance:raw}}],psp_documents:[{id:'d',case_id:'c',title:privateName}],psp_document_versions:[{id:'v',document_id:'d',extraction_state:'read',metadata:{relevance:raw,summary:{state:'verified_extract',text:privateName,source_url:'https://www.psp.cz/'}}}]};const before=JSON.stringify(source),m=project(source);
 assert.equal(JSON.stringify(source),before);assert.equal(m.cases[0].title,'[interní subjekt]');assert.equal(m.cases[0].documents[0].summaries[0].text,'[interní subjekt]');assert(!JSON.stringify(m.cases[0].reasons).includes(privateName));
});
test('Publication chronology precedes relevance; PN author is searchable',()=>{
 const documents=[{id:'old',case_id:'c',category:'proposals',document_kind:'written_amendment',published_on:'2026-09-23',relevance:{score:9}},
 {id:'new',case_id:'c',category:'proposals',document_kind:'written_amendment',published_on:'2026-09-24',relevance:{score:0}}];
 const c={id:'c',title:'Credit',print_no:'145',documents,amendments:[{document_id:'new',sd_no:'10',proposer:'Autor Novák'}]};
 const all=M.view({cases:[c],cards:[]},{now:'2026-09-24'}).publications[1];assert.deepEqual(all.visible.map(d=>d.id),['new','old']);
 const searched=M.view({cases:[c],cards:[]},{now:'2026-09-24',search:'Novák'}).publications[1];assert.equal(searched.total,2);assert.equal(searched.visible.length,1);
});
test('Adaptive PN lists retain every identity and filter before progressive rendering',()=>{
 for(const n of [0,1,18,30,31,141]){const c={amendments:Array.from({length:n},(_,i)=>({id:'a'+i,sd_no:String(i),proposer:'Author '+i,relevance:{score:i%3===0?9:0},outcomes:[]}))};
 const first=M.pnList(c);assert.equal(first.visible.length,Math.min(30,n));assert.equal(first.total,n);
 assert.equal(M.pnList(c,{limit:180}).visible.length,n);assert.equal(new Set(M.pnList(c,{limit:180}).visible.map(a=>a.id)).size,n);
 if(n>30)assert.equal(M.pnList(c,{search:'Author '+(n-1)}).visible.length,1);}
});
test('PN outcomes remain stage-specific, partial and evidence-based',()=>{
 const c={amendments:[{id:'a',sd_no:'1',outcomes:[{venue:'committee',state:'committee_recommends_adopt',link_state:'verified',evidence:{source_url:'https://www.psp.cz/sqw/hlasy.sqw?g=1'}},{venue:'plenary',state:'rejected',link_state:'verified',evidence:{source_url:'https://www.psp.cz/sqw/hlasy.sqw?g=1'}}]},
 {id:'b',sd_no:'2',outcomes:[{venue:'plenary',state:'adopted',link_state:'unverified',evidence:{source_url:'https://www.psp.cz/sqw/hlasy.sqw?g=1'}}]},
 {id:'c',sd_no:'3',outcomes:[{venue:'plenary',state:'unvotable',link_state:'verified',evidence:{source_url:'https://www.psp.cz/sqw/hlasy.sqw?g=1'}}]}]};
 assert.deepEqual(M.pnList(c,{outcome:'rejected'}).visible.map(a=>a.id),['a']);assert.deepEqual(M.pnList(c,{outcome:'unverified'}).visible.map(a=>a.id),['b']);assert.deepEqual(M.pnList(c,{outcome:'unvotable'}).visible.map(a=>a.id),['c']);
});
test('Vote subject needs identity evidence and preserves group membership',()=>{
 const c={amendments:[{sd_no:'1149'},{sd_no:'1168'}]},e={vote:{amendment_link_state:'verified',links:[{sd_no:'1149',label:'B',source_url:'https://www.psp.cz/',identity_quote:'B (SD 1149)'},{sd_no:'1168',label:'F1',source_url:'https://www.psp.cz/',identity_quote:'F1 (SD 1168)'}]}};
 assert.equal(M.voteSubject(e,c).verified,true);assert.match(M.voteSubject(e,c).title,/Společné/);assert.equal(M.voteSubject(e,c).links.length,2);
 e.vote.amendment_link_state='unverified';assert.equal(M.voteSubject(e,c).verified,false);e.vote.amendment_link_state='verified';e.vote.links[0].sd_no='999';assert.equal(M.voteSubject(e,c).verified,false);
});
const options={from:'2026-09-25',days:7,type:'all',search:'',relevantOnly:false};

test('PN publication is visible before extraction, with identity, author and truthful date',async()=>{
 const source='https://www.psp.cz/sqw/text/orig2.sqw?idd=281265';
 const tables={psp_cases:[{id:'c',print_no:'321',title:'Návykové látky'}],
 psp_documents:[1,2].map(n=>({id:'d'+n,case_id:'c',full_reference:'SD '+n,title:'Písemný PN '+n,document_kind:'written_amendment',category:'proposals',published_at:'2026-09-24T09:37:59Z',first_detected_at:'2026-09-24T17:55:00Z',source_metadata:{source_url:source}})),
 psp_amendments:[1,2].map(n=>({id:'a'+n,case_id:'c',document_id:'d'+n,sd_no:String(n),proposer:'Michaela Šebelová'})),
 psp_parliamentary_events:[1,2].map(n=>({id:'e'+n,change_type:'document_publication',first_detected_at:'2026-09-24T17:55:00Z',metadata:{summary:'Zveřejněn SD '+n,published_at:'2026-09-24T09:37:59Z',evidence:{source_url:source}}})),
 psp_event_cases:[1,2].map(n=>({event_id:'e'+n,case_id:'c'})),psp_event_documents:[1,2].map(n=>({event_id:'e'+n,document_id:'d'+n,relationship:'publication'}))};
 const h=harness({feed:async()=>({tables}),print:async()=>tables});await h.ui.ensure(options);
 let html=h.ui.html(options);
 assert.match(html,/2 zveřejněné PN k ST 321/);assert.match(html,/Michaela Šebelová/);
 assert.match(html,/Obsah čeká na zpracování/);assert.match(html,/Zveřejněno/);assert(html.includes(source));
 assert.doesNotMatch(html,/Přijato|Předloženy ve druhém čtení/);
 h.context.location.hash='#foundation/print/c';await h.ui.ensure(options);html=h.ui.html(options);
 assert.match(html,/Poslední evidované PN/);assert.match(html,/Michaela Šebelová/);
});

test('Briefing uses available source extracts and drawer has only one scrolling viewport',async()=>{
 const summary='Návrh zachovává regulovaný prodej a vyžaduje elektronické ověření věku.';
 const tables={psp_cases:[{id:'c',print_no:'321'}],psp_documents:[{id:'d',case_id:'c',full_reference:'SD 2012',document_kind:'written_amendment',category:'proposals',published_on:'2026-09-24'}],psp_amendments:[{id:'a',case_id:'c',document_id:'d',sd_no:'2012',proposer:'Předkladatelka'}],psp_document_versions:[{id:'v',document_id:'d',extraction_state:'read',metadata:{summary:{state:'verified_extract',text:summary,source_url:'https://www.psp.cz/',version_id:'v'}}}]};
 const h=harness({feed:async()=>({tables})});await h.ui.ensure(options);const html=h.ui.html(options);
 assert(html.includes(summary));assert.match(html,/Omezený citovaný výňatek/);
 const css=fs.readFileSync('app/foundation/information.css','utf8');
 assert.match(css,/\.ia-drawer \.ia-pn-detail\{position:static;max-height:none;overflow:visible\}/);
 assert.match(css,/\.ia-drawer \.oc-case-heading\{position:sticky/);
});
test('Freshness never turns a common successful sync into evidence for all domains',()=>{
 const {dataFreshness}=require('../app/core.js'),finished_at='2026-10-10T12:00:00Z',now=Date.parse(finished_at);
 assert.match(dataFreshness({status:'success',finished_at},now)[0].status,/není potvrzena/);
 const run={finished_at,stats:{stages:['sync_calendar','sync_plenary','sync_committee_originals'].map(stage=>({stage,status:'success'}))}};
 assert.match(dataFreshness(run,now)[0].status,/dokončeny/);
 assert.match(dataFreshness(run,now)[1].status,/není potvrzena/);
 run.stats.stages[0].status='partial';assert.match(dataFreshness(run,now)[0].status,/neúplná/);
 assert.match(dataFreshness(null,now)[0].status,/není potvrzena/);
});
test('Each phase displays its own verification state independently of vote outcomes',async()=>{
 for(const state of ['VERIFIED RESULT','PENDING PROCESSING','REVIEW REQUIRED','BLOCKED','NOT YET DECIDED','CHECKED / UNVERIFIABLE']){
  const tables={psp_cases:[{id:'c',print_no:'83'}],psp_documents:[{id:'d',case_id:'c',source_metadata:{document_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=279368'}}],psp_amendments:[{id:'a',case_id:'c',document_id:'d',sd_no:'1167',source_metadata:{result_checks:{committee:{state,reason:'phase_source_scope_unverified'},plenary:{state:'PENDING PROCESSING'}},outcomes:[{venue:'committee',state:'committee_recommends_adopt',link_state:'verified',evidence:{source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=279368'}}]}}]};
  const h=harness({print:async()=>tables});h.context.location.hash='#foundation/print/c?tab=pn&pn=a';await h.ui.ensure(options);const html=h.ui.html(options);
  assert(html.includes(({'VERIFIED RESULT':'Doložený výsledek','PENDING PROCESSING':'Čeká na zpracování','REVIEW REQUIRED':'Vyžaduje kontrolu','BLOCKED':'Zpracování blokováno','NOT YET DECIDED':'Dosud nerozhodnuto','CHECKED / UNVERIFIABLE':'Prověřeno, výsledek nelze doložit'})[state]));assert(html.includes('Čeká na zpracování'));assert.match(html,/Rozsah zdrojů/);assert.match(html,/279368/);assert.match(html,/Čerstvost výsledkové kontroly není doložena/);
 }
});
test('Thematic PN detail is not labelled no thematic match or direct impact',async()=>{
 const low={kind:'thematic',topic:'Energy',reason:'Only a thematic connection',evidence:'Exact quotation'};
 const version={id:'v',document_id:'d',content_sha256:'a'.repeat(64),extraction_state:'read',metadata:{}};
 const tables={psp_cases:[{id:'c',print_no:'145'}],psp_documents:[{id:'d',case_id:'c',document_kind:'written_amendment'}],
  psp_amendments:[{id:'a',case_id:'c',document_id:'d',sd_no:'1149'}],psp_document_versions:[version]};
 const h=harness({print:async()=>tables,pnAlerts:async()=>[{alert_type:'pn_relevance_assessment',entity_id:'a',metadata:{pn_relevance:{
  model:'thematic-v1',regulatory_level:'thematic',state:'NO_MATCH',areas:[low],source_versions:[{id:'v',sha256:version.content_sha256}]}}}]});
 h.context.PSPPNRelevance=require('../app/pn-relevance-ui.js');
 h.context.location.hash='#foundation/print/c?tab=pn&pn=a';await h.ui.ensure(options);
 const html=h.ui.html(options);
 assert.match(html,/Pouze tematická souvislost/);assert.match(html,/regulatorní dopad nedoložen/);
 assert.match(html,/Exact quotation/);
 assert.doesNotMatch(html,/Vyhodnoceno bez tematické shody|Přímý dopad/);
});

test('PN topic filter waits for bounded evidence, searches exact identities and reports failure explicitly',async()=>{
 const topic='Pracovní právo',requested=[],work={topics:()=>[topic],checked:()=>'',watched:()=>false};
 const h=harness({pnBriefTopics:async ids=>{requested.push([...ids]);return ids.map(entity_id=>({entity_id}));}});
 Object.assign(h.context,{OCWorkspace:require('../app/workspace.js'),PSPPNRelevance:{apply:(m)=>{m.cases[0].amendments[0].relevance={topics:[topic],score:9};}},
  requestAnimationFrame:cb=>cb()});
 h.context.location.hash='#foundation/amendments?pnperiod=all&q=PN+1149';
 const opts={...options,search:'PN 1149',view:'amendments',workspace:work};
 await h.ui.ensure(opts);assert.match(h.ui.html(opts),/Ověřuji vybrané filtry/);
 const container={querySelectorAll:()=>[],querySelector:()=>null};
 await new Promise(resolve=>h.ui.bind(container,resolve));
 assert.deepEqual(requested,[['a']]);assert.match(h.ui.html(opts),/PN 1149/);
 const failed=harness({pnBriefTopics:async()=>{throw Error('Network unavailable');}});
 Object.assign(failed.context,{OCWorkspace:h.context.OCWorkspace,requestAnimationFrame:cb=>cb()});
 failed.context.location.hash=h.context.location.hash;await failed.ui.ensure(opts);
 await new Promise(resolve=>failed.ui.bind(container,resolve));
 assert.match(failed.ui.html(opts),/Výběr se nepodařilo ověřit/);assert.doesNotMatch(failed.ui.html(opts),/0 odpovídajících PN/);
});

test('Briefing shows drafts scheduled for today independently of event ingestion',async()=>{
 const {context,ui}=harness({feed:async()=>({tables:{psp_cases:[{id:'psp:10:print:114',print_no:'114'}],psp_documents:[
  {id:'pn2648',case_id:'psp:10:print:114',document_kind:'written_amendment',category:'proposals',published_on:'2026-09-24'}
 ]}})});
 context.OCWorkspace=require('../app/workspace.js');context.PSPUtils.dateKey=()=> '2026-09-25';
 const session={id:'psp:plenary:10:39',institution:'PSP',period:10,event_type:'plénum',title:'39. schůze · navržený pořad',event_date:'2026-09-25',
  agenda_items:[{id:'a',print_no:300,title:'Novela zákoníku práce'},{id:'a-repeat',print_no:300,title:'Další bod pro stejný tisk'},
   {id:'b',print_no:301,title:'Zákon o platformové práci'},{id:'c',print_no:299,status:'removed',title:'Zrušený bod'}]};
 const opts={...options,view:'overview',workspace:{topics:()=>[],watched:()=>false,checked:()=>''},briefingEvents:[session]};
 await ui.ensure(opts);const html=ui.html(opts);
 assert.match(html,/ST 114/);assert.match(html,/Dnes na plénu/);
 const programme=html.split('Dnes na plénu')[1].split('Další jednání')[0];
 assert.match(programme,/ST 301 · Zákon o platformové práci/);assert.equal((programme.match(/ST 300/g)||[]).length,1);
 assert.doesNotMatch(programme,/Zrušený bod|Schváleno|Hlasováno/);
});

test('December 9 parliamentary events render in briefing, news and print history',async()=>{
 const tables=JSON.parse(fs.readFileSync('tests/fixtures/plenary-december9.json','utf8'));
 const h=harness({feed:async()=>({tables}),print:async()=>({...tables,detail_loaded:true})});
 h.context.OCWorkspace=require('../app/workspace.js');
 const utils=require('../app/core.js');
 h.context.PSPUtils={...utils,dateKey:()=> '2026-12-09',windowFor:(f,d,c)=>utils.windowFor(f,d,c,'2026-12-09')};
 const opts={...options,from:'2026-12-09',days:1,relevantOnly:true,view:'overview',
  workspace:{topics:()=>[],watched:()=>false,checked:()=>'',reportSize:()=>0,reported:()=>false}};
 await h.ui.ensure(opts);
 const brief=h.ui.html(opts);
 h.context.location.hash='#foundation/changes/development';await h.ui.ensure(opts);
 const news=h.ui.html(opts);
 for(const id of [300,301,285,199])for(const html of [brief,news])assert.match(html,new RegExp('ST '+id));
 assert.match(news,/Projednávání v plénu · první čtení/);
 assert.match(news,/Projednávání v plénu · třetí čtení/);
 assert.match(news,/Oficiální podklad/);
 h.context.location.hash='#foundation/print/psp%3A10%3Aprint%3A300?tab=timeline';await h.ui.ensure(opts);
 const detail=h.ui.html(opts);
 assert.match(detail,/Projednávání bodu ukončeno/);
 assert.match(detail,/89526/);
 assert.match(detail,/89527/);
});

function harness(overrides={}){
 const c={id:'c',print_no:'145',title:'Spotřebitelský úvěr',period:10,source_metadata:{lifecycle:{label:'Senát'}}};
 const data={psp_cases:[c],psp_documents:[{id:'d',case_id:'c',full_reference:'PN 1149',title:'Public source title',document_kind:'written_amendment',category:'proposals',published_on:'2026-09-24'}],psp_amendments:[{id:'a',case_id:'c',sd_no:'1149',document_id:'d',proposer:'Autor',source_metadata:{}}]};
 const utils=require('../app/core.js'),paths=[],context=vm.createContext({location:{hash:'#foundation/changes/overview'},URL,URLSearchParams,Date,Intl,console,
  PSPUtils:{...utils,windowFor:(f,d,c)=>utils.windowFor(f,d,c,'2026-09-25')},PSPProject:{project},PSPFoundation:M,
  PSPData:{create:()=>({feed:async()=>{paths.push('feed');return{tables:data,index:[c]}},print:async()=>{paths.push('print');return {...data,detail_loaded:true}},registry:async()=>{paths.push('registry');return data},...overrides})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),context);return {context,ui:context.PSPInformationUI.create(()=>{}),paths};
}

test('Visited sections reuse session models, expire safely and stop repeated failed refreshes',async()=>{
 const {ui,context,paths}=harness();let time=Date.now();context.Date=class extends Date{static now(){return time;}};
 const options={from:'2026-09-25',days:7};await ui.ensure(options);await ui.ensure(options);assert.equal(paths.length,1);
 context.location.hash='#foundation/changes/development';await ui.ensure(options);assert.equal(paths.length,1);
 time+=61000;await ui.ensure(options);assert.equal(paths.length,2);
 ui.reset();await ui.ensure(options);assert.equal(paths.length,3);
 let attempts=0;const failed=harness({feed:async()=>{attempts++;throw Object.assign(Error('402'),{status:402});}});
 await failed.ui.ensure(options);await failed.ui.ensure(options);assert.equal(attempts,1);assert.match(failed.ui.html(options),/HTTP 402/);
});

test('Detail preview stays truthful and replaces loading with an error if inventories fail',async()=>{
 let reject;const {ui,context}=harness({print:async(id,{onPreview})=>{onPreview({psp_cases:[{id:'c',print_no:'145',title:'Fixture title'}],detail_loaded:false});await new Promise((_,r)=>reject=r);}});
 context.location.hash='#foundation/print/c';const options={from:'2026-09-25',days:7};const pending=ui.ensure(options);await new Promise(setImmediate);
 assert.match(ui.html(options),/Fixture title/);assert.match(ui.html(options),/Počty a výsledky zatím nejsou načtené/);
 reject(Error('unavailable'));await pending;assert.doesNotMatch(ui.html(options),/Načítám dokumenty/);assert.match(ui.html(options),/nepodařilo/);
});

test('Stale view remains usable during refresh and an error never masquerades as current data',async()=>{
 let attempts=0,time=Date.now(),reject;
 const {ui,context}=harness({feed:async()=>{if(++attempts===1)return {tables:{psp_cases:[{id:'c',print_no:'1',title:'Known fixture'}]}};return new Promise((_,r)=>reject=r);}});
 context.Date=class extends Date{static now(){return time;}};
 context.location.hash='#foundation/changes/overview';const o={from:'2026-09-25',days:7};await ui.ensure(o);time+=61000;
 const pending=ui.ensure(o);await new Promise(setImmediate);assert.match(ui.html(o),/Obnovuji na pozadí/);
 reject(Error('network'));await pending;assert.match(ui.html(o),/nemusí být aktuální/);assert.match(ui.html(o),/Pohled uložený/);
 await ui.ensure(o);assert.equal(attempts,2);
});

test('Master feed and selected drawer begin independently',async()=>{
 let finish;const {ui,context,paths}=harness({feed:()=>new Promise(r=>finish=r)});context.location.hash='#foundation/changes/overview?case=c';
 const pending=ui.ensure({from:'2026-09-25',days:7});await new Promise(setImmediate);assert(paths.includes('print'));
 finish({tables:{psp_cases:[{id:'c',print_no:'145'}]}});await pending;
});
test('Reference dossier keeps seven functional routes and never copies illustrative facts',async()=>{
 const h=harness();h.context.location.hash='#foundation/print/c';await h.ui.ensure(options);
 const html=h.ui.html(options);
 for(const label of ['Harmonogram','Pozměňovací návrhy','Dokumenty','Usnesení','Související tisky','Legislativní vývoj'])assert(html.includes(label));
 assert.match(html,/oc-reference-heading/);assert.match(html,/Doručeno do PSP<\/dt><dd>Neověřeno/);
 assert.doesNotMatch(html,/European Accessibility|MPO|3\. 11\. 2026|infringement/);
 for(const tab of ['schedule','resolutions','related']){h.context.location.hash='#foundation/print/c?tab='+tab;assert.equal(h.context.PSPInformationUI.route().tab,tab);assert.doesNotMatch(h.ui.html(options),/undefined|NaN/);}
});

test('Reference r2 uses one metadata row, no inferred proposer, and phase links filter actual history',async()=>{
 const h=harness({print:async()=>({psp_cases:[{id:'c',title:'Vládní návrh zákona',source_metadata:{lifecycle:{label:'Výbory'}}}],psp_documents:[{id:'d',case_id:'c',category:'new_print',published_on:'2026-09-01'}],psp_parliamentary_events:[{id:'first',change_type:'lifecycle',lifecycle_stage:'first_reading',occurred_on:'2026-09-02',metadata:{summary:'Zahájeno první čtení.',evidence:{source_url:'https://www.psp.cz/sqw/historie.sqw?t=1'}}},{id:'second',change_type:'lifecycle',lifecycle_stage:'second_reading',occurred_on:'2026-09-03',metadata:{summary:'Zahájeno druhé čtení.',evidence:{source_url:'https://www.psp.cz/sqw/historie.sqw?t=1'}}}],psp_event_cases:[{event_id:'first',case_id:'c'},{event_id:'second',case_id:'c'}]})});
 h.context.location.hash='#foundation/print/c';await h.ui.ensure(options);const html=h.ui.html(options),facts=html.match(/<dl class="oc-reference-facts">([\s\S]*?)<\/dl>/)[1];
 assert.equal((facts.match(/<dt>/g)||[]).length,3);assert.match(facts,/Doručeno do PSP<\/dt><dd>Neověřeno/);assert.doesNotMatch(facts,/Vláda ČR|2026/);assert.doesNotMatch(html,/oc-case-facts|oc-eu-context/);
 assert.equal((html.match(/class="oc-step-link"/g)||[]).length,2);assert(html.indexOf('class="oc-process oc-process-compact"')<html.indexOf('<nav class="ia-tabs"'));
 h.context.location.hash='#foundation/print/c?tab=timeline&stage=first_reading';const history=h.ui.html(options).split('aria-label="Legislativní vývoj"')[1];assert.match(history,/Zahájeno první čtení/);assert.doesNotMatch(history,/Zahájeno druhé čtení/);assert.match(history,/Všechny fáze/);
});

test('Process strip requires source evidence and never infers completed earlier stages or PN outcomes',async()=>{
 const h=harness({print:async()=>({psp_cases:[{id:'c',title:'Návrh zákona',source_metadata:{lifecycle:{label:'2. čtení'}}}],psp_parliamentary_events:[{id:'e',body_id:'PSP',lifecycle_stage:'first_reading',change_type:'lifecycle',occurred_on:'2026-09-01',metadata:{summary:'Zahájeno první čtení.',evidence:{source_url:'https://www.psp.cz/sqw/historie.sqw?t=1'}}},{id:'bad',lifecycle_stage:'third_reading',change_type:'lifecycle',metadata:{summary:'Schváleno',evidence:{source_url:'https://example.com/'}}}],psp_event_cases:[{event_id:'e',case_id:'c'},{event_id:'bad',case_id:'c'}]})});
 h.context.location.hash='#foundation/print/c';await h.ui.ensure(options);const html=h.ui.html(options),strip=html.split('class="oc-process oc-process-compact"')[1].split('</section>')[0];
 assert.equal((strip.match(/class="is-recorded"/g)||[]).length,1);assert.equal((strip.match(/class="is-current"/g)||[]).length,1);
 assert.match(strip,/Doložený úkon/);assert.match(strip,/Možný další krok/);assert.doesNotMatch(strip,/Dokončeno|PN.*přijat|neproběhlo/);
});

test('Interpellations use their own recorded course and resolutions do not absorb opinions',async()=>{
 const h=harness({print:async()=>({psp_cases:[{id:'c',title:'Písemná interpelace',psp_type:'Interpelace'}],psp_documents:[{id:'r',case_id:'c',title:'Usnesení výboru',document_kind:'committee_resolution'},{id:'o',case_id:'c',title:'Stanovisko výboru',document_kind:'committee_opinion'}]})});
 h.context.location.hash='#foundation/print/c';await h.ui.ensure(options);assert.match(h.ui.html(options),/oc-process-state/);assert.doesNotMatch(h.ui.html(options),/oc-process-compact/);assert.doesNotMatch(h.ui.html(options),/oc-step-number/);
 h.context.location.hash='#foundation/print/c?tab=resolutions';const body=h.ui.html(options).split('aria-label="Usnesení"')[1];assert.match(body,/Usnesení výboru/);assert.doesNotMatch(body,/Stanovisko výboru/);
});

test('Briefing uses precise transition verbs without inferring publication or PN adoption',()=>{
 const {context}=harness(),label=context.PSPInformationUI.eventSummary;
 assert.equal(label({summary:'1. čtení · zahájeno · 1. čtení'}),'Zahájeno první čtení.');
 assert.equal(label({summary:'2. čtení · podrobná rozprava · ukončena'}),'Ukončena podrobná rozprava ve druhém čtení.');
 assert.equal(label({summary:'Sbírka zákonů · odeslán · KONEC'}),'Zákon odeslán k vyhlášení ve Sbírce zákonů.');
 assert.doesNotMatch(label({summary:'Sbírka zákonů · odeslán · KONEC'}),/byl vyhlášen|PN.*přijat/i);
 assert.equal(label({summary:'1. čtení · zamítnut · KONEC'}),'1. čtení · zamítnut · KONEC');
});

test('Reference ST 300, 301 and 67 use bounded source-derived names',()=>{
 const title=harness().context.PSPInformationUI.briefTitle;
 assert.equal(title({title:'Vládní návrh zákona, kterým se mění zákon č. 262/2006 Sb., zákoník práce, ve znění pozdějších předpisů a další zákony'}),'Zákoník práce');
 assert.equal(title({title:'Vládní návrh zákona o platformové práci'}),'Vládní návrh zákona o platformové práci');
 assert.equal(title({title:'Návrh poslanců Andreje Babiše, Karla Havlíčka a dalších na vydání zákona, kterým se mění zákon č. 283/2021 Sb., stavební zákon, ve znění pozdějších předpisů'}),'Stavební zákon');
 assert(title({title:'Úřední název '.repeat(80)}).length<=110);
});

test('Agenda groups only an identical official publication and preserves each date and identity',()=>{
 const group=harness().context.PSPInformationUI.agendaGroups;
 const rows=[{id:'a',title:'Mise',institution:'PSP',status:'scheduled',event_date:'2026-10-22',source_url:'https://public.psp.cz/zprava/22907'},{id:'b',title:'Mise',institution:'PSP',status:'scheduled',event_date:'2026-10-23',source_url:'https://public.psp.cz/zprava/22907'},{id:'g1',title:'Přijetí zástupce Gruzie',source_url:'https://public.psp.cz/zprava/22852'},{id:'g2',title:'Přijetí zástupce Gruzie',source_url:'https://public.psp.cz/zprava/22885'}];
 const before=JSON.stringify(rows),result=group(rows);assert.equal(result.length,3);assert.deepEqual(Array.from(result[0].occurrences,e=>e.id),['a','b']);assert.equal(JSON.stringify(rows),before);
 assert.equal(group([{...rows[0],room:'A'},{...rows[1],room:'B'}]).length,2);
 assert.equal(group([{...rows[0],source_url:null},{...rows[1],source_url:null}]).length,2);
});

test('Briefing agenda is day grouped and keyboard accessible; case cards belong to the left column',async()=>{
 const h=harness();await h.ui.ensure(options);
 const events=Array.from({length:5},(_,i)=>({id:'e'+i,institution:'PSP',event_date:'2026-09-'+(26+i),event_type:'výbor',title:'Jednání '+i,source_url:'https://www.psp.cz/sqw/hp.sqw?k=1'}));
 const html=h.ui.html({...options,events});assert.match(html,/Legislativní briefing/);assert.match(html,/Tisky v tomto období/);assert.doesNotMatch(html,/Sledované tisky/);
 assert.match(html,/class="oc-agenda-scroll" role="region"[^>]*tabindex="0"/);assert.equal((html.match(/class="oc-agenda-day /g)||[]).length,5);
 assert(html.indexOf('Tisky v tomto období')<html.indexOf('<aside class="oc-brief-agenda"'));assert.match(html,/Otevřít celý kalendář/);assert.match(html,/oc-agenda-day-extra/);
 const css=fs.readFileSync('app/foundation/information.css','utf8');assert.match(css,/max-height:clamp\(240px,55dvh,520px\);overflow-y:auto/);assert.match(css,/@media\(max-width:900px\)[\s\S]*\.oc-agenda-scroll\{max-height:none;overflow:visible/);
});

test('Topics use stable bounded chips; no numeric client-impact score is added to briefing',async()=>{
 const topics=['Mobilita','Platformová práce','Online obchod a výrobky','Nápoje a věková omezení','Platby a finanční infrastruktura'];
 const tables={psp_cases:[{id:'c',print_no:'300',title:'Zákoník práce',source_metadata:{relevance:{score:9,state:'relevant',topics}}}],psp_parliamentary_events:[{id:'e',change_type:'lifecycle',occurred_on:'2026-09-24',metadata:{summary:'1. čtení · zahájeno · 1. čtení'}}],psp_event_cases:[{case_id:'c',event_id:'e'}]};
 const h=harness({feed:async()=>({tables})});await h.ui.ensure(options);const html=h.ui.html(options),card=html.split('oc-feed-card">')[1].split('</article>')[0];
 assert.match(card,/\+2 další/);assert.equal((card.split('<details>')[0].match(/class="oc-topic"/g)||[]).length,3);assert.doesNotMatch(card,/9\/10|dopad na klienta/);
 assert.match(card,/Zahájeno první čtení/);assert(!card.includes('1. čtení · zahájeno · 1. čtení')||card.indexOf('1. čtení · zahájeno')>card.indexOf('Podrobnosti a důkazy'));
});

test('Release feed prioritizes evidenced actions, deduplicates PN publication and preserves dates and evidence',()=>{
 const pn={id:'d',document_kind:'written_amendment',case_id:'321',display_date:'2026-10-15',date_basis:'published'},e={id:'e',change_type:'document_publication',document_ids:['d']},vote={id:'v',change_type:'vote',evidence:{source_url:'https://www.psp.cz/'}};
 const view={cases:new Map([['321',{documents:[pn],score:6}],['83',{documents:[],score:0}]]),cards:[{case_id:'321',date:'2026-10-15',date_basis:'published',events:[e]},{case_id:'83',date:'2026-10-14',date_basis:'occurred',events:[vote]}],publications:[{visible:[pn]}]};
 const before=JSON.stringify(view.cards);let rows=M.workFeed(view);assert.equal(rows.length,2);assert.equal(rows[0].case_id,'83');assert.equal(rows[1].documents.length,1);assert.equal(rows[1].events[0],e);
 rows=M.workFeed(view,view,'chronological');assert.equal(rows[0].case_id,'321');assert.equal(rows[0].date_basis,'published');assert.equal(JSON.stringify(view.cards),before);
});

test('Registry searches ST, SD, topic and proposer over existing metadata',()=>{
 const c={id:'98',print_no:'98',title:'Daňová spolupráce',topics:['Daně'],amendments:[{sd_no:'2042',proposer:'Autor Novák'}]};
 for(const search of ['ST 98','SD 2042','Daně','Novák','Daňová'])assert.equal(M.registry([c],{search}).length,1);
 assert.equal(M.registry([c],{search:'2012'}).length,0);
});

test('Late discovery of a dated old action does not displace a newly published PN in the work feed',()=>{
 const view={cases:new Map([['83',{documents:[]}],['98',{documents:[]}]]),cards:[{case_id:'83',date:'2026-10-20',date_basis:'detected',events:[{id:'old',change_type:'lifecycle',occurred_on:'2026-09-23'}]}],publications:[{visible:[{id:'pn',case_id:'98',document_kind:'written_amendment',display_date:'2026-10-19',published_on:'2026-10-19',date_basis:'published'}]}]};
 assert.equal(M.workFeed(view)[0].case_id,'98');assert.equal(M.workFeed(view,view,'chronological')[0].case_id,'83');
});

test('ST 98 incomplete PN stays visible, with a full-page deep link and honest fallback',async()=>{
 const tables={psp_cases:[{id:'c',print_no:'98'}],psp_documents:[{id:'d',case_id:'c',full_reference:'SD 2042',title:'Oficiální název PN',document_kind:'written_amendment',category:'proposals',published_on:'2026-09-24',source_metadata:{source_url:'https://www.psp.cz/'}}],psp_amendments:[{id:'a',case_id:'c',document_id:'d',sd_no:'2042',proposer:'Autor'}]};
 const h=harness({feed:async()=>({tables})});await h.ui.ensure(options);const html=h.ui.html(options);
 assert.match(html,/SD 2042/);assert.match(html,/věcné shrnutí není doloženo/);assert.match(html,/#foundation\/print\/c[^\"]*tab=pn[^\"]*pn=a/);assert.doesNotMatch(html,/case=c/);
});

test('ST 320 coverage does not turn a read main version into complete annex coverage',async()=>{
 const tables={psp_cases:[{id:'c',print_no:'320',source_metadata:{lifecycle:{label:'Vláda'}}}],psp_documents:[{id:'d',case_id:'c',category:'new_print',title:'Ústavní návrh',source_metadata:{formats:[{label:'main.pdf',url:'main'},{label:'annex.docx',url:'annex'}]}}],psp_document_versions:[{id:'v',document_id:'d',extraction_state:'read',metadata:{source_url:'main'}}]};
 const h=harness({print:async()=>tables});h.context.location.hash='#foundation/print/c?tab=documents';await h.ui.ensure(options);assert.match(h.ui.html(options),/Přečtena pouze část dokumentu/);
});

test('Calendar return parameters survive a dossier deep link and unsafe returns are rejected',async()=>{
 const h=harness();h.context.location.hash='#foundation/print/c?return='+encodeURIComponent('#calendar?from=2026-09-25&days=14&group=expert');await h.ui.ensure(options);assert.match(h.ui.html(options),/href="#calendar\?from=2026-09-25&amp;days=14&amp;group=expert"/);
});

test('Registry distinguishes unassessed annexes, assessed no-match and non-legislative material',async()=>{
 const tables={psp_cases:[
  {id:'pending',print_no:'341',psp_type:'Písemná interpelace',processing_scope:'active'},
  {id:'none',print_no:'340',processing_scope:'active'},
  {id:'outside',print_no:'1',processing_scope:'metadata_only'}],
  psp_documents:[{id:'p',case_id:'pending',source_metadata:{formats:[{label:'main.pdf',url:'main'},{label:'annex.pdf',url:'annex'}]}},{id:'n',case_id:'none'}],
  psp_document_versions:[{id:'pv',document_id:'p',extraction_state:'read',metadata:{source_url:'main'}},{id:'nv',document_id:'n',extraction_state:'read',metadata:{relevance:{state:'evaluated_without_match',score:0}}}]};
 const h=harness({registry:async()=>tables});h.context.location.hash='#foundation/prints';await h.ui.ensure(options);const html=h.ui.html(options);
 assert.match(html,/Písemná interpelace/);assert.match(html,/Neúplný obsah; témata dosud nevyhodnocena/);
 assert.match(html,/Dosud nevyhodnoceno/);assert.match(html,/Vyhodnoceno bez tematické shody/);
 assert.match(html,/Pouze evidence mimo aktivní monitoring/);assert(!html.includes('Bez doložené vysoké relevance'));
 const cases=project(tables).cases;
 assert.equal(cases[0].relevance.state,'unevaluated');assert.equal(cases[0].relevance.partial,true);
 assert.equal(cases[1].relevance.state,'evaluated_without_match');assert.equal(cases[1].relevance.partial,false);
});

test('Phase counts separate verified parts, unverified outcomes and documented undecided state',()=>{
 const evidence={source_url:'https://www.psp.cz/sqw/hlasy.sqw?g=1'};
 const c={amendments:[
  {outcomes:[{venue:'committee',state:'committee_recommends_adopt',link_state:'verified',evidence},{venue:'plenary',state:'rejected',link_state:'verified',evidence}]},
  {outcomes:[{venue:'plenary',state:'adopted',link_state:'unverified',evidence:{}}]},
  {result_checks:{plenary:{state:'NOT YET DECIDED'}}},
  {outcomes:[{venue:'plenary',state:'adopted',label:'A',link_state:'verified',evidence},{venue:'plenary',state:'rejected',label:'B',link_state:'verified',evidence:{source_url:'https://www.psp.cz/sqw/hlasy.sqw?g=2'}}]}]};
 assert.deepEqual(M.phaseCounts(c,'plenary'),{counts:{adopted:0,rejected:0,unvotable:0,withdrawn:0,not_voted:0,mixed:1,partial_adopted:0,partial_rejected:0,partial_other:0,unknown_scope:1},verified:2,unverified:1,undecided:1,total:4,certified:0});
 assert.equal(M.phaseCounts(c,'committee').counts.committee_recommends_adopt,1);
 assert.equal(M.phaseCounts(c,'committee').verified,1);
});

test('Registry retains positive evidence while explicitly marking incomplete assessment',()=>{
 const tables={psp_cases:[{id:'c'}],psp_documents:[{id:'d',case_id:'c'},{id:'missing',case_id:'c'}],psp_document_versions:[{id:'v',document_id:'d',extraction_state:'read',metadata:{relevance:{state:'relevant',score:9,topics:['Platformová práce']}}}]};
 const c=project(tables).cases[0];assert.equal(c.relevance.state,'relevant');assert.equal(c.relevance.score,9);assert.equal(c.relevance.partial,true);assert.deepEqual(c.topics,['Platformová práce']);
});

test('Work briefing separates upcoming meetings, evidenced changes and complete publication inventory',async()=>{
 const h=harness();await h.ui.ensure(options);
 const events=[{id:'later',institution:'PSP',event_date:'2026-09-27',event_time:'14:00',title:'Pozdější jednání',agenda_items:[]},{id:'early',institution:'PSP',event_date:'2026-09-26',event_time:'08:00',title:'Dřívější jednání',agenda_items:[]}];
 const html=h.ui.html({...options,events});
 assert.match(html,/oc-brief-lead/);assert.match(html,/oc-brief-agenda/);assert.match(html,/oc-brief-cases/);
 assert(html.indexOf('Dřívější jednání')<html.indexOf('Pozdější jednání'));
 assert.match(html,/Všechny podklady podle typu/);assert.match(html,/category=proposals.*mode=all/);
 const failed=h.ui.html({...options,events,loadError:'network'});assert.match(failed,/Kalendář se nepodařilo/);assert.match(failed,/PN 1149/);
 assert.doesNotMatch(failed,/Dřívější jednání/);
});

test('Briefing groups events without hiding unknowns or empty group headings',async()=>{
 const h=harness();await h.ui.ensure(options);
 const events=['výbor','seminář','event'].map((event_type,i)=>({id:'group'+i,institution:'PSP',event_date:'2026-09-26',event_time:'10:00',event_type,title:'Událost '+i,agenda_items:[]}));
 const html=h.ui.html({...options,events});
 for(const title of ['Parlamentní jednání','Odborné a doprovodné akce','Další události · typ neupřesněn','Událost 0','Událost 1','Událost 2'])assert(html.includes(title));
 const single=h.ui.html({...options,events:events.slice(0,1)});assert(!single.includes('Odborné a doprovodné akce'));assert(!single.includes('Další události · typ neupřesněn'));
});

test('Briefing labels late observations truthfully and links documents and programme to official sources',async()=>{
 const source='https://www.psp.cz/sqw/text/orig2.sqw?idd=1';
 const tables={psp_cases:[{id:'c',print_no:'98'}],psp_documents:[{id:'d',case_id:'c',full_reference:'SD 2042',category:'proposals',published_on:'2026-09-10',first_detected_at:'2026-09-24T12:00:00Z',source_metadata:{source_url:source}}],
  psp_parliamentary_events:[{id:'e',change_type:'lifecycle',occurred_on:'2026-09-10',first_detected_at:'2026-09-24T12:00:00Z',metadata:{summary:'Doručeno',evidence:{source_url:source}}}],psp_event_cases:[{event_id:'e',case_id:'c'}]};
 const h=harness({feed:async()=>({tables})});h.context.location.hash='#foundation/changes/overview?history=1';await h.ui.ensure(options);
 const html=h.ui.html({...options,events:[{id:'calendar',institution:'PSP',event_date:'2026-09-26',event_type:'výbor',title:'Výbor',source_url:source}]});
 assert.match(html,/Zjištěno 24\. 9\. 2026/);assert.match(html,/Úkon 10\. 9\. · Zjištěno 24\. 9\./);
 assert.match(html,/Zveřejněno 10\. 9\. 2026/);assert.doesNotMatch(html,/datum zjištění není datem úkonu/);
 assert.match(html,/Dokument PSP/);assert.match(html,/Oficiální program/);
 assert.match(html,/tab=documents.*doc=d/);assert.match(html,/tab=timeline.*event=e/);
 assert.doesNotMatch(html,/>Úkon 24\. 9\. 2026</);
});

test('Changes lead with the evidenced action, distinguish discovery date and expose the official source',async()=>{
 const tables={psp_cases:[{id:'c',print_no:'83',title:'Zákon o silničním provozu'}],psp_parliamentary_events:[{id:'e',body_id:'PSP',change_type:'lifecycle',occurred_on:'2026-09-22',first_detected_at:'2026-09-25T12:00:00Z',metadata:{summary:'Návrh byl doručen Senátu',evidence:{source_url:'https://www.psp.cz/sqw/historie.sqw?o=10&t=83'}}}],psp_event_cases:[{case_id:'c',event_id:'e'}]};
 const h=harness({feed:async()=>({tables})});h.context.location.hash='#foundation/changes/development?history=1';await h.ui.ensure(options);const html=h.ui.html(options);
 assert.match(html,/Úkon 22\. 9\. 2026/);assert.match(html,/Zjištěno 25\. 9\. 2026/);assert.match(html,/Oficiální podklad/);
 assert(html.indexOf('Zákon o silničním provozu')<html.indexOf('Návrh byl doručen Senátu'));assert.match(html,/Úplná chronologická evidence/);
});

test('Document directory collapses groups without removing inventory or version disclosures',async()=>{
 const h=harness();h.context.location.hash='#foundation/print/c?tab=documents';await h.ui.ensure(options);const html=h.ui.html(options);
 assert.match(html,/<details class="oc-document-group"/);assert.match(html,/data-doc-group="Písemné pozměňovací návrhy"/);
 assert.match(html,/PN 1149/);assert.match(html,/Public source title/);assert.match(html,/oc-document-items/);
});
test('Real tabs render one view and reuse the same loaded case',async()=>{
 const {ui,context,paths}=harness();context.location.hash='#foundation/print/c?tab=overview';await ui.ensure(options);
 let html=ui.html(options);assert.match(html,/oc-stage-pill">v Senátu/);assert.doesNotMatch(html,/ia-pn-row|data-section|scrollIntoView/);
 context.location.hash='#foundation/print/c?tab=pn';assert.equal(await ui.ensure(options),false);html=ui.html(options);assert.match(html,/PN 1149/);assert.doesNotMatch(html,/Co je to za návrh/);
 context.location.hash='#foundation/print/c?tab=pn&pn=a';html=ui.html(options);assert.match(html,/neověřen/);assert.match(html,/Public source title/);
 context.location.hash='#foundation/print/c?tab=votes';html=ui.html(options);assert.match(html,/nejsou doložená hlasování/);assert.doesNotMatch(html,/ia-pn-row/);assert.deepEqual(paths,['print']);
});
test('Total drilldown is complete despite relevance/search and preserves the selected interval',async()=>{
 const {ui,context}=harness();await ui.ensure(options);const html=ui.html(options);assert.match(html,/category=proposals.*mode=all/);assert.match(html,/from=2026-09-25.*days=7/);
 context.location.hash='#foundation/changes/publications?category=proposals&mode=all';const all=ui.html({...options,search:'no match',relevantOnly:true});assert.match(all,/PN 1149/);assert.match(all,/úplný seznam bez filtru relevance a hledání/);
});
test('Registry is independent of lookback and links to canonical cases',async()=>{
 const {ui,context,paths}=harness();context.location.hash='#foundation/prints';await ui.ensure(options);assert.deepEqual(paths,['registry']);assert.match(ui.html(options),/Spotřebitelský úvěr/);assert.match(ui.html(options),/#foundation\/print\/c/);
});
test('Registry total explicitly clears search and relevance in its address',async()=>{
 const {ui,context}=harness();context.location.hash='#foundation/prints';await ui.ensure(options);
 const html=ui.html({...options,search:'no match',relevantOnly:true});assert.match(html,/q=&amp;relevant=0/);
});

test('Information view rejects stale data after logout and presents retry on read failure',async()=>{
 let resolve;const pending=new Promise(r=>resolve=r),h=harness({feed:()=>pending});
 const work=h.ui.ensure(options);h.ui.reset();resolve({tables:{psp_cases:[{id:'private',title:'Old private case'}]}});
 assert.equal(await work,false);assert.doesNotMatch(h.ui.html(options),/Old private case/);
 const failed=harness({feed:async()=>{throw Error('HTTP 503')}});await failed.ui.ensure(options);
 const html=failed.ui.html(options);assert.match(html,/data-ia-retry/);assert.doesNotMatch(html,/HTTP 503|fixtures/);
});

test('Print return links accept only internal list routes',async()=>{
 const {ui,context}=harness();context.location.hash='#foundation/print/c?return=javascript%3Aalert(1)';await ui.ensure(options);
 assert.doesNotMatch(ui.html(options),/javascript:|alert\(1\)/);
 context.location.hash='#foundation/print/c?return='+encodeURIComponent('#foundation/prints?q=145');
 assert.match(ui.html(options),/href="#foundation\/prints\?q=145"/);
});
test('Inline counts separate individual PN from aggregate proposals without losing documents',async()=>{
 const c={id:'c',print_no:'145',title:'Credit'};const docs=[{id:'a',case_id:'c',category:'proposals',document_kind:'written_amendment',full_reference:'PN 1',published_on:'2026-09-24'},{id:'b',case_id:'c',category:'proposals',document_kind:'print_document',full_reference:'145/2',title:'Souhrn návrhů',published_on:'2026-09-24'}];
 const {ui,context}=harness({feed:async()=>({tables:{psp_cases:[c],psp_documents:docs}})});await ui.ensure(options);
 const html=ui.html(options);assert.match(html,/<span>Individuální PN<\/span> <small>1/);assert.match(html,/<span>Další dokumenty<\/span> <small>1/);assert.match(html,/changes\/overview.*inventory=1/);
 context.location.hash='#foundation/changes/overview?inventory=1&category=proposals&mode=all';let list=ui.html(options);assert.match(list,/PN 1/);assert.doesNotMatch(list,/Souhrn návrhů/);
 context.location.hash='#foundation/changes/overview?inventory=1&category=other&mode=all';list=ui.html(options);assert.match(list,/Souhrn návrhů/);
});
test('Workspace detail retains inventory, four main views and legacy voting links and the same cached case',async()=>{
 const {ui,context,paths}=harness();context.location.hash='#foundation/changes/overview?inventory=1&category=proposals&mode=all';await ui.ensure(options);
 context.location.hash+='&case=c&tab=pn&pn=a';await ui.ensure(options);let html=ui.html(options);
 assert.match(html,/ia-workspace is-open/);assert.match(html,/ia-master/);assert.match(html,/ia-drawer/);assert.match(html,/PN 1149/);assert.match(html,/neověřen/);assert.doesNotMatch(html,/ia-pn-row/);
 context.location.hash=context.location.hash.replace('tab=pn&pn=a','tab=documents');assert.equal(await ui.ensure(options),false);html=ui.html(options);assert.match(html,/Dokumenty a zdroje/);assert.doesNotMatch(html,/ia-pn-detail/);
 context.location.hash='#foundation/changes/overview?inventory=1&category=proposals&mode=all';assert.doesNotMatch(ui.html(options),/Načítám|ia-drawer/);await ui.ensure(options);assert.doesNotMatch(ui.html(options),/ia-drawer/);assert.deepEqual(paths,['feed','print']);
 context.location.hash='#foundation/print/c?tab=pn';await ui.ensure(options);assert.doesNotMatch(ui.html(options),/ia-drawer/);assert.deepEqual(paths,['feed','print']);
});
test('Failed drawer read does not replace the complete master inventory with an empty state',async()=>{
 const {ui,context}=harness({print:async()=>{throw Error('HTTP 503')}});await ui.ensure(options);
 context.location.hash='#foundation/changes/overview?inventory=1&category=proposals&mode=all&case=c';await ui.ensure(options);
 const html=ui.html(options);assert.match(html,/PN 1149/);assert.match(html,/data-ia-retry/);assert.match(html,/ia-drawer/);
});
test('Agenda disclosure preserves complete official text and separates time, heading and excerpt',()=>{
 const U=require('../app/core.js');const item={title:'II. 08:45–10:15 | ODBORNÉ PREZENTACE A EXPERTNÍ PANEL Odborná vystoupení: • Prof. JUDr. Milan Damohorský, DrSc., univerzita • Prof. Ing. Martin Hanel, Ph.D., univerzita • Další řečník, instituce'};
 const out=U.agendaDisclosure(item);assert.equal(out.time,'08:45–10:15');assert.equal(out.heading,'ODBORNÉ PREZENTACE A EXPERTNÍ PANEL');assert.match(out.excerpt,/Milan Damohorský/);assert.match(out.excerpt,/Martin Hanel/);assert(!out.excerpt.includes('instituce'));assert.equal(out.original,item.title);
 assert.equal(U.agendaDisclosure({title:'Projednání tisku 145'}).heading,'Projednání tisku 145');
});

test('Agenda block subtitle remains visible rather than being mistaken for metadata',()=>{const {agendaDisclosure}=require('../app/core.js');assert.equal(agendaDisclosure({title:'III. 10:15–11:40 | POLITICKÝ PANEL: Voda pro Česko – jak připravit zemi na sucho • Ing. Martin Šebestyán, ministr'}).heading,'POLITICKÝ PANEL: Voda pro Česko – jak připravit zemi na sucho');});

test('Invitation times preserve exact, approximate and relative source wording',()=>{
 const {eventTime}=require('../app/core.js');
 const relative={event_time:null,raw:{calendar_text:'č. 21 (14. října 2026, po skončení dopoledního jednání PS)'}};
 assert.equal(eventTime(relative),'po skončení dopoledního jednání PS');
 const approximate={event_time:'14:10:00',raw:{calendar_text:'č. 5 (14. října 2026, 10min po začátku polední pauzy/cca 14:10 hodin)'}};
 assert.equal(eventTime(approximate),'10min po začátku polední pauzy/cca 14:10 hodin');
 assert.equal(eventTime({raw:{daily_context:'č. 5 (14. října 2026, cca 14:10)'}}),'cca 14:10');
 assert.equal(eventTime({event_time:'14:00:00',raw:{invitation_times:[{start:'14:00',end:'15:00'}]}}),'14:00–15:00');
 assert.equal(eventTime({raw:{calendar_text:'č. 5 (14. října 2026)',invitation_times:[{start:'',end:'15:00'}]},title:'po skončení schůze'}),'');
 assert.equal(relative.event_time,null);
});

test('Open Chamber registry filters real phases and preserves unknown cases',()=>{
 const cases=[{id:'a',print_no:'67',title:'Návrh A',topics:['Mobilita'],score:9,lifecycle_detail:{label:'Senát'}},{id:'b',print_no:'83',title:'Návrh B',topics:[],score:0}];
 assert.deepEqual(M.registry(cases,{phase:'Senát'}).map(c=>c.id),['a']);
 assert.deepEqual(M.registry(cases,{search:'83'}).map(c=>c.id),['b']);
 assert.equal(M.registry(cases,{relevance:'high'}).length,1);assert.equal(M.registry(cases).length,2);
});
test('Open Chamber groups all documents and retains source links and older vote URLs',async()=>{
 const documents=[['original','new_print','print_document'],['pn','proposals','written_amendment'],['summary','proposals','print_document'],['committee','positions','print_document'],['transcript','other','transcript'],['other','other','unknown']].map(([id,category,document_kind])=>({id,case_id:'c',category,document_kind,title:id==='committee'?'Usnesení výboru':id,source_metadata:{document_url:'https://www.psp.cz/'+id}}));
 const h=harness({print:async()=>({psp_cases:[{id:'c',print_no:'67'}],psp_documents:documents})});h.context.location.hash='#foundation/print/c?tab=documents';await h.ui.ensure(options);const html=h.ui.html(options);
 for(const d of documents)assert(html.includes('https://www.psp.cz/'+d.id));
 for(const label of ['Původní tisk','Souhrny a další návrhy','Výborová stanoviska','Stenozáznamy','Písemné pozměňovací návrhy','Další dokumenty'])assert(html.includes(label));
 assert.equal((html.match(/<nav class="ia-tabs"[^>]*>(.*?)<\/nav>/s)[1].match(/<a /g)||[]).length,7);
});
test('Open Chamber retains 152 PN with separate committee and plenary checks',async()=>{
 const pn=Array.from({length:152},(_,i)=>({id:'a'+i,case_id:'c',sd_no:String(i+1),source_metadata:{result_checks:{committee:{state:'VERIFIED RESULT'},plenary:{state:'REVIEW REQUIRED'}}}}));
 const h=harness({print:async()=>({psp_cases:[{id:'c',print_no:'67'}],psp_amendments:pn})});h.context.location.hash='#foundation/print/c?tab=pn';await h.ui.ensure(options);const html=h.ui.html(options);
 assert.match(html,/152 PN celkem/);assert.match(html,/Doložený výsledek/);assert.match(html,/Vyžaduje kontrolu/);assert.match(html,/VÝBOR/);assert.match(html,/PLÉNUM/);assert.equal(M.pnList({amendments:pn},{limit:200}).visible.length,152);
});

test('ST83 acceptance keeps adoption, uncertain PN and non-votability distinct',async()=>{
 const pn=[['1010','VERIFIED RESULT','adopted'],['1040','PENDING PROCESSING',null],['1437','VERIFIED RESULT','unvotable']].map(([sd,state,outcome])=>({id:sd,case_id:'c',sd_no:sd,source_metadata:{result_checks:{plenary:{state}},outcomes:outcome?[{venue:'plenary',state:outcome,link_state:'verified',evidence:{vote_url:'https://www.psp.cz/sqw/hlasy.sqw?g=17'}}]:[]}}));
 const h=harness({print:async()=>({psp_cases:[{id:'c',print_no:'83'}],psp_amendments:pn})});
 for(const sd of ['1010','1040','1437']){h.context.location.hash='#foundation/print/c?tab=pn&pn='+sd;await h.ui.ensure(options);const html=h.ui.html(options).split('class="ia-panel ia-pn-detail"')[1];
  if(sd==='1010')assert.match(html,/Přijato/);
  if(sd==='1040'){assert.match(html,/Čeká na zpracování/);assert.doesNotMatch(html,/>Přijato<|>Zamítnuto</);}
  if(sd==='1437'){assert.match(html,/Nehlasovatelné/);assert.match(html,/nejde o zamítnutí/);}
 }
 h.context.location.hash='#foundation/print/c?tab=pn';await h.ui.ensure(options);const overview=h.ui.html(options);
 assert.match(overview,/PN a výsledky PSP fáze/);assert.match(overview,/Výborová doporučení/);
 assert.match(overview,/Plénum PSP — individuální PN/);assert.match(overview,/<strong>2<\/strong> Neověřený rozsah hlasování/);
 assert.doesNotMatch(overview,/<strong>1<\/strong> Nehlasovatelné/);assert.match(overview,/<strong>1<\/strong> Bez samostatného výsledkového záznamu/);
 assert.match(overview,/Celý legislativní průběh a hlasování/);assert.match(overview,/>Důkaz/);
});

test('Document grouping never presents a government position as a committee decision',()=>{
 assert.equal(M.documentGroup({category:'positions',title:'Stanovisko vlády k návrhu zákona'}),'Stanoviska vlády');
 assert.equal(M.documentGroup({category:'positions',title:'Stanovisko k návrhu'}),'Další stanoviska a usnesení');
});

test('Exact ST numbers, one-digit prefixes and SD identities have predictable search results',()=>{
 const cases=[83,283,231,183,173,167,90,8,80,81,82].map(n=>({id:'c'+n,print_no:String(n),title:'Návrh '+n,topics:[],amendments:n===83?[{sd_no:'1167',proposer:'Předkladatel'}]:[]}));
 assert.deepEqual(M.registry(cases,{search:'83'}).map(c=>c.print_no),['83']);
 assert.deepEqual(M.registry(cases,{search:'ST 83'}).map(c=>c.print_no),['83']);
 assert.deepEqual(M.registry(cases,{search:'8'}).map(c=>c.print_no),['8','80','81','82','83']);
 assert.deepEqual(M.registry(cases,{search:'SD 1167'}).map(c=>c.print_no),['83']);
 assert.deepEqual(M.registry(cases,{search:'1167'}).map(c=>c.print_no),['83']);
});

test('Name matches precede topic matches and Czech text can be searched without accents',()=>{
 const cases=[{id:'topic',print_no:'341',title:'Zákon o dopravě',topics:['Platformy'],amendments:[]},{id:'name',print_no:'300',title:'Platformy a platformová práce',topics:[],amendments:[]}];
 assert.deepEqual(M.registry(cases,{search:'platformy'}).map(c=>c.id),['name','topic']);
 assert.deepEqual(M.registry(cases,{search:'zakon doprave'}).map(c=>c.id),['topic']);
});

test('A committee resolution concerning a government bill is not a government position',()=>{
 assert.equal(M.documentGroup({category:'positions',title:'Usnesení výboru k vládnímu návrhu zákona'}),'Výborová stanoviska a usnesení');
 assert.equal(M.documentGroup({document_kind:'committee_resolution',title:'Usnesení HV'}),'Výborová stanoviska a usnesení');
});

test('PN content filter retains source identity, author and empty processing state',async()=>{
 const source='https://www.psp.cz/sqw/text/orig2.sqw?idd=1';
 const tables={psp_cases:[{id:'c',print_no:'321'}],psp_documents:[{id:'pn',case_id:'c',document_kind:'written_amendment',category:'proposals',full_reference:'SD 2013',published_on:'2026-09-24',source_metadata:{source_url:source}},{id:'other',case_id:'c',category:'other',full_reference:'321/1',published_on:'2026-09-24'}],psp_amendments:[{id:'a',case_id:'c',document_id:'pn',sd_no:'2013',proposer:'Autorka'}]};
 const h=harness({feed:async()=>({tables})});h.context.location.hash='#foundation/changes/overview?content=pn';await h.ui.ensure(options);const html=h.ui.html(options);
 assert.match(html,/SD 2013/);assert.match(html,/Autorka/);assert.match(html,/Obsah čeká na zpracování/);assert.match(html,/idd=1/);
 assert.doesNotMatch(html,/doc=other/);
});

test('Local review uses the real data adapter and views, and cannot write or request production',async()=>{
 const store=new Map(),context=vm.createContext({URL,URLSearchParams,Date,Intl,Response,console,
  location:{origin:'http://127.0.0.1:8766',href:'http://127.0.0.1:8766/review/',hash:''},
  localStorage:{getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)},
  document:{addEventListener:()=>{}},addEventListener:()=>{},fetch:()=>{throw Error('Unexpected network');},
  PSPUtils:require('../app/core.js'),PSPProject:{project},PSPFoundation:M,PSPRelevance:require('../app/relevance-ui.js')});
 context.window=context;
 vm.runInContext(fs.readFileSync('tests/fixtures/ui-review.js','utf8'),context);
 vm.runInContext(fs.readFileSync('app/foundation/data.js','utf8'),context);
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),context);
 const read=async path=>(await context.fetch(context.location.origin+'/fixture-api'+path)).json();
 const ui=context.PSPInformationUI.create(read),opts={...options,from:'2026-10-27',days:7};
 await ui.ensure(opts);assert.match(ui.html(opts),/Co se změnilo/);
 context.location.hash='#foundation/prints';await ui.ensure(opts);
 assert.match(ui.html({...opts,search:'83'}),/oc-registry-number/);
 for(const no of [321,83,115,98,320])for(const tab of ['overview','timeline','pn','documents']){
  context.location.hash='#foundation/print/c'+no+'?tab='+tab;await ui.ensure(opts);
  const html=ui.html(opts);assert.match(html,new RegExp('>ST '+no+'<'));assert.doesNotMatch(html,/Načítám produkční data|Data se nepodařilo načíst/);
 }
 await assert.rejects(context.fetch('https://example.com/'),/External requests/);
 await assert.rejects(context.fetch('http://127.0.0.1:8766/fixture-api/rest/v1/psp_cases',{method:'POST'}),/read-only/);
});

test('Identical source extracts do not suggest duplicate PN identities',async()=>{
 const docs=['1417','1418','1422'].map(sd=>({id:'d'+sd,case_id:'c',source_metadata:{}}));
 const versions=docs.map(d=>({id:'v'+d.id,document_id:d.id,extraction_state:'read',metadata:{summary:{state:'verified_extract',text:'Stejný obecný výňatek autora.',source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'}}}));
 const pn=docs.map(d=>({id:d.id,document_id:d.id,case_id:'c',sd_no:d.id.slice(1),source_metadata:{}}));
 const h=harness({print:async()=>({psp_cases:[{id:'c',print_no:'115'}],psp_documents:docs,psp_document_versions:versions,psp_amendments:pn})});
 h.context.location.hash='#foundation/print/c?tab=pn';await h.ui.ensure(options);const html=h.ui.html(options);
 for(const sd of ['1417','1418','1422'])assert.match(html,new RegExp('PN '+sd));
 assert.doesNotMatch(html,/Stejný obecný výňatek autora/);
 assert.match(html,/Věcné shrnutí zatím nedoloženo/);
});

test('Briefing and News keep authorized observations distinct from confirmed publications and filing',async()=>{
 const type='psp:10:print:',id=type+'114',source_url='https://www.psp.cz/sqw/historie.sqw?o=10&t=114',date='2026-12-09T10:00:00Z';
 const c={id,period:10,print_no:'114',title:'Věcný název'};
 const db={psp_cases:[c],psp_documents:[]};
 const doc={id:'d',case_id:id,full_reference:'114/5',document_kind:'print_document',title:'Doložená publikace',category:'other',published_at:date,source_metadata:{source_url}};
 const index=[c,{id:type+'384',period:10,print_no:'384',title:'Název doložený v rejstříku'}];
 const h=harness({feed:async()=>({tables:db,index}),publicationSignals:async()=>({finished_at:date,status:'partial',signals:[
  {id:type+'114/5',kind:'rss',print_no:'114',reference:'114/5',date,source_url},
  {id:type+'384/0',kind:'rss',print_no:'384',reference:'384/0',date,source_url},
  {id:'psp:10:sd:2675',kind:'archive',print_no:'301',reference:'SD 2675',date,source_url:'https://www.psp.cz/eknih/cdrom/opendata/sd.zip'}
 ]})});
 const utils=require('../app/core.js');
 Object.assign(h.context,{OCWorkspace:require('../app/workspace.js'),PSPUtils:{...utils,dateKey:()=> '2026-12-10',windowFor:(f,d,c)=>utils.windowFor(f,d,c,'2026-12-10')}});
 const opts={...options,from:'2026-12-10',days:7,type:'all',workspace:{topics:()=>[],watched:()=>false,checked:()=>'',reportSize:()=>0,reported:()=>false}};
 h.context.location.hash='#foundation/changes/overview';
 await h.ui.ensure(opts);
 assert.match(h.ui.html(opts),/114\/5 · RSS PSP/);
 assert.match(h.ui.html(opts),/Nejnovější publikace a záchyty/);
 assert.match(h.ui.html(opts),/Vše <strong>0<\/strong>/);
 assert.match(h.ui.html(opts),/Potvrzené změny <strong>0.*Čeká na potvrzení <strong>3/);
 assert.match(h.ui.html(opts),/ST 384 · Název doložený v rejstříku/);
 db.psp_documents.push(doc);
 h.ui.reset();
 for(const route of ['overview','development']){
  h.context.location.hash='#foundation/changes/'+route;
  await h.ui.ensure(opts);
  const html=h.ui.html(opts);
  assert.match(html,/384\/0 · RSS PSP/);assert.match(html,/SD 2675 · export PSP/);
  assert.match(html,/datum zveřejnění neověřeno/);assert.doesNotMatch(html,/114\/5 · RSS PSP/);
  assert.match(html,/Vše <strong>1<\/strong>/);
  assert.match(html,/Potvrzené změny <strong>1.*Čeká na potvrzení <strong>2/);
  assert.match(html,/ST 384 · Název doložený v rejstříku/);
  if(route==='development'){
   assert.equal((html.match(/<time datetime="2026-12-09">/g)||[]).length,1);
   assert.equal((html.match(/Doložená publikace/g)||[]).length,1);
  }
 }
});

test('One confirmed whole-bill result leads all five print and update surfaces',async()=>{
 const id='psp:10:print:301',event='vote-89574',vote_url='https://www.psp.cz/sqw/hlasy.sqw?G=89574';
 const timing='2026-12-10T12:00:00Z';
 const c={id,period:10,print_no:'301',psp_type:'Vládní návrh zákona',lifecycle:'open',title:'Platformová práce',source_metadata:{lifecycle:{label:'2. čtení - obecná rozprava'}}};
 const tables={psp_cases:[c],psp_parliamentary_events:[{id:event,period:10,body_id:'PSP',occurred_on:'2026-12-09',change_type:'vote',
  metadata:{official_id:'vote:89574',summary:'Sněmovna návrh zákona schválila',yes:131,no:0,vote_no:53,outcome:'adopted',vote_result:{yes:131,no:0,vote_no:53,outcome:'adopted'},
   evidence:{vote_url,source_url:'https://www.psp.cz/eknih/2025ps/stenprot/039schuz/bqbs/b02700201.htm',transcript_tally:{yes:130,no:0}}}}],
  psp_event_cases:[{event_id:event,case_id:id}]};
 const h=harness({feed:async()=>({tables}),registry:async()=>tables,print:async()=>({...tables,detail_loaded:true})});
 const utils=require('../app/core.js');
 Object.assign(h.context,{OCWorkspace:require('../app/workspace.js'),PSPUtils:{...utils,dateKey:()=> '2026-12-10',windowFor:(f,d,c)=>utils.windowFor(f,d,c,'2026-12-10')},
  PSPFoundation:{...M,legislativePhase:c=>M.legislativePhase(c,timing),phase:c=>M.legislativePhase(c,timing).label}});
 const opts={...options,from:'2026-12-10',days:7,now:timing,workspace:{topics:()=>[],watched:()=>false,checked:()=>'',reportSize:()=>0,reported:()=>false}};
 for(const route of ['changes/overview','changes/development','prints','print/'+encodeURIComponent(id),'print/'+encodeURIComponent(id)+'?tab=schedule']){
  h.context.location.hash='#foundation/'+route;
  await h.ui.ensure(opts);
  const html=h.ui.html(opts);
  assert.match(html,/Schváleno Sněmovnou/,route);
  if(route.includes('?tab=schedule'))assert.match(html,/Postoupení návrhu Senátu/);
  if(route.includes('print/')){assert.match(html,/G=89574/);assert.match(html,/131 pro · 0 proti/);}
 }
});

test('Legislation search accepts Czech inflection, unaccented queries and official people and PN identifiers',()=>{
 const rows=[
  {id:'301',print_no:'301',title:'Vládní návrh zákona o platformové práci',amendments:[{sd_no:'2479',proposer:'Jan Bureš'}]},
  {id:'300',print_no:'300',title:'Návrh, kterým se mění zákoník práce',proposer_references:[{person_name:'Jan Bureš',person_name_verified:true}]},
  {id:'12',print_no:'12',title:'Zcela jiný návrh',amendments:[{sd_no:'24790'}]}
 ];
 for(const query of ['ST 301','platformová práce','platformove prace','PN 2479','SD 2479'])
  assert.deepEqual(M.registry(rows,{search:query}).map(row=>row.id),['301'],query);
 assert.deepEqual(M.registry(rows,{search:'zákoník práce'}).map(row=>row.id),['300']);
 assert.deepEqual(M.registry(rows,{search:'Bureš'}).map(row=>row.id),['301','300']);
});
