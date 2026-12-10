const test=require('node:test'),assert=require('node:assert/strict');
const {within,view}=require('../app/foundation/model.js');
test('A later correction supersedes stored vote evidence without touching unrelated PN',()=>{
 const {project}=require('../app/foundation/project.js'),{pnProcess}=require('../app/foundation/model.js');
 const url='https://www.psp.cz/sqw/hlasy.sqw?g=89526';
 const event={id:'vote',change_type:'vote',occurred_on:'2026-12-09',metadata:{vote_url:url,official_id:'vote:89526',yes:81,no:5,
  outcome:'rejected',amendment_link_state:'revised',evidence:{vote_revision:{outcome:'rejected'}}}};
 const tables={psp_cases:[{id:'case'}],psp_parliamentary_events:[event],psp_event_cases:[{case_id:'case',event_id:'vote'}]};
 const pn={id:'a',case_id:'case',sd_no:'2350',outcomes:[{venue:'plenary',state:'adopted',whole:true,link_state:'verified',
  canonical_event_id:'vote',evidence:{vote_url:url}}]};
 let c=project(tables).cases[0];
 assert.equal(c.timeline[0].vote.outcome,'rejected');
 assert.equal(c.timeline[0].vote.yes,null);
 assert.equal(pnProcess(pn,c).state,'registered');
 event.metadata.outcome='invalid_vote';
 c=project(tables).cases[0];
 assert.equal(pnProcess(pn,c).review,true);
 assert.equal(pnProcess({...pn,outcomes:[]},c).state,'registered');
});

test('Lookback uses Prague calendar days and never substitutes detection dates',()=>{
 assert(within('2026-09-18','2026-09-24T12:00:00Z',7));
 assert(!within('2026-09-17','2026-09-24T12:00:00Z',7));
 assert(!within('2026-09-25','2026-09-24T12:00:00Z',7));
 assert(!within(null,'2026-09-24T12:00:00Z',7));
});
test('Relevant filter changes visibility, never complete counts or child inventory',()=>{
 const docs=Array.from({length:12},(_,i)=>({id:'d'+i,case_id:'c',category:'proposals',document_kind:'written_amendment',published_on:'2026-09-24',relevance:{score:i<3?9:0}}));
 const model={cases:[{id:'c',print_no:'145',title:'Case',documents:docs}],cards:[{case_id:'c',date:'2026-09-24',score:9,events:[{venue:'plenary'},{venue:'committee'}]}]};
 const result=view(model,{onlyRelevant:true,now:'2026-09-24T12:00:00Z'});
 assert.equal(result.publications[1].total,12);assert.equal(result.publications[1].visible.length,3);
 assert.equal(result.publications[1].relevant,3);assert.equal(model.cases[0].documents.length,12);
 docs[11].relevance={state:'unevaluated',score:null};
 assert.equal(view(model,{now:'2026-09-24T12:00:00Z'}).publications[1].unevaluated,1);
 assert.equal(view(model,{filter:'plenary',now:'2026-09-24T12:00:00Z'}).cards[0].events.length,1);
});

// Include the IA suite in the existing CI entry point.
require('./information-ui.test.cjs');
require('./information-data.test.cjs');

require('./navigation-history.test.cjs');
require('./pn-content-ui.test.cjs');
require('./pn-process-ui.test.cjs');
require('./senate.test.cjs');
require('./session-reads.test.cjs');
require('./legislative-timing.test.cjs');
require('./pn-relevance-ui.test.cjs');
