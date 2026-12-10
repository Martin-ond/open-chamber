const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const M=require('../app/foundation/model.js'),P=require('../app/foundation/project.js'),{create}=require('../app/foundation/data.js');
const NOW='2026-12-04T12:00:00Z',SOURCE='https://www.psp.cz/sqw/historie.sqw?o=10&t=300';
const dossier=phase=>({id:'psp:10:print:300',period:10,print_no:'300',psp_type:'Vládní návrh zákona',title:'Změna pracovních podmínek',lifecycle:'open',lifecycle_detail:{label:phase},timeline:[],committee_assignments:[]});
function step(c,id,on,action,to,note='',more={}){const e={id,case_ids:[c.id],change_type:'lifecycle',occurred_on:on,registry_history:{id,action,to_state:to,note,...more},lifecycle_stage:to,summary:action+' '+to,evidence:{source_url:SOURCE}};c.timeline.push(e);return e;}
const result=(c,options={})=>M.processTiming(c,{now:NOW,...options});

test('President and Senate require explicit recipient facts; days exclude start and roll non-working final day',()=>{
 const c=dossier('Prezident');step(c,'receipt','2026-03-19','postoupen','Prezident');
 const r=result(c).deadlines[0];assert.equal(r.kind,'calculated');assert.equal(r.base_date,'2026-04-03');assert.equal(r.date,'2026-04-07');assert.equal(r.rule.id,'constitution-50.1');assert.equal(r.anchor.source_url,SOURCE);
 const s=dossier('Senát');step(s,'s','2026-10-29','doručen','Senát');assert.equal(result(s).deadlines[0].date,'2026-11-30');
 s.timeline[0].registry_history.action='odeslán';assert.equal(result(s).deadlines.length,0);
 const absent=dossier('Prezident');step(absent,'x',null,'postoupen','Prezident');assert.equal(result(absent).deadlines[0].kind,'unverified');
 c.timeline[0].occurred_on='2026-12-18';assert.equal(result(c).deadlines.length,0);assert.equal(result(c,{now:'2026-12-20T12:00:00Z'}).deadlines[0].date,'2027-01-04');
});

test('A source decision controls explicit dates; shortening/extension needs explicit linkage, not observation date',()=>{
 const c=dossier('Výbory');const add=(id,on,due,modifier='')=>{step(c,id,on,'lhůta změněna','Výbory',`Sněmovna rozhodla: lhůta k projednání ve výboru byla ${modifier}do ${due}`,{resolution_no:id});c.committee_assignments.push({history_id:id,organ_id:'1764',relationship:'2'});};
 add('a','2026-12-01','30. 12. 2026');add('b','2026-12-02','20. 12. 2026','zkrácena ');
 let r=result(c).deadlines[0];assert.equal(r.date,'2026-12-20');assert.equal(r.changes[0].date,'2026-12-30');assert.equal(r.kind,'documented');
 add('c','2026-12-03','31. 12. 2026','prodloužena ');r=result(c).deadlines[0];assert.equal(r.date,'2026-12-31');assert.equal(r.changes.length,2);
 c.timeline[2].registry_history.note='Sněmovna rozhodla: lhůta k projednání ve výboru do 31. 12. 2026';r=result(c).deadlines[0];assert.equal(r.kind,'unverified');assert.equal(r.date,null);
});

test('Committee and PN filing deadlines are distinct; committees retain separate organ identities',()=>{
 const c=dossier('Výbory');for(const [id,organ,due]of [['a','1764','10. 12. 2026'],['b','1770','15. 12. 2026']]){step(c,id,'2026-12-01','stanovena lhůta','Výbory',`Výbor stanovil: lhůta k projednání ve výboru do ${due}`,{resolution_no:id});c.committee_assignments.push({history_id:id,organ_id:organ,relationship:'2'});}
 const r=result(c);assert.equal(r.deadlines.length,2);assert.deepEqual(r.deadlines.map(x=>x.organ_id).sort(),['1764','1770']);
 step(c,'pn','2026-12-02','stanovena lhůta','Výbory','Výbor stanovil termín pro podávání PN do 8. 12. 2026',{resolution_no:'3'});assert(result(c).deadlines.some(x=>x.rule.id==='decision-pn'));
 const bare=dossier('Výbory');step(bare,'ref','2026-12-01','přikázán','Výbory');bare.committee_assignments=[{history_id:'ref',organ_id:'1764',relationship:'2'}];assert.equal(result(bare).deadlines[0].date,null);assert.match(result(bare).deadlines[0].reason,/přerušení/);
 const absolute=dossier('Výbory');step(absolute,'due',null,'stanovena lhůta','Výbory','Výbor stanovil lhůta k projednání ve výboru do 10. 12. 2026',{resolution_no:'10'});assert.equal(result(absolute).deadlines[0].kind,'documented');assert.equal(result(absolute).deadlines[0].anchor.date,null);
});

test('Special regimes, constitutional/bicameral laws, interruption and new proceedings never inherit ordinary deadlines',()=>{
 for(const title of ['Ústavní návrh zákona','Volební zákon','Zákon o státním rozpočtu','Zákon o jednacím řádu Senátu']){const c=dossier('Senát');c.title=title;step(c,'s','2026-12-01','doručen','Senát');assert.equal(result(c).deadlines[0].kind,'unverified');}
 for(const regime of ['§ 90 odst. 2','legislativní nouze','opakované projednání']){const c=dossier('Prezident');step(c,'x','2026-12-01','postoupen','Prezident',regime);assert.equal(result(c).deadlines[0].date,null);}
 const c=dossier('Výbory');step(c,'a','2026-12-01','stanovena lhůta','Výbory','Výbor stanovil lhůta k projednání ve výboru do 10. 12. 2026',{resolution_no:'1'});step(c,'pause','2026-12-03','přerušeno','Výbory');assert.equal(result(c).deadlines[0].kind,'unverified');
});

test('Returned bill uses delivery to MPs, not veto/rejection date, and earliest is not a scheduled sitting',()=>{
 const c=dossier('Sněmovna (Senát)');step(c,'return','2026-12-01','vrácen','Sněmovna (Senát)','Usnesení doručeno poslancům dne 2. 12. 2026');
 const r=result(c);assert.equal(r.deadlines[0].date,'2026-12-12');assert.equal(r.deadlines[0].kind,'earliest');assert.equal(r.nearest_meeting,null);assert.match(r.expected_step,/Opakované/);
 c.timeline[0].registry_history.note='Senát zamítl návrh dne 1. 12. 2026';assert.equal(result(c).deadlines.length,0);
});

const meeting=(id,date,changes={})=>({id,institution:'PSP',event_date:date,event_time:'09:00',status:'active',title:'Výbor – program',source_url:'https://www.psp.cz/sqw/hp.sqw?k=500',agenda_items:[{id:'item',print_no:'300',detail_url:SOURCE,status:'active'}],...changes});
test('Programme uses exact term + print identity, preserves cancellation, tentative dates and ambiguity',()=>{
 const c=dossier('Výbory'),m=meeting('m','2026-12-05');let r=result(c,{programme:[m,m],programmeLoaded:true});assert.equal(r.meetings.length,1);assert.equal(r.nearest_meeting.kind,'scheduled');assert.equal(r.completed.length,0);
 assert.equal(result(c,{programme:[{...m,agenda_items:[{print_no:'300'}]}]}).meetings.length,0);
 assert.equal(result({...c,period:9},{programme:[m]}).meetings.length,0);
 assert.equal(result(c,{programme:[{...m,agenda_items:[{detail_url:SOURCE.replace('o=10&t=300','O=10&T=300')}]}]}).meetings.length,1);
 assert.equal(result(c,{programme:[{...m,status:'cancelled'}]}).nearest_meeting,null);
 assert.equal(result(c,{programme:[m,{...m,event_date:'2026-12-06'}]}).meetings[0].kind,'unverified');
 assert.equal(result(c,{programme:[{...m,title:'Předběžný program'}]}).meetings[0].kind,'tentative');
 const qualified=result(c,{programme:[{...m,raw:{calendar_text:'(5. prosince 2026, cca 09:00)'}}]}).meetings[0];assert.equal(qualified.at,null);assert.match(qualified.local_time,/cca/);
});

test('Urgency uses a controlled clock, exact 48h/7d boundaries and Prague DST without generating events',()=>{
 assert.equal(M.timingUrgency({kind:'scheduled',date:'2026-12-06',at:'2026-12-06T13:00:00+01:00'},NOW),'immediate');
 assert.equal(M.timingUrgency({kind:'scheduled',date:'2026-12-06',at:'2026-12-06T13:00:01+01:00'},NOW),'soon');
 assert.equal(M.timingUrgency({kind:'scheduled',date:'2026-12-11',at:'2026-12-11T13:00:00+01:00'},NOW),'soon');
 assert.equal(M.timingUrgency({kind:'scheduled',date:'2026-12-11',at:'2026-12-11T13:00:01+01:00'},NOW),'scheduled');
 assert.equal(M.timingUrgency({kind:'documented',date:'2026-12-04'},'2026-12-04T22:59:59Z'),'immediate');assert.equal(M.timingUrgency({kind:'documented',date:'2026-12-04'},'2026-12-04T23:00:00Z'),'elapsed');
 assert.equal(M.timingUrgency({kind:'tentative',date:'2026-12-04'},NOW),'tentative');
 const c=dossier('Výbory');let m=result(c,{programme:[meeting('spring','2026-03-29',{event_time:'09:00'})]}).meetings[0];assert.match(m.at,/\+02:00$/);
 m=result(c,{programme:[meeting('autumn','2026-10-25',{event_time:'02:30'})]}).meetings[0];assert.equal(m.at,null);assert.match(m.reason,/jednoznačně/);
 assert.equal(M.timingDay('2026-02-30'),null);assert.equal(M.timingDay('2026-03-28T23:30:00Z'),'2026-03-29');
 assert.equal(M.timingDay('2026-02-30T12:00:00Z'),null);
 assert.equal(M.timingUrgency({kind:'earliest',date:'2026-12-03'},NOW),'eligible');
 const before=JSON.stringify(c);result(c);assert.equal(JSON.stringify(c),before);
});

test('Repeated read and moving urgency do not alter canonical feed or masquerade as a new legislative change',()=>{
 const c=dossier('Prezident');step(c,'x','2026-12-01','postoupen','Prezident');c.documents=[];c.amendments=[];
 const original=JSON.stringify(c),before=M.view({cases:[c],cards:[]},{now:NOW});
 const first=result(c),again=result(c);assert.deepEqual(first,again);
 assert.notEqual(result(c,{now:'2026-12-15T12:00:00Z'}).deadlines[0].urgency,first.deadlines[0].urgency);
 assert.deepEqual(M.view({cases:[c],cards:[]},{now:NOW}),before);assert.equal(JSON.stringify(c),original);
});

test('Third-reading publication and an unsupported regime have no fabricated admissible date',()=>{
 const c=dossier('2. čtení');step(c,'publication','2026-12-01','rozeslán','Pozměňovací návrhy','Souhrn PN zveřejněn dne 1. 12. 2026');
 const r=result(c);assert.equal(r.deadlines.length,0);assert.equal(r.nearest_meeting,null);assert.match(r.expected_step,/třetí čtení/);
});

test('Programme failure stays local and normal detail still loads',async()=>{
 const c=dossier('Prezident'),tables={psp_cases:[{...c,source_metadata:{lifecycle:c.lifecycle_detail}}]},paths=[];
 const ctx=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/print/'+encodeURIComponent(c.id)+'?tab=schedule'},PSPUtils:require('../app/core.js'),PSPFoundation:M,PSPProject:P,PSPData:{create:()=>({print:async()=>tables,programme:async()=>{paths.push('programme');throw Error('offline');}})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);const ui=ctx.PSPInformationUI.create(()=>{});await ui.ensure({now:NOW,from:'2026-12-04',days:7});
 const html=ui.html({now:NOW,from:'2026-12-04',days:7});assert(html.includes('Úplnost programu neověřena'));assert(html.includes('Harmonogram'));assert.equal(paths.length,1);
});

test('Expiry never implies adoption or breach, contradictory sources fail closed and fetch time is irrelevant',()=>{
 const c=dossier('Prezident');step(c,'x','2026-11-01','postoupen','Prezident');const r=result(c);assert.equal(r.deadlines[0].urgency,'elapsed');assert.equal(c.lifecycle,'open');assert(!r.completed.some(x=>/přijat/i.test(x.label)));
 const conflict=structuredClone(c.timeline[0]);conflict.occurred_on='2026-11-02';c.timeline.push(conflict);assert.equal(result(c).deadlines[0].kind,'unverified');
 const next=dossier('Prezident');step(next,'a','2026-11-01','postoupen','Prezident');step(next,'b','2026-11-02','postoupen','Prezident');assert.equal(result(next).deadlines[0].kind,'unverified');
 next.timeline[1].case_ids=['other'];assert.equal(result(next).deadlines[0].kind,'calculated');
});

test('Archived actual PSP ST48/ST300/ST324 process facts stay evidence, incomplete snapshots do not invent deadlines',()=>{
 const fixture=JSON.parse(fs.readFileSync('tests/fixtures/registry-process-three.json','utf8')),rows=n=>fixture.files[n+'.unl'].trim().split(/\r?\n/).map(x=>x.split('|'));
 const types=new Map(rows('typ_stavu')),states=new Map(rows('stavy').map(x=>[x[0],types.get(x[1])])),actions=new Map(rows('typ_akce')),transitions=new Map(rows('prechody').map(x=>[x[0],x]));
 const c=dossier('Výbory');c.print_no='48';c.id='psp:10:print:48';
 for(const h of rows('hist'))if(h[1]==='43155'){const t=transitions.get(h[4]);step(c,h[0],h[2]?h[2].slice(0,10):null,actions.get(t?.[3]),states.get(t?.[2]),h[14]);}
 c.committee_assignments=rows('hist_vybory').filter(r=>r[0]==='43155').map(r=>({history_id:r[3],organ_id:r[1],relationship:r[2]}));
 const r=result(c);assert(r.completed.length>0);assert(r.deadlines.some(t=>t.organ_id==='1770'&&t.kind==='unverified'));assert(!r.deadlines.some(t=>t.kind==='calculated'));
 assert.equal(fixture.complete_registry,false);assert.equal(fixture.source_sha256,'1d9af5d53849707e1e189ae23fbebddb4b9a7993b68afa3c7dc5160ab09f590a');
});

test('Archived actual Senate 289 / PSP145 supports the presidential receipt day, not an invented third-reading date',()=>{
 const source=JSON.parse(fs.readFileSync('tests/fixtures/senate/sources.json','utf8')).find(x=>x.file==='history-289.html');
 const html=fs.readFileSync('tests/fixtures/senate/history-289.html','utf8').replace(/\r\n/g,'\n');
 assert.equal(require('node:crypto').createHash('sha256').update(html).digest('hex'),source.fixture_sha256);
 const text=html.replace(/<[^>]*>/g,' ').replace(/&nbsp;/g,' ').replace(/\s+/g,' '),receipt=text.match(/Zákon doručen prezidentovi k podepsání (\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})/);
 assert(receipt);const day=receipt[3]+'-'+receipt[2].padStart(2,'0')+'-'+receipt[1].padStart(2,'0');assert.equal(day,'2026-10-27');
 // Test adapter supplies only the explicit fact from the archived source; it
 // does not claim that this Senate fact has been imported into production.
 const c=dossier('Prezident');c.id='psp:10:print:145';c.print_no='145';
 const e=step(c,'source-receipt',day,'doručen','Prezident');e.evidence={source_url:source.url,quote:receipt[0]};
 const r=result(c,{now:'2026-11-01T12:00:00Z'}).deadlines[0];assert.equal(r.date,'2026-11-11');assert.equal(r.anchor.source_url,source.url);
 assert(text.includes('změněna na 7 dnů'));assert(!result(c).deadlines.some(t=>t.rule.id==='psp-95.1'&&t.kind==='calculated'));
});

test('Programme read is bounded and keeps protected parent interface; registry preserves existing evidence aliases',async()=>{
 const paths=[],api=create(async path=>{paths.push(path);return [];});await api.programme(new Date(NOW));
 assert.equal(paths.length,1);assert.match(paths[0],/event_date=gte.2026-12-04/);assert.match(paths[0],/event_date=lt.2027-01-04/);assert.match(paths[0],/detail_url/);assert.doesNotMatch(paths[0],/clients|client_relevance/);
 await api.registry();assert(paths.some(p=>p.includes('registry_history:metadata->registry_history')));
});

test('Actual registry, seven-tab dossier and schedule render legal provenance without private fields or extra phases',async()=>{
 const c=dossier('Prezident');step(c,'receipt','2026-12-01','postoupen','Prezident');
 const tables={psp_cases:[{...c,source_metadata:{lifecycle:c.lifecycle_detail}}],psp_parliamentary_events:c.timeline.map(e=>({...e,metadata:{registry_history:e.registry_history,evidence:e.evidence,summary:e.summary}})),psp_event_cases:c.timeline.map(e=>({event_id:e.id,case_id:c.id}))};
 const ctx=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/print/'+encodeURIComponent(c.id)+'?tab=schedule'},PSPUtils:require('../app/core.js'),PSPFoundation:M,PSPProject:P,PSPData:{create:()=>({print:async()=>tables,registry:async()=>tables})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);const ui=ctx.PSPInformationUI.create(()=>{});await ui.ensure({now:NOW,from:'2026-12-04',days:7});let html=ui.html({now:NOW,from:'2026-12-04',days:7});
 for(const word of ['Nejbližší procesní kroky','Vypočtená lhůta','Právní základ a podklad','Pl. ÚS 33/97','Uskutečněné milníky'])assert(html.includes(word),word);
 assert.equal((html.match(/data-route aria-current/g)||[]).length,1);assert.doesNotMatch(html,/client_id|client_name|client_score/);
 ctx.location.hash='#foundation/prints';await ui.ensure({now:NOW,from:'2026-12-04',days:7});html=ui.html({now:NOW,from:'2026-12-04',days:7});assert(html.includes('Vypočtená lhůta'));assert(html.includes('Prezident'));
});

test('Future confirmed meeting or deadline wins over past and inactive facts in every nearest-term selection',()=>{
 const c=dossier('Prezident');step(c,'receipt','2026-11-01','postoupen','Prezident');
 const r=result(c,{programme:[meeting('future','2026-12-05')],programmeLoaded:true});
 assert.equal(r.nearest_deadline.urgency,'elapsed');assert.equal(r.nearest_meeting.id,'future');assert.equal(r.nearest_term.id,'future');
 assert.equal(result(c).nearest_term.urgency,'elapsed');
 const future={id:'due',kind:'documented',active:true,date:'2026-12-06'},inactive={id:'old',kind:'documented',active:false,date:'2026-12-01'};
 assert.equal(M.nearestTiming([inactive,future],NOW).id,'due');
 assert.equal(M.nearestTiming([r.nearest_deadline,inactive,future],NOW).id,'due');
 const times=result(dossier('Výbory'),{programme:[meeting('morning','2026-12-04'),meeting('afternoon','2026-12-04',{event_time:'16:00'})]});
 assert.equal(times.nearest_meeting.id,'afternoon');assert.equal(times.nearest_term.id,'afternoon');
});

test('Past, tentative, cancelled and removed programme entries are not legal expiry or proof of occurrence',()=>{
 const c=dossier('Výbory'),past=result(c,{programme:[meeting('past','2026-12-03')]});
 assert.equal(past.meetings[0].urgency,'past_meeting');assert.equal(past.nearest_meeting,null);assert.equal(past.nearest_term.id,'past');assert.equal(past.completed.length,0);
 assert.match(M.timingUrgencies.past_meeting,/uskutečnění neověřeno/);assert.doesNotMatch(M.timingUrgencies.past_meeting,/Lhůta uplynula/);
 const cancelled=result(c,{programme:[meeting('cancelled','2026-12-05',{status:'cancelled'})]});
 assert.equal(cancelled.meetings[0].kind,'cancelled');assert.equal(cancelled.meetings[0].urgency,'cancelled');assert.equal(cancelled.nearest_meeting,null);assert.equal(cancelled.nearest_term.id,'cancelled');
 const tentative=result(c,{programme:[meeting('tentative','2026-12-05',{title:'Předběžný program'})]});
 assert.equal(tentative.meetings[0].urgency,'tentative');assert.equal(tentative.nearest_meeting,null);assert.equal(tentative.nearest_term.kind,'tentative');
 assert.equal(result(c,{programme:[meeting('old-tentative','2026-12-03',{title:'Předběžný program'})]}).meetings[0].urgency,'past_tentative');
 const removed=result(c,{programme:[meeting('removed','2026-12-05',{status:'removed'})]});
 assert.equal(removed.meetings[0].kind,'unverified');assert.equal(removed.meetings[0].urgency,'unknown');assert.match(removed.meetings[0].reason,/Odstraněna|odstraněna/);assert.equal(removed.completed.length,0);
});

test('Senate counting cites its documented institutional interpretation, not a direct article46 holding of PlUS33/97',()=>{
 const c=dossier('Senát');const e=step(c,'senate-receipt','2026-10-29','doručen','Senát');let r=result(c).deadlines[0];
 assert.equal(r.base_date,'2026-11-28');assert.equal(r.date,'2026-11-30');
 assert.equal(r.counting_source,'https://www.senat.cz/cinnost/zpravy/vyrzpr2003/cinnostov.php');
 assert.match(r.counting_source_label,/OV Senátu/);assert.match(r.calculation,/nejde o přímý výrok soudu o čl\. 46/);
 e.occurred_on='2026-03-04';r=result(c).deadlines[0];assert.equal(r.base_date,'2026-04-03');assert.equal(r.date,'2026-04-07');
 e.occurred_on='2026-10-29';e.registry_history.resolution_no='1';e.registry_history.note='Lhůta k projednání v Senátu do 28. 11. 2026';
 r=result(c).deadlines[0];assert.equal(r.kind,'unverified');assert.equal(r.date,null);assert.match(r.reason,/Rozporné/);
});

async function timingUI(c,programme){
 const tables={psp_cases:[{...c,source_metadata:{lifecycle:c.lifecycle_detail}}],psp_parliamentary_events:c.timeline.map(e=>({...e,metadata:{registry_history:e.registry_history,evidence:e.evidence,summary:e.summary}})),psp_event_cases:c.timeline.map(e=>({event_id:e.id,case_id:c.id}))};
 const ctx=vm.createContext({URL,URLSearchParams,Date,Intl,console,location:{hash:'#foundation/prints'},PSPUtils:require('../app/core.js'),PSPFoundation:M,PSPProject:P,PSPData:{create:()=>({print:async()=>tables,registry:async()=>tables,programme:async()=>programme})}});
 vm.runInContext(fs.readFileSync('app/foundation/information-view.js','utf8'),ctx);const ui=ctx.PSPInformationUI.create(()=>{}),options={now:NOW,from:'2026-12-04',days:7};await ui.ensure(options);await Promise.resolve();
 return {ctx,ui,options};
}
test('Actual registry summary prefers future programme; detail labels past programme and cancellation without implying occurrence',async()=>{
 const c=dossier('Prezident');step(c,'receipt','2026-11-01','postoupen','Prezident');
 const h=await timingUI(c,[meeting('next','2026-12-05')]);let html=h.ui.html(h.options),summary=html.match(/<small class="oc-process-time">([^<]*)/)[1];
 assert.match(summary,/5\. 12\. 2026/);assert.match(summary,/Oficiální program/);assert.doesNotMatch(summary,/Lhůta uplynula/);
 h.ctx.location.hash='#foundation/print/'+encodeURIComponent(c.id);await h.ui.ensure(h.options);html=h.ui.html(h.options);
 const process=html.match(/<p class="oc-next-step">([^]*?)<\/p>/)[1];assert.match(process,/V programu.*5\. 12\. 2026/);assert.doesNotMatch(process,/Lhůta uplynula/);
 const k=await timingUI(dossier('Výbory'),[meeting('past','2026-12-03'),meeting('cancelled','2026-12-05',{status:'cancelled'}),meeting('tentative','2026-12-06',{title:'Předběžný program'})]);
 k.ctx.location.hash='#foundation/print/'+encodeURIComponent(c.id)+'?tab=schedule';await k.ui.ensure(k.options);html=k.ui.html(k.options).split('aria-label="Harmonogram"')[1];
 assert(html.includes('Termín jednání minul; uskutečnění neověřeno'));assert(html.includes('Zrušený termín'));assert(html.includes('Předběžný termín'));assert.doesNotMatch(html,/Lhůta uplynula/);
 const s=dossier('Senát');step(s,'s','2026-10-29','doručen','Senát');const sen=await timingUI(s,[]);sen.ctx.location.hash='#foundation/print/'+encodeURIComponent(s.id)+'?tab=schedule';await sen.ui.ensure(sen.options);html=sen.ui.html(sen.options);
 assert(html.includes('https://www.senat.cz/cinnost/zpravy/vyrzpr2003/cinnostov.php'));assert(html.includes('Výklad OV Senátu k čl. 46'));
});

test('Verified whole-bill votes for ST 300/301 supersede an older status without fabricating a Senate handoff',()=>{
 const now='2026-12-10T12:00Z';
 for(const [print,g,number,yes,no] of [[300,89560,39,83,64],[301,89574,53,131,0]]){
  const c={...dossier('2. čtení - obecná rozprava'),id:'psp:10:print:'+print,print_no:String(print)};
  const e={id:'vote-event-'+g,case_ids:[c.id],change_type:'vote',body_id:'PSP',occurred_on:'2026-12-09',summary:'Sněmovna návrh zákona schválila',evidence:{vote_url:'https://www.psp.cz/sqw/hlasy.sqw?G='+g,source_url:'https://www.psp.cz/eknih/2025ps/stenprot/039schuz/s039027.htm'},vote:{official_id:'vote:'+g,outcome:'adopted',vote_no:number,yes,no,result:{outcome:'adopted',vote_no:number,yes,no}}};
  c.timeline=[e];assert.equal(M.legislativePhase(c,now).label,'Schváleno Sněmovnou');
  const timing=M.processTiming(c,{now});assert.equal(timing.phase,'Schváleno Sněmovnou');assert.equal(timing.expected_step,'Postoupení návrhu Senátu');
  assert.equal(timing.deadlines.some(t=>t.rule?.id===M.timingRules.senate.id),false);
  c.lifecycle_detail.label='Senát';assert.equal(M.legislativePhase(c,now).label,'Senát');
  c.lifecycle_detail.label='2. čtení - obecná rozprava';
  c.timeline=[e,{...e,vote:{...e.vote,outcome:'invalid_vote',result:null},evidence:{...e.evidence,vote_revision:{outcome:'invalid_vote'}}}];
  assert.equal(M.finalPspVote(c),null);assert.equal(M.legislativePhase(c,now).label,'2. čtení - obecná rozprava');
  const revised={...e,summary:'Sněmovna návrh zákona neschválila',vote:{...e.vote,outcome:'rejected',result:{...e.vote.result,outcome:'rejected'}},evidence:{...e.evidence,vote_revision:{outcome:'rejected'}}};
  c.timeline=[revised];assert.equal(M.legislativePhase(c,now).label,'Neschváleno Sněmovnou');assert.equal(M.processTiming(c,{now}).expected_step,null);
 }
});
