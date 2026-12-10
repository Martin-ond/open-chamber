const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),crypto=require('node:crypto'),vm=require('node:vm');
const M=require('../app/foundation/model.js'),{project}=require('../app/foundation/project.js');
const official=require('./fixtures/pn-process-official.json');
function dossier(row=official[0]){
 const r=structuredClone(row);
 return project({psp_cases:[r.case],psp_amendments:[r.amendment],psp_parliamentary_events:[r.event],psp_event_cases:[{event_id:r.event.id,case_id:r.case.id}]}).cases[0];
}
const process=c=>M.pnProcess(c.amendments[0],c);

test('Official cached ST83/1010 adopted and ST144/1435 rejected retain exact global votes and counts',()=>{
 for(const [i,state,yes,no]of [[0,'adopted',147,0],[1,'rejected',43,69]]){
  // These are UTF-8 repository text fixtures, not archived HTTP entity bytes.
  // Git checkout may translate LF to CRLF on Windows; pin the declared LF form.
  for(const s of official[i].sources){assert.equal(s.hash_basis,'utf8_fixture_lf');assert.equal(crypto.createHash('sha256').update(fs.readFileSync(s.fixture,'utf8').replace(/\r\n/g,'\n')).digest('hex'),s.lf_sha256);}
  const c=dossier(official[i]),before=JSON.stringify(c),r=process(c);
  assert.equal(r.state,state);assert.equal(r.partial,false);assert.equal(r.results[0].vote.yes,yes);assert.equal(r.results[0].vote.no,no);
  assert.equal(JSON.stringify(c),before);assert.deepEqual(process(c),r);
 }
});

test('Wrong case, term, SD, official vote, incomplete transcript or conflicting counts cannot establish a result',()=>{
 for(const fault of ['case','period','sd','id','counts','source','unverified','missing','ambiguous','quote']){
  const c=dossier(),e=c.timeline[0],v=e.vote;
  if(fault==='case')e.case_ids=['other'];if(fault==='period')e.period=9;if(fault==='sd')v.links[0].sd_no='1435';
  if(fault==='id')v.official_id='vote:999';if(fault==='counts')v.result.yes--;
  if(fault==='source')v.links[0].source_url='https://example.com/';if(fault==='unverified')v.amendment_link_state='candidate';
  if(fault==='missing')v.result=null;if(fault==='ambiguous')v.links.push({...v.links[0],label:'unknown'});
  if(fault==='quote'){v.links[0].identity_quote='A1';v.links[0].subject_quote='Hlasujeme o A1';}
  assert.notEqual(process(c).state,'adopted',fault);
  if(['counts','unverified','missing'].includes(fault))assert.equal(M.voteSubject(e,c,true).verified,false);
 }
});

test('Explicit joint vote preserves both PN identities; mixed part outcomes never become whole-PN adoption',()=>{
 const c=dossier(),e=c.timeline[0];c.amendments.push({...c.amendments[0],id:'second',sd_no:'1040'});
 e.vote.links[0].group_vote=true;e.vote.links.push({...e.vote.links[0],sd_no:'1040',label:'SD 1040'});
 for(const l of e.vote.links){l.identity_quote='Hlasujeme společně o PN 1010 a PN 1040.';l.subject_quote=l.identity_quote;}
 for(const a of c.amendments){const r=M.pnProcess(a,c);assert.equal(r.state,'adopted');assert.equal(r.results[0].group_vote,true);}
 const a=c.amendments[0];a.outcomes=[{state:'rejected',venue:'plenary',label:'B',link_state:'verified',evidence:{source_url:'https://www.psp.cz/sqw/hlasy.sqw?g=999'}}];
 e.vote.links[0].label='A';e.vote.links[0].scope_kind='part';
 const r=M.pnProcess(a,c);assert.equal(r.state,'partial_result');assert.equal(r.partial,true);
 assert.deepEqual(M.pnList(c,{outcome:'adopted'}).visible.map(a=>a.id),c.amendments.map(a=>a.id));
});

test('Invalidated first vote is suppressed, a verified repeat remains valid, conflicting same-part results require review',()=>{
 const c=dossier(),old=c.timeline[0],a=c.amendments[0];
 a.outcomes=[{state:'invalid_vote',canonical_event_id:old.id}];assert.equal(process(c).state,'unverified');
 const next=structuredClone(old);next.id='repeat';next.vote.vote_url='https://www.psp.cz/sqw/hlasy.sqw?g=999';next.vote.official_id='vote:999';c.timeline.push(next);assert.equal(process(c).state,'adopted');
 a.outcomes.push({venue:'plenary',state:'rejected',label:next.vote.links[0].label,link_state:'verified',evidence:{source_url:next.vote.vote_url}});
 assert.equal(process(c).state,'unverified');
});

test('Committee recommendation, closed parent, registration date and missing vote never prove plenary adoption or non-vote',()=>{
 const c=dossier();c.timeline=[];c.lifecycle='closed';const a=c.amendments[0];a.submitted_at='2026-05-01';
 assert.equal(process(c).state,'registered');
 a.outcomes=[{state:'committee_recommends_adopt',venue:'committee',link_state:'verified',evidence:{source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=277793'}}];
 assert.equal(process(c).state,'discussed');assert.match(process(c).label,/výboru.*pléna neověřen/);
});

test('Only explicit PN-linked proceeding evidence supports submission, discussion, waiting or procedural non-vote',()=>{
 for(const state of ['submitted','discussed','pending_vote','withdrawn','not_voted','unvotable']){
  const c=dossier(),e=c.timeline[0];e.vote=null;
  e.evidence={source_url:official[0].event.metadata.evidence.source_url,quote:'Výslovná informace o tomto PN.'};
  e.pn_proceeding={outcome:state,amendment_link_state:'verified',links:structuredClone(dossier().timeline[0].vote.links)};
  assert.equal(process(c).state,state);
  delete e.evidence.quote;assert.notEqual(process(c).state,state);
 }
});

test('Canonical result feed reuses event identity, legislative date and idempotent grouping',()=>{
 const c=dossier(),e=c.timeline[0],model={cases:[c],cards:[{case_id:c.id,date:e.occurred_on,events:[e,e]}]};
 const options={now:'2026-09-24T12:00:00Z',days:7};
 const view=M.view(model,options),first=M.workFeed(view,view,'chronological');
 assert.equal(first[0].events.length,1);assert.equal(first[0].date,e.occurred_on);
 assert.deepEqual(M.workFeed(M.view(model,options),M.view(model,options),'chronological'),first);
});

test('Real detail and PN list show process, vote counts and official links without new requests or private data',async()=>{
 const r=structuredClone(official[0]),tables={psp_cases:[r.case],psp_amendments:[r.amendment],psp_parliamentary_events:[r.event],psp_event_cases:[{event_id:r.event.id,case_id:r.case.id}]};
 const ctx=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/print/'+encodeURIComponent(r.case.id)+'?tab=pn&pn='+encodeURIComponent(r.amendment.id)},PSPFoundation:M,PSPProject:{project},PSPUtils:require('../app/core.js'),PSPData:{create:()=>({print:async()=>tables})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);
 const ui=ctx.PSPInformationUI.create(()=>{});await ui.ensure({from:'2026-09-23',days:7});const html=ui.html({from:'2026-09-23',days:7});
 for(const text of ['Přijatý PN','147 pro','0 proti','88547','Oficiální hlasování','Výbor','Plénum PSP'])assert(html.includes(text),text);
 assert.doesNotMatch(html,/podání evidováno|client_id|client_name/);assert.match(html,/nejsou důkazem účinnosti/);
 tables.psp_amendments[0].source_metadata={outcomes:[{venue:'plenary',state:'adopted',canonical_event_id:r.event.id,link_state:'verified',label:'C',evidence:{vote_url:r.event.metadata.vote_url}},
  {state:'invalid_vote',canonical_event_id:r.event.id}]};
 ui.reset();await ui.ensure({from:'2026-09-23',days:7});const invalid=ui.html({from:'2026-09-23',days:7});
 assert.match(invalid,/Zpochybněné nebo opakované/);assert.match(invalid,/Historické a neaktuální výsledkové podklady/);
 assert(!invalid.split('Historické a neaktuální výsledkové podklady')[0].includes('Přijatý PN'));
});

test('PN filter in the actual changes UI includes verified votes, not only document publications',async()=>{
 const r=structuredClone(official[0]),tables={psp_cases:[r.case],psp_amendments:[r.amendment],psp_parliamentary_events:[r.event],psp_event_cases:[{event_id:r.event.id,case_id:r.case.id}]};
 const ctx=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/changes/development?content=pn'},PSPFoundation:M,PSPProject:{project},PSPUtils:require('../app/core.js'),PSPData:{create:()=>({feed:async()=>({tables,index:tables.psp_cases})})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);
 const ui=ctx.PSPInformationUI.create(()=>{});await ui.ensure({from:'2026-09-23',days:7});const html=ui.html({from:'2026-09-23',days:7});
 assert.match(html,/PN 1010/);assert.match(html,/Přijato/);assert.match(html,/88547/);
});

test('Whole, partial, same-state parts and unknown scope have separate counts and truthful filters',()=>{
 for(const state of ['adopted','rejected'])for(const labels of [['A'],['A','B'],[null]]){
  const c=dossier(),a=c.amendments[0];c.timeline=[];
  a.outcomes=labels.map((label,i)=>({venue:'plenary',state,label,link_state:'verified',evidence:{vote_url:'https://www.psp.cz/sqw/hlasy.sqw?g='+(900+i)}}));
  const result=process(c),counts=M.phaseCounts(c,'plenary').counts;
  assert.equal(result.partial,true);assert.equal(counts[state],0);
  assert.equal(counts[labels[0]?'partial_'+state:'unknown_scope'],1);
  assert.equal(M.pnList(c,{outcome:state}).visible.length,1);
 }
 const c=dossier();assert.equal(process(c).partial,false);assert.equal(M.phaseCounts(c,'plenary').counts.adopted,1);
});
function certFor(c,url){const a=c.amendments[0];return M.certificateFacts(a,[{state:'COMPLETE',amendment_id:a.id,case_id:a.case_id,position_id:a.id+'/plenary',venue:'plenary',body_id:'PSP',inventory_complete:true,roster_complete:true,conflicts:[],individual_result:'adopted',references:[{url,source_sha256:'a'.repeat(64)}]}]);}
function repeatVote(c){const next=structuredClone(c.timeline[0]);next.id='repeat';next.vote.vote_url='https://www.psp.cz/sqw/hlasy.sqw?g=999';next.vote.official_id='vote:999';c.timeline.push(next);return next;}
test('Invalidated certificates remain historical and cannot revive old votes; a distinct verified repeat survives',()=>{
 const c=dossier(),a=c.amendments[0],old=c.timeline[0],cert=certFor(c,old.vote.vote_url);
 assert.equal(cert.length,1);assert.equal(M.pnProcess(a,c,cert).state,'adopted');
 a.outcomes=[{state:'invalid_vote',canonical_event_id:old.id}];
 assert.equal(process(c).state,'unverified');assert.equal(M.pnProcess(a,c,cert).state,'unverified');
 const next=repeatVote(c);next.vote.outcome='rejected';next.vote.result.outcome='rejected';
 assert.equal(M.pnProcess(a,c,cert).state,'rejected');assert.equal(M.pnProcess(a,c,cert).results.length,1);
 assert.equal(cert[0].state,'adopted'); // original historical evidence is not mutated
 const noIdentity=certFor(c,'https://www.psp.cz/sqw/text/orig2.sqw?idd=1');
 c.timeline=[];a.outcomes=[];assert.notEqual(M.pnProcess(a,c,noIdentity).state,'adopted');assert.equal(noIdentity.length,1);
});
test('Same actual vote with different part labels conflicts; dates alone cannot supersede a result',()=>{
 const c=dossier(),a=c.amendments[0],e=c.timeline[0];e.vote.links[0].label='A';e.vote.links[0].scope_kind='part';
 a.outcomes=[{venue:'plenary',state:'rejected',label:'B',canonical_event_id:e.id,link_state:'verified',evidence:{source_url:e.vote.vote_url}}];
 assert.equal(process(c).review,true);assert.equal(M.pnList(c,{outcome:'adopted'}).visible.length,0);assert.equal(M.phaseCounts(c,'plenary').verified,0);
 a.outcomes[0].canonical_event_id='another';a.outcomes[0].evidence.source_url='https://www.psp.cz/sqw/hlasy.sqw?g=999';
 assert.equal(process(c).state,'partial_result');assert(!process(c).review);
 a.outcomes[0].label='A';a.outcomes[0].occurred_on='2099-01-01';assert.equal(process(c).review,true);
 // Explicit invalidation, not a later date, removes the old result.
 a.outcomes.push({state:'invalid_vote',canonical_event_id:'another'});assert.equal(process(c).state,'adopted');
});

test('Actual detail retains invalidated COMPLETE certificate as historical evidence, never as current adoption',async()=>{
 const r=structuredClone(official[0]),tables={psp_cases:[r.case],psp_amendments:[r.amendment],psp_parliamentary_events:[r.event],psp_event_cases:[{event_id:r.event.id,case_id:r.case.id}]};
 r.amendment.source_metadata={outcomes:[{state:'invalid_vote',canonical_event_id:r.event.id}],result_checks:{plenary:{content_certification:{state:'COMPLETE'}}}};
 const cert={state:'COMPLETE',amendment_id:r.amendment.id,case_id:r.case.id,position_id:r.amendment.id+'/plenary',venue:'plenary',body_id:'PSP',inventory_complete:true,roster_complete:true,conflicts:[],individual_result:'adopted',references:[{url:r.event.metadata.vote_url,source_sha256:'a'.repeat(64)}]};
 const ctx=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/print/'+encodeURIComponent(r.case.id)+'?tab=pn&pn='+encodeURIComponent(r.amendment.id)},PSPFoundation:M,PSPProject:{project},PSPUtils:require('../app/core.js'),PSPData:{create:()=>({print:async()=>tables,certificateFacts:async()=>[cert]})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);
 const ui=ctx.PSPInformationUI.create(()=>{});await ui.ensure({from:'2026-09-23',days:7});const html=ui.html({from:'2026-09-23',days:7});
 const current=html.match(/<section class="ia-note oc-pn-process">([^]*?)<\/section>/)[1];
 assert.match(current,/Plénum PSP/);assert.doesNotMatch(current,/Přijatý PN|Schválen/);
 assert(html.includes('Historick\u00fd certifikovan\u00fd podklad'));assert(html.includes(r.event.metadata.vote_url));
});
test('Certificate contradicting the same valid vote requires review; no timestamp overrides it',()=>{
 const c=dossier(),a=c.amendments[0],cert=certFor(c,c.timeline[0].vote.vote_url);cert[0].state='rejected';cert[0].occurred_on='2099-01-01';
 assert.equal(M.pnProcess(a,c,cert).review,true);
});
