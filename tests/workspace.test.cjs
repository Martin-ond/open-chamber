const test=require('node:test');
const assert=require('node:assert/strict');
globalThis.PSPUtils=require('../app/core.js');
const Workspace=require('../app/workspace.js');
const Relevance=require('../app/relevance-ui.js');
const Data=require('../app/foundation/data.js');

test('Calendar uses an official day listing for competing committee invitations and keeps the older source',()=>{
 const common={institution:'PSP',period:10,meeting_no:'28',organ_name:'Rozpočtový výbor',event_type:'výbor',event_date:'2026-12-09',status:'active'};
 const old={...common,id:'psp:invite:292846',source_url:'https://public.psp.cz/sqw/text/text2.sqw?idd=292846',event_time:'09:00:00',agenda_items:[{id:'prev',title:'Starší program'}]};
 const witness={url:'https://public.psp.cz/sqw/hp.sqw?k=699&dx=20261209',date:'2026-12-09',sha256:'c'.repeat(64),observed_at:'2026-12-08T21:43:22Z',invitation_ids:['psp:invite:292975']};
 const current={...common,id:'psp:invite:292975',source_url:'https://public.psp.cz/sqw/text/text2.sqw?idd=292975',event_time:'08:30:00',raw:{calendar_observation:witness}};
 const only=PSPUtils.canonicalCalendar([current,old]);
 assert.deepEqual(only.map(e=>e.id),[current.id]);
 assert.deepEqual(only[0].programme_history,[old]);
 assert.deepEqual(only[0].agenda_items,[]);
 assert.equal(PSPUtils.canonicalCalendar([current,{...old,period:9}]).length,2);
 assert.equal(PSPUtils.canonicalCalendar([{...current,raw:{calendar_observation:{...witness,invitation_ids:[current.id,old.id]}}},old]).length,2);
});

test('Calendar title context requires an exact existing theme phrase',()=>{
 const themes=['Platformová práce','Obchod'];
 const rule=require('../config/thematic-topics.json').topics.find(rule=>rule.topic==='Platformová práce');
 const patterns={[rule.topic]:rule.regulated_subjects.filter(pattern=>pattern.startsWith('platformov'))};
 assert.deepEqual(Workspace.agendaTitleTopics('Vládní návrh zákona o platformové práci',themes,patterns),['Platformová práce']);
 assert.deepEqual(Workspace.agendaTitleTopics('Platformová práce: projednání návrhu',themes),['Platformová práce']);
 assert.deepEqual(Workspace.agendaTitleTopics('Maloobchod',themes),[]);
});

test('Topic facets share identity and never count cross-listed themes twice',()=>{
 assert(Workspace.matches(['Kybernetická odolnost a digitální regulace'],['Digitální regulace a kybernetická odolnost']));
 assert(!Workspace.matches(['Platformová práce'],['Taxislužba a mobilita']));
 const catalog=require('../config/workspace-topic-groups.json'),source=require('../config/thematic-topics.json').topics;
 const ids=new Set(Object.values(catalog).flat());
 assert.equal(ids.size,50);
 assert.deepEqual([...ids].sort((a,b)=>a-b),source.map(rule=>Number(rule.id.split('-').at(-1))).sort((a,b)=>a-b));
 assert.equal(new Set(source.map(rule=>rule.topic)).size,49);
});
test('Since last check keeps date-only publication imprecision and honors exact instants',()=>{
 const origin={now:new Date('2026-12-09T15:00:00Z'),checked:'2026-12-09T09:00:00Z'};
 assert(!Workspace.publicationWindow('2026-12-09T08:30:00Z','since',origin));
 assert(Workspace.publicationWindow('2026-12-09','since',origin));
 assert(!Workspace.publicationWindow('2026-12-08','since',origin));
 assert(Workspace.publicationWindow(null,'all',origin));
});
test('A proposal preview retains the operative words and dates while omitting long recitals',()=>{
 const prefix='V § 14 odst. 5 větě první zákona č. 589/1992 Sb., o pojistném, ve znění '+('zákona č. 1/2000 Sb., '.repeat(30));
 const text=Workspace.operativeExcerpt(prefix+' se slova „40 %“ nahrazují slovy „37,5 %“.');
 assert.match(text,/§ 14 odst\. 5/);
 assert.match(text,/„40 %“ nahrazují slovy „37,5 %“/);
 assert.doesNotMatch(text,/1\/2000/);
});
test('Print digest keeps historical detections separate and deduplicates evidence',()=>{
 const row={case_id:'A',date:'2026-12-09',date_basis:'published',documents:[{id:'D'}],events:[]};
 const history={...row,date_basis:'detected'};
 const [digest]=Workspace.groupByCase([history,row,row,{...row,events:[{id:'E'}]}]);
 assert.deepEqual(digest.documents,[{id:'D'}]);
 assert.deepEqual(digest.events,[{id:'E'}]);
 assert.deepEqual(digest.history,[history]);
});
test('ICS only exports a uniquely timed official event and does not invent an end',()=>{
 const event={id:'meeting',event_date:'2026-12-09',event_time:'09:30',title:'Výbor, Praha',status:'scheduled',source_url:'https://www.psp.cz/'};
 const file=Workspace.calendarFile(event);
 assert.match(file,/DTSTART:20261209T083000Z/);
 assert.match(file,/SUMMARY:Výbor\\, Praha/);
 assert.doesNotMatch(file,/DTEND/);
 assert.equal(Workspace.calendarFile({...event,status:'cancelled'}),null);
 assert.equal(Workspace.calendarFile({...event,event_time:''}),null);
 assert.equal(Workspace.calendarFile({...event,event_date:'2026-10-25',event_time:'02:30'}),null);
 assert.equal(Workspace.calendarFile({...event,source_url:'https://psp.cz.example.org/'}),null);
});
test('Invitation facts reach calendar and ICS with explicit date, address, room and end',()=>{
 const event={id:'roundtable',institution:'PSP',event_date:'2026-12-08',event_time:'10:00',title:'Zodpovědné hraní',
  status:'active',source_url:'https://public.psp.cz/zprava/23188',
  raw:{invitation_details:{date:'2026-12-08',start:'10:00',address:'Sněmovní 4, Praha 1',room:'A 22',
   context:'Ochrana hráčů',source_url:'https://public.psp.cz/sqw/text/orig2.sqw?idd=283705'}}};
 assert.equal(PSPUtils.eventTime(event),'10:00');
 assert.match(Workspace.calendarFile(event),/LOCATION:Sněmovní 4\\, Praha 1 · A 22/);
 assert.doesNotMatch(Workspace.calendarFile(event),/DTEND/);
 event.raw.invitation_details.end='12:00';
 assert.match(Workspace.calendarFile(event),/DTEND:20261208T110000Z/);
 assert.doesNotMatch(Workspace.calendarFile({...event,event_date:'2026-12-09'}),/DTEND|LOCATION/);
 assert.equal(Workspace.calendarFile({...event,raw:{...event.raw,invitation_time_conflict:true}}),null);
});
test('New topic select stays on the protected view and filters unrelated metadata',()=>{
 const path='/rest/v1/thematic_relevance?select=entity_type,topics,unrelated';
 assert.match(decodeURIComponent(Relevance.readPath(path)),/^\/rest\/v1\/ui_read_thematic_relevance\?select=entity_type,entity_id,regulatory_level,reason,topics$/);
 const [row]=Relevance.publicData([{entity_type:'agenda_item',entity_id:'A',regulatory_level:'direct',topics:[
  {topic:'Platformová práce',reason:'Doložený důvod',unrelated:'x'},{topic:'not-a-topic'}
 ]}],path);
 assert.deepEqual(row.topics,[{topic:'Platformová práce',reason:'Doložený důvod'}]);
});
test('Authenticated legislative links accept only their existing public ID projection',()=>{
 assert.equal(Relevance.readPath('/rest/v1/psp_event_cases?select=event_id,case_id'),'/rest/v1/psp_event_cases?select=event_id,case_id');
 assert.throws(()=>Relevance.readPath('/rest/v1/psp_event_documents?select=*'));
 assert.throws(()=>Relevance.readPath('/rest/v1/client_rules?select=id'));
});
test('Preliminary PN reads only the observation array and preserves RSS versus ZIP status',async()=>{
 let requested;
 const data=Data.create(()=>{throw Error('Unbounded read used');},async path=>{
  requested=new URL(path,'https://test.invalid');
  return [{observations:[
   {id:'psp:10:sd:1',kind:'individual_amendment',verification:'export_only',detection_source:'sd_zip',checkpoint:{do_not_return:true}},
   {id:'psp:10:print:10/2',kind:'amendment_summary',verification:'print_publication',detection_source:'print_rss'},
   {id:'false',kind:'individual_amendment',verification:'registry_observed',detection_source:'print_rss'}
  ]}];
 });
 const observed=await data.pnObservations();
 assert.equal(requested.searchParams.get('select'),'observations:stats->short_collect->pn_observations');
 assert.equal(requested.searchParams.get('limit'),'8');
 assert.deepEqual(observed.map(row=>row.kind),['individual_amendment','amendment_summary']);
 assert(!Object.hasOwn(observed[0],'checkpoint'));
});
