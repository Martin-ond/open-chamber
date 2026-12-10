const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const M=require('../app/foundation/model.js'),P=require('../app/foundation/project.js'),PN=require('../app/pn-relevance-ui.js'),U=require('../app/core.js');
function setup(){
 const tables={psp_cases:[{id:'c48',print_no:'48',title:'Rostlinolékařská péče'},{id:'c83',print_no:'83',title:'Jiný tisk'}]};
 const rows=Array.from({length:40},(_,i)=>({id:'alert-'+i,alert_type:'pn_review_required',entity_id:'sd'+i,print_no:i<20?'48':'83',first_detected_at:'2026-11-18T10:00:00Z',metadata:{case_id:i<20?'c48':'c83',proposer:'Autor',pn_relevance:{state:'REVIEW_REQUIRED',reason:'Ověřit normativní vazbu',clients:[],review_clients:[]}}}));
 rows.push({...rows[0],id:'old',entity_id:'old',first_detected_at:'2026-10-01T10:00:00Z'});
 const paths=[],ctx=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/prints?from=2026-11-18&days=7&q=48&relevant=0&type=all'},PSPUtils:U,PSPFoundation:M,PSPProject:P,PSPPNRelevance:PN,
  PSPData:{create:()=>({registry:async()=>{paths.push('registry');return tables;},feed:async()=>{paths.push('feed');return {tables};},print:async id=>({...tables,psp_cases:tables.psp_cases.filter(c=>c.id===id),detail_loaded:true}),pnAlerts:async()=>rows})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);const ui=ctx.PSPInformationUI.create(()=>{});
 return {ctx,ui,paths,options:{from:'2026-11-18',days:7,search:'48',relevantOnly:false,type:'all',view:'prints'}};
}
test('Actual user ST48 URL shows registry search first, without an unrelated PN history wall',async()=>{
 const {ctx,ui,paths,options}=setup();await ui.ensure(options);await new Promise(r=>setImmediate(r));const html=ui.html(options);
 assert.match(html,/<h1>Sněmovní tisky<\/h1>/);assert.match(html,/Rostlinolékařská péče/);assert.doesNotMatch(html,/Jiný tisk|Historie relevantních PN|Hodnocení relevance PN/);
 assert.equal((html.match(/ia-registry-row/g)||[]).length,1);assert.deepEqual(paths,['registry']);assert.equal(ctx.PSPInformationUI.route().registry,true);
});
test('Changes has its own feed and bounded collapsed history after the main content; section return keeps search',async()=>{
 const {ctx,ui,paths,options}=setup();await ui.ensure(options);
 ctx.location.hash='#foundation/changes/development?from=2026-11-18&days=7&q=48&history=1';const o={...options,view:'changes'};await ui.ensure(o);await new Promise(r=>setImmediate(r));const html=ui.html(o);
 assert.match(html,/<h1>Změny<\/h1>/);assert.doesNotMatch(html,/<h1>Sněmovní tisky<\/h1>/);
 assert(html.indexOf('<h1>Změny')<html.indexOf('Analytická posouzení PN'));assert.match(html,/nejde o legislativní události/);assert.match(html,/<details class="ia-panel oc-pn-history"><summary>/);assert.match(html,/20 záznamů/);
 assert.equal((html.match(/<article class="ia-panel">/g)||[]).length,10);assert.doesNotMatch(html,/ST 83 · PN/);assert.match(html,/data-ia-more=/);
 ctx.location.hash='#foundation/prints?q=48';await ui.ensure(options);assert.match(ui.html(options),/Rostlinolékařská péče/);assert.deepEqual(paths,['registry','feed']);
});
test('A print detail heading comes before its assessment and is not replaced by global history',async()=>{
 const {ctx,ui,options}=setup();ctx.location.hash='#foundation/print/c48?tab=pn';await ui.ensure(options);await new Promise(r=>setImmediate(r));const html=ui.html(options);
 assert(html.indexOf('Rostlinolékařská péče')>=0);assert.doesNotMatch(html,/ST 83 · PN|Historie relevantních PN/);
});
