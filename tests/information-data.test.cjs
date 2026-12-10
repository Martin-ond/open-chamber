const test=require('node:test'),assert=require('node:assert/strict');
const {create}=require('../app/foundation/data.js');

test('Print detail selects historical presentation facts without full case audit JSON',async()=>{
 const paths=[],adapter=create(async path=>{paths.push(path);return path.includes('/psp_cases?')?[{id:'c',print_no:'35',registry_proposer:'Babiš A. a další',created_on:'2025-11-20',proposer_references:[{person_id:'6150',person_name_verified:false}],committee_assignments:[{history_id:'210603',organ_id:'1772',guarantor:'1'}],process_source_url:'https://www.psp.cz/eknih/cdrom/opendata/tisky.zip'}]:[];});
 const tables=await adapter.print('c'),meta=tables.psp_cases[0].source_metadata;
 assert.equal(meta.registry_proposer,'Babiš A. a další');assert.equal(meta.created_on,'2025-11-20');
 assert.equal(meta.registry_process.facts.committee_assignments[0].organ_id,'1772');
 assert.equal(meta.registry_process.facts.proposer_references[0].person_name_verified,false);
 const path=paths.find(p=>p.includes('/psp_cases?'));assert.match(path,/registry_row->>9/);assert.match(path,/registry_process->facts->committee_assignments/);assert(!path.includes('select=*'));assert(!path.includes('registry_history'));
});
test('Proposer names require the exact official print identity',async()=>{
 const paths=[],person={person_id:'51',person_name:'Jana Nová',person_name_verified:true};
 let identity='512';
 const adapter=create(async path=>{
  paths.push(path);
  if(path.includes('/psp_cases?'))return [{id:'c',print_no:'35',period:10,registry_id:'512'}];
  if(path.includes('/legislative_prints?'))return [{proposers:{official_print_id:identity,people:[person]}}];
  return [];
 });
 assert.deepEqual((await adapter.print('c')).psp_cases[0].source_metadata.verified_proposers,[person]);
 identity='513';
 assert.equal((await adapter.print('c')).psp_cases[0].source_metadata.verified_proposers,undefined);
 assert(paths.filter(p=>p.includes('/legislative_prints?')).every(p=>p.includes('period=eq.10&print_no=eq.35&limit=2')));
});

test('Light feed retains older documents explicitly linked from recent events without loading case history',async()=>{
 const calls=[];const adapter=create(async path=>{calls.push(path);if(path.includes('/psp_cases?'))return [{id:'c'}];if(path.includes('/psp_documents?'))return [{id:'d',case_id:'c',document_kind:'written_amendment'}];return [];});
 const result=await adapter.feed(new Date('2026-09-27'),14,{light:true});assert.equal(result.tables.psp_documents.length,1);
 assert(!calls.some(p=>p.includes('/psp_documents?')&&p.includes('case_id=in.')));
 assert(!calls.some(p=>/source_links|source_references|coverage_checks|extracted_text/.test(p)));
 assert.equal(calls.filter(p=>p.includes('/psp_parliamentary_events?')).length,1);
});

test('Registry loads PN identity and last-action metadata without transporting PN audit or event evidence',async()=>{
 const paths=[],adapter=create(async path=>{paths.push(path);if(path.includes('/psp_amendments?'))return [{id:'a',sd_no:'2042',case_id:'c',proposer:'Autor'}];if(path.includes('/psp_parliamentary_events?'))return [{id:'e',summary:'Doručeno',date_conflict:true}];return [];});
 const t=await adapter.registry();assert.equal(t.psp_amendments[0].sd_no,'2042');assert.equal(t.psp_parliamentary_events[0].metadata.summary,'Doručeno');assert.equal(t.psp_parliamentary_events[0].metadata.date_conflict,true);
 const p=paths.find(p=>p.includes('/psp_amendments?'));assert(!/outcomes|result_checks|source_metadata/.test(p));assert(!paths.some(p=>p.includes('extracted_text')));
});

test('Publication signals expose bounded source fields, without treating archive detection as filing',async()=>{
 const paths=[],when='2026-12-09T14:00:00Z',adapter=create(async()=>[],async path=>{paths.push(path);return [{finished_at:when,status:'partial',rss:{'psp:10:print:384/0':when,'psp:10:print:114/5':when,'psp:9:print:8/4':when},zip:{2675:{id:'psp:10:sd:2675',kind:'individual_amendment',period:10,print_no:'301',sd_no:'2675',observed_at:when,verification:'export_only',detection_source:'sd_zip',private_hint:'no'},2682:{id:'psp:10:sd:2682'}}}];});
 const result=await adapter.publicationSignals();
 assert.deepEqual(result.signals.map(s=>s.id),['psp:10:print:384/0','psp:10:print:114/5','psp:10:sd:2675']);
 assert.equal(result.signals[2].date,when);assert.equal(result.signals[2].kind,'archive');
 assert.match(paths[0],/archive_pending.*limit=1/);assert.doesNotMatch(JSON.stringify(result),/private_hint|submitted_at|2682/);
});
