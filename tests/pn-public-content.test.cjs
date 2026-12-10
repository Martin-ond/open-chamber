const test=require('node:test'),assert=require('node:assert/strict'),fs=require('fs'),vm=require('vm');
const privacy=require('../app/relevance-ui.js'),UI=require('../app/pn-relevance-ui.js');
const names=['Synthetic account 1','Synthetic account 2','Synthetic account 3','Synthetic account 4','Synthetic account 5','Synthetic account 6','Synthetic account 7','Synthetic account 8','Synthetic account 9','Synthetic account 10','Synthetic account eleven'];
function fixture(state='HIGH') {return [{id:'a:relevance-assessment',entity_id:'a',print_no:'324',alert_type:'pn_relevance_assessment',metadata:{case_id:'c',phase:{status:'submitted'},pn_relevance:{state,reason:'Konkrétní navržená úprava.',clients:state==='HIGH'?names.map(client=>({client,topic:'Platby',provision:'§ 4',reason:'Navrhuje se evidence transakcí.',evidence:'Provozovatel vede evidenci.'})):[],review_clients:state==='REVIEW_REQUIRED'?names.map(client=>({client,topic:'Digitální služby',reason:'Rozsah povinnosti vyžaduje ověření.',evidence:'Poskytovatel předkládá údaje.'})):[],low_clients:state==='NO_MATCH'?[{client:'Synthetic account 2',topic:'Finance',reason:'Jen souvislost.',evidence:'Finanční prostředky.'}]:[]}}}];}
test('Every PN surface and public JSON projection omit client identities and records',()=>{
 for(const state of ['HIGH','REVIEW_REQUIRED','NO_MATCH','UNVERIFIED']){
  const input=fixture(state),before=JSON.stringify(input),json=JSON.stringify(privacy.publicData(input));
  assert.doesNotMatch(json,/client_name|"client"|"clients"|review_clients|low_clients|client_id/);
  for(const mode of ['overview','changes','detail']){const html=UI.render(input,{mode,caseId:'c'});for(const name of names)assert(!html.includes(name),name);}
  for(const name of names)assert(!json.includes(name),name);
  assert.equal(JSON.stringify(input),before);
 }
});
test('Only regulator-level reasons are attached to a PN, with unknown distinct from zero',()=>{
 for(const [state,kind]of [['HIGH','direct'],['REVIEW_REQUIRED',undefined],['NO_MATCH',undefined],['UNVERIFIED',undefined]]){
  const model={cases:[{amendments:[{id:'a'}]}]};UI.apply(model,fixture(state));const a=model.cases[0].amendments[0];assert.equal(a.relevance.kind,kind);for(const n of names)assert(!JSON.stringify(model).includes(n));if(state==='UNVERIFIED')assert.equal(a.relevance.score,null);
 }
 const rows=privacy.publicData([{entity_type:'event',entity_id:'e',regulatory_level:'unverified'},{entity_type:'event',entity_id:'f',regulatory_level:'none'}],'/rest/v1/thematic_relevance?select=*');
 assert.equal(rows[0].score,null);assert.equal(rows[1].score,0);assert(!JSON.stringify(rows).includes('client'));
});
test('Short content keeps a complete condition and hides generic legal boilerplate',()=>{
 const ctx=vm.createContext({URL,URLSearchParams,Date,Intl,PSPRelevance:privacy,OCWorkspace:require('../app/workspace.js')});vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);
 const html=ctx.PSPInformationUI.structuredContent({content_state:'partial',extraction_state:'read',pn_content:{readings:[{kind:'source_reading',source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=1',text:'V § 4 se doplňuje povinnost předložit všechny údaje, pouze pokud s tím dotčená osoba souhlasí.'}]}});
 assert.match(html,/Co PN navrhuje/);assert.match(html,/pouze pokud s tím dotčená osoba souhlasí/);assert.match(html,/Chybí úplné zpracování/);assert.doesNotMatch(html,/Úplný právní posudek|Srovnání s původním návrhem/);
});
