const test=require('node:test'),assert=require('node:assert/strict');
const S=require('../app/senate.js');
const row=(period=15,number='289',psp='145',pspPeriod=10)=>({id:`senat:${period}:print:${number}`,institution:'Senát',period,print_no:number,title:'Úvěr <script>alert(1)</script>',status:'schvaluje',source_url:'https://www.senat.cz/xqw/xervlet/pssenat/historie?action=detail&value=5644',metadata:{contract:S.contract,open:true,availability:'verified',verified_at:'2026-11-01T12:00Z',psp_link:{institution:'PSP',period:pspPeriod,print_no:psp,url:'https://www.psp.cz/sqw/historie.sqw?O=10&T=145'},timeline:[{date:'2026-11-02',kind:'plenary_scheduled',planned:true,text:'Plán',source_url:'https://www.senat.cz/'},{date:'2026-10-21',kind:'senate_decision',planned:false,text:'Rozhodnutí',source_url:'https://www.senat.cz/'}],documents:[],committees:[],conflicts:[]}});
test('Senate detail escapes source text and retains planned/actual distinction',()=>{
 const html=S.detail(row());assert(!html.includes('<script>'));assert(html.includes('&lt;script&gt;'));assert(html.includes('Plánováno'));assert(html.includes('Rozhodnutí Senátu'));
 assert(html.indexOf('2026-10-21')<html.indexOf('2026-11-02'));
});
test('PSP phase joins on chamber, period and print number, never title',()=>{
 assert(S.phase([row()],{period:10,print_no:'145'}).includes('Senát 289/15'));
 for(const p of [{period:9,print_no:'145'},{period:10,print_no:'90'}])assert(!S.phase([row()],p).includes('Senát 289/15'));
 const p=row();p.metadata.psp_link=null;assert(!S.phase([p],{period:10,print_no:'145'}).includes('Senát 289/15'));
});
test('Closed records can be reviewed without being presented as current open cases',()=>{
 const p=row();p.metadata.open=false;assert(!S.registry([p]).includes('data-senate-print='));assert(S.registry([p],{includeClosed:true}).includes('data-senate-print='));
});
test('Unavailable and conflicting data stay explicit',()=>{
 const p=row();p.metadata.availability='stale';p.metadata.conflicts=[{kind:'future_actual_date',value:'2029-06-10'}];
 const html=S.detail(p);assert(html.includes('poslední ověřený stav'));assert(html.includes('rozporů k ověření'));assert(html.includes('2029-06-10'));
});
test('Official source links reject executable, credential and external URLs',()=>{
 for(const url of ['javascript:alert(1)','https://senat.cz.evil.example/','https://user@senat.cz/','data:text/html,x'])assert.equal(S.source(url),'');
});
test('Calendar presents past event as plan, with place and programme source',()=>{
 const html=S.calendar([{title:'Kulatý stůl',event_date:'2026-10-20',event_time:'10:00',event_type:'kulatý stůl',raw:{place:'Zelený salonek',verified_at:'2026-11-01',programme_sources:[{url:'https://www.senat.cz/xqw/webdav/1',title:'Pozvánka'}]}}]);
 assert(html.includes('PLÁNOVÁNO'));assert(html.includes('Zelený salonek'));assert(html.includes('Pozvánka'));assert(!html.includes('USKUTEČNĚNO'));
});
test('REST projection excludes archived versions and hydrates the existing metadata contract',()=>{
 assert(!S.printFields.includes('versions'));assert(S.printFields.includes('timeline:metadata->timeline'));
 const r=S.hydrate({institution:'Senát',contract:S.contract,open:true,timeline:[]});
 assert(S.valid(r));assert.equal(r.metadata.open,true);
 assert.equal(S.hydrate(row()).metadata.contract,S.contract);
});

test('Dashboard separates actual plenary decisions from committee and planned acts',()=>{
 const p=row();p.metadata.timeline.push({kind:'committee',planned:false,date:'2026-10-20',text:'Výbor doporučuje zamítnout',source_url:'https://www.senat.cz/'});
 const html=S.overview([p],[]);
 assert.match(html,/Poslední rozhodnutí pléna/);assert.match(html,/Výborová stanoviska/);
 assert.equal((html.match(/Výbor doporučuje zamítnout/g)||[]).length,2); // Committee panel and official PSP feed.
 assert(!S.acts([p]).some(x=>x.e.date==='2026-11-02'));assert.match(html,/Pokrytí Senátu/);assert.match(html,/starších a přerušených/);
 assert.equal(S.actLabel(p.metadata.timeline.at(-1)),'Stanovisko / úkon výboru');
});
test('Plenary outcomes are labelled only for actual plenary records',()=>{
 for(const [outcome,label]of [['schvaluje návrh zákona','Schválení návrhu'],['zamítá','Zamítnutí návrhu'],['pozměňovací návrhy','Vrácení s pozměňovacími návrhy']])assert.equal(S.actLabel({kind:'senate_decision',outcome}),label);
 assert.equal(S.actLabel({kind:'committee',outcome:'schvaluje'}),'Stanovisko / úkon výboru');
 assert.equal(S.actLabel({kind:'senate_decision',planned:true,outcome:'schvaluje'}),'Plánované projednání');
});
test('Conflicted dates remain in detail but cannot lead the latest verified feed',()=>{
 const p=row();p.metadata.timeline.push({kind:'committee',date:'2029-06-10',date_conflict:true,text:'Konfliktní úkon'});
 assert(!S.acts([p]).some(x=>x.e.date==='2029-06-10'));assert.match(S.detail(p),/ROZPOR DATA/);
});
test('Programme is chronological and grouped by day, week view is optional',()=>{
 const rows=[{id:'b',event_date:'2026-10-21',event_time:'12:00',title:'Později',raw:{}},{id:'a',event_date:'2026-10-20',event_time:'09:00',title:'Dříve',raw:{}}];
 const before=JSON.stringify(rows),html=S.programme(rows,{from:'2026-10-19'});
 assert(html.indexOf('Dříve')<html.indexOf('Později'));assert(!html.includes('senate-program senate-week'));
 const week=S.programme(rows,{mode:'week',from:'2026-10-19',days:7});assert.match(week,/senate-program senate-week/);assert.equal((week.match(/class="senate-day"/g)||[]).length,7);
 assert.equal(JSON.stringify(rows),before);assert.match(S.programme([]),/nejde o potvrzení prázdného programu/);
});
test('Open registry has committees, last actual act, next planned date and explicit coverage',()=>{
 const html=S.registry([row()]);assert.match(html,/Poslední úkon/);assert.match(html,/Další termín/);assert.match(html,/2026-11-02/);assert.match(html,/Pokrytí Senátu/);
 const p=row();p.metadata.open=false;assert(!S.registry([p]).includes('data-senate-print='));
});
test('PSP compact phase keeps committee sources and planned steps in one chronology',()=>{
 const p=row();p.metadata.timeline.push({kind:'committee',date:'2026-10-20',text:'Doporučení',source_url:'https://www.senat.cz/'});
 const html=S.phase([p],{period:10,print_no:'145'});assert.match(html,/Doporučení/);assert.match(html,/Plánováno/);assert.match(html,/Senát 289\/15/);
});

test('Senate phase uses a dated main decision and ignores programme dates and conflicts',()=>{
 const p=row(),source_url=p.source_url;p.status='Projednávání / výsledek nedoložen';
 p.metadata.timeline=[{kind:'assigned',date:'2026-10-25',source_url},{kind:'plenary_scheduled',date:'2026-11-02',planned:true,source_url}];
 assert.equal(S.senateState(p),'Přikázáno výborům');
 p.metadata.timeline.push({kind:'senate_decision',date:'2026-11-01',outcome:'Schvaluje návrh zákona',source_url},{kind:'returned_psp',date:'2026-11-02',date_conflict:true,source_url});
 assert.equal(S.senateState(p),'Schvaluje návrh zákona');
 assert.match(S.detail(p),/Schvaluje návrh zákona/);
 p.metadata.timeline.push({kind:'senate_decision',date:'2026-11-01',outcome:'Zamítá návrh zákona',source_url});
 assert.match(S.senateState(p),/Rozpor/);
});

test('Senate print detail identifies its current phase and separates planned from expected next steps',()=>{
 const p=row();
 p.status='Projednávání / výsledek nedoložen';
 p.metadata.timeline=[{kind:'assigned',date:'2026-10-25',source_url:p.source_url},{kind:'plenary_scheduled',date:'2026-11-02',planned:true,source_url:p.source_url}];
 const html=S.detail(p,'2026-11-01');
 assert.match(html,/oc-reference-identity"><strong>Senát 289\/15/);
 assert.match(html,/oc-stage-pill">Přikázáno výborům/);
 assert.match(html,/V programu Senátu<\/strong> · 2026-11-02/);
 const expired=S.detail(p,'2026-11-03');
 assert.doesNotMatch(expired,/V programu Senátu<\/strong>/);
 assert.match(expired,/Očekávaný krok<\/strong> · Projednání ve výborech · termín neověřen/);
 p.metadata.timeline.push({kind:'senate_decision',date:'2026-11-01',outcome:'schvaluje',source_url:p.source_url});
 assert.doesNotMatch(S.detail(p,'2026-11-01'),/class="oc-next-step"/);
});
