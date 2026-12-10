const test=require('node:test'),assert=require('node:assert/strict');
const UI=require('../app/pn-relevance-ui.js'),Data=require('../app/foundation/data.js');
test('populated ST300/PN2350 thematic assessment keeps source-grounded potential relevance',()=>{
 const R=require('../app/relevance-ui.js');
 const raw={model:'thematic-v1',state:'REVIEW_REQUIRED',regulatory_level:'potential',
  reason:'Doložená regulatorní souvislost vyžaduje přezkum.',source_versions:['v2350'],
  areas:[{topic:'Doprava',kind:'potential',evidence:'Zdrojový text návrhu.',source_versions:['v2350']}]};
 const projected=R.assessment(raw);
 assert.equal(projected.reason,raw.reason);assert.equal(projected.regulatory_level,'potential');
 assert.deepEqual(projected.areas,raw.areas.map(a=>({...a,reason:undefined,provision:undefined,act_reference:undefined})));
 assert.deepEqual(R.publicData({pn_relevance:raw}).pn_relevance,projected);
 assert.equal(R.assessment({...raw,state:'UNVERIFIED',regulatory_level:'unverified'}).regulatory_level,'unverified');
 const legacy=R.assessment({clients:[{client:'Private identity',topic:'Doprava',reason:'Private identity'}]});
 assert.doesNotMatch(JSON.stringify(legacy),/Private identity/);assert.deepEqual(legacy.areas,[]);
});
test('ST83 historical submissions are not November legislative news; assessment history remains explicit',()=>{
 const rows=['1040','1436'].flatMap((sd,i)=>{
  const m={case_id:'psp:10:print:83',checked_at:'2026-11-23T07:18:29Z',phase:{submitted_at:i?'2026-06-24T14:08:22Z':'2026-05-05T20:15:23Z'},pn_relevance:{state:'HIGH',material_hash:sd,model:'thematic-v1',regulatory_level:'direct',reason:'Doložená změna evidence.',areas:[{kind:'direct',topic:'Doprava',evidence:'Řidič musí vést evidenci.'}]}};
  return [{id:sd+'-current',entity_id:'psp:10:sd:'+sd,print_no:'83',alert_type:'pn_relevance_assessment',first_detected_at:'2026-11-05',metadata:m},
   {id:sd+'-edition',entity_id:'psp:10:sd:'+sd,print_no:'83',alert_type:'relevant_pn',first_detected_at:'2026-11-23',metadata:m}];
 });
 const range={from:'2026-11-23',to:'2026-11-30'};
 assert.equal(UI.history(rows,range).length,0);
 assert.doesNotMatch(UI.render(rows,range),/pn=psp%3A10%3Asd%3A(?:1040|1436)/);
 const archive=UI.render(rows,{...range,mode:'changes',dateBasis:'assessment'});
 assert.match(archive,/1040/);assert.match(archive,/1436/);assert.match(archive,/nejde o legislativní události/);
 assert.doesNotMatch(archive,/klientského profilu|Private/);assert.match(archive,/Řidič musí vést evidenci/);
 assert.equal(UI.history(rows)[0].entity_id,'psp:10:sd:1436');
 assert.match(UI.render(rows,{mode:'detail',caseId:'psp:10:print:83'}),/1040/);
});
test('New submission on an old print stays visible; missing event date is not replaced with processing date',()=>{
 const rows=records();for(const r of rows){r.metadata.phase.submitted_at='2026-11-24';r.first_detected_at='2026-11-24';}
 const range={from:'2026-11-23',to:'2026-11-30'};
 assert.match(UI.render(rows,range),/1539/);
 for(const r of rows){delete r.metadata.phase.submitted_at;r.metadata.checked_at='2026-11-24';}
 assert.equal(UI.history(rows,range).length,0);
 assert.match(UI.render(rows,{...range,mode:'changes',dateBasis:'assessment'}),/1539/);
 assert.match(UI.render(rows,{mode:'detail',caseId:'psp:10:print:189'}),/Podáno: neuvedeno/);
});
test('Changes history respects search, Prague legislative dates and an explicit display limit',()=>{
 const rows=Array.from({length:25},(_,i)=>({id:'history-'+i,alert_type:'relevant_pn',entity_id:'psp:10:sd:'+i,print_no:i===24?'83':'48',occurred_at:i===23?'2026-11-01T12:00:00Z':'2026-11-17T23:30:00Z',first_detected_at:i===23?'2026-11-01T12:00:00Z':'2026-11-17T23:30:00Z',metadata:{case_id:'psp:10:print:48',proposer:'Autor',pn_relevance:{model:'thematic-v1',regulatory_level:'direct',state:'HIGH',areas:[]}}}));
 const opts={mode:'changes',from:'2026-11-18',to:'2026-11-19',search:'ST 48',limit:10};
 assert.equal(UI.history(rows,opts).length,23);assert.equal((UI.render(rows,opts).match(/<article /g)||[]).length,10);
 assert.equal(UI.history(rows,{...opts,search:'PN 24'})[0].print_no,'83');
 assert.equal(UI.history(rows,{...opts,search:'ST 999'}).length,0);
 assert.equal(UI.history(rows,{...opts,from:'2026-11-19',to:'2026-11-20'}).length,0);
 assert.equal(rows.length,25);
});
const assessment={model:'thematic-v1',regulatory_level:'direct',state:'HIGH',reason:'Změna evidence plateb',version:'pn-normative-1',material_hash:'edition',parent:{state:'LOW'},
 areas:[{kind:'direct',topic:'Platby',provision:'§ 13',evidence:'Evidovanou tržbou nejsou bezhotovostní platby.'}],
 source_versions:[{id:'version-1',sha256:'a'.repeat(64),url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=277945'}]};
function records(){const metadata={pn_relevance:assessment,case_id:'psp:10:print:189',proposer:'Předkladatel',phase:{status:'submitted',submitted_at:'2026-11-04'},checked_at:'2026-11-04'};
 return [{id:'assessment',entity_id:'psp:10:sd:1539',alert_type:'pn_relevance_assessment',print_no:'189',metadata},
 {id:'edition',entity_id:'psp:10:sd:1539',alert_type:'relevant_pn',title:'Relevantní PN mimo hlavní téma',print_no:'189',metadata}];}
function reviewRecords(){const a={model:'thematic-v1',regulatory_level:'potential',state:'REVIEW_REQUIRED',reason:'Možný nepřímý pracovněprávní dopad; přímá regulace platformy není doložena.',
 material_hash:'review-edition',version:'pn-normative-1',parent:{state:'LOW'},
 areas:[{kind:'potential',topic:'Platformová práce — nepřímý dopad',provision:'§ 250a',evidence:'Zastřené zprostředkování zaměstnání'}],
 review_evidence:{provision:'§ 250a',evidence:'Zastřené zprostředkování zaměstnání'},
 source_versions:[{id:'official-version-2115',sha256:'a'.repeat(64),url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=281651'}]};
 const metadata={pn_relevance:a,case_id:'psp:10:print:213',proposer:'Aleš Juchelka',checked_at:'2026-11-04',phase:{status:'submitted'},phase_history:[{changed_at:'2026-11-04',phase:{status:'registered'}}]};
 return [{id:'review-assessment',entity_id:'psp:10:sd:2115',alert_type:'pn_relevance_assessment',print_no:'213',metadata},
 {id:'review-edition',entity_id:'psp:10:sd:2115',alert_type:'pn_review_required',title:'PN k přezkumu',print_no:'213',metadata}];
}
test('Priority PN appears without followed parent, and remains in Changes and detail',()=>{
 for(const mode of ['overview','changes','detail']){const html=UI.render(records(),{mode,caseId:mode==='detail'?'psp:10:print:189':null});
  assert.match(html,/1539/);if(mode!=='overview')assert.match(html,/§ 13/);if(mode!=='overview')assert.doesNotMatch(html,/Synthetic account/);else assert.match(html,/Platby/);if(mode!=='overview')assert.match(html,/SHA-256/);assert.match(html,/tab=pn/);}
});
test('Stale current evidence suppresses priority but preserves historical edition',()=>{
 const rows=records().map(r=>structuredClone(r));rows[0].metadata.pn_relevance.state='UNVERIFIED';
 assert.doesNotMatch(UI.render(rows,{mode:'overview'}),/tab=pn/);
 assert.match(UI.render(rows,{mode:'overview'}),/Úplnost vyhodnocení PN není doložena/);
 assert.match(UI.render(rows,{mode:'changes'}),/Relevance neověřena/);
});
test('Independent assessment replaces inherited PN badge; unknown is never zero',()=>{
 const model={cases:[{amendments:[{id:'psp:10:sd:1539'},{id:'psp:10:sd:1776',relevance:{score:9}}]}]};
 UI.apply(model,records());assert.equal(model.cases[0].amendments[0].relevance.score,9);
 assert.match(model.cases[0].amendments[0].relevance.reasons[0].reason,/Platby.*§ 13.*Evidovanou tržbou/);
 assert.equal(model.cases[0].amendments[1].relevance.score,null);
});

test('Potential relevance remains visible in the relevant PN filter with a source-grounded explanation',()=>{
 const row={id:'current',entity_id:'a',alert_type:'pn_relevance_assessment',metadata:{pn_relevance:{model:'thematic-v1',regulatory_level:'potential',state:'REVIEW_REQUIRED',areas:[{kind:'potential',topic:'Topic',state:'POTENTIAL',reason:'Doložená podmínka vyžaduje ověření rozsahu.',evidence:'Přesná věta ze zdroje.'}]}}};
 const model={cases:[{amendments:[{id:'a'}]}]};UI.apply(model,[row]);const a=model.cases[0].amendments[0];assert.equal(a.relevance.kind,'potential');assert.equal(a.relevance.score,6);assert.match(a.relevance.reasons[0].reason,/Topic.*Potenciální dopad.*Doložená podmínka/);assert.doesNotMatch(a.relevance.reasons[0].reason,/Přímý dopad/);
 const M=require('../app/foundation/model.js');assert.equal(M.pnList(model.cases[0],{onlyRelevant:true}).visible.length,1);
});
test('Evidence is escaped; off-domain or executable source links are not accepted',()=>{
 const rows=structuredClone(records());rows[1].metadata.pn_relevance.areas[0].evidence='<script>bad()</script>';
 rows[1].metadata.pn_relevance.source_versions[0].url='javascript:bad()';
 const html=UI.render(rows);assert.ok(!html.includes('<script>'));assert.ok(!html.includes('javascript:'));
});
test('Authenticated parent reader supplies bounded projection, not full PN text or credentials',async()=>{
 const calls=[];const data=Data.create(async path=>{calls.push(path);return [];});await data.pnAlerts('psp:10:print:189');
 assert.match(calls[0],/monitor_alerts/);assert.match(calls[0],/print_no=eq.189/);
 assert.ok(!calls[0].includes('raw_text'));assert.ok(!calls[0].includes('token'));
});
test('Logout discards a late PN response and the next account reads a fresh cache',async()=>{
 const vm=require('node:vm'),fs=require('node:fs');let release,calls=0;
 const first=new Promise(resolve=>release=resolve),rows=records();rows[1].metadata.proposer='Only account B';
 const context=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/changes/overview'},
  PSPUtils:require('../app/core.js'),PSPFoundation:require('../app/foundation/model.js'),PSPProject:require('../app/foundation/project.js'),PSPPNRelevance:UI,
  PSPData:{create:()=>({feed:async()=>({tables:{}}),pnAlerts:()=>++calls===1?first:Promise.resolve(rows)})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),context);
 const ui=context.PSPInformationUI.create(()=>{}),o={from:'2026-11-04',days:7,view:'overview',search:'',relevantOnly:false,type:'all'};
 const pending=ui.ensure(o);ui.reset();release(records());await pending;
 assert.doesNotMatch(ui.html(o),/1539/);
 await ui.ensure(o);await new Promise(resolve=>setImmediate(resolve));
 assert.match(ui.html(o),/Only account B/);assert.equal(calls,2);
 ui.reset();assert.doesNotMatch(ui.html(o),/Only account B/);
});
test('Standalone REVIEW_REQUIRED is visible without a HIGH alert or followed parent',()=>{
 const rows=reviewRecords();
 for(const mode of ['overview','changes']){
  const html=UI.render(rows,{mode}),compact=html.split('<details>')[0];
  assert.match(html,/2115/);assert.match(html,/Vyžaduje přezkum/);
  assert.match(compact,/Platformová práce/);assert.match(compact,/281651/);assert.match(compact,/[Nn]ejde o potvrzenou přímou regulaci/);
  assert.match(compact,/Možný nepřímý pracovněprávní dopad/);
  assert.equal((html.match(/pn=psp%3A10%3Asd%3A2115/g)||[]).length,1);
  assert.doesNotMatch(html,/Vysoká věcná relevance/);
 }
 const detail=UI.render(rows,{mode:'detail',caseId:'psp:10:print:213'});
 assert.match(detail,/§ 250a/);assert.match(detail,/Zastřené zprostředkování zaměstnání/);assert.match(detail,/registered/);
});
test('Pre-edition review assessment is discoverable, and resolved reviews remain in Changes',()=>{
 const rows=reviewRecords();
 assert.match(UI.render([rows[0]],{mode:'overview'}),/PN k přezkumu/);
 const resolved=rows.map(r=>structuredClone(r));resolved[0].metadata.pn_relevance.state='NO_MATCH';
 assert.doesNotMatch(UI.render(resolved,{mode:'overview'}),/tab=pn/);
 assert.match(UI.render(resolved,{mode:'changes'}),/Dřívější edice/);
});
test('Global adapter discovers review assessments independently and does not fetch all pending records',async()=>{
 const calls=[],rows=reviewRecords();
 const data=Data.create(async path=>{calls.push(path);return path.includes('state=eq.REVIEW_REQUIRED')?[rows[0]]:[];});
 const result=await data.pnAlerts();
 assert.match(UI.render(result),/2115/);
 assert.ok(calls.some(p=>p.includes('pn_review_required')));
 assert.ok(calls.some(p=>p.includes('metadata->pn_relevance->>state=eq.REVIEW_REQUIRED')));
 assert.ok(!calls.some(p=>p.includes('raw_text')||p.includes('extracted_text')));
});
test('Review overflow remains discoverable through Changes',()=>{
 const base=reviewRecords(),rows=[];
 for(let i=0;i<12;i++)for(const r of base)rows.push({...structuredClone(r),id:r.id+i,entity_id:'psp:10:sd:'+i});
 const overview=UI.render(rows),changes=UI.render(rows,{mode:'changes'});
 assert.match(overview,/[Zz]obrazeno 8 z 12/);assert.match(overview,/#foundation\/changes\/publications/);
 assert.equal((changes.match(/tab=pn/g)||[]).length,12);
});


test('Empty overview keeps one compact panel without claiming complete evaluation',()=>{
 const html=UI.render([]);
 assert.match(html,/aria-label="Pozměňovací návrhy"/);
 assert.equal((html.match(/<h2>/g)||[]).length,1);
 assert.match(html,/0 potvrzených upozornění/);
 assert.match(html,/Úplnost vyhodnocení PN není doložena/);
 assert.match(html,/Počet čekajících PN není k dispozici/);
 assert.doesNotMatch(html,/Žádné relevantní PN|<article/);
 assert.equal(UI.render([],{mode:'changes'}),'');
 assert.match(UI.render([],{mode:'detail'}),/zatím není doloženo/);
});

test('Pending counts only use distinct assessments actually supplied, never imply global coverage',()=>{
 const row={entity_id:'psp:10:sd:1',alert_type:'pn_relevance_assessment',metadata:{pn_relevance:{state:'PENDING'}}};
 const html=UI.render([row,structuredClone(row),{...row,entity_id:'psp:10:sd:2'}]);
 assert.match(html,/V načtených posouzeních čeká na vyhodnocení 2 PN/);
 assert.match(html,/Úplnost vyhodnocení PN není doložena/);
 assert.doesNotMatch(html,/tab=pn|0 PN/);
 const populated=UI.render([...records(),...reviewRecords(),row]);
 assert.match(populated,/V načtených posouzeních čeká na vyhodnocení 1 PN/);
 assert.match(populated,/1539/);assert.match(populated,/2115/);
});

test('Loading and failed alert reads retain headings, never show stale cards as current',()=>{
 for(const loadState of ['loading','error']){
  const html=UI.render([...records(),...reviewRecords()],{loadState});
  assert.match(html,/aria-label="Pozměňovací návrhy"/);
  assert.equal((html.match(/<h2>/g)||[]).length,1);
  assert.doesNotMatch(html,/tab=pn|0 potvrzen?ch/);
  assert.match(html,loadState==='error'?/UNVERIFIED/:/Načítám upozornění PN/);
 }
});

test('Information view displays compact PN panel on actual alert read failure',async()=>{
 const vm=require('node:vm'),fs=require('node:fs');
 const context=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/changes/overview'},
  PSPUtils:require('../app/core.js'),PSPFoundation:require('../app/foundation/model.js'),PSPProject:require('../app/foundation/project.js'),PSPPNRelevance:UI,
  PSPData:{create:()=>({feed:async()=>({tables:{}}),pnAlerts:async()=>{throw new Error('unavailable');}})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),context);
 const ui=context.PSPInformationUI.create(()=>{}),o={from:'2026-11-04',days:7,view:'overview',search:'',relevantOnly:false,type:'all'};
 assert.doesNotMatch(ui.html(o),/oc-pn-panel/);
 await ui.ensure(o);await new Promise(resolve=>setImmediate(resolve));
 const html=ui.html(o);assert.match(html,/UNVERIFIED/);
 assert.equal((html.match(/oc-pn-panel/g)||[]).length,1);assert.match(html,/aria-label="Pozměňovací návrhy"/);
 ui.reset();assert.doesNotMatch(ui.html(o),/oc-pn-panel/);assert.doesNotMatch(ui.html(o),/UNVERIFIED/);
});


test('PN panel stays inside briefing and respects its legislative period',async()=>{
 const vm=require('node:vm'),fs=require('node:fs');
 const rows=[...records(),...reviewRecords()];
 const context=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/changes/overview?content=documents'},
  PSPUtils:require('../app/core.js'),PSPFoundation:require('../app/foundation/model.js'),PSPProject:require('../app/foundation/project.js'),PSPPNRelevance:UI,
  PSPData:{create:()=>({feed:async()=>({tables:{}}),pnAlerts:async()=>rows})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),context);
 const ui=context.PSPInformationUI.create(()=>{}),o={from:'2030-01-01',days:7,view:'overview',search:'unmatched',relevantOnly:true,type:'all'};
 await ui.ensure(o);await new Promise(resolve=>setImmediate(resolve));
 const html=ui.html(o),panel=html.indexOf('aria-label="Pozm\u011b\u0148ovac\u00ed n\u00e1vrhy"');
 assert.ok(panel>html.indexOf('<h1>'));
 assert.ok(panel>html.indexOf('class="oc-brief-main"'));
 assert.ok(panel<html.indexOf('class="oc-brief-cases"'));
 assert.equal((html.match(/oc-pn-panel/g)||[]).length,1);
 assert.doesNotMatch(html,/pn=psp%3A10%3Asd%3A(?:1539|2115)/);
 assert.match(html,/PN podle/);
 assert.doesNotMatch(html,/<h2>Relevantn\u00ed pozm\u011b\u0148ovac\u00ed n\u00e1vrhy/);
 const css=fs.readFileSync('app/foundation/information.css','utf8');
 assert.match(css,/@media\(max-width:600px\)/);assert.match(css,/oc-pn-row[^}]*overflow-wrap:anywhere/);
});

test('Thematic NO_MATCH keeps its evidence without direct or potential promotion',()=>{
 const model={cases:[{amendments:[{id:'pn'}]}]};
 const low={kind:'thematic',topic:'Energy',state:'LOW',evidence:'Exact source quote',reason:'Only thematic evidence'};
 UI.apply(model,[{entity_id:'pn',alert_type:'pn_relevance_assessment',metadata:{pn_relevance:{model:'thematic-v1',regulatory_level:'thematic',state:'NO_MATCH',areas:[low]}}}]);
 const r=model.cases[0].amendments[0].relevance;
 assert.equal(r.kind,'thematic');assert.equal(r.score,2);
 assert.deepEqual(r.topics,['Energy']);assert.match(r.reasons[0].reason,/Energy.*Exact source quote/);
 assert.doesNotMatch(r.reasons[0].reason,/Přímý dopad|Potenciální dopad/);
 low.reason='Only a thematic connection: '+low.evidence;
 UI.apply(model,[{entity_id:'pn',alert_type:'pn_relevance_assessment',metadata:{pn_relevance:{model:'thematic-v1',regulatory_level:'thematic',state:'NO_MATCH',areas:[low]}}}]);
 assert.equal(model.cases[0].amendments[0].relevance.reasons[0].reason.split(low.evidence).length-1,1);
 UI.apply(model,[{entity_id:'pn',alert_type:'pn_relevance_assessment',metadata:{pn_relevance:{model:'thematic-v1',regulatory_level:'none',state:'NO_MATCH',areas:[]}}}]);
 assert.equal(model.cases[0].amendments[0].relevance.state,'evaluated_without_match');
});

test('Old PN assessment labels submission, assessment and first detection independently',()=>{
 const rows=reviewRecords();for(const row of rows){row.metadata.phase.submitted_at='2026-03-11';row.first_detected_at='2026-11-22';}
 for(const mode of ['overview','changes','detail']){
  const html=UI.render(rows,{mode,caseId:mode==='detail'?'psp:10:print:213':null});
  assert.ok(html.includes('Pod\u00e1no: 2026-03-11'));
  assert.ok(html.includes('Posouzeno: 2026-11-04'));
  assert.ok(html.includes('Zji\u0161t\u011bno: 2026-11-22'));
  assert.ok(!html.includes('Ov\u011b\u0159eno 2026-11-04'));
 }
 delete rows[0].first_detected_at;delete rows[0].metadata.phase.submitted_at;
 const html=UI.render(rows,{mode:'detail',caseId:'psp:10:print:213'});
 assert.ok(html.includes('Pod\u00e1no: neuvedeno'));
 assert.ok(html.includes('Zji\u0161t\u011bno: neuvedeno'));
 assert.ok(html.includes('Posouzeno: 2026-11-04'));
});
