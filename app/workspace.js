(function(root){
'use strict';
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const unique=values=>[...new Set(values.filter(Boolean))];
const groups=root.OC_TOPIC_GROUPS||{};
const normalize=value=>String(value||'').normalize('NFD').replace(/\p{Diacritic}/gu,'').toLowerCase();
const known=new Set(Object.values(groups).flat());
const aliases={'Mobilita':'Taxislužba a mobilita','Digitální regulace a kybernetická odolnost':'Kybernetická odolnost a digitální regulace'};
// PSP poslanci.zip, organy.unl, parent 174 (10th term), organ type 3 (committee).
// Snapshot SHA-256: 96f4a60f9bd301e7e872113dc83ebb6dd127ac9bad469816ac04c6c58a2bd411
const committeeNames={
 1755:'Mandátový a imunitní výbor',1756:'Výbor pro lidská práva a petice',1757:'Kontrolní výbor',
 1758:'Organizační výbor',1759:'Výbor pro média a kulturu',1760:'Výbor pro evropské záležitosti',
 1761:'Hospodářský výbor',1762:'Ústavně-právní výbor',1763:'Výbor pro obranu',1764:'Výbor pro sociální politiku',
 1765:'Výbor pro vědu, vzdělávání, mládež a sport',1766:'Výbor pro veřejnou správu a regionální rozvoj',
 1767:'Výbor pro zdravotnictví',1768:'Výbor pro životní prostředí',1769:'Zahraniční výbor',
 1770:'Zemědělský výbor',1771:'Výbor pro bezpečnost',1772:'Rozpočtový výbor'
};
function committeeName(period,id){return String(period)==='10'&&Object.hasOwn(committeeNames,id)?committeeNames[id]:null;}
function matches(selected,topics=[]){
 return !selected.length||topics.some(topic=>selected.includes(aliases[topic]||topic));
}
const titleWords=value=>' '+normalize(value).replace(/[^\p{L}\p{N}]+/gu,' ').trim()+' ';
function agendaTitleTopics(title,available=known,patterns=root.OC_TITLE_TOPIC_PATTERNS||{}){
 const haystack=titleWords(title);
 return [...available].filter(topic=>topic&&(haystack.includes(titleWords(topic))||
  (patterns[topic]||[]).some(pattern=>new RegExp('(?:^| )'+normalize(pattern)).test(haystack))));
}
const calendarTitles=[...known].map(topic=>({
 topic,
 phrases:[topic,...(root.OC_CALENDAR_TITLE_PHRASES?.[topic]||[])].map(titleWords),
 patterns:(root.OC_TITLE_TOPIC_PATTERNS?.[topic]||[]).map(pattern=>new RegExp('(?:^| )'+normalize(pattern))),
}));
function calendarTitleTopics(title){
 if(!title)return [];
 const text=titleWords(title);
 return calendarTitles.filter(({phrases,patterns})=>phrases.some(phrase=>text.includes(phrase))||patterns.some(pattern=>pattern.test(text))).map(({topic})=>topic);
}
function official(url){
 try{const u=new URL(url);return /^https?:$/.test(u.protocol)&&/(^|\.)(psp|senat)\.cz$/i.test(u.hostname)&&!u.username&&!u.password?u.href:'';}catch{return '';}
}
function publicationWindow(value,period,{now=new Date(),from='',to='',checked=''}={}){
 if(period==='all'||period==='since'&&!checked)return true;
 if(!value)return false;
 const day=root.PSPUtils.dateKey(now);
 if(period==='custom')return (!from||value.slice(0,10)>=from)&&(!to||value.slice(0,10)<=to);
 const cutoff=period==='since'?Date.parse(checked):+now-(period==='24h'?1:7)*86400000;
 if(!value.includes('T'))return value<=day&&value>=root.PSPUtils.dateKey(new Date(cutoff));
 const stamp=Date.parse(value);return stamp>cutoff&&stamp<=+now;
}
function briefText(value,max=145){
 const text=String(value||'').replace(/\s+/gu,' ').trim();
 if(text.length<=max)return text;
 const part=text.slice(0,max-1),space=part.lastIndexOf(' ');
 return (space>max*.6?part.slice(0,space):part)+'…';
}
function agendaHighlights(items,relevance,limit=2){
 const routine=/^\s*(?:\d+(?:[.:]\d+)?\s*(?:hod\.?\s*)?[-–.]?\s*)?(?:úvod|zahájení|ukončení|schválení (?:návrhu )?(?:pořadu|programu)|volba ověřovatel|různé|sdělení předsed|organizační)/iu;
 return items.map((item,index)=>({item,index,rel:relevance(item)}))
  .filter(({item,rel})=>!routine.test(item.title||'')&&(rel.score>=6||rel.topics?.length))
  .sort((a,b)=>(b.rel.score||0)-(a.rel.score||0)||a.index-b.index).slice(0,limit).map(({item})=>item);
}
// Preserve the exact operative fragment. Only an explicit amendment formula
// with an unambiguous reference permits omitting the long list of earlier laws.
function operativeExcerpt(quote,max=380){
 const original=String(quote||'').replace(/\s+/gu,' ').trim();
 const reference=original.match(/^(V §\s*\d+[a-z]?(?:\s+odst\.\s*\d+)?(?:\s+(?:větě|písm\.)\s+[^,]+?)?\s+zákona č\.\s*\d+\/\d+\s+Sb\.)/iu);
 const action=original.match(/,\s*(se slova „[^“]+“ (?:nahrazují slovy „[^“]+“|zrušují)[^\n]*)$/iu);
 if(reference&&action&&original.length>max)return briefText(reference[1]+' … '+action[1],max);
 return briefText(original,max);
}
function groupByCase(rows){
 const result=new Map();
 for(const row of rows){
  if(!result.has(row.case_id))result.set(row.case_id,{case_id:row.case_id,date:row.date,documents:[],events:[],history:[]});
  const group=result.get(row.case_id);
  if(row.date_basis==='detected'){group.history.push(row);continue;}
  group.date=group.date<row.date?row.date:group.date;
  for(const name of ['documents','events']){
   const ids=new Set(group[name].map(item=>item.id));
   group[name].push(...row[name].filter(item=>!ids.has(item.id)));
  }
 }
 return [...result.values()];
}
function calendarTime(day,time){
 if(!/^\d{4}-\d{2}-\d{2}$/.test(day||'')||!/^([01]\d|2[0-3]):[0-5]\d$/.test(time||''))return null;
 const wall=Date.parse(day+'T'+time+':00Z'),identity=day+'T'+time;
 if(!Number.isFinite(wall))return null;
 const format=new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Prague',dateStyle:'short',timeStyle:'short'});
 const possible=[1,2].map(hours=>new Date(wall-hours*3600000)).filter(date=>format.format(date).replace(' ','T')===identity);
 return possible.length===1?possible[0]:null;
}
function calendarFile(event,now=new Date()){
 if(event.status==='cancelled'||event.status==='removed'||root.PSPUtils.invitationTimeConflict(event)||event.raw?.time_conflict||/tentative|provisional|unverified|unconfirmed/i.test(event.status||''))return null;
 const schedule=root.PSPUtils.eventSchedule(event),invitation=root.PSPUtils.eventInvitation(event);
 const start=calendarTime(event.event_date,schedule.start),url=official(event.source_url);
 if(!start||!url)return null;
 const end=schedule.end?calendarTime(event.event_date,schedule.end):null;
 const stamp=date=>date.toISOString().replace(/[-:]|\.\d{3}/g,'');
 const escape=text=>String(text).replace(/\\/g,'\\\\').replace(/\r?\n/g,'\\n').replace(/[;,]/g,'\\$&');
 const place=unique(Object.values(root.PSPUtils.eventPlace(event))).join(' · ');
 const context=unique([event.institution,event.event_type,invitation.context,official(invitation.source_url),url]).join('\n');
 const lines=['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//Open Chamber//CZ','BEGIN:VEVENT','UID:'+escape(event.id)+'@openchamber',
  'DTSTAMP:'+stamp(now),'DTSTART:'+stamp(start),'SUMMARY:'+escape(event.title||event.organ_name||'Jednání'),
  ...(end&&end>start?['DTEND:'+stamp(end)]:[]),
  ...(place?['LOCATION:'+escape(place)]:[]),'DESCRIPTION:'+escape(context),'URL:'+url,'END:VEVENT','END:VCALENDAR',''];
 const utf8=new TextEncoder();
 return lines.map(line=>{
  let text='',count=0;
  for(const character of line){
   const length=utf8.encode(character).length;
   if(count+length>75){text+='\r\n ';count=1;}
   text+=character;count+=length;
  }
  return text;
 }).join('\r\n');
}
function create(){
 let owner='',data={},reports=new Map();
 function openAccount(id){
  if(id===owner)return;
  owner=id;reports=new Map();data={};
  if(id)try{data=JSON.parse(root.localStorage.getItem('oc-workspace:'+id))||{};}catch{}
 }
 function store(patch){
  Object.assign(data,patch);
  if(owner)try{root.localStorage.setItem('oc-workspace:'+owner,JSON.stringify(data));}catch{}
 }
 const topics=()=>Array.isArray(data.topics)?unique(data.topics.filter(topic=>known.has(topic))):[];
 const watched=id=>Array.isArray(data.watch)&&data.watch.includes(id);
 const watch=id=>store({watch:watched(id)?data.watch.filter(value=>value!==id):unique([...(data.watch||[]),id])});
 function topicFilter(redraw){
  const dialog=root.document.createElement('dialog');
  dialog.className='oc-work-dialog';
  const selected=new Set(topics());
  const views=Array.isArray(data.views)?data.views:[];
  dialog.innerHTML='<form><header><h2>Témata</h2><button class="btn" type="button" data-close>Zavřít</button></header>'+
   '<label>Najít téma nebo oblast<input type="search" class="input" data-topic-search></label>'+
   '<div class="oc-filter-actions">'+views.map((view,i)=>'<button class="btn" type="button" data-saved="'+i+'">'+esc(view.name)+'</button>').join('')+'</div>'+
   Object.entries(groups).map(([name,items])=>'<fieldset><legend>'+esc(name)+'</legend><label><input type="checkbox" data-area> Celá oblast</label>'+
    items.map(topic=>'<label class="oc-topic-option"><input type="checkbox" value="'+esc(topic)+'" data-topic> '+esc(topic)+'</label>').join('')+'</fieldset>').join('')+
   '<footer><button class="btn" type="submit">Použít témata</button><button class="btn" type="button" data-clear>Vymazat</button>'+
   '<label>Název uloženého výběru<input maxlength="60" class="input" name="name"></label><button class="btn" type="button" data-save>Uložit výběr</button><small role="status"></small></footer></form>';
  const boxes=[...dialog.querySelectorAll('[data-topic]')],fields=[...dialog.querySelectorAll('fieldset')];
  function refresh(){
   for(const box of boxes)box.checked=selected.has(box.value);
   for(const field of fields){
    const area=field.querySelector('[data-area]'),items=[...field.querySelectorAll('[data-topic]')];
    area.checked=items.every(box=>box.checked);area.indeterminate=!area.checked&&items.some(box=>box.checked);
   }
  }
  dialog.addEventListener('change',ev=>{
   const box=ev.target;
   const items=box.matches('[data-area]')?[...box.closest('fieldset').querySelectorAll('[data-topic]')]:box.matches('[data-topic]')?[box]:[];
   for(const item of items)box.checked?selected.add(item.value):selected.delete(item.value);
   refresh();
  });
  const search=dialog.querySelector('[data-topic-search]');
  search.oninput=()=>{
   const term=normalize(search.value);
   for(const field of fields){
    const area=normalize(field.querySelector('legend').textContent).includes(term);
    for(const label of field.querySelectorAll('.oc-topic-option'))label.hidden=!area&&!normalize(label.textContent).includes(term);
    field.hidden=!area&&[...field.querySelectorAll('.oc-topic-option')].every(label=>label.hidden);
   }
  };
  const apply=()=>{store({topics:[...selected]});dialog.close();redraw();};
  dialog.querySelector('form').onsubmit=event=>{event.preventDefault();apply();};
  dialog.querySelector('[data-clear]').onclick=()=>{selected.clear();apply();};
  dialog.querySelector('[data-close]').onclick=()=>dialog.close();
  for(const button of dialog.querySelectorAll('[data-saved]'))button.onclick=()=>{
   selected.clear();for(const topic of views[button.dataset.saved].topics)if(known.has(topic))selected.add(topic);apply();
  };
  dialog.querySelector('[data-save]').onclick=()=>{
   const name=dialog.querySelector('[name=name]').value.trim();
   if(!name||!selected.size){dialog.querySelector('[role=status]').textContent='Zadejte název a vyberte témata.';return;}
   store({views:[...views.filter(view=>view.name!==name),{name,topics:[...selected]}].slice(-30)});apply();
  };
  dialog.onclose=()=>{dialog.remove();root.document.querySelector('#oc-topics')?.focus();};
  refresh();root.document.body.append(dialog);dialog.showModal();search.focus();
 }
 function copyDialog(title,text){
  const dialog=root.document.createElement('dialog');dialog.className='oc-work-dialog';
  dialog.innerHTML='<header><h2>'+esc(title)+'</h2><button class="btn" data-close>Zavřít</button></header>'+
   '<label>Text k úpravě a kopírování<textarea class="input" rows="12"></textarea></label><button class="btn" data-copy>Kopírovat</button><small role="status"></small>';
  const input=dialog.querySelector('textarea');input.value=text;
  dialog.querySelector('[data-close]').onclick=()=>dialog.close();
  dialog.querySelector('[data-copy]').onclick=async()=>{
   try{await root.navigator.clipboard.writeText(input.value);dialog.querySelector('[role=status]').textContent='Zkopírováno.';}
   catch{input.focus();input.select();dialog.querySelector('[role=status]').textContent='Text je vybraný ke kopírování.';}
  };
  const origin=root.document.activeElement;
  dialog.onclose=()=>{dialog.remove();origin?.focus();};
  root.document.body.append(dialog);dialog.showModal();input.focus();input.setSelectionRange(0,0);input.scrollTop=0;
 }
 return {openAccount,topics,watched,watch,topicFilter,copyDialog,checked:()=>data.checked||'',
  markChecked:()=>store({checked:new Date().toISOString()}),reportSize:()=>reports.size,
  reported:id=>reports.has(id),toggleReport:(id,text)=>reports.has(id)?reports.delete(id):reports.set(id,text),
  report:()=>copyDialog('Pracovní briefing',[...reports.values()].join('\n\n'))};
}
const api={create,official,matches,normalize,publicationWindow,groupByCase,calendarFile,calendarTime,briefText,agendaHighlights,agendaTitleTopics,calendarTitleTopics,operativeExcerpt,committeeName};
if(typeof module!=='undefined')module.exports=api;else root.OCWorkspace=api;
})(typeof window==='undefined'?globalThis:window);
