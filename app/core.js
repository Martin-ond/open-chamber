(function (root) {
  const dateKey = value => new Intl.DateTimeFormat('sv-SE', {timeZone:'Europe/Prague',year:'numeric',month:'2-digit',day:'2-digit'}).format(value || new Date());
  function addDays(iso, days) { const d = new Date(iso+'T12:00:00Z'); d.setUTCDate(d.getUTCDate()+days); return d.toISOString().slice(0,10); }
  function institutionMatches(value, selected) { const names=String(value||'PSP').toLowerCase(); return selected==='PSP' ? names.includes('psp') : /senát|senat/.test(names); }
  function windowFor(from, days, changes, today=dateKey()) { return changes && from===today ? {from:addDays(today,1-days),to:addDays(today,1)} : {from,to:addDays(from,days)}; }
  function activeItems(event) { return (event.agenda_items||[]).filter(i=>(!i.status||i.status==='active')&&!String(i.id||'').endsWith(':public-event')).sort((a,b)=>(a.position??999)-(b.position??999)); }
  function midnight(iso) {
    const value=new Date(iso+'T00:00:00Z');
    const zone=new Intl.DateTimeFormat('en',{timeZone:'Europe/Prague',timeZoneName:'longOffset'}).formatToParts(value).find(p=>p.type==='timeZoneName').value;
    return iso+'T00:00:00'+zone.replace('GMT','');
  }
  function syncHealth(run,now=Date.now()) {
    if(!run?.finished_at)return 'Stav synchronizace zatím není dostupný.';
    const age=now-new Date(run.finished_at).getTime();
    if(!Number.isFinite(age)||age>36*3600000)return 'Data mohou být zastaralá: běžná synchronizace neběžela déle než 36 hodin.';
    if(run.status==='success')return 'dokončena';
    const names={sync_calendar:'kalendář PSP',sync_plenary:'plénum PSP',sync_senate:'Senát',sync_committee_originals:'programy a pozvánky',legislative_enrich:'tisky a pozměňovací návrhy',sync_committee_watch:'výborové dokumenty',legislative_evidence:'stanoviska a hlasování',sync_thematic_relevance:'relevance',sync_changes:'nové změny'};
    const incomplete=(run.stats?.stages||[]).filter(s=>s.status!=='success').map(s=>names[s.stage]).filter(Boolean);
    return 'neúplná, některé zdroje mohou být neaktuální'+(incomplete.length?' — '+incomplete.join(', '):'');
  }
  function meaningfulObservation(x) { return x.status!=='superseded'&&!/^(česky|english|nahoru|přejít na .+|hlavní menu|navigace sekce)$/i.test(String(x.title||'').trim()); }
  function agendaPreview(event,limit=3){
    const items=activeItems(event),take=items.slice(0,Math.min(limit,3));
    const titles=take.map(i=>{
      let title=String(i.title||'').split(/\s*[•●]\s*|Odborná vystoupení a expertní část:|Zástupci zemědělského sektoru:/i)[0].trim();
      if(title.length>130)title=title.slice(0,127).replace(/\s+\S*$/,'')+'…';
      return (i.print_no?'ST '+i.print_no+' · ':'')+title;
    });
    return titles.join(' · ')+(items.length>take.length?' · +'+(items.length-take.length)+' dalších':'');
  }
  const normalize = s => String(s||'').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,' ').trim();
  const eventTitle = s => normalize(s).replace(/^(seminář|kulatý stůl|konference)\s+/,'');
  function calendarCategory(e){
    const t=normalize(e.event_type);
    if(t==='plénum')return 'plenary';
    if(['výbor','podvýbor','komise'].includes(t))return 'committee';
    if(t==='seminář')return 'seminar';
    if(t==='kulatý stůl')return 'roundtable';
    return 'other';
  }
  // Presentation only: do not change canonical identity or source records.
  function calendarKind(e){
    const t=normalize(e.event_type), parliamentary=['plénum','výbor','podvýbor','komise','odborná komise'];
    const accompanying=['seminář','kulatý stůl','konference','veřejné slyšení','slyšení','odborná akce','mezinárodní akce'];
    if(parliamentary.includes(t))return {group:'parliamentary',type:t,label:e.event_type};
    if(accompanying.includes(t))return {group:'expert',type:t,label:e.event_type};
    let official=false;try{official=/(^|\.)(psp|senat)\.cz$/.test(new URL(e.source_url).hostname);}catch{}
    if(['','event','akce'].includes(t)&&official){
      // Only an explicit event heading, never the whole day page or agenda text.
      const title=normalize(e.title),kind=['veřejné slyšení','kulatý stůl','seminář','konference'].find(x=>title===x||title.startsWith(x+' '));
      if(kind)return {group:'expert',type:kind,label:kind};
      if(normalize(e.raw?.section)==='semináře konference a kulaté stoly')return {group:'expert',type:t||'unknown',label:e.event_type||'Typ neuveden'};
    }
    return {group:'unknown',type:t||'unknown',label:e.event_type||'Typ neuveden'};
  }
  function calendarMatches(e,group='all',type='all'){const k=calendarKind(e);return (group==='all'||k.group===group)&&(type==='all'||k.type===type);}
  function similarAgenda(a,b){
    if(String(a.print_no||'')!==String(b.print_no||'')||a.position!==b.position)return false;
    const x=normalize(a.title),y=normalize(b.title);
    if(x===y)return true;
    const xs=new Set(x.split(' ')),ys=new Set(y.split(' '));
    return xs.size>=12&&ys.size>=12&&[...xs].filter(t=>ys.has(t)).length/Math.max(xs.size,ys.size)>=.9;
  }
  // Require an official day observation plus meeting and programme evidence.
  // A larger publication ID or a later fetch alone is not revision evidence.
  function committeeProgrammeRevision(a,b){
    if(![a,b].every(e=>e.institution==='PSP'&&String(e.id).startsWith('psp:invite:')&&calendarCategory(e)==='committee'))return null;
    for(const k of ['organ_name','meeting_no','event_date','status'])if(!a[k]||a[k]!==b[k])return null;
    if(!a.event_time||!b.event_time||a.event_time.slice(0,5)!==b.event_time.slice(0,5))return null;
    if(a.event_type!==b.event_type||a.raw?.invitation_time_conflict||b.raw?.invitation_time_conflict)return null;
    for(const k of ['room','location']){
      if(a[k]&&b[k]&&normalize(a[k])!==normalize(b[k]))return null;
      if(a.raw?.[k]&&b.raw?.[k]&&normalize(a.raw[k])!==normalize(b.raw[k]))return null;
    }
    const ai=activeItems(a),bi=activeItems(b),key=i=>normalize(i.title)+'|'+String(i.print_no||'');
    const ak=new Set(ai.map(key)),bk=new Set(bi.map(key));
    if(Math.min(ak.size,bk.size)<3||[...ak].filter(x=>bk.has(x)).length/Math.max(ak.size,bk.size)<.8)return null;
    const valid=e=>{
      const p=e.raw?.calendar_observation;
      if(!p||p.date!==e.event_date||!Number.isFinite(Date.parse(p.observed_at))||! /^[a-f0-9]{64}$/.test(p.sha256||'')||!Array.isArray(p.invitation_ids))return false;
      const url=/^https:\/\/(?:public|www)\.psp\.cz\/sqw\/hp\.sqw\?k=699&dx=(\d{8})$/.exec(p.url||'');
      const source=/^https:\/\/(?:public|www)\.psp\.cz\/sqw\/text\/text2\.sqw\?idd=(\d+)$/.exec(e.source_url||'');
      return url&&source&&e.id==='psp:invite:'+source[1]&&url[1]===e.event_date.replaceAll('-','')&&p.invitation_ids.includes(e.id);
    };
    const observations=[a,b].filter(valid).sort((x,y)=>Date.parse(y.raw.calendar_observation.observed_at)-Date.parse(x.raw.calendar_observation.observed_at));
    if(!observations.length)return null;
    const current=observations[0],other=current===a?b:a,p=current.raw.calendar_observation;
    if(p.invitation_ids.includes(other.id))return null;
    if(observations.length===2&&Date.parse(p.observed_at)===Date.parse(other.raw.calendar_observation.observed_at))return null;
    return current;
  }
  // A verified day listing can choose the currently listed invitation for the
  // same committee meeting. The other source remains available in the detail.
  function currentCommitteeInvitation(a,b){
    if(![a,b].every(e=>e.institution==='PSP'&&e.status==='active'&&calendarCategory(e)==='committee'
      &&typeof e.id==='string'&&e.id.startsWith('psp:invite:')
      &&/^https:\/\/(?:public|www)\.psp\.cz\/sqw\/text\/text2\.sqw\?idd=\d+$/.test(e.source_url||'')
      &&e.source_url.endsWith('='+e.id.slice(11))))return null;
    for(const k of ['organ_name','meeting_no','event_date','period','event_type'])if(!a[k]||a[k]!==b[k])return null;
    if(a.raw?.invitation_time_conflict||b.raw?.invitation_time_conflict)return null;
    for(const k of ['room','location'])if(a[k]&&b[k]&&normalize(a[k])!==normalize(b[k]))return null;
    const witness=(current,other)=>{
      const p=current.raw?.calendar_observation,old=other.raw?.calendar_observation;
      return p&&p.date===current.event_date&&p.url==='https://public.psp.cz/sqw/hp.sqw?k=699&dx='+p.date.replaceAll('-','')
        &&/^[a-f0-9]{64}$/.test(p.sha256||'')&&Number.isFinite(Date.parse(p.observed_at))
        &&Array.isArray(p.invitation_ids)&&p.invitation_ids.includes(current.id)&&!p.invitation_ids.includes(other.id)
        &&(!old||Date.parse(old.observed_at)<Date.parse(p.observed_at));
    };
    return witness(a,b)?a:witness(b,a)?b:null;
  }
  // Both PSP originals name commission 1774, meeting 6 on 9 Dec 2026,
  // at 13:30 in A 22. Original 292973 explicitly cancels the programme in
  // 292904. The official day index lists both, so index position is irrelevant.
  function familyCommissionNotice(e){
    if(e.institution!=='PSP'||e.event_date!=='2026-12-09'||String(e.meeting_no)!=='6'||
      normalize(e.organ_name)!=='stálá komise pro rodinu a rovné příležitosti')return '';
    const match=/^https:\/\/(?:public|www)\.psp\.cz\/sqw\/text\/text2\.sqw\?idd=(292973|292904)$/.exec(e.source_url||'');
    return match&&e.id==='psp:invite:'+match[1]?match[1]:'';
  }
  function documentedCancellation(a,b){
    const first=familyCommissionNotice(a),second=familyCommissionNotice(b);
    return first&&second&&first!==second?(first==='292973'?a:b):null;
  }
  const preferredCommittee=(a,b)=>documentedCancellation(a,b)||committeeProgrammeRevision(a,b)||currentCommitteeInvitation(a,b);
  // Conservative physical-event identity, separate from source-record identity.
  // Require independent programme evidence, never title similarity alone.
  function sameCalendarEvent(a,b){
    if(![a,b].every(e=>e.institution==='PSP'&&String(e.id).startsWith('psp:public:')))return false;
    if(a.event_date!==b.event_date||a.status!==b.status||!a.event_time||!b.event_time||a.event_time.slice(0,5)!==b.event_time.slice(0,5))return false;
    if(a.raw?.invitation_time_conflict||b.raw?.invitation_time_conflict)return false;
    const title=eventTitle(a.title);
    if(title.length<12||title!==eventTitle(b.title))return false;
    for(const key of ['organ_name','meeting_no','room','location'])if(a[key]&&b[key]&&normalize(a[key])!==normalize(b[key]))return false;
    for(const key of ['room','location'])if(a.raw?.[key]&&b.raw?.[key]&&normalize(a.raw[key])!==normalize(b.raw[key]))return false;
    if(a.raw?.invitation_times?.end&&b.raw?.invitation_times?.end&&a.raw.invitation_times.end!==b.raw.invitation_times.end)return false;
    const ta=calendarCategory(a),tb=calendarCategory(b);
    if([ta,tb].some(t=>['plenary','committee'].includes(t))||(ta!==tb&&ta!=='other'&&tb!=='other'))return false;
    const ai=activeItems(a),bi=activeItems(b);
    if(ai.length!==bi.length||!ai.every((x,i)=>similarAgenda(x,bi[i])))return false;
    const hashes=new Set((a.raw?.invitation_documents||[]).map(d=>d.hash).filter(Boolean));
    const sameDocument=(b.raw?.invitation_documents||[]).some(d=>d.hash&&hashes.has(d.hash));
    return sameDocument||(ai.length>=3&&ai.filter((x,i)=>normalize(x.title)===normalize(bi[i].title)).length/ai.length>=.8);
  }
  function canonicalCalendar(events){
    const groups=[];
    for(const e of [...events].sort((a,b)=>String(a.id).localeCompare(String(b.id)))){
      const group=groups.find(g=>{
        if(calendarCategory(e)!=='committee')return g.every(other=>sameCalendarEvent(e,other));
        const candidates=[...g,e];
        return candidates.some(current=>candidates.every(other=>current===other||preferredCommittee(current,other)===current));
      });
      if(group)group.push(e);else groups.push([e]);
    }
    return groups.map(g=>{
      if(g.length===1){const e=g[0];return familyCommissionNotice(e)==='292973'&&e.status!=='cancelled'?{...e,status:'cancelled'}:e;}
      if(calendarCategory(g[0])==='committee'){
        const preferred=g.find(e=>g.every(other=>e===other||preferredCommittee(e,other)===e));
        return {...preferred,status:familyCommissionNotice(preferred)==='292973'?'cancelled':preferred.status,source_ids:g.map(e=>e.id),relevance_source_ids:[preferred.id],source_records:g,
          source_urls:[...new Set(g.map(e=>e.source_url).filter(Boolean))],
          programme_history:g.filter(e=>e!==preferred),agenda_items:activeItems(preferred)};
      }
      const preferred=[...g].sort((a,b)=>(calendarCategory(a)==='other')-(calendarCategory(b)==='other')||String(b.title).length-String(a.title).length)[0];
      const docs=[...new Map(g.flatMap(e=>e.raw?.invitation_documents||[]).map(d=>[d.url,d])).values()];
      const agenda=activeItems(g[0]).map((item,index)=>{
        const variants=g.map(e=>activeItems(e)[index]);
        const richest=[...variants].sort((a,b)=>String(b.title).length-String(a.title).length)[0];
        return {...richest,id:item.id,source_items:variants,source_item_ids:variants.map(v=>v.id),categories:[...new Set(variants.flatMap(v=>v.categories||[]))]};
      });
      return {...preferred,id:g[0].id,source_ids:g.map(e=>e.id),source_records:g,
        source_urls:[...new Set(g.map(e=>e.source_url).filter(Boolean))],agenda_items:agenda,
        raw:{...preferred.raw,invitation_documents:docs}};
    });
  }
  // Calendar wording belongs to this invitation, not to an arbitrary agenda
  // item. Preserve qualifiers instead of manufacturing an exact start time.
  function eventInvitation(event){
    const invitation=event.raw?.invitation_details;
    return invitation&&invitation.date===event.event_date?invitation:{};
  }
  function eventPlace(event){
    const details=eventInvitation(event);
    return {venue:details.venue||event.location||event.raw?.place,
      address:details.address,room:details.room||event.room||event.raw?.room};
  }
  function invitationTimeConflict(event){
    const raw=event.raw;
    return Boolean(raw?.invitation_time_conflict&&(!raw.invitation_details?.date||raw.invitation_details.date===event.event_date));
  }
  function eventSchedule(event){
    for(const text of [event.raw?.calendar_text,event.raw?.daily_context]){
      const match=String(text||'').match(/\(\s*\d{1,2}\.\s*[^,()]+\d{4}\s*,\s*([^()]+)\)/u);
      if(match && /(?:\bcca\b|přibližně|orientačně|po\s+(?:skončení|ukončení|zahájení|začátku))/iu.test(match[1]))return {qualifier:match[1].trim()};
    }
    const start=(event.event_time||'').slice(0,5);
    const invitation=eventInvitation(event);
    if(!start||invitationTimeConflict(event)||event.raw?.time_conflict)return {start};
    const legacy=event.raw?.invitation_time_date===event.event_date?
      (event.raw?.invitation_times||[]).filter(x=>x.start===start).map(x=>x.end):[];
    const candidates=invitation.date?(invitation.start===start?[invitation.end]:[]):legacy;
    if(event.institution==='Senát'&&event.raw?.availability==='verified')candidates.push(event.raw.end_time);
    const ends=[...new Set(candidates.filter(end=>/^\d{2}:\d{2}$/.test(end||'')&&end>start))];
    return {start,end:ends.length===1?ends[0]:''};
  }
  function eventTime(event){
    const {qualifier,start,end}=eventSchedule(event);
    return qualifier||(start||'')+(end?'–'+end:'');
  }
  // Presentation-only projection. Original source text is never changed.
  function agendaDisclosure(item){
    const original=String(item.title||''),match=original.match(/^\s*(?:[IVXLCDM]+\.\s*)?(\d{1,2}[:.]\d{2}\s*(?:[–—-]\s*\d{1,2}[:.]\d{2})?)\s*[|·:]?\s*/u);
    const time=match?match[1]:'',rest=match?original.slice(match[0].length):original;
    const parts=rest.split(/[•●]/u),lead=parts[0].trim();
    const caps=lead.match(/^([\p{Lu}\d\s,:–—-]{8,})(?=\p{Lu}\p{Ll})/u);
    const splitHeading=caps&&!caps[1].trim().endsWith(':');
    const heading=(splitHeading?caps[1].trim():lead)||rest;
    const speakers=parts.slice(1,3).map(x=>x.trim().split(',')[0]).filter(Boolean);
    const excerpt=item.summary|| (speakers.length?'Z programu: '+speakers.join(' · '):splitHeading?lead.slice(caps[1].length).trim():'');
    const shorten=(v,n)=>v.length>n?v.slice(0,n).replace(/\s+\S*$/u,'')+'…':v;
    return {time,heading:shorten(heading,145),excerpt:shorten(String(excerpt),180),original};
  }
  function dataFreshness(run,now=Date.now()) {
    const stages=run?.stats?.stages||[],required=['sync_calendar','sync_plenary','sync_committee_originals'];
    const complete=required.every(name=>stages.some(s=>s.stage===name&&s.status==='success'));
    const failed=required.some(name=>stages.some(s=>s.stage===name&&s.status!=='success'));
    const age=now-Date.parse(run?.finished_at),recent=Number.isFinite(age)&&age>=0&&age<=36*3600000;
    return [{area:'Kalendář a agenda',at:run?.finished_at,status:failed?'Poslední aktualizace je neúplná; některé údaje mohou být zastaralé.':complete&&recent?'Všechny sledované kroky poslední aktualizace dokončeny.':'Aktuálnost není potvrzena; chybí úplná nebo čerstvá kontrola.'},
      {area:'Dokumenty a PN',status:'Celková aktuálnost není potvrzena. Pokrytí a zdroje ověřte v detailu tisku; čas společné synchronizace je nepotvrzuje.'},
      {area:'Výsledkové kontroly',status:'Aktuálnost se posuzuje pro každý PN a fázi zvlášť. Nezpracované a neověřené kontroly jsou označeny v detailu PN.'}];
  }
  // Private, bounded, memory-only GET cache. Its owner controls session changes.
  // Errors are never cached; clear also prevents late requests crossing logout.
  function sessionReads({ttl=60000,maxAge=300000,maxEntries=128,maxBytes=8*1024*1024,now=()=>Date.now()}={}) {
    const values=new Map(),pending=new Map();let epoch=0,bytes=0;
    function drop(k){const old=values.get(k);if(old){bytes-=old.bytes;values.delete(k);}}
    function peek(k){const v=values.get(k);if(v&&now()-v.at>maxAge){drop(k);return null;}return v||null;}
    function clear(){epoch++;values.clear();pending.clear();bytes=0;}
    function read(k,fetcher){
      const hit=peek(k);if(hit&&now()-hit.at<ttl){values.delete(k);values.set(k,hit);const version=epoch;return Promise.resolve().then(()=>{if(version!==epoch)throw Error('AUTH');return hit.value;});}
      if(pending.has(k))return pending.get(k);
      const version=epoch;
      const promise=Promise.resolve().then(fetcher).then(value=>{
        if(version!==epoch)throw Error('AUTH');
        const size=JSON.stringify(value).length*2;
        drop(k);
        if(size<=maxBytes){values.set(k,{value,at:now(),bytes:size});bytes+=size;
          while(values.size>maxEntries||bytes>maxBytes)drop(values.keys().next().value);}
        return value;
      }).finally(()=>{if(pending.get(k)===promise)pending.delete(k);});
      pending.set(k,promise);return promise;
    }
    return {read,peek,clear};
  }
  const api={sessionReads,calendarKind,calendarMatches,eventTime,eventSchedule,eventInvitation,eventPlace,invitationTimeConflict,dataFreshness,agendaDisclosure,dateKey,addDays,institutionMatches,windowFor,activeItems,midnight,syncHealth,meaningfulObservation,agendaPreview,canonicalCalendar,sameCalendarEvent,calendarCategory,committeeProgrammeRevision};
  if(typeof module!=='undefined')module.exports=api; else root.PSPUtils=api;
})(typeof window==='undefined'?globalThis:window);
