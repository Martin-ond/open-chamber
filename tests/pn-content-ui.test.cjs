const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const {project}=require('../app/foundation/project.js'),{create}=require('../app/foundation/data.js');
const ctx=vm.createContext({URL,URLSearchParams,Date,Intl});
vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);
// Synthetic UI fixture, not an official PN analysis.
function fixture(){const a={state:'draft_source_extract',method:'extractive_not_legal_opinion',document_version_id:'v',summary:{state:'verified_extract',text:'Navrhuje se doplnit podmínku zveřejnění údajů. <script>not HTML</script>'},sources:[{url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=1',version_id:'v',content_sha256:'a'.repeat(64)}]};
 for(const k of ['proposed_changes','affected_subjects','financial_impacts','regulatory_impacts','effectiveness'])a[k]={state:'not_stated_in_extract',statements:[]};
 a.proposed_changes={state:'source_statements',statements:[{quote:'Znění navrhované úpravy.',section:'proposal'}]};
 return {psp_cases:[{id:'c',period:10,print_no:'1',title:'Fixture'}],psp_documents:[{id:'d',case_id:'c',document_kind:'written_amendment'}],psp_amendments:[{id:'a',case_id:'c',document_id:'d',sd_no:'1',source_metadata:{outcomes:[{state:'unverified'}]}}],psp_document_versions:[{id:'v',document_id:'d',content_sha256:'a'.repeat(64),extraction_state:'read',metadata:{source_url:a.sources[0].url,content_analysis:a}}]};}
test('Structured source content is visible independently of outcome and COMPLETE, with safe labels',()=>{
 const input=fixture(),before=JSON.stringify(input),doc=project(input).cases[0].documents[0],html=ctx.PSPInformationUI.structuredContent(doc);
 assert.match(html,/Co PN navrhuje/);assert.match(html,/doplnit podmínku zveřejnění/);assert.match(html,/not HTML/);assert(!html.includes('<script>'));
 assert.doesNotMatch(html,/Neznamená to nulový dopad|Úplný právní posudek|Finanční údaje/);assert.doesNotMatch(html,/Přijatý PN|Schváleno/);
 assert(html.includes('https://www.psp.cz/sqw/text/orig2.sqw?idd=1'));assert.equal(JSON.stringify(input),before);
});

test('Legal source reading displays proposed duties, exact replacements and uncertainty without enactment',()=>{
 const t=fixture();t.psp_document_versions[0].metadata.legal_interpretation={version:'pn-legal-evidence-1',state:'evidence_checked',document_version_id:'v',content_sha256:'a'.repeat(64),source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=1',proposed_instructions:[{quote:'V § 4 se částka nahrazuje částkou 2 Kč, pokud obec zveřejní všechny podklady.'}],normative_statements:[{quote:'Obec může stanovit podmínku, pokud…'}],affected_subjects:{subjects:[{text:'Obec'}],reason:'Doslovně doložený subjekt'},original_bill_comparison:{reason:'Nejde o úplný nezávislý diff.',replacements:[{before:'1 Kč',after:'2 Kč'}]},practical_regulatory_significance:{reason:'Podmíněno přijetím návrhu.'},process_status:{state:'unverified'},review_reasons:[],limitations:{proposal_is_not_enacted_law:true}};
 const d=project(t).cases[0].documents[0],html=ctx.PSPInformationUI.structuredContent(d);
 assert.match(html,/Co PN navrhuje/);assert.match(html,/částkou 2 Kč, pokud obec zveřejní všechny podklady/);assert.doesNotMatch(html,/Úplný právní posudek|Srovnání s původním návrhem/);
 assert.equal(d.legal_interpretations[0].original_bill_comparison.replacements[0].before,'1 Kč');
 t.psp_document_versions[0].metadata.legal_interpretation.content_sha256='b'.repeat(64);assert.equal(project(t).cases[0].documents[0].legal_interpretations.length,0);
});
test('Wrong version, hash, unread text, unofficial source or malformed structure is not presented',()=>{
 for(const fault of ['version','sha','read','url','shape']){const t=fixture(),v=t.psp_document_versions[0];
  if(fault==='version')v.metadata.content_analysis.document_version_id='old';if(fault==='sha')v.content_sha256='b'.repeat(64);if(fault==='read')v.extraction_state='pending';if(fault==='url')v.metadata.content_analysis.sources[0].url='https://example.org/';if(fault==='shape')v.metadata.content_analysis.effectiveness.statements='bad';
  assert.equal(project(t).cases[0].documents[0].content_analyses.length,0);
 }
});
test('Only dossier data requests rich content; light feed retains its small projection',async()=>{
 const t=fixture(),calls=[],v=t.psp_document_versions[0];
 const source=create(async path=>{calls.push(path);const table=/psp_([^?]+)/.exec(path)[1];
  if(table==='document_versions')return [{...v,source_url:v.metadata.source_url,content_analysis:v.metadata.content_analysis}];return t['psp_'+table]||[];});
 const detail=await source.print('c');assert(calls.some(p=>p.includes('psp_document_versions')&&p.includes('content_analysis:metadata->content_analysis')));
 assert.equal(project(detail).cases[0].documents[0].content_analyses.length,1);
 calls.length=0;await source.feed(new Date('2026-11-19T00:00:00Z'),7,{light:true});
 assert(!calls.some(p=>p.includes('content_analysis:metadata->content_analysis')));
});

test('Selected PN detail actually includes the structured content, without a COMPLETE certificate',async()=>{
 const data=fixture(),M=require('../app/foundation/model.js'),utils=require('../app/core.js');
 const c=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/print/c?tab=pn&pn=a'},PSPFoundation:M,PSPProject:{project},PSPUtils:utils,
  PSPData:{create:()=>({print:async()=>({...data,detail_loaded:true}),feed:async()=>({tables:data,index:data.psp_cases})})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),c);
 const ui=c.PSPInformationUI.create(()=>{});await ui.ensure({from:'2026-11-19',days:7});
 const html=ui.html({from:'2026-11-19',days:7});assert.match(html,/Co PN navrhuje/);assert.match(html,/Podklad a citace/);
 assert.match(html,/Tematicky nevyhodnoceno/);assert.match(html,/Evidovaný PN · další stav neověřen/);
 assert.equal((html.match(/class="ia-note oc-pn-process"/g)||[]).length,1);
});

test('A new unanalysed revision cannot silently make an older analysis current',()=>{
 const t=fixture();t.psp_document_versions.push({id:'new',document_id:'d',content_sha256:'b'.repeat(64),extraction_state:'read',metadata:{source_url:'https://www.psp.cz/'}});
 const doc=project(t).cases[0].documents[0];assert.equal(doc.content_analyses.length,1);
 const html=ctx.PSPInformationUI.structuredContent(doc);
 assert.match(html,/Aktuální revizi nelze určit/);assert.match(html,/Další obsahové podklady/);
 assert(!html.split('Další obsahové podklady')[0].includes('doplnit podmínku'));
});

function legalFixture(){
 const t=fixture(),v=t.psp_document_versions[0];
 v.first_detected_at='2026-11-20T08:00:00Z';
 const quote='Provozovatel musí zveřejnit podklady do třiceti dnů, pokud o podporu žádá.';
 v.metadata.legal_interpretation={state:'evidence_checked',document_version_id:v.id,content_sha256:v.content_sha256,
  source_url:v.metadata.source_url,summary:{state:'verified_extract',version_id:v.id,source_url:v.metadata.source_url,
   text:'Pozměňovací návrh doplňuje podmínku zveřejnění podkladů při žádosti o podporu.',quotes:['Pozměňovací návrh doplňuje podmínku zveřejnění podkladů při žádosti o podporu.']},
  proposed_instructions:[{quote:'V § 4 se doplňuje povinnost zveřejnění podkladů při žádosti o podporu.'}],
  normative_statements:[{quote,start:10,end:10+quote.length,kinds:['obligation','condition_or_exception']}],
  practical_regulatory_significance:{state:'conditional_on_adoption',reason:'GENERIC DIAGNOSTIC MUST NOT APPEAR',
   observations:[{quote,start:10,end:10+quote.length,meaning:'UNSUPPORTED PARAPHRASE MUST NOT APPEAR'}]},
  limitations:{proposal_is_not_enacted_law:true},review_reasons:[]};
 return t;
}

test('Integration: one dossier retains content, pinned themes, vote result and future programme without duplicate sections',async()=>{
 // Real cached voting evidence combined with synthetic content/programme; not legal validation of that PN.
 const r=structuredClone(require('./fixtures/pn-process-official.json')[0]),t=legalFixture(),M=require('../app/foundation/model.js');
 t.psp_cases=[r.case];t.psp_amendments=[{...r.amendment,document_id:'d'}];t.psp_documents[0].case_id=r.case.id;
 t.psp_parliamentary_events=[r.event];t.psp_event_cases=[{event_id:r.event.id,case_id:r.case.id}];
 const v=t.psp_document_versions[0],alerts=[{alert_type:'pn_relevance_assessment',entity_id:r.amendment.id,metadata:{pn_relevance:{model:'thematic-v1',state:'HIGH',regulatory_level:'direct',source_versions:[{id:v.id,sha256:v.content_sha256}],areas:[{topic:'Zveřejňování podkladů',kind:'direct',reason:'Doložená podmínka zveřejnění.',evidence:'Provozovatel musí zveřejnit podklady.'}]}}}];
 const options={now:'2026-12-04T12:00:00Z',from:'2026-12-04',days:7,calendarAvailable:true,events:[{id:'synthetic-programme',institution:'PSP',event_date:'2026-12-05',event_time:'09:00',status:'active',title:'Výbor – program',source_url:'https://www.psp.cz/sqw/hp.sqw?k=500',agenda_items:[{id:'item',print_no:'83',detail_url:'https://www.psp.cz/sqw/historie.sqw?o=10&t=83',status:'active'}]}]};
 async function render(tab){
  const c=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/print/'+encodeURIComponent(r.case.id)+'?tab='+tab+(tab==='pn'?'&pn='+encodeURIComponent(r.amendment.id):'')},PSPFoundation:M,PSPProject:{project},PSPUtils:require('../app/core.js'),PSPPNRelevance:require('../app/pn-relevance-ui.js'),PSPData:{create:()=>({print:async()=>({...t,detail_loaded:true}),pnAlerts:async()=>alerts})}});
  vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),c);const ui=c.PSPInformationUI.create(()=>{});await ui.ensure(options);return ui.html(options);
 }
 const html=await render('pn');
 for(const phrase of ['Co PN navrhuje','Praktický dopad','Podklad a citace','Přijatý PN','Zveřejňování podkladů'])assert(html.includes(phrase),phrase);
 assert.equal((html.match(/class="ia-note oc-pn-process"/g)||[]).length,1);assert.equal((html.match(/<h3>Co PN navrhuje/g)||[]).length,1);
 assert(html.includes('hlasy.sqw?g=88547'));assert.doesNotMatch(html,/GENERIC DIAGNOSTIC|UNSUPPORTED PARAPHRASE|client_id|client_score/);
 const schedule=await render('schedule');assert(schedule.includes('Harmonogram'));assert(schedule.includes('Výbor – program'));assert(schedule.includes('Zařazení na program není důkazem projednání'));
 assert.equal(M.pnProcess(project(t).cases[0].amendments[0],project(t).cases[0]).state,'adopted');
});

test('Validated legal reading takes precedence over a raw extract and shows only anchored effects',()=>{
 const t=legalFixture(),d=project(t).cases[0].documents[0],html=ctx.PSPInformationUI.structuredContent(d);
 assert.match(html,/doplňuje povinnost zveřejnění podkladů/);
 assert.doesNotMatch(html,/not HTML|GENERIC DIAGNOSTIC|UNSUPPORTED PARAPHRASE/);
 assert.match(html,/Praktický dopad/);assert.match(html,/do třiceti dnů, pokud o podporu žádá/);
 assert.match(html,/Doložené analytické čtení.*<details><summary>Zdrojový výtah/);
 assert.doesNotMatch(html,/právní posudek|účinná úprava/);
 assert.equal((html.match(/<blockquote>/g)||[]).length,1); // Equal quotes have one citation.
});

test('Unanchored observations, rationale and review-required readings cannot manufacture practical effects',()=>{
 for(const fault of ['quote','offset','review','missing']){
  const t=legalFixture(),l=t.psp_document_versions[0].metadata.legal_interpretation;
  if(fault==='quote')l.practical_regulatory_significance.observations[0].quote='Only a thematic keyword';
  if(fault==='offset')l.practical_regulatory_significance.observations[0].start++;
  if(fault==='review')l.state='review_required';
  if(fault==='missing')delete l.practical_regulatory_significance.observations;
  const html=ctx.PSPInformationUI.structuredContent(project(t).cases[0].documents[0]);
  assert.doesNotMatch(html,/Praktický dopad|Only a thematic keyword/);
  if(fault==='review'){
   assert.match(html,/Zdrojový výtah · vyžaduje kontrolu/);
   assert.doesNotMatch(html,/Doložené analytické čtení/);
  }
 }
});

test('Different hashes at one source URL require a canonical pin, never a timestamp heuristic',()=>{
 const t=legalFixture(),old=t.psp_document_versions[0];old.last_verified_at='2026-12-04T10:00:00Z';
 const next=structuredClone(old);next.id='v2';next.first_detected_at='2026-12-01T10:00:00Z';next.content_sha256='b'.repeat(64);
 next.metadata={source_url:old.metadata.source_url};t.psp_document_versions.push(next);
 for(const versions of [[old,next],[next,old]]){
  t.psp_document_versions=versions;const d=project(t).cases[0].documents[0],html=ctx.PSPInformationUI.structuredContent(d);
  assert.deepEqual(d.current_version_ids,[]);assert.deepEqual(d.pn_content.readings,[]);
  assert.match(html,/Aktuální revizi nelze určit/);
  assert(!html.split('Další obsahové podklady')[0].includes('doplňuje podmínku'));
  assert.match(html,/Další obsahové podklady/);assert.equal(d.versions.length,2);
 }
});

test('An explicit current official origin selects its own read version without rewriting history',()=>{
 const t=legalFixture(),old=t.psp_document_versions[0],next=structuredClone(old);
 next.id='v2';next.content_sha256='b'.repeat(64);next.metadata={source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=2'};
 t.psp_document_versions.push(next);t.psp_documents[0].source_metadata={source_url:next.metadata.source_url};
 const d=project(t).cases[0].documents[0];assert.deepEqual(d.current_version_ids,['v2']);
 assert.deepEqual(d.pn_content.readings,[]);assert.equal(d.pn_history[0].version_id,old.id);assert.equal(d.versions.length,2);
});

test('Unavailable, held and incomplete sources remain honest without empty impact sections',()=>{
 const t=legalFixture();t.psp_cases[0].processing_scope='metadata_only';
 t.psp_documents[0].source_metadata={source_url:t.psp_document_versions[0].metadata.source_url,
  required_parts:[{url:t.psp_document_versions[0].metadata.source_url},{url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=2'}]};
 const before=JSON.stringify(t),d=project(t).cases[0].documents[0];
 assert.equal(d.content_state,'partial');assert.match(ctx.PSPInformationUI.structuredContent(d),/jedné nebo více příloh/);
 assert.equal(JSON.stringify(t),before); // No scope, source or protection mutation.
 t.psp_document_versions=[];const empty=ctx.PSPInformationUI.structuredContent(project(t).cases[0].documents[0]);
 assert.match(empty,/Dokument dosud není přečten/);assert.doesNotMatch(empty,/Praktický dopad|Podklad a citace/);
});

test('Current thematic pins are required and unknown is never downgraded to no-match',()=>{
 const UI=require('../app/pn-relevance-ui.js');
 for(const fault of ['none','version','hash','unverified']){
  const t=legalFixture(),model=project(t),v=t.psp_document_versions[0];
  const r={model:'thematic-v1',state:'HIGH',regulatory_level:'direct',source_versions:[{id:v.id,sha256:v.content_sha256}],
   areas:[{topic:'Obaly a zálohování',kind:'direct',reason:'Zveřejnění podkladů podle doloženého znění.',evidence:'Provozovatel musí zveřejnit podklady.'}]};
  if(fault==='version')r.source_versions[0].id='old';if(fault==='hash')r.source_versions[0].sha256='c'.repeat(64);
  if(fault==='unverified'){r.state='UNVERIFIED';r.regulatory_level='unverified';}
  UI.apply(model,[{alert_type:'pn_relevance_assessment',entity_id:'a',metadata:{pn_relevance:r}}]);
  const result=model.cases[0].amendments[0].relevance;
  assert.equal(result.score,fault==='none'?9:null);assert.equal(result.state,fault==='none'?'evaluated':'unevaluated');
 }
});

test('Direct, potential, thematic, no-match and incomplete findings retain separate meanings',()=>{
 const UI=require('../app/pn-relevance-ui.js');
 for(const [state,level,score]of [['HIGH','direct',9],['REVIEW_REQUIRED','potential',6],['NO_MATCH','thematic',2],['NO_MATCH','none',0]]){
  const t=legalFixture(),v=t.psp_document_versions[0];
  t.psp_documents[0].source_metadata={required_parts:[{url:v.metadata.source_url},{url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=missing'}]};
  const model=project(t),r={model:'thematic-v1',state,regulatory_level:level,source_versions:[{id:v.id,sha256:v.content_sha256}],
   areas:level==='none'?[]:[{topic:'Obaly a zálohování',kind:level,reason:'Doložená podmínka zveřejnění podkladů.'}]};
  UI.apply(model,[{alert_type:'pn_relevance_assessment',entity_id:'a',metadata:{pn_relevance:r}}]);
  const result=model.cases[0].amendments[0].relevance;
  assert.equal(result.score,score===0?null:score);assert.equal(result.partial,true);
  if(level==='none')assert.equal(result.state,'unevaluated');else assert.equal(result.kind,level);
 }
 const t=legalFixture(),v=t.psp_document_versions[0],model=project(t);
 UI.apply(model,[{alert_type:'pn_relevance_assessment',entity_id:'a',metadata:{pn_relevance:{model:'thematic-v1',state:'NO_MATCH',regulatory_level:'none',source_versions:[{id:v.id,sha256:v.content_sha256}],areas:[]}}}]);
 assert.equal(model.cases[0].amendments[0].relevance.score,0);
 assert.equal(model.cases[0].amendments[0].relevance.state,'evaluated_without_match');
});

test('Existing public projection never exposes profile fields but preserves official source facts',()=>{
 const t=legalFixture(),v=t.psp_document_versions[0];
 v.metadata.clients=[{client_id:'private-id',client_name:'Private client',score:10}];
 v.metadata.legal_interpretation.client_score=9;
 v.metadata.legal_interpretation.summary.text='Návrh mění podmínky zveřejnění údajů pro společnost Uvedená ve zdroji a.s.';
 v.metadata.legal_interpretation.summary.quotes=[v.metadata.legal_interpretation.summary.text];
 const d=project(t).cases[0].documents[0],html=ctx.PSPInformationUI.structuredContent(d);
 assert.doesNotMatch(JSON.stringify(d),/Private client|private-id|client_score/);
 assert.match(html,/Uvedená ve zdroji a.s./);assert(!html.includes('<script>'));
});
