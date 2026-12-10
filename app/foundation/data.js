(function(root){
 'use strict';
 const selections={
  cases:'id,period,print_no,title,psp_type,lifecycle,processing_scope,lifecycle_detail:source_metadata->lifecycle,relevance:source_metadata->relevance,created_on:source_metadata->>created_on,registry_proposer:source_metadata->registry_row->>9,registry_id:source_metadata->registry_row->>0,proposer_references:source_metadata->registry_process->facts->proposer_references,committee_assignments:source_metadata->registry_process->facts->committee_assignments,process_source_url:source_metadata->registry_process->>source_url',
  documents:'id,case_id,document_kind,full_reference,title,psp_type,category,published_on,published_at,first_detected_at,document_url:source_metadata->>document_url,source_url:source_metadata->>source_url,formats:source_metadata->formats,required_parts:source_metadata->required_parts',
  // Result checks themselves contain historical source inventories. Select only
  // presentation fields; never transport either the checks or audit wholesale.
  amendments:'id,case_id,document_id,sd_no,proposer,submitted_on,submitted_at,outcomes:source_metadata->outcomes,outcome_state:source_metadata->outcome_state,'+['committee','plenary'].flatMap(phase=>[...['state','reason','checked_at'].map(key=>phase+'_'+key+':source_metadata->result_checks->'+phase+'->>'+key),phase+'_certification_state:source_metadata->result_checks->'+phase+'->content_certification->>state']).join(','),
  document_versions:'id,document_id,media_type,content_sha256,extraction_state,first_detected_at,last_verified_at,summary:metadata->summary,relevance:metadata->relevance,interpretation_state:metadata->interpretation_state,source_url:metadata->source_url,source_urls:metadata->source_urls',
  parliamentary_events:'id,period,change_type,body_id,body_name,occurred_on,occurred_at,first_detected_at,lifecycle_stage,interpretation_state,metadata',
  event_cases:'event_id,case_id',event_documents:'event_id,document_id,relationship',
  source_links:'id,source_id,case_id,document_id,version_id,amendment_id,event_id,relationship',
  source_references:'id,original_url,source_type,last_verified_at',
  coverage_scopes:'id,case_id,category,checkpoint,last_verified_at',
  coverage_checks:'id,scope_id,dimension,checked_at,status,expected_count,actual_count,source_complete,details'
 };
 const unique=items=>[...new Set(items.filter(Boolean))];
 function create(readSource,readSlice=readSource){
  const privacy=root.PSPRelevance||(typeof require==='function'?require('../relevance-ui.js'):null);
  const read=async path=>privacy.publicData(await readSource(path),path);
  // `read` is the authenticated, refresh-aware, paginated parent API. No token
  // copy is stored in this view and no service key is ever used by this layer.
  async function query(table,filter='',light=false,content=false){
   const order=table==='event_cases'?'event_id,case_id':table==='event_documents'?'event_id,document_id':'id';
   const selection=table==='amendments'&&light?'id,case_id,document_id,sd_no,proposer,submitted_on,submitted_at':selections[table]+(table==='document_versions'&&content?',content_analysis:metadata->content_analysis,legal_interpretation:metadata->legal_interpretation':'');
   const rows=await read('/rest/v1/psp_'+table+'?select='+selection+filter+'&order='+order);
   if(table==='documents')return rows.map(d=>({...d,source_metadata:{document_url:d.document_url??d.source_metadata?.document_url,source_url:d.source_url??d.source_metadata?.source_url,formats:d.formats??d.source_metadata?.formats,required_parts:d.required_parts??d.source_metadata?.required_parts}}));
   if(table==='document_versions')return rows.map(v=>({...v,metadata:{summary:v.summary,relevance:v.relevance,interpretation_state:v.interpretation_state,source_url:v.source_url,source_urls:v.source_urls,content_analysis:v.content_analysis,legal_interpretation:v.legal_interpretation}}));
   if(table==='cases')return rows.map(c=>({...c,source_metadata:{lifecycle:c.lifecycle_detail,relevance:c.relevance,created_on:c.created_on,registry_proposer:c.registry_proposer,registry_id:c.registry_id,registry_process:{source_url:c.process_source_url,facts:{proposer_references:c.proposer_references,committee_assignments:c.committee_assignments}}}}));
   if(table==='amendments')return rows.map(a=>({...a,source_metadata:{outcomes:a.outcomes||[],outcome_state:a.outcome_state,result_checks:Object.fromEntries(['committee','plenary'].map(phase=>[phase,{...Object.fromEntries(['state','reason','checked_at'].map(key=>[key,a[phase+'_'+key]])),content_certification:{state:a[phase+'_certification_state']||null}}]))}}));
   return rows;
  }
  async function forIds(table,field,ids,light=false,content=false){
   ids=unique(ids);const chunks=[];let chunk=[];
   const encodedId=id=>encodeURIComponent('"'+String(id).replaceAll('\\','\\\\').replaceAll('"','\\"')+'"');
   let size=0;for(const id of ids){const length=encodedId(id).length+3;
    if(chunk.length&&(chunk.length>=100||size+length>6000)){chunks.push(chunk);chunk=[];size=0;}
    chunk.push(id);size+=length;
   }if(chunk.length)chunks.push(chunk);
   const result=new Array(chunks.length);let next=0;
   // Preserve every paginated chunk and its ordering; bound concurrency to three.
   async function worker(){for(;;){const index=next++;if(index>=chunks.length)return;
    const encoded=chunks[index].map(id=>'"'+String(id).replaceAll('\\','\\\\').replaceAll('"','\\"')+'"').join(',');
    result[index]=await query(table,'&'+field+'=in.'+encodeURIComponent('('+encoded+')'),light,content);
   }}
   await Promise.all(Array.from({length:Math.min(3,chunks.length)},worker));return result.flat();
  }

  async function details(cases){
   const ids=cases.map(c=>c.id),tables={psp_cases:cases,detail_loaded:true};
   const [docs,pn,links,scopes]=await Promise.all([forIds('documents','case_id',ids),forIds('amendments','case_id',ids),forIds('event_cases','case_id',ids),forIds('coverage_scopes','case_id',ids)]);
   const docIds=docs.map(d=>d.id),eventIds=unique(links.map(l=>l.event_id));
   const [versions,events,eventDocuments,checks,sourceParts]=await Promise.all([forIds('document_versions','document_id',docIds,false,true),forIds('parliamentary_events','id',eventIds),forIds('event_documents','event_id',eventIds),forIds('coverage_checks','scope_id',scopes.map(s=>s.id)),
    Promise.all([forIds('source_links','case_id',ids),forIds('source_links','document_id',docIds),forIds('source_links','event_id',eventIds),forIds('source_links','amendment_id',pn.map(a=>a.id))])]);
   sourceParts.push(await forIds('source_links','version_id',versions.map(v=>v.id)));
   const sources=[...new Map(sourceParts.flat().map(s=>[s.id,s])).values()];
   Object.assign(tables,{psp_documents:docs,psp_amendments:pn,psp_event_cases:links,psp_document_versions:versions,
    psp_parliamentary_events:events,psp_event_documents:eventDocuments,psp_coverage_checks:checks,
    psp_source_links:sources,psp_source_references:await forIds('source_references','id',sources.map(s=>s.source_id))});
   return tables;
  }
  async function feed(now=new Date(),days=21,{light=false}={}){
   const since=new Date(now);since.setUTCDate(since.getUTCDate()-days-1);
   const bound=since.toISOString().slice(0,10);
   const [cases,documents,events]=await Promise.all([query('cases'),query('documents','&or=(published_on.gte.'+bound+',published_at.gte.'+bound+',first_detected_at.gte.'+bound+')'),
    query('parliamentary_events','&or=(occurred_on.gte.'+bound+',occurred_at.gte.'+bound+',first_detected_at.gte.'+bound+')')]);
   const links=await forIds('event_cases','event_id',events.map(e=>e.id));
   const active=new Set([...documents.map(d=>d.case_id),...links.map(l=>l.case_id)]);
   if(!light)return {tables:await details(cases.filter(c=>active.has(c.id))),index:cases};
   // Feed needs recent publications/actions and lightweight document relevance,
   // not full case history, sources, coverage, or every amendment's outcome.
   const eventDocuments=await forIds('event_documents','event_id',events.map(e=>e.id));
   const recentIds=new Set(documents.map(d=>d.id));
   const referenced=await forIds('documents','id',eventDocuments.map(link=>link.document_id).filter(id=>!recentIds.has(id)));
   const scopeDocs=[...documents,...referenced];
   const pnDocumentIds=new Set(scopeDocs.filter(d=>d.document_kind==='written_amendment').map(d=>d.id));
   const [versions,pn]=await Promise.all([
    forIds('document_versions','document_id',scopeDocs.map(d=>d.id)),
    forIds('amendments','document_id',[...pnDocumentIds],true)]);
   const tables={psp_cases:cases.filter(c=>active.has(c.id)),psp_documents:scopeDocs,
    psp_document_versions:versions,psp_amendments:pn.filter(a=>pnDocumentIds.has(a.document_id)),psp_parliamentary_events:events,
    psp_event_cases:links,psp_event_documents:eventDocuments};
   return {tables,index:cases};
  }
  async function text(versionId){
   const rows=await read('/rest/v1/psp_document_versions?select=id,extracted_text&id=eq.'+encodeURIComponent(versionId)+'&order=id');
   if(rows.length!==1)throw Error('Document version is unavailable');
   return rows[0].extracted_text;
  }
  async function certificateFactsBatch(ids){
   // On-demand official citations and result fields, never full certificates,
   // source inventories, audit packets or copied document bodies.
   const keys=['state','amendment_id','case_id','position_id','venue','body_id','individual_result','outcome_kind','occurred_on','conflicts','inventory_complete','roster_complete','references'];
   const select='id,case_id,'+['committee','plenary'].flatMap(phase=>keys.map(k=>phase+'_'+k+':source_metadata->result_checks->'+phase+'->content_certification->'+k)).join(',');
   ids=unique(ids);
   if(!ids.length)return new Map();
   const list='('+ids.map(id=>'"'+String(id).replaceAll('\\','\\\\').replaceAll('"','\\"')+'"').join(',')+')';
   const rows=await read('/rest/v1/psp_amendments?select='+select+'&id=in.'+encodeURIComponent(list)+'&order=id');
   return new Map(rows.filter(row=>ids.includes(row.id)).map(row=>[row.id,['committee','plenary'].map(phase=>Object.fromEntries(keys.map(k=>[k,row[phase+'_'+k]])))]));
  }
  async function certificateFacts(amendmentId){
   const result=await certificateFactsBatch([amendmentId]);
   if(!result.has(amendmentId))throw Error('Certificate identity is unavailable');
   return result.get(amendmentId);
  }
  const pnBriefs=ids=>forIds('document_versions','document_id',ids,false,true);
  async function pnBriefTopics(ids){
   ids=unique(ids).filter(id=>/^psp:\d+:sd:\d+$/.test(id));
   if(!ids.length)return [];
   const list='('+ids.join(',')+')';
   const rows=await read('/rest/v1/monitor_alerts?select=id,entity_id,alert_type,first_detected_at,pn:metadata->pn_relevance&alert_type=eq.pn_relevance_assessment&entity_id=in.'+encodeURIComponent(list)+'&order=id');
   return rows.map(({pn,...row})=>({...row,metadata:{pn_relevance:pn}}));
  }
  async function registry({amendmentResults=false}={}){
   // Metadata only: sufficient to reflect relevant children for the entire
   // registry, including cases outside the current publication lookback.
   const [cases,documents,versions,pn,links,events]=await Promise.all([query('cases'),query('documents'),query('document_versions'),
    query('amendments','',!amendmentResults),query('event_cases'),
    amendmentResults?query('parliamentary_events','&change_type=in.(vote,plenary_proceeding)'):
     read('/rest/v1/psp_parliamentary_events?select=id,change_type,occurred_on,occurred_at,first_detected_at,body_id,body_name,lifecycle_stage,summary:metadata->summary,date_conflict:metadata->date_conflict,evidence:metadata->evidence,registry_history:metadata->registry_history,official_id:metadata->official_id,vote_no:metadata->vote_no,outcome:metadata->outcome,yes:metadata->yes,no:metadata->no,vote_result:metadata->vote_result&order=id')]);
   return {psp_cases:cases,psp_documents:documents,psp_document_versions:versions,psp_amendments:pn,psp_event_cases:links,
    psp_parliamentary_events:amendmentResults?events:events.map(e=>({...e,metadata:{summary:e.summary,date_conflict:e.date_conflict,evidence:e.evidence,registry_history:e.registry_history,official_id:e.official_id,vote_no:e.vote_no,outcome:e.outcome,yes:e.yes,no:e.no,vote_result:e.vote_result}}))};
  }
  async function programme(now=new Date()){
   const from=new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Prague',year:'numeric',month:'2-digit',day:'2-digit'}).format(now),end=new Date(from+'T12:00:00Z');end.setUTCDate(end.getUTCDate()+31);
   // Existing protected calendar interface and parent pagination. No outcomes,
   // relevance profiles or raw private payloads are added to this request.
   const rows=await read('/rest/v1/events?select=id,institution,title,status,event_date,event_time,source_url,calendar_text:raw->calendar_text,daily_context:raw->daily_context,agenda_items(id,status,print_no,source_url,detail_url)&event_date=gte.'+from+'&event_date=lt.'+end.toISOString().slice(0,10)+'&order=event_date.asc,id');
   return rows.map(e=>({...e,raw:{calendar_text:e.calendar_text,daily_context:e.daily_context}}));
  }
  async function print(id,{onPreview}={}){
   const cases=await forIds('cases','id',[id]);
   onPreview?.({psp_cases:cases,detail_loaded:false});
   const c=cases[0];
   if(!c||!c.source_metadata?.registry_id||!/^\d+$/.test(String(c.print_no)))return details(cases);
   const names=read('/rest/v1/legislative_prints?select=period,print_no,proposers:metadata->registry_proposers&institution=eq.PSP&period=eq.'+encodeURIComponent(c.period)+'&print_no=eq.'+encodeURIComponent(c.print_no)+'&limit=2').catch(()=>[]);
   const [result,rows]=await Promise.all([details(cases),names]);
   const proof=rows.length===1?rows[0].proposers:null;
   if(proof?.official_print_id===c.source_metadata.registry_id&&Array.isArray(proof.people))
    result.psp_cases=[{...c,source_metadata:{...c.source_metadata,verified_proposers:proof.people}}];
   return result;
  }
  async function pnAlerts(caseId=null){
   const base='/rest/v1/monitor_alerts?select=id,alert_type,entity_type,entity_id,print_no,title,summary,source_url,occurred_at,first_detected_at,metadata&institution=eq.PSP';
   async function withPrints(rows){
    const scope=caseId?'&entity_id=in.'+encodeURIComponent('('+[caseId,'PSP:'+caseId.split(':').pop(),'PSP:10:'+caseId.split(':').pop()].map(x=>'"'+x+'"').join(',')+')'):'';
    return [...rows,...await read(base+'&alert_type=eq.thematic_assessment&entity_type=eq.print'+scope+'&order=id')];
   }
   if(caseId)return withPrints(await read(base+'&alert_type=in.(relevant_pn,pn_review_required,pn_relevance_assessment)&entity_id=like.'+encodeURIComponent('psp:'+caseId.split(':')[1]+':sd:*')+'&print_no=eq.'+encodeURIComponent(caseId.split(':').pop())+'&order=first_detected_at.desc,id'));
   // Global priority is independent of the parent's lookback/watch filters.
   // Do not download the accumulating inventory of negative/unknown assessments.
   const [editions,reviews]=await Promise.all([
    read(base+'&alert_type=in.(relevant_pn,pn_review_required)&order=first_detected_at.desc,id'),
    read(base+'&alert_type=eq.pn_relevance_assessment&metadata->pn_relevance->>state=eq.REVIEW_REQUIRED&order=first_detected_at.desc,id')]);
   const reviewed=new Set(reviews.map(r=>r.entity_id)),ids=[...new Set(editions.map(r=>r.entity_id))].filter(id=>!reviewed.has(id)),current=[];
   for(let i=0;i<ids.length;i+=100)current.push(...await read(base+'&alert_type=eq.pn_relevance_assessment&entity_id=in.('+ids.slice(i,i+100).map(encodeURIComponent).join(',')+')&order=id'));
   return withPrints([...editions,...reviews,...current]);
  }
  async function pnObservations(){
   // Read only the bounded public observation array, never the surrounding run
   // statistics, checkpoint, receipt, diagnostic payload or writer data.
   const since=new Date(Date.now()-7*86400000).toISOString();
   const rows=await readSlice('/rest/v1/sync_runs?select=observations:stats->short_collect->pn_observations&message=eq.collect-lite&status=in.(success,partial)&finished_at=gte.'+encodeURIComponent(since)+'&order=finished_at.desc,id.desc&limit=8');
   return rows.flatMap(row=>Array.isArray(row.observations)?row.observations:[]).filter(row=>
    row?.kind==='individual_amendment'&&
     (row.verification==='registry_observed'&&row.detection_source==='html_register'||row.verification==='export_only'&&row.detection_source==='sd_zip')||
    row?.kind==='amendment_summary'&&row.verification==='print_publication'&&row.detection_source==='print_rss'
   ).map(row=>Object.fromEntries(['id','kind','period','print_no','sd_no','detection_source','verification','observed_at','published_at','source_url','url'].map(key=>[key,row[key]])));
  }
  async function publicationSignals(){
   // These two bounded maps contain source observations only. Do not fetch
   // the parent checkpoint, run statistics or the production receipt.
   const since=new Date(Date.now()-7*86400000).toISOString();
   const [[latest],observations]=await Promise.all([
    readSlice('/rest/v1/sync_runs?select=finished_at,status,rss:stats->short_collect->checkpoint->rss_seen,pending:stats->short_collect->checkpoint->publication_pending,zip:stats->short_collect->checkpoint->archive_pending&message=eq.collect-lite&status=in.(success,partial)&finished_at=gte.'+encodeURIComponent(since)+'&order=finished_at.desc,id.desc&limit=1'),
    pnObservations().catch(()=>[])
   ]);
   const summaries=new Set(observations.filter(row=>row.kind==='amendment_summary').map(row=>row.id));
   const signals=[];
   const rss=latest?.pending&&typeof latest.pending==='object'?Object.entries(latest.pending):Object.entries(latest?.rss||{}).map(([id,published_at])=>[id,{published_at}]);
   for(const [id,row]of rss){
    const published_at=row?.published_at;
    const ref=/^psp:10:print:([1-9]\d{0,5})\/(\d{1,4})$/.exec(id);
    if(ref&&typeof published_at==='string'&&Number.isFinite(Date.parse(published_at)))signals.push({id,kind:summaries.has(id)||row.kind==='amendment_summary'?'summary':'rss',print_no:ref[1],reference:ref[1]+'/'+ref[2],date:published_at,
     ...(ref[2]==='0'&&typeof row.title==='string'&&row.title.trim()?{print_title:row.title.trim()}:{}),
     source_url:'https://www.psp.cz/sqw/historie.sqw?o=10&t='+ref[1]+'&rss-cz='+ref[2]});
   }
   for(const [sd,row]of Object.entries(latest?.zip||{})){
    const type=row?.detection_source==='sd_zip'&&row.verification==='export_only'?'archive':row?.detection_source==='html_register'&&row.verification==='registry_observed'?'register':null;
    if(!type||!/^[1-9]\d{0,7}$/.test(sd)||row.id!=='psp:10:sd:'+sd||row.kind!=='individual_amendment'||row.period!==10||String(row.sd_no)!==sd||!/^[1-9]\d{0,5}$/.test(row.print_no)||typeof row.observed_at!=='string'||!Number.isFinite(Date.parse(row.observed_at)))continue;
    signals.push({id:row.id,kind:type,print_no:String(row.print_no),reference:'SD '+sd,date:type==='register'&&Number.isFinite(Date.parse(row.registry_observed_at))?row.registry_observed_at:row.observed_at,source_url:type==='archive'?'https://www.psp.cz/eknih/cdrom/opendata/sd.zip':'https://www.psp.cz/sqw/ppn.sqw?o=10&ct='+row.print_no});
   }
   for(const row of observations){
    const sd=String(row.sd_no),no=String(row.print_no);
    if(row.verification!=='registry_observed'||row.period!==10||!/^[1-9]\d{0,7}$/.test(sd)||!/^[1-9]\d{0,5}$/.test(no)||row.id!=='psp:10:sd:'+sd||!Number.isFinite(Date.parse(row.observed_at)))continue;
    signals.push({id:row.id,kind:'register',print_no:no,reference:'SD '+sd,date:row.observed_at,source_url:'https://www.psp.cz/sqw/ppn.sqw?o=10&ct='+no});
   }
   return {signals,finished_at:latest?.finished_at,status:latest?.status};
  }
  async function meetingDocuments(caseIds){
   const ids=unique(caseIds).filter(id=>/^psp:\d+:print:\d+$/.test(id)).slice(0,20);
   if(!ids.length)return [];
   const set='('+ids.map(id=>'"'+id+'"').join(',')+')';
   return readSlice('/rest/v1/psp_documents?select=id,case_id,document_kind,full_reference,title,published_on,published_at,document_url:source_metadata->>document_url,source_url:source_metadata->>source_url&case_id=in.'+
    encodeURIComponent(set)+'&order=published_on.desc.nullslast,id&limit=120');
  }
  return {feed,details,text,certificateFacts,certificateFactsBatch,pnBriefs,pnBriefTopics,registry,print,pnAlerts,programme,pnObservations,publicationSignals,meetingDocuments};
 }
 const api={create,selections};if(typeof module!=='undefined')module.exports=api;else root.PSPData=api;
})(typeof window!=='undefined'?window:globalThis);
