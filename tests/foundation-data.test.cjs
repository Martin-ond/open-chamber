const test=require('node:test'),assert=require('node:assert/strict');
const {project}=require('../app/foundation/project.js');
const {create,selections}=require('../app/foundation/data.js');
const {view}=require('../app/foundation/model.js');
const now='2026-09-24T12:00:00Z';

test('ST124/1023,1037,1038 import does not become a November legislative publication',()=>{
 const ids=['1023','1037','1038'],c={id:'psp:10:print:124',print_no:'124'};
 const documents=ids.map(id=>({id:'psp:10:sd:'+id+':document',case_id:c.id,category:'proposals',document_kind:'written_amendment',published_at:'2026-05-05T12:55:55Z',first_detected_at:'2026-11-22T19:18:37.516799Z',source_metadata:{source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=269961'}}));
 // Real observed November action and a new document for an older print remain eligible.
 const e={id:'psp:event:295d29e7f73cb11add0132dfcb877dce1082d937864b502e73bfd689242bd4e9',change_type:'lifecycle',occurred_on:'2026-11-20',first_detected_at:'2026-11-22T19:00:00Z'};
 const model=project({psp_cases:[c],psp_documents:documents,psp_parliamentary_events:[e],psp_event_cases:[{case_id:c.id,event_id:e.id}]});
 const options={now:'2026-11-22T23:00:00Z',days:7},recent=view(model,options),late=view(model,{...options,includeHistorical:true});
 assert.equal(recent.publications.flatMap(p=>p.visible).length,0);assert.equal(recent.cards[0].date,'2026-11-20');
 assert.equal(late.publications.flatMap(p=>p.visible).length,3);assert(late.publications.flatMap(p=>p.visible).every(d=>d.date_basis==='detected'));
 assert.equal(model.cases[0].documents.length,3);assert.equal(view(model,{now:'2026-05-06',days:7}).publications.flatMap(p=>p.visible).length,3);
 const revised=project({psp_cases:[c],psp_documents:[{...documents[0],published_at:'2026-11-21T10:00:00Z'}]});
 assert.equal(view(revised,options).publications.flatMap(p=>p.visible).length,1);
});

test('Light feed reads PN by scoped document identity and rejects an out-of-scope response',async()=>{
 const paths=[];const result=await create(async path=>{paths.push(path);
  if(path.includes('/psp_cases?'))return [{id:'c'}];
  if(path.includes('/psp_documents?'))return [{id:'pn',case_id:'c',document_kind:'written_amendment'}];
  if(path.includes('/psp_amendments?'))return [{id:'kept',case_id:'c',document_id:'pn'},{id:'outside',case_id:'c',document_id:'not-in-inventory'}];
  return [];
 }).feed(new Date(now),7,{light:true});
 assert.deepEqual(result.tables.psp_amendments.map(a=>a.id),['kept']);
 assert(paths.filter(p=>p.includes('/psp_amendments?')).every(p=>p.includes('&document_id=in.')&&!p.includes('&case_id=')));
 assert(paths.filter(p=>p.includes('/psp_amendments?')).every(p=>!p.includes('outcome')&&!p.includes('result_checks')));
 paths.length=0;await create(async path=>{paths.push(path);return path.includes('/psp_cases?')?[{id:'c'}]:[];}).print('c');
 assert(paths.some(p=>p.includes('/psp_amendments?')&&p.includes('outcomes:source_metadata')));
});

test('Print identity is available before inventories and projected document evidence keeps its contract',async()=>{
 let release,preview;const blocker=new Promise(r=>release=r);
 const api=create(async path=>{if(path.includes('psp_cases?'))return [{id:'c',print_no:'1'}];
  if(path.includes('psp_documents?')){await blocker;return [{id:'d',case_id:'c',document_url:'https://www.psp.cz/',formats:['doc'],required_parts:['main']}];}return [];});
 const pending=api.print('c',{onPreview:value=>preview=value});await new Promise(setImmediate);
 assert.equal(preview.psp_cases[0].id,'c');assert.equal(preview.detail_loaded,false);release();
 const result=await pending;assert.deepEqual(result.psp_documents[0].source_metadata.formats,['doc']);assert.equal(result.psp_documents[0].source_metadata.document_url,'https://www.psp.cz/');
 assert(!selections.documents.split(',').includes('source_metadata'));
});

test('Large identity chunks run with bounded concurrency and preserve every result in order',async()=>{
 const cases=Array.from({length:301},(_,i)=>({id:'c'+i}));let active=0,max=0;
 const api=create(async path=>{if(!path.includes('psp_documents?'))return [];active++;max=Math.max(max,active);
  const ids=JSON.parse('['+new URL('http://local'+path).searchParams.get('case_id').slice(4,-1)+']');
  await new Promise(r=>setTimeout(r,ids[0]==='c0'?8:1));active--;return ids.map(id=>({id:'d'+id,case_id:id}));});
 const result=await api.details(cases);assert.equal(max,3);assert.deepEqual(result.psp_documents.map(d=>d.case_id),cases.map(c=>c.id));
});

test('Feed queries both official dates and detection dates without loading document text',async()=>{
 const paths=[];await create(async path=>{paths.push(path);return [];}).feed(new Date('2026-10-31T12:00:00Z'),14,{light:true});
 for(const table of ['documents','parliamentary_events'])assert(paths.some(p=>p.startsWith('/rest/v1/psp_'+table+'?')&&p.includes('first_detected_at.gte.')));
 assert(!paths.some(p=>p.includes('extracted_text')));
});

test('Briefing includes late evidence with separate dates, deduplicates publication observations and preserves no-match inputs',()=>{
 const tables={psp_cases:[{id:'c',print_no:'98'}],psp_documents:[{id:'d',case_id:'c',category:'proposals',published_on:'2026-10-02',first_detected_at:'2026-10-03',source_metadata:{source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=1'}}],
  psp_parliamentary_events:[{id:'old',change_type:'lifecycle',occurred_on:'2026-10-15',first_detected_at:'2026-10-19T09:00:00Z',metadata:{summary:'Doručeno',evidence:{source_url:'https://www.psp.cz/sqw/historie.sqw?o=10&t=98'}}},
   {id:'unknown',change_type:'lifecycle',first_detected_at:'2026-10-19T09:00:00Z',metadata:{evidence:{source_url:'https://www.psp.cz/sqw/historie.sqw?o=10&t=98'}}},
   {id:'pub',change_type:'document_publication',first_detected_at:'2026-10-19T09:00:00Z'},
   {id:'pub2',change_type:'document_publication',first_detected_at:'2026-10-19T10:00:00Z'}],
  psp_event_cases:['old','unknown','pub','pub2'].map(event_id=>({event_id,case_id:'c'})),
  psp_event_documents:['pub','pub2'].map(event_id=>({event_id,document_id:'d'}))};
 const model=project(tables),v=view(model,{includeHistorical:true,now:'2026-10-31T12:00:00Z',days:14});
 assert.equal(v.cards.length,1);assert.equal(v.cards[0].date_basis,'detected');assert.equal(v.cards[0].events.length,2);
 assert.equal(v.cards[0].events[0].occurred_on,'2026-10-15');
 const docs=v.publications.flatMap(p=>p.visible);assert.equal(docs.length,1);assert.equal(docs[0].date_basis,'detected');assert.equal(docs[0].published_on,'2026-10-02');
 assert.equal(view(model,{now:'2026-10-31T12:00:00Z',days:14,onlyRelevant:true}).cards.length,0);
 assert.equal(view(model,{now:'2026-10-20T12:00:00Z',days:1}).cards.length,0);
});

test('Date presets and custom windows retain Prague midnight boundaries and exclude future evidence',()=>{
 const U=require('../app/core.js');
 const model=project({psp_cases:[{id:'c'}],psp_parliamentary_events:[{id:'e',change_type:'lifecycle',occurred_on:'2026-10-01',first_detected_at:'2026-10-19T22:30:00Z',metadata:{evidence:{source_url:'https://www.psp.cz/sqw/historie.sqw?o=10&t=1'}}},{id:'future',change_type:'lifecycle',occurred_on:'2026-11-11',first_detected_at:'2026-11-11T08:00:00Z'}],psp_event_cases:[{event_id:'e',case_id:'c'},{event_id:'future',case_id:'c'}]});
 for(const days of [1,7,14,21]){const range=U.windowFor('2026-10-20',days,true,'2026-10-20'),v=view(model,{includeHistorical:true,days,now:U.addDays(range.to,-1)+'T12:00:00Z'});assert.equal(v.cards.flatMap(c=>c.events).length,1);assert.equal(v.cards[0].date,days===21?'2026-10-01':'2026-10-20');}
 const custom=view(model,{includeHistorical:true,days:14,now:'2026-10-31T12:00:00Z'});assert.equal(custom.cards.flatMap(c=>c.events).length,1);
 assert.equal(view(model,{days:1,now:'2026-10-19T12:00:00Z'}).cards.length,0);
});
test('ST67 and ST83 sized projections preserve all PN, outcomes and phase states without audits',async()=>{
 assert(!selections.amendments.split(',').includes('source_metadata'));
 assert(!selections.amendments.includes('result_check_audit'));
 assert(!selections.amendments.split(',').some(s=>s.endsWith('->result_checks')));
 for(const [print,count] of [['67',152],['83',6]]){
  const outcomes=[{venue:'committee',state:'committee_recommends_adopt',link_state:'verified',evidence:{source_url:'https://www.psp.cz/sqw/text/orig2.sqw?idd=279368'}}];
  const adapter=create(async path=>path.startsWith('/rest/v1/psp_cases?')?[{id:'c',print_no:print}]:path.startsWith('/rest/v1/psp_amendments?')?Array.from({length:count},(_,i)=>({id:'a'+i,case_id:'c',sd_no:String(i),outcomes,committee_state:'VERIFIED RESULT',plenary_state:'PENDING PROCESSING',plenary_reason:'phase_source_scope_unverified'})):[]);
  const c=project(await adapter.print('c')).cases[0];
  assert.equal(c.amendments.length,count);assert.equal(new Set(c.amendments.map(a=>a.id)).size,count);
  for(const a of c.amendments){assert.deepEqual(a.outcomes,outcomes);assert.equal(a.result_checks.committee.state,'VERIFIED RESULT');assert.equal(a.result_checks.plenary.state,'PENDING PROCESSING');}
 }
});
function dataset(){return {psp_cases:[{id:'c',print_no:'311',title:'Návrh',period:10}],
 psp_documents:Array.from({length:12},(_,i)=>({id:'d'+i,case_id:'c',category:'proposals',document_kind:'written_amendment',published_on:'2026-09-24'})),
 psp_amendments:Array.from({length:12},(_,i)=>({id:'a'+i,case_id:'c',document_id:'d'+i,sd_no:String(1000+i)})),
 psp_document_versions:[{id:'v',document_id:'d3',extraction_state:'read',extracted_text:'DO NOT LOAD IN A LIST',metadata:{relevance:{score:9,state:'relevant',topics:['Transport'],reasons:[]}}}],
 psp_parliamentary_events:[{id:'e1',change_type:'vote',body_id:'PSP',occurred_on:'2026-09-24',metadata:{summary:'Doložené hlasování'}},
  {id:'e2',change_type:'resolution',body_id:'committee',occurred_on:'2026-09-24',metadata:{summary:'Usnesení'}},
  {id:'e3',change_type:'resolution',body_id:'committee',first_detected_at:now}],
 psp_event_cases:[{event_id:'e1',case_id:'c'},{event_id:'e2',case_id:'c'},{event_id:'e3',case_id:'c'}],
 psp_coverage_checks:[{scope_id:'c:amendments',dimension:'evidence',status:'verified',expected_count:12,actual_count:12,checked_at:now},
  {scope_id:'c:amendments',dimension:'evidence',status:'partial',expected_count:12,actual_count:3,checked_at:'2026-09-23T00:00:00Z'}]};}
test('Live projection keeps all PN and chooses latest coverage regardless of response order',()=>{
 const model=project(dataset(),now),c=model.cases[0];
 assert.equal(c.pn_total,12);assert.equal(c.pn_relevant,1);assert.equal(c.amendments[0].sd_no,'1003');
 assert.equal(c.pn_coverage.actual_count,12);assert.equal(c.coverage.length,1);
 assert.equal(model.cards.length,1);assert.equal(model.cards[0].events.length,2);
 assert.equal(c.timeline.length,3);assert(!JSON.stringify(model).includes('DO NOT LOAD'));
 const shown=view(model,{now,onlyRelevant:true});assert.equal(shown.publications[1].total,12);assert.equal(shown.publications[1].visible.length,1);
});
test('Data selections cannot fetch document text or the processing queue in a list',()=>{
 assert(!Object.values(selections).some(x=>x.includes('*')||x.includes('extracted_text')));
 assert(!('processing_jobs' in selections));
 assert(!selections.document_versions.split(',').includes('metadata'));
});
test('Detail is case-scoped and large ID sets are chunked without truncation',async()=>{
 const calls=[],data=dataset();
 data.psp_documents=Array.from({length:205},(_,i)=>({id:'d'+i,case_id:'c'}));
 const adapter=create(async path=>{calls.push(path);const table=path.match(/\/psp_(\w+)\?/)[1];return data['psp_'+table]||[];});
 const result=await adapter.details(data.psp_cases);
 assert.equal(result.psp_documents.length,205);
 assert.equal(calls.filter(x=>x.includes('/psp_document_versions?')).length,3);
 assert(calls.every(x=>x.includes('/rest/v1/psp_')&&x.includes('&order=')));
 assert(calls.filter(x=>x.includes('/psp_documents?')).every(x=>x.includes('case_id=in.')));
 assert(!calls.some(x=>x.includes('extracted_text')));
});
test('Text is loaded only by explicit version identity',async()=>{
 const calls=[];const adapter=create(async path=>{calls.push(path);return [{id:'v',extracted_text:'Document content'}];});
 assert.equal(await adapter.text('v'),'Document content');
 assert.equal(calls.length,1);assert(calls[0].includes('id=eq.v'));
});

test('Live adapter retains multipart source evidence without loading text',async()=>{
 const urls=['https://www.psp.cz/one','https://www.psp.cz/two'];
 const adapter=create(async path=>{
  if(path.includes('/psp_documents?'))return [{id:'d',case_id:'c',source_metadata:{required_parts:urls.map(url=>({url}))}}];
  if(path.includes('/psp_document_versions?'))return [{id:'v',document_id:'d',extraction_state:'read',source_urls:urls,relevance:{state:'relevant',score:8,topics:[],reasons:[]}}];
  return [];
 });
 const model=project(await adapter.details([{id:'c'}]));
 assert.equal(model.cases[0].documents[0].extraction_state,'read');
 assert.equal(model.cases[0].documents[0].relevance.score,8);
});
test('Failed read propagates rather than fabricating empty coverage',async()=>{
 const adapter=create(async()=>{throw Error('HTTP 503');});
 await assert.rejects(adapter.feed(),/HTTP 503/);
});

test('Multipart PN needs all attachments read and keeps highest part relevance',()=>{
 const {project}=require('../app/foundation/project.js');
 const parts=[{url:'https://www.psp.cz/one',label:'one'},{url:'https://www.psp.cz/two',label:'two'}];
 const data={psp_cases:[{id:'c'}],psp_documents:[{id:'d',case_id:'c',source_metadata:{required_parts:parts}}],
 psp_document_versions:[{id:'v1',document_id:'d',extraction_state:'read',first_detected_at:'2026-09-24T00:00:00Z',
 metadata:{source_url:parts[0].url,relevance:{state:'relevant',score:9,topics:['A'],reasons:[]}}}]};
 let doc=project(data).cases[0].documents[0];
 assert.equal(doc.extraction_state,'pending');assert.equal(doc.required_parts.length,2);
 assert.equal(doc.relevance.score,9);assert.equal(doc.relevance.partial,true);
 data.psp_document_versions.push({id:'v2',document_id:'d',extraction_state:'read',first_detected_at:'2026-09-25T00:00:00Z',
 metadata:{source_url:parts[1].url,relevance:{state:'evaluated_without_match',score:0,topics:[],reasons:[]}}});
 doc=project(data).cases[0].documents[0];
 assert.equal(doc.extraction_state,'read');assert.equal(doc.relevance.score,9);
});
