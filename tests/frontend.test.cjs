const test=require('node:test');const assert=require('node:assert/strict');const U=require('../app/core.js');
const vm=require('node:vm'),fs=require('node:fs');
const calendarFixtures=require('./fixtures/calendar-identity.json');
const budgetProgrammes=require('./fixtures/budget-committee-programmes.json');
require('./navigation-history.test.cjs');
test('Budget committee 24 has one current programme; old ST35 and provenance remain historical',()=>{
 const before=JSON.stringify(budgetProgrammes),events=U.canonicalCalendar(budgetProgrammes);
 assert.equal(events.length,1);const e=events[0];
 assert.equal(e.id,'psp:invite:291524');assert.equal(e.agenda_items.length,10);
 assert.ok(e.agenda_items[1].title.includes('Akademie věd'));
 assert.ok(!e.agenda_items.some(i=>i.print_no==='35'));
 assert.equal(e.programme_history.length,1);
 assert.ok(e.programme_history[0].agenda_items.some(i=>i.print_no==='35'));
 assert.equal(e.source_urls.length,2);assert.equal(e.source_records.length,2);
 assert.deepEqual(events,U.canonicalCalendar([...budgetProgrammes].reverse()));
 assert.deepEqual(events,U.canonicalCalendar(events));
 assert.equal(JSON.stringify(budgetProgrammes),before);
 assert.deepEqual(e.agenda_items,budgetProgrammes[1].agenda_items);
});
test('Historical programme relevance does not leak into current card or filters',()=>{
 const {context,run}=appContext();context.fixtures=budgetProgrammes;
 run("S.events=fixtures;S.rels=[{entity_type:'event',entity_id:fixtures[0].id,score:3},{entity_type:'agenda_item',entity_id:fixtures[0].agenda_items.find(i=>i.print_no==='35').id,score:3}]");
 assert.equal(run('eventRel(U.canonicalCalendar(S.events)[0]).score'),0);
 assert.match(run('programmeHistory(U.canonicalCalendar(S.events)[0])'),/Historický program/);
 assert.match(run('programmeHistory(U.canonicalCalendar(S.events)[0])'),/291189/);
 assert.match(run('programmeHistory(U.canonicalCalendar(S.events)[0])'),/data-print="35"/);
 run("S.rels.push({entity_type:'agenda_item',entity_id:fixtures[1].agenda_items[4].id,score:8,level:'high'})");
 assert.equal(run('eventRel(U.canonicalCalendar(S.events)[0]).score'),8);
});
test('Committee revision needs official source proof, matching identity and substantial programme evidence',()=>{
 const [old,current]=budgetProgrammes;
 const reject=patch=>assert.equal(U.canonicalCalendar([old,{...current,...patch}]).length,2);
 for(const patch of [{meeting_no:'25'},{event_date:'2026-10-13'},{event_time:'15:00:00'},{organ_name:'Jiný výbor'},{source_url:'https://example.org/291524'},{raw:{}},{agenda_items:current.agenda_items.slice(0,2)}])reject(patch);
 const p=current.raw.calendar_observation;
 for(const change of [{sha256:null},{observed_at:null},{date:'2026-10-13'},{url:'https://example.org/'},{invitation_ids:[old.id,current.id]},{invitation_ids:[]}])reject({raw:{...current.raw,calendar_observation:{...p,...change}}});
 assert.equal(U.canonicalCalendar([{...old,room:'101'},{...current,room:'102'}]).length,2);
 const simultaneous={...old,raw:{...old.raw,calendar_observation:{...p,invitation_ids:[old.id]}}};
 assert.equal(U.canonicalCalendar([simultaneous,current]).length,2);
});
test('Official public-event publications resolve to two canonical events without losing sources',()=>{
 const before=JSON.stringify(calendarFixtures),resolved=U.canonicalCalendar(calendarFixtures);
 assert.equal(resolved.length,2);assert.deepEqual(resolved,U.canonicalCalendar([...calendarFixtures].reverse()));
 assert.equal(JSON.stringify(calendarFixtures),before);
 for(const e of resolved){assert.equal(e.source_ids.length,2);assert.equal(e.source_records.length,2);assert.equal(e.source_urls.length,2);assert.equal(e.raw.invitation_documents.length,2);for(const i of e.agenda_items)assert.equal(i.source_item_ids.length,2);}
 assert.deepEqual(resolved.map(e=>e.agenda_items.length).sort(),[4,5]);
 assert.ok(resolved.some(e=>e.agenda_items.some(i=>i.title.includes('stream 1'))));
});
test('Identity requires compatible date, time, type, organ and independent agenda evidence',()=>{
 const e=U.canonicalCalendar(calendarFixtures)[0],a=e.source_records[0],b=e.source_records[1];
 for(const patch of [{event_time:null},{event_date:'2026-10-01'},{event_time:'10:00:00'},{event_type:'kulatý stůl'},{status:'cancelled'},{raw:{invitation_time_conflict:true}}])assert.equal(U.sameCalendarEvent(a,{...b,...patch}),false);
 assert.equal(U.sameCalendarEvent({...a,organ_name:'A'},{...b,organ_name:'B'}),false);
 assert.equal(U.sameCalendarEvent({...a,room:'108'},{...b,room:'205'}),false);
 assert.equal(U.sameCalendarEvent({...a,raw:{},agenda_items:[]},{...b,raw:{},agenda_items:[]}),false);
 assert.equal(U.canonicalCalendar([{...a,event_time:null},{...b,event_time:null}]).length,2);
});
test('Canonical identity does not merge by transitive similarity or discard original metadata',()=>{
 const e=U.canonicalCalendar(calendarFixtures)[0],a={...e.source_records[0],room:'108'},b={...e.source_records[1]},c={...b,id:b.id+'z',room:'205'};
 assert.equal(U.canonicalCalendar([a,b,c]).length,2);
 const projected=U.canonicalCalendar([{...a,annotation:'human' },b])[0];
 assert.equal(projected.source_records[0].annotation,'human');
});
test('Calendar categories distinguish event type without using relevance',()=>{
 for(const [event_type,expected] of [['plénum','plenary'],['podvýbor','committee'],['seminář','seminar'],['kulatý stůl','roundtable'],['akce','other']])assert.equal(U.calendarCategory({event_type,score:9}),expected);
});
test('Canonical card relevance includes all original event and agenda identities',()=>{
 const {context,run}=appContext();context.fixtures=calendarFixtures;
 run("S.events=fixtures;S.rels=[{entity_type:'agenda_item',entity_id:fixtures[0].agenda_items[0].id,score:9,level:'high'}]");
 assert.equal(run('Math.max(...U.canonicalCalendar(S.events).map(e=>eventRel(e).score))'),9);
});
function appContext({storedInstitution,foundationUI=false,calendarTopics=false}={}){
 const storage=new Map([['unrelated','keep']]),app={innerHTML:''},button={};
 if(storedInstitution)storage.set('pm_institution',storedInstitution);
 const nodes={'#app':app,'#send':button,'#login-form':{reportValidity:()=>true},'#em':{value:' Person@Example.com ',reportValidity:()=>true},'#pw':{value:'test-only-password'},'#auth-message':{textContent:''}};
 const context=vm.createContext({window:{PSP_CONFIG:{FOUNDATION_UI:foundationUI},PSPUtils:U,PSPRelevance:require('../app/relevance-ui.js'),addEventListener:()=>{}},document:{querySelector:s=>nodes[s]||null,querySelectorAll:()=>[]},
  localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,String(v)),removeItem:k=>storage.delete(k)},
  location:{hash:''},URLSearchParams,console,Date,Intl});
 if(calendarTopics){
  Object.assign(context.window,{
   OC_TOPIC_GROUPS:{test:['Platformová práce','Hazard a ochrana hráčů','Platby a finanční infrastruktura']},
   OC_TITLE_TOPIC_PATTERNS:{'Platformová práce':require('../config/thematic-topics.json').topics.find(rule=>rule.id==='topic-rule-02').regulated_subjects.filter(pattern=>pattern.startsWith('platformov'))},
   OC_CALENDAR_TITLE_PHRASES:{'Hazard a ochrana hráčů':['ochrana hráčů'],'Platby a finanční infrastruktura':['platební služby']},
  });
  vm.runInContext(fs.readFileSync(require.resolve('../app/workspace.js'),'utf8'),context);
 }
 vm.runInContext(fs.readFileSync(require.resolve('../app/app-v2.js'),'utf8'),context);
 return {context,storage,app,nodes,run:code=>vm.runInContext(code,context)};
}
test('Monitoring freshness accepts standalone collection receipts and excludes document runs',()=>{
 const {run}=appContext();
 const query=new URL(run('monitoringHealthPath'),'https://fixture.invalid').searchParams;
 assert.equal(query.get('message'),'in.(normal,collect)');
 assert.equal(query.get('order'),'finished_at.desc');
 assert.equal(query.get('limit'),'1');
});
test('Global legislation search uses the current input and clears unrelated context filters',()=>{
 const {context,run,nodes}=appContext();nodes['#search']={value:'48'};
 run("S.search='old';S.view='changes';S.type='plenary';S.relevantOnly=true;rememberWorkspace=()=>{}");
 run('searchLegislation()');const q=new URLSearchParams(context.location.hash.split('?')[1]);
 assert(context.location.hash.startsWith('#foundation/prints?'));assert.equal(q.get('q'),'48');assert.equal(q.get('relevant'),'0');assert.equal(q.get('type'),'all');assert.equal(run('S.view'),'prints');
 let calls=0;context.reload=()=>calls++;run('load=reload');run('searchLegislation()');assert.equal(calls,1);
});

test('Authenticated GETs deduplicate, retry 401 once and clear private cache on account change',async()=>{
 const {context,run}=appContext();let calls=0;
 context.fetch=async()=>{calls++;return {ok:true,status:200,json:async()=>[{id:calls}]};};
 run("save({access_token:'user-a',refresh_token:'r',user:{id:'a'}})");
 await Promise.all([run("request('/same')"),run("request('/same')")]);assert.equal(calls,1);
 run("save({access_token:'user-b',refresh_token:'r',user:{id:'b'}})");await run("request('/same')");assert.equal(calls,2);
 context.fetch=async url=>{calls++;return url.includes('/auth/')?{ok:true,status:200,json:async()=>({access_token:'new-b',user:{id:'b'}})}:{ok:calls>3,status:calls>3?200:401,json:async()=>[]};};
 await run("request('/retry')");assert.equal(calls,5);
});

test('HTTP 402 stops repeat reads; logout discards a late private response',async()=>{
 const {context,run}=appContext();let calls=0;
 run("save({access_token:'a',user:{id:'a'}})");context.fetch=async()=>{calls++;return {ok:false,status:402,json:async()=>({})};};
 await assert.rejects(run("request('/first')"),e=>e.status===402);
 await assert.rejects(run("request('/second')"),e=>e.status===402);assert.equal(calls,1);
 let finish;context.fetch=()=>new Promise(r=>finish=r);run('serviceBlockedUntil=0');
 const pending=run("request('/private')");await new Promise(setImmediate);run('logout()');finish({ok:true,status:200,json:async()=>['secret']});await assert.rejects(pending,/AUTH/);
 assert.equal(run('readCache.peek(JSON.stringify(["/private",null]))'),null);
});

test('A slow health check never blocks useful calendar data',async()=>{
 const {context,run}=appContext();context.read=async path=>path.includes('sync_runs')?new Promise(()=>{}):[];
 run("render=()=>{};S.view='calendar';apiAll=read;api=read");await run('load()');assert.equal(run('S.loading'),false);assert.equal(run('S.calendarAvailable'),true);
});

test('Calendar relevance keeps official event and agenda aliases without reading the global inventory',async()=>{
 const {context,run}=appContext(),paths=[];
 context.rows=[{id:'event',source_ids:['event-source'],agenda_items:[{id:'item',source_item_ids:['item-source']}]}];
 context.read=async path=>{paths.push(path);return [{entity_id:'item-source',score:8}];};
 run('apiAll=read');const result=await run('calendarRelevance(rows)');
 assert.equal(result.length,1);assert.equal(result[0].score,8);
 const ids=paths.map(path=>new URL('http://local'+path).searchParams.get('entity_id')).join();
 for(const id of ['event','event-source','item','item-source'])assert(ids.includes('"'+id+'"'));
 assert(paths.every(path=>path.includes('&entity_id=in.')));
});

test('Production week alignment shares a calendar view only for the same actual date bounds',async()=>{
 const {context,run}=appContext(),paths=[];
 context.read=async path=>{paths.push(path);return [];};
 run("render=()=>{};apiAll=read;api=read;S.view='calendar';S.from='2026-10-28';S.days=7");
 await run('load()');const first=paths.length;
 assert(paths.some(p=>p.includes('event_date=gte.2026-10-26')&&p.includes('event_date=lt.2026-11-02')));
 run("S.from='2026-10-30'");await run('load()');assert.equal(paths.length,first);
 run("S.from='2026-11-02'");await run('load()');assert(paths.length>first);
 assert(paths.some(p=>p.includes('event_date=gte.2026-11-02')&&p.includes('event_date=lt.2026-11-09')));
});

test('Fetch timeout covers a stalled JSON body and reports a bounded failure',async()=>{
 const {context,run}=appContext();context.setTimeout=fn=>setTimeout(fn,5);context.clearTimeout=clearTimeout;context.AbortController=AbortController;
 context.fetch=async()=>({ok:true,json:()=>new Promise(()=>{})});await assert.rejects(run("fetchJSON('/local')"),/TIMEOUT/);
});

test('Open Chamber separates sidebar navigation from the workspace and retains account controls',()=>{
 const {run,app}=appContext();run('bind=()=>{};render()');
 assert.match(app.innerHTML,/<aside class="oc-sidebar"/);assert.match(app.innerHTML,/<main class="shell"/);
 assert.equal((app.innerHTML.match(/data-view=/g)||[]).length,4);
 assert(app.innerHTML.indexOf('</aside>')<app.innerHTML.indexOf('<main'));
 assert.match(app.innerHTML,/id="password-settings"/);assert.match(app.innerHTML,/id="out"/);
});

test('Display event groups preserve unknowns, official subtypes and source data',()=>{
 const rows=['plénum','výbor','podvýbor','komise','odborná komise','seminář','kulatý stůl','konference','veřejné slyšení','slyšení','mezinárodní akce','event','akce'].map(event_type=>({event_type}));
 const before=JSON.stringify(rows);
 assert.equal(rows.filter(e=>U.calendarMatches(e)).length,13);
 assert.equal(rows.filter(e=>U.calendarMatches(e,'parliamentary')).length,5);
 assert.equal(rows.filter(e=>U.calendarMatches(e,'expert')).length,6);
 assert.equal(rows.filter(e=>U.calendarMatches(e,'all','komise')).length,1);
 assert.equal(JSON.stringify(rows),before);
 const generic={event_type:'event',source_url:'https://public.psp.cz/zprava/1',title:'Seminář o bydlení'};
 assert.equal(U.calendarKind(generic).type,'seminář');
 assert.equal(U.calendarKind({...generic,source_url:'https://example.org'}).group,'unknown');
 assert.equal(U.calendarKind({...generic,title:'Informace o semináři'}).group,'unknown');
 assert.equal(U.calendarKind({...generic,title:'Setkání',raw:{public_context:'Seminář jiné události'}}).group,'unknown');
 assert.equal(U.calendarKind({...generic,title:'Setkání',raw:{section:'Semináře, konference a kulaté stoly'}}).type,'event');
 assert.equal(U.calendarKind({...generic,event_type:'výbor'}).group,'parliamentary');
});

test('Contextual search is separated from filters without changing its input contract',()=>{
 const {run,app}=appContext();run('bind=()=>{};render()');
 assert.equal((app.innerHTML.match(/id="search"/g)||[]).length,1);
 const search=app.innerHTML.indexOf('id="search"'),filters=app.innerHTML.indexOf('class="toolbar"');
 assert(search<filters);assert.match(app.innerHTML,/Hledat v aktuální sekci/);
 assert.match(app.innerHTML,/aria-label="Filtry aktuálního pohledu"/);
});

test('Compact header keeps search handlers and moves a truthful freshness indicator to the sidebar',()=>{
 const {context,run,nodes}=appContext(),moved=[],handler=()=>{},freshness={};
 nodes['.top']={insertBefore:(el,before)=>moved.push(el)};nodes['.oc-search']={};nodes['#search-legislation']={onclick:handler};nodes['.account-actions']={};
 nodes['.oc-freshness-indicator']=freshness;nodes['.oc-sidebar-foot']={replaceChildren:el=>moved.push(el)};nodes['.oc-workspace-meta']={hidden:false};
 context.document.createElement=()=>({children:[],appendChild(el){this.children.push(el);}});run('compactWorkspaceHeader()');
 assert.equal(moved[0].className,'oc-header-search');assert.equal(moved[0].children[0],nodes['.oc-search']);assert.equal(moved[0].children[1].onclick,handler);assert.equal(moved[1],freshness);assert.equal(nodes['.oc-workspace-meta'].hidden,true);
});


test('Workspace restores independent section positions, open details and focus after the content is ready',()=>{
 const {context,run,nodes}=appContext();let top=null,focused=false;const detail={open:true},link={getAttribute:()=> '#foundation/print/c',focus:()=>focused=true};
 context.window.scrollY=420;context.window.scrollTo=(x,y)=>top=y;context.window.requestAnimationFrame=f=>f();
 context.document.activeElement=link;context.document.querySelectorAll=selector=>selector.includes('details')?[detail]:[link];
 context.location.hash='#foundation/changes/overview?days=14';run('renderedLocation=location.hash;rememberWorkspace()');
 assert.equal(run("sectionLocations.get('overview')"),context.location.hash);
 context.window.scrollY=0;detail.open=false;nodes['#workspace-main [role="status"]']={};run('restoreWorkspace()');assert.equal(top,null);
 delete nodes['#workspace-main [role="status"]'];run('restoreWorkspace()');assert.equal(top,420);assert.equal(detail.open,true);assert.equal(focused,true);
});

test('Delayed route restoration never steals focus while search is being edited',()=>{
 const {context,run}=appContext();let focused=false,scrolled=false;
 context.document.activeElement={matches:s=>s==='input,textarea,select'};
 context.window.requestAnimationFrame=f=>f();context.window.scrollTo=()=>scrolled=true;
 context.document.querySelector=()=>({focus:()=>focused=true});
 context.location.hash='#foundation/changes/overview?q=pla';run('restoreWorkspace()');
 assert.equal(focused,false);assert.equal(scrolled,false);
});

test('Overview navigation clears a search even when Overview is already active',()=>{
 const {context,run}=appContext();context.location.hash='#foundation/changes/overview?q=83';
 run("S.search='83';S.view='overview';rememberWorkspace=()=>{};goHome()");
 assert.equal(run('S.search'),'');assert.match(context.location.hash,/q=&/);assert.equal(run('S.view'),'overview');
});

test('Freshness indicates the actual incomplete sync without claiming all data is current',()=>{
 const {run}=appContext();run("S.health={status:'partial',finished_at:'2026-10-27T05:30:00Z'}");
 const html=run('freshnessIndicator()');assert.match(html,/Poslední synchronizace/);assert.match(html,/neúplná/);assert.doesNotMatch(html,/Data aktuální/);
});

test('Calendar shows seven day columns and prioritizes parliamentary events without dropping other types',()=>{
 const {context,run}=appContext();context.sample=[{id:'mission',institution:'PSP',event_type:'mezinárodní akce',title:'Zahraniční cesta',event_date:'2026-10-27',event_time:'08:00',agenda_items:[]},{id:'committee',institution:'PSP',event_type:'výbor',title:'Jednání výboru',event_date:'2026-10-27',event_time:'09:00',agenda_items:[]}];
 run("S.from='2026-10-27';S.days=7");
 const html=run('renderCalendar(sample)');assert.equal((html.match(/class="oc-week-day /g)||[]).length,7);assert(html.indexOf('Jednání výboru')<html.indexOf('Zahraniční cesta'));assert.match(html,/Zahraniční cesta/);
});

test('Work week aligns to Monday across month and DST boundaries, preserving weekend access',()=>{
 const {context,run}=appContext();run("S.view='calendar';S.from='2026-11-01';S.days=7");
 assert.equal(run('calendarWindow().from'),'2026-10-26');assert.equal(run('calendarWindow().to'),'2026-11-02');
 context.sample=[{id:'sat',institution:'PSP',event_type:'seminář',title:'Sobota',event_date:'2026-10-31',agenda_items:[]}];
 let html=run('renderCalendar(sample)');assert.match(html,/work-week/);assert.match(html,/--calendar-days:5/);assert.match(html,/is-weekend/);assert.match(html,/1 o víkendu/);assert.match(html,/value="2026-10-31"/);
 run('S.calendarWeekend=true');html=run('renderCalendar(sample)');assert.match(html,/show-weekends/);assert.match(html,/--calendar-days:7/);
 run("S.from=U.addDays(calendarWindow().from,7)");assert.equal(run('calendarWindow().from'),'2026-11-02');
 run("S.days=1;S.from='2026-11-01'");assert.equal(run('calendarWindow().from'),'2026-11-01');
});

test('Calendar cards keep time and type together, separate proven relevance and defer all agenda content',()=>{
 const {context,run}=appContext();context.sample={id:'one',institution:'PSP',event_type:'výbor',title:'Jednání',event_date:'2026-10-27',event_time:'09:00',agenda_items:[{id:'item',title:'Podrobný bod programu',print_no:'98'}]};
 let html=run('calendarItem(sample)');assert.match(html,/<time>09:00<\/time><span class="oc-calendar-kind">Výbor/);assert.doesNotMatch(html,/Podrobný bod programu|Tematická shoda/);
 run("S.rels=[{entity_type:'event',entity_id:'one',score:9,level:'high',reason:'Mobilita'}]");html=run('calendarItem(sample)');assert.match(html,/oc-calendar-match/);assert(html.indexOf('oc-calendar-match')>html.indexOf('</strong>'));
});

test('Event panel preserves complete title, available facts, agenda, print links and source only',()=>{
 const {context,run}=appContext();context.sample={id:'one',institution:'PSP',event_type:'výbor',title:'Úplný název jednání',organ_name:'Výbor',event_date:'2026-10-27',event_time:'09:00',location:'Praha',room:'205',source_url:'https://www.psp.cz/sqw/hp.sqw',agenda_items:[{id:'i',title:'Bod programu',print_no:'98'}]};
 const html=run('eventDetailHtml(sample)');for(const part of ['Úplný název jednání','Praha','205','09:00','Bod programu','data-print="98"','https://www.psp.cz/sqw/hp.sqw'])assert(html.includes(part));
 assert.doesNotMatch(html,/Nejvyšší relevance|Outlook.*button/);
 context.empty={id:'none',event_type:'seminář',title:'Bez podkladů',agenda_items:[]};const absent=run('eventDetailHtml(empty)');assert.doesNotMatch(absent,/<dt>Čas|<dt>Místo|<dt>Místnost|Oficiální zdroje|Související tisky/);assert.match(absent,/Program není/);
});

test('Calendar weekend mode is URL state and event drawer closes without discarding the weekly view',()=>{
 const {context,run,nodes}=appContext();context.location.hash='#calendar?from=2026-10-26&days=7&weekends=1&day=2026-10-31';run('applyInformationRoute()');assert.equal(run('S.calendarWeekend'),true);assert.equal(run('S.calendarDay'),'2026-10-31');
 let closed=false,removed=false,restored=false;nodes['.oc-event-drawer']={close:()=>closed=true,remove:()=>removed=true};context.origin={isConnected:true,focus:()=>restored=true};run('calendarDetailFocus=origin;closeModal()');assert(closed&&removed&&restored);assert.equal(run('S.calendarDay'),'2026-10-31');assert.equal(run('S.view'),'calendar');
});

test('Calendar routing restores its own filters and dossier keeps the calendar active',()=>{
 const {context,run}=appContext();context.location.hash='#calendar?from=2026-10-15&days=14&q=semin%C3%A1%C5%99&group=expert&calendarType=seminar';run('applyInformationRoute()');
 assert.equal(run('S.days'),14);assert.equal(run('S.calendarGroup'),'expert');assert.equal(run('S.search'),'seminář');
 const origin=context.location.hash;context.window.PSPInformationUI={route:()=>({id:'c',q:new URLSearchParams('return='+encodeURIComponent(origin))})};context.location.hash='#foundation/print/c';run('applyInformationRoute()');assert.equal(run('S.view'),'calendar');
});

test('Plenary presentation groups explicit readings and preserves every item and official order',()=>{
 const {context,run}=appContext();
 context.meeting={id:'plenary',event_type:'plénum'};
 context.items=[{id:'third',title:'Návrh zákona, třetí čtení',position:1},{id:'unknown',title:'Zpráva o činnosti',position:2},{id:'second',title:'Návrh zákona, 2. čtení',position:3},{id:'ambiguous',title:'První čtení a druhé čtení',position:4}];
 assert.equal(run('agendaReading(items[0])'),3);assert.equal(run('agendaReading(items[2])'),2);assert.equal(run('agendaReading(items[3])'),0);
 const official=run("agendaBody(meeting,items,'official')"),grouped=run("agendaBody(meeting,items,'reading')");
 assert(official.indexOf('třetí čtení')<official.indexOf('2. čtení'));
 assert(grouped.indexOf('Druhé čtení')<grouped.indexOf('Třetí čtení'));
 for(const html of [official,grouped]){assert.equal((html.match(/class="agenda-block"/g)||[]).length,4);for(const item of context.items)assert(html.includes(item.title));}
 assert.deepEqual(context.items.map(x=>x.id),['third','unknown','second','ambiguous']);
});

test('Briefing loads only existing lightweight calendar inputs and reports calendar failure independently',async()=>{
 const {context,run}=appContext(),calls=[];
 context.read=async path=>{calls.push(path);return []};
 run("render=()=>{};C.FOUNDATION_UI=true;S.view='overview';apiAll=read;api=read");await run('load()');
 assert.equal(calls.length,3);assert(calls.every(p=>!p.includes('/amendments?')&&!p.includes('/monitor_alerts?')));
 context.fail=async()=>{throw Error('network')};run('apiAll=fail;api=fail');await run('load({force:true})');
 assert.equal(run('S.loading'),false);assert.match(run('S.loadError'),/nepodařilo/);
});

test('Overview does not inherit a hidden relevance filter and still respects an explicit selection',()=>{
 const {context,run,storage}=appContext();storage.set('pm_relevant','true');
 assert.equal(run('S.relevantOnly'),false);
 context.window.PSPInformationUI={route:()=>({view:'overview',q:new URLSearchParams()})};
 run("location.hash='#foundation/changes/overview';S.relevantOnly=true;applyInformationRoute()");
 assert.equal(run('S.relevantOnly'),false);
 context.window.PSPInformationUI.route=()=>({view:'overview',q:new URLSearchParams('relevant=1')});
 run('applyInformationRoute()');assert.equal(run('S.relevantOnly'),true);
});

test('Calendar preview prioritizes relevant items without dropping the full programme',()=>{
 const {context,run}=appContext({foundationUI:true,calendarTopics:true});
 context.meeting={id:'m',event_date:'2026-10-14',event_time:'07:30',event_type:'committee',title:'Výbor',agenda_items:[{id:'a',item_no:1,title:'Zahájení'},{id:'b',item_no:2,title:'Platformová práce'},{id:'c',item_no:3,title:'Různé'}]};
 run("S.rels=[{entity_type:'agenda_item',entity_id:'b',score:9,level:'high',topics:[{topic:'Platformová práce'}]}]");
 const preview=run('eventCard(meeting)');assert.match(preview,/Platformová práce/);assert.match(preview,/data-event="m"/);
 assert.doesNotMatch(preview,/Zahájení|Různé|0\/10/);
 assert.equal(context.meeting.agenda_items.length,3);assert.equal(context.meeting.agenda_items[0].id,'a');
});

const authResponse=(status,data)=>({ok:status===200,status,headers:{get:()=> 'application/json'},json:async()=>data});
test('Calendar loads independently of legacy PN and reports loading immediately',async()=>{
 const {context,run,app}=appContext(),calls=[],pending=[];
 context.delayed=path=>{calls.push(path);return new Promise(resolve=>pending.push(resolve))};
 run('bind=()=>{};apiAll=delayed;api=delayed');const work=run('load()');
 assert.equal(run('S.loading'),true);assert.match(app.innerHTML,/role="status"/);assert.doesNotMatch(run('renderCalendar([])'),/nejsou události/);
 assert.equal(calls.length,3);assert.ok(calls.every(p=>!p.includes('/amendments?')&&!p.includes('/monitor_alerts?')));
 pending.forEach(resolve=>resolve([]));await work;assert.equal(run('S.loading'),false);
});
test('Repeated loading reuses in-flight requests; new feed is immediate and ignores old results',async()=>{
 const {context,run}=appContext(),pending=[];let calls=0;
 context.delayed=path=>{calls++;if(path.includes("thematic_relevance"))return Promise.resolve([]);return new Promise(resolve=>pending.push(resolve))};
 run('render=()=>{};apiAll=delayed;api=delayed');const first=run('load()'),second=run('load()');assert.equal(calls,3);
 run("C.FOUNDATION_UI=true;S.view='changes'");await run('load()');assert.equal(calls,3);assert.equal(run('S.loading'),false);
 pending.forEach(resolve=>resolve([{id:'old-calendar'}]));await Promise.all([first,second]);assert.equal(run('S.events.length'),0);
});
test('Calendar fetch failure shows retry rather than claiming there are no events',async()=>{
 const {context,run,app}=appContext();context.fail=async()=>{throw Error('network')};run('bind=()=>{};apiAll=fail;api=fail');await run('load()');
 assert.match(app.innerHTML,/Zkusit znovu/);assert.doesNotMatch(run('renderCalendar([])'),/nejsou události/);assert.equal(run('S.loading'),false);
});
test('Password login uses token endpoint, normalizes email, stores only session and clears password',async()=>{
 const {context,storage,nodes,run}=appContext();let request;
 context.fetch=async(url,opts)=>{request={url,...opts};return authResponse(200,{access_token:'test-access',refresh_token:'test-refresh',expires_in:3600});};
 run("C.SUPABASE_URL='https://auth.example';load=async()=>{};");await run('signInPassword()');
 assert.equal(request.url,'https://auth.example/auth/v1/token?grant_type=password');
 assert.deepEqual(JSON.parse(request.body),{email:'person@example.com',password:'test-only-password'});
 assert.equal(storage.get('pm_tok'),'test-access');assert.equal(nodes['#pw'].value,'');assert.ok(!JSON.stringify([...storage]).includes('test-only-password'));
});
test('Failed password login does not save session and gives a useful error',async()=>{
 const {context,storage,nodes,run}=appContext();context.fetch=async()=>authResponse(400,{code:'invalid_credentials'});
 await run('signInPassword()');assert.equal(storage.has('pm_tok'),false);assert.match(nodes['#auth-message'].textContent,/E-mail nebo heslo/);assert.equal(nodes['#pw'].value,'');
});
test('Auth failure handles non-JSON/network errors without exposing response or password',async()=>{
 const {context,nodes,run}=appContext();context.fetch=async()=>({ok:false,status:502,headers:{get:()=> 'text/html'},json:()=>{throw Error('must not parse')}});
 await run('signInPassword()');assert.match(nodes['#auth-message'].textContent,/Požadavek/);
 context.fetch=async()=>{throw Error('private request details')};nodes['#pw'].value='another-test-password';await run('signInPassword()');assert.match(nodes['#auth-message'].textContent,/připojení/);assert.doesNotMatch(nodes['#auth-message'].textContent,/private/);
});
test('OTP keeps signup disabled, uses documented redirect query and blocks repeat sends',async()=>{
 const {context,nodes,run}=appContext();let requests=[];context.location.origin='https://app.example';
 context.fetch=async(url,opts)=>{requests.push({url,...opts});return authResponse(429,{code:'over_email_send_rate_limit'})};
 await run('send()');assert.match(nodes['#auth-message'].textContent,/Limit odesílání/);await run('send()');assert.equal(requests.length,1);
 assert.match(requests[0].url,/otp\?redirect_to=https%3A%2F%2Fapp.example/);assert.equal(JSON.parse(requests[0].body).create_user,false);
 assert.match(run("authError({code:'otp_disabled'},422)"),/povoleného účtu/);
});
test('Login in flight cannot overwrite logout and duplicate submission is suppressed',async()=>{
 const {context,storage,run}=appContext();let complete,count=0;context.fetch=()=>{count++;return new Promise(resolve=>complete=resolve)};
 run('closeModal=()=>{}');const first=run('signInPassword()');await run('signInPassword()');run('logout()');complete(authResponse(200,{access_token:'late',refresh_token:'late'}));await first;
 assert.equal(count,1);assert.equal(storage.has('pm_tok'),false);
});
test('Password settings require matching passwords and authenticated user update only',async()=>{
 const {context,run}=appContext();let request;
 const fields={'#new-password':{value:'new-test-password'},'#repeat-password':{value:'different'},'#password-message':{},button:{}};
 context.evt={preventDefault(){},currentTarget:{dataset:{},reportValidity:()=>true,querySelector:s=>fields[s]}};
 context.fetch=async(url,opts)=>{request={url,...opts};return authResponse(200,{id:'test-user'})};
 run("save({access_token:'test-access',refresh_token:'test-refresh'});C.SUPABASE_URL='https://auth.example'");
 await run('updatePassword(evt)');assert.equal(request,undefined);assert.match(fields['#password-message'].textContent,/neshodují/);
 fields['#repeat-password'].value='new-test-password';await run('updatePassword(evt)');
 assert.equal(request.url,'https://auth.example/auth/v1/user');assert.equal(request.method,'PUT');assert.equal(request.headers.Authorization,'Bearer test-access');assert.deepEqual(JSON.parse(request.body),{password:'new-test-password'});assert.equal(fields['#new-password'].value,'');assert.equal(fields.button.disabled,false);
});

test('Approved candidate routes PSP print links to one addressable master detail',async()=>{
 const {context,run}=appContext();let routed;
 context.history={replaceState:(state,title,url)=>{routed=url;}};
 run("C.FOUNDATION_UI=true;closeModal=()=>{};render=()=>{};");
 await run("printDetail('145','PSP')");
 assert.match(context.location.hash,/^#foundation\/print\/psp%3A10%3Aprint%3A145\?/);
 const origin=new URLSearchParams(context.location.hash.split('?')[1]).get('return');assert(origin.startsWith('#calendar?'));assert.equal(new URLSearchParams(origin.split('?')[1]).get('days'),'7');
 assert.equal(run('S.view'),'calendar');
});
test('Logout prevents a pending token refresh from restoring the session',async()=>{
 const {context,storage,run}=appContext();let finish;
 context.fetch=()=>new Promise(resolve=>{finish=resolve});
 run("save({access_token:'old',refresh_token:'refresh'});S.events=[{id:'private'}]");
 const pending=run('refresh()');run('logout()');
 finish({ok:true,json:async()=>({access_token:'late',refresh_token:'late-refresh'})});
 assert.equal(await pending,false);assert.equal(storage.has('pm_tok'),false);
 assert.equal(storage.get('unrelated'),'keep');assert.equal(run('S.events.length'),0);
});
test('Logout prevents a pending data load from rendering private records',async()=>{
 const {context,run,app}=appContext();const pending=[];
 context.delayed=()=>new Promise(resolve=>pending.push(resolve));
 run('apiAll=delayed;api=delayed;bind=()=>{}');const load=run('load()');run('logout()');
 const loginHtml=app.innerHTML;pending.forEach(resolve=>resolve([{id:'private'}]));
 await load;assert.equal(run('S.events.length'),0);assert.equal(app.innerHTML,loginHtml);
});
test('Prague day is independent of host timezone',()=>{assert.equal(U.dateKey(new Date('2026-09-17T22:30:00Z')),'2026-09-18')});
test('Sync health distinguishes stale data and partial runs',()=>{
 const now=Date.parse('2026-09-18T12:00:00Z');
 assert.match(U.syncHealth({finished_at:'2026-09-16T12:00:00Z',status:'success'},now),/36 hodin/);
 assert.match(U.syncHealth({finished_at:'2026-09-18T10:00:00Z',status:'partial'},now),/neúplná/);
 assert.equal(U.syncHealth({finished_at:'2026-09-18T10:00:00Z',status:'success'},now),'dokončena');
 assert.match(U.syncHealth({finished_at:'2026-09-18T10:00:00Z',status:'partial',stats:{stages:[{stage:'sync_calendar',status:'success'},{stage:'sync_senate',status:'partial'}]}},now),/— Senát$/);
});
test('REST action-date bounds include Prague midnight and DST transitions',()=>{
 assert.equal(U.midnight('2026-09-18'),'2026-09-18T00:00:00+02:00');
 assert.equal(U.midnight('2026-10-25'),'2026-10-25T00:00:00+02:00');
 assert.equal(U.midnight('2026-10-26'),'2026-10-26T00:00:00+01:00');
});
test('Forward and lookback windows have all selected days',()=>{
 assert.deepEqual(U.windowFor('2026-09-18',7,false),{from:'2026-09-18',to:'2026-09-25'});
 assert.deepEqual(U.windowFor('2026-09-18',7,true,'2026-09-18'),{from:'2026-09-12',to:'2026-09-19'});
 assert.deepEqual(U.windowFor('2026-09-01',7,true,'2026-09-18'),{from:'2026-09-01',to:'2026-09-08'});
 assert.equal(U.addDays('2026-10-25',1),'2026-10-26');
});
test('Joint events appear in both institutions, Senate-only never in PSP',()=>{
 assert.equal(U.institutionMatches('Senát','PSP'),false);assert.equal(U.institutionMatches('PSP','Senát'),false);
 assert.equal(U.institutionMatches('PSP + Senát','PSP'),true);assert.equal(U.institutionMatches('PSP + Senát','Senát'),true);
});
test('No synthetic agenda and inactive rows do not leak into relevance',()=>{
 assert.deepEqual(U.activeItems({}),[]);
 assert.deepEqual(U.activeItems({agenda_items:[{id:1,status:'removed'},{id:2,status:'inactive'},{id:3,status:'active'}]}).map(i=>i.id),[3]);
});

test('Water seminar preview stays compact while complete agenda remains in detail',()=>{
 const {run,context}=appContext();
 const titles=['I. 08:30–08:45 | ÚVODNÍ SLOVO • Ing. Monika Oborná, předsedkyně Zemědělského výboru','II. 08:45–10:15 | ODBORNÉ PREZENTACE A EXPERTNÍ PANEL • Prof. JUDr. Milan Damohorský, Univerzita Karlova','III. 10:15–11:40 | POLITICKÝ PANEL: Voda pro Česko • zástupci parlamentních klubů','IV. 11:40–11:45 | ZÁVĚREČNÉ SLOVO'];
 const e={agenda_items:titles.map((title,i)=>({id:String(i),position:i+1,title}))};
 const preview=U.agendaPreview(e);assert(preview.length<420);assert.match(preview,/1 dalších/);assert.doesNotMatch(preview,/Monika Oborná|Damohorský/);
 context.event=e;context.item=e.agenda_items[0];assert.match(run('itemHtml(event,item)'),/Monika Oborná/);
 assert.equal(e.agenda_items[0].title,titles[0]);
});

test('Print detail distinguishes a PN vote, bill approval and committee advice',()=>{
 const {context,run}=appContext();
 context.print={id:'PSP:83',print_no:'83',title:'Doprava',metadata:{plenary_votes:[{kind:'amendment',sd:'1436',label:'D',vote_no:16,yes:92,no:50,result:'přijat'}],committee_positions:[{context:'Stanovisko výboru',recommendations:[{sd:'1437',label:'B',position:'nedoporučující'}]}]}};
 const html=run('printDetailHtml(print,[],[],[])');
 assert.match(html,/PN 1436 \(D\)/);assert.match(html,/92 pro, 50 proti/);assert.match(html,/nedoporučující/);
 assert.equal(U.meaningfulObservation({title:'Česky'}),false);
 assert.equal(U.meaningfulObservation({title:'Přejít na navigaci sekce'}),false);
 assert.equal(U.meaningfulObservation({title:'Usnesení k tisku 83'}),true);
});

test('Relevant filter applies consistently to the change feed',()=>{
 const {run}=appContext();
 run("S.from='2026-09-23';S.days=7;S.alerts=[{id:'a',occurred_at:'2026-09-23T12:00:00+02:00',institution:'PSP',relevance_score:3,print_no:'83',alert_type:'Hlasování',summary:'Výsledek'}]");
 assert.equal(run('S.relevantOnly=false;changes().length'),1);
 assert.equal(run('S.relevantOnly=true;changes().length'),0);
});

test('Candidate UI requires explicit flag and never replaces Senate or Calendar',()=>{
 const {run,context}=appContext();
 context.window.PSP_CONFIG={FOUNDATION_UI:true}; // Existing C is captured at boot: no accidental runtime activation.
 assert(!run('renderChanges()').includes('iframe'));
 run("C.FOUNDATION_UI=true;S.institution='PSP'");
 context.window.PSPInformationUI={create:()=>({html:()=>'<section class="foundation">Production data</section>'})};
 assert(run('renderChanges()').includes('class="foundation"'));
 assert(!run('renderChanges()').includes('iframe'));
 run("S.institution='Senát'");assert(!run('renderChanges()').includes('iframe'));
 assert.equal(run('S.view'),'calendar');
});

test('Senate loading shares session GETs, sends bounded projections and provides a timeout',async()=>{
 const {context,run}=appContext();context.window.OCSenate=require('../app/senate.js');
 let calls=[];context.AbortSignal={timeout:ms=>{assert.equal(ms,15000);return 'bounded-signal';}};
 context.mockRequest=async(path,range,retried,signal)=>{calls.push(path);return [];};
 run("render=()=>{};request=mockRequest;S.institution='Senát'");
 await Promise.all([run('load()'),run('load()')]);
 assert.equal(calls.length,2);assert(calls.every(p=>p.includes('institution=eq.Sen%C3%A1t')&&p.includes('limit=')));
 assert(!calls.some(p=>p.includes('/amendments')||p.includes('/monitor_alerts')));
 await run('load()');assert.equal(calls.length,2);
 run('authGeneration++');await run('load()');assert.equal(calls.length,4);
});

test('Senate HTTP 402 ends loading with a truthful error, never an empty success',async()=>{
 const {context,run}=appContext();context.window.OCSenate=require('../app/senate.js');context.AbortSignal=AbortSignal;
 context.blocked=async()=>{throw Error('Data request failed: 402');};
 run("render=()=>{};request=blocked;S.institution='Senát'");await run('load()');
 assert.equal(run('S.loading'),false);assert.match(run('S.loadError'),/HTTP 402/);
 assert.equal(run('senateCache.size'),0);
});

test('Senate response from a logged-out user cannot populate the next session',async()=>{
 const {context,run}=appContext();context.window.OCSenate=require('../app/senate.js');context.AbortSignal=AbortSignal;
 const pending=[];context.delayed=()=>new Promise(resolve=>pending.push(resolve));
 run("render=()=>{};request=delayed;S.institution='Senát'");const work=run('load()');
 run('authGeneration++;load.version++;senateCache.clear()');pending.forEach(resolve=>resolve([{id:'private'}]));await work;
 assert.equal(run("S.prints.some(x=>x.id==='private')"),false);
});

// Registered in the existing frontend CI entry point.
require('./senate.test.cjs');

test('Senate routes select their own workspace and keep PSP routes intact',()=>{
 const {context,run}=appContext();context.location.hash='#senate/prints';run('applyInformationRoute()');
 assert.equal(run('S.institution'),'Senát');assert.equal(run('S.view'),'prints');
 context.window.PSPInformationUI={route:()=>({registry:true,q:new URLSearchParams()})};context.location.hash='#foundation/prints';run('applyInformationRoute()');
 assert.equal(run('S.institution'),'PSP');assert.equal(run('S.view'),'prints');
});
test('Opening the home page shows PSP even after browsing the Senate',()=>{
 const {context,run}=appContext({storedInstitution:'Senát',foundationUI:true});
 assert.equal(run('S.institution'),'PSP');assert.equal(run('S.view'),'overview');
 context.location.hash='#senate/prints';run('applyInformationRoute()');
 assert.equal(run('S.institution'),'Senát');
 context.location.hash='';run('applyInformationRoute()');
 assert.equal(run('S.institution'),'PSP');assert.equal(run('S.view'),'overview');
});
test('Calendar shows a named round-table topic and a programme topic without a linked print',()=>{
 const {context,run}=appContext({foundationUI:true,calendarTopics:true});
 context.roundtable={id:'psp:public:a13979496f9f00c1',event_type:'kulatý stůl',institution:'PSP',event_date:'2026-12-08',
  title:'Kulatý stůl "Zodpovědné hraní: Ochrana hráčů, prevence a efektivní regulace"',source_url:'https://public.psp.cz/zprava/23188'};
 context.committee={id:'psp:invite:292804',event_type:'výbor',institution:'PSP',event_date:'2026-12-01',
  title:'Výbor pro sociální politiku – schůze č. 15',source_url:'https://public.psp.cz/sqw/text/text2.sqw?idd=292804',
  agenda_items:[{id:'sample-agenda',title:'Vládní návrh zákona o platformové práci /ST 301/',status:'active'}]};
 assert.equal(run('eventRel(roundtable).score'),0);
 assert.match(run('eventCard(roundtable)'),/has-agenda-relevance.*oc-calendar-topic.*Hazard a ochrana hráčů/);
 assert.match(run('calendarItem(roundtable)'),/has-agenda-relevance.*Hazard a ochrana hráčů/);
 assert.equal(run('agendaPrintKeys(committee,committee.agenda_items[0]).length'),0);
 assert.match(run('eventCard(committee)'),/has-agenda-relevance.*oc-calendar-topic.*Platformová práce/);
 assert.match(run('eventDetailHtml(committee)'),/agenda-block has-agenda-relevance.*oc-calendar-topic.*Platformová práce/);
 assert.doesNotMatch(run('eventDetailHtml(committee)'),/Téma v názvu|Tematické posouzení|Tematický signál/);
 assert.equal(run("eventRel({...roundtable,title:'Seminář: obecné otázky marketingu a plateb'}).topics"),undefined);
 assert.equal(run("eventRel({...committee,title:'Výbor pro platformovou práci – schůze č. 15',agenda_items:[]}).topics"),undefined);
});
test('Agenda distinguishes the item evidence from proof linked to a different source entity',()=>{
 const {context,run}=appContext({foundationUI:true,calendarTopics:true});
 context.event={institution:'PSP',period:10};
 context.item={id:'agenda-1',title:'Stav služeb'};
 context.assessments=[{entity_type:'agenda_item',entity_id:'agenda-1',regulatory_level:'potential',
  topics:[{topic:'Platby a finanční infrastruktura',reason:'Doložená diskuze o platebních službách.',source_versions:[{id:'agenda-1'}]}]}];
 run("S.rels=window.PSPRelevance.publicData(assessments,'/thematic_relevance?')");
 assert.match(run('compactAgendaItem(event,item)'),/oc-calendar-topic.*Platby.*Doložená diskuze/);
 context.assessments[0].topics[0].source_versions=[{id:'psp:10:print:301'}];
 run("S.rels=window.PSPRelevance.publicData(assessments,'/thematic_relevance?')");
 assert.equal(run('itemRel(item,event).context'),'print');
 assert.match(run('compactAgendaItem(event,item)'),/oc-calendar-topic.*Platby/);
 assert.doesNotMatch(run('compactAgendaItem(event,item)'),/Téma souvisejícího tisku/);
});
test('Senate calendar passes assessment rows from the protected projection to its agenda',async()=>{
 const {context,run}=appContext({foundationUI:true,calendarTopics:true});
 context.window.OCSenate=require('../app/senate.js');
 context.event={id:'senat:event:45942',event_type:'výbor',institution:'Senát',event_date:'2026-11-19',
  title:'1. schůze Výboru pro územní rozvoj, veřejnou správu a životní prostředí',
  source_url:'https://www.senat.cz/zpravodajstvi/akce.php?cinnost=jedna&id=45942'};
 const requests=[];
 context.read=async path=>{requests.push(path);return path.includes('/events?')?[context.event]:[];};
 context.relevanceRead=async path=>{requests.push(path);return [{entity_type:'event',entity_id:context.event.id,score:6,
  topics:[{topic:'Platby a finanční infrastruktura',reason:'Modelové posouzení pro test přenosu.'}]}];};
 run("render=()=>{};senateRead=read;apiAll=relevanceRead;S.institution='Senát';S.view='calendar'");
 await run('loadSenate()');
 assert(requests.some(path=>path.includes('/thematic_relevance?')&&decodeURIComponent(path).includes(context.event.id)));
 assert.match(run('eventCard(event)'),/has-agenda-relevance.*oc-calendar-topic.*Platby/);
 run("S.from='2026-11-19';S.calendarMode='week'");
 assert.match(run('senateContent()'),/oc-week-grid.*has-agenda-relevance.*oc-calendar-topic.*Platby/);
});
test('Senate session view cache survives section return but clears on account change',async()=>{
 const {context,run}=appContext();context.window.OCSenate=require('../app/senate.js');context.respond=async()=>[];
 run("render=()=>{};request=respond;S.institution='Senát'");await run('load()');
 assert(run('sectionCache.size')>0);assert.equal(run('S.calendarAvailable'),true);
 run("S.view='prints'");await run('load()');assert.equal(run('S.loading'),false);
 run('clearUserReads()');assert.equal(run('sectionCache.size'),0);assert.equal(run('senateCache.size'),0);assert.equal(run('S.prints.length'),0);
});
test('Senate programme filters do not inherit PSP calendar relevance categories',()=>{
 const {context,run}=appContext();context.event={id:'s',institution:'Senát',event_type:'výbor',title:'Jednání'};
 run("S.institution='Senát';S.view='calendar';S.calendarType='unknown-psp';S.relevantOnly=false;S.type='all'");assert.equal(run('visible(event)'),true);
 run("S.type='plenary'");assert.equal(run('visible(event)'),false);run("S.type='committees'");assert.equal(run('visible(event)'),true);
});

test('Senate phase mounts under the current PSP dossier heading with official period-aware data',async()=>{
 const {context,run,nodes}=appContext();
 assert.match(fs.readFileSync(require.resolve('../app/foundation/information-view.js'),'utf8'),/<header class="oc-reference-heading"[^>]*>/);
 let inserted=0;const slot={isConnected:true,setAttribute(){},innerHTML:''};
 nodes['.oc-reference-heading']={after(node){assert.equal(node,slot);inserted++;nodes['#senate-phase-slot']=node;}};
 context.document.createElement=()=>slot;
 context.window.PSPInformationUI={route:()=>({id:'psp:10:print:145'})};
 context.window.OCSenate=require('../app/senate.js');
 context.rows=[{id:'senat:15:print:289',institution:'Senát',period:15,print_no:'289',status:'schvaluje návrh zákona',source_url:'https://www.senat.cz/xqw/xervlet/pssenat/historie?action=detail&value=5644',metadata:{contract:'senate-light-v1',psp_link:{institution:'PSP',period:10,print_no:'145'},timeline:[]}}];
 run('senateRead=async()=>rows');await run('mountSenatePhase()');
 assert.equal(inserted,1);assert.match(slot.innerHTML,/Senát 289\/15/);
 await run('mountSenatePhase()');assert.equal(inserted,1);
});

test('Legacy ZIP baseline is historical evidence, keeps action date and canonical feed separate',()=>{
 const {context,run}=appContext();
 context.alerts=[{id:'zip',entity_id:'PSP:300',institution:'PSP',status:'active',alert_type:'Process',occurred_at:'2026-03-11T12:00:00Z',first_detected_at:'2026-11-22T00:00:00Z',metadata:{generated_from:'legislative_prints.metadata.registry_process'},summary:'Old step'},
 {id:'new',institution:'PSP',status:'active',alert_type:'Actual action',occurred_at:'2026-11-22T12:00:00Z',first_detected_at:'2026-11-22T12:00:00Z',summary:'New step'}];
 run("S.alerts=alerts;S.amends=[];S.from='2026-03-01';S.days=365;S.relevantOnly=false;S.institution='PSP'");
 const changes=run('changes()');assert.equal(changes.length,2);
 assert.equal(changes[0].kind,'Actual action');
 assert.equal(changes[1].date,'2026-03-11');
 assert.equal(changes[1].kind,'Dopln\u011bn\u00ed historick\u00e9 evidence (ZIP)');
 run("S.from='2026-11-22';S.days=1");assert.equal(run('changes().length'),1);
 assert.equal(context.alerts[0].occurred_at,'2026-03-11T12:00:00Z');
});

test('Compact header reparents existing search and freshness without replacing their handlers',()=>{
 const {context,run,nodes}=appContext(),moved=[],handler=()=>{};
 nodes['.top']={insertBefore:el=>moved.push(el)};nodes['.oc-search']={};nodes['#search-legislation']={onclick:handler};nodes['.account-actions']={};
 nodes['.oc-freshness-indicator']={};nodes['.oc-sidebar-foot']={replaceChildren:el=>moved.push(el)};nodes['.oc-workspace-meta']={hidden:false};
 context.document.createElement=()=>({children:[],appendChild(el){this.children.push(el);}});run('compactWorkspaceHeader()');
 assert.equal(moved[0].className,'oc-header-search');assert.equal(moved[0].children[0],nodes['.oc-search']);assert.equal(moved[0].children[1].onclick,handler);
 assert.equal(moved[1],nodes['.oc-freshness-indicator']);assert.equal(nodes['.oc-workspace-meta'].hidden,true);
});

test('Commission 6 cancellation replaces only the verified original invitation and retains both sources',()=>{
 const make=(id)=>({id:'psp:invite:'+id,institution:'PSP',period:10,event_type:'komise',meeting_no:'6',
  event_date:'2026-12-09',organ_name:'Stálá komise pro rodinu a rovné příležitosti',status:'active',
  source_url:'https://public.psp.cz/sqw/text/text2.sqw?idd='+id,agenda_items:[]});
 const original=make('292904'),notice=make('292973');
 original.agenda_items=[{id:'p',title:'Sociálně právní ochrana dětí'}];
 const events=U.canonicalCalendar([notice,original]);
 assert.equal(events.length,1);assert.equal(events[0].id,notice.id);assert.equal(events[0].status,'cancelled');
 assert.deepEqual(events[0].source_urls,[original.source_url,notice.source_url]);
 assert.deepEqual(events[0].programme_history[0].agenda_items,original.agenda_items);
 assert.deepEqual(U.canonicalCalendar(events),events);
 assert.equal(U.canonicalCalendar([original])[0].status,'active');
 assert.equal(U.canonicalCalendar([notice])[0].status,'cancelled');
 assert.equal(U.canonicalCalendar([original,make('292978')]).length,2);
 assert.equal(U.canonicalCalendar([original,{...notice,event_date:'2026-12-10'}]).length,2);
});
