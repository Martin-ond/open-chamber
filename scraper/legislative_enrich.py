from __future__ import annotations
import os,re,json,hashlib,time,random
from datetime import datetime,timezone,timedelta
from urllib.parse import urljoin, urlsplit, parse_qs
import requests
import runtime
from daily_budget import DailyBudgetStop,DailyStageDeferred
from runtime import get_all, upsert_changed, source_get, source_checked, STATS, today as prague_today, record_failure
from bs4 import BeautifulSoup
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from dates import parliamentary_date
from relevance import score
from source_html import content_root

PSP='https://www.psp.cz'
UA='Parlament-Monitoring/3.0'
PN_INDEX=PSP+'/sqw/ppn.sqw'
PN_STATE='id,institution,period,print_no,amendment_no,proposer,title,summary,source_url,submitted_at,document_url,metadata'


def has_stored_text(row):
    if 'raw_text' in row:return bool(row['raw_text'])
    meta=row.get('metadata') or {}
    return bool(meta.get('document_hydrated') and meta.get('content_hash'))

def hdr(key,prefer=None):
    h={'apikey':key,'Content-Type':'application/json'}
    if not key.startswith('sb_secret_'): h['Authorization']=f'Bearer {key}'
    if prefer:h['Prefer']=prefer
    return h

def get(api,key,path):
    return get_all(api,key,path)

def upsert(api,key,table,rows,conflict='id'):
    return upsert_changed(api,key,table,rows,conflict)

def fetch(url):
    last=None
    # Regular source_get owns the bounded retry, cooldown and host circuit.
    # Re-entering it only sleeps on an already deferred source.
    attempts=1 if runtime._regular_active else 3
    for attempt in range(attempts):
        try:
            r=source_get(url,headers={'User-Agent':UA},timeout=runtime.source_timeout(url,read=12))
            r.raise_for_status();  return r.text
        except Exception as e:
            last=e
            if attempt<attempts-1: time.sleep((attempt+1)*1.5+random.random())
    raise last

def clean(s): return re.sub(r'\s+',' ',s or '').strip()

def document_text(url):
    from documents import document_text as read_text
    return read_text(url)

def document_info(url):
    from documents import document_info as read_info
    return read_info(url)

def fetch_bytes(url):
    last=None
    attempts=1 if runtime._regular_active else 2
    for attempt in range(attempts):
        try:
            r=source_get(url,headers={'User-Agent':UA},timeout=runtime.source_timeout(url),allow_redirects=True); r.raise_for_status(); return r.content,r.headers.get('content-type','')
        except Exception as e:
            last=e
            if attempt<attempts-1: time.sleep(1.5+random.random())
    raise last

def extract_docx_text(url):
    if not url:return None
    return document_text(url)

def extract_pdf_text(url):
    if not url:return None
    return document_text(url)

def extract_document_text(url):
    if not url:return None
    return document_text(url)

def summarize_amendment(raw,desc=None):
    d=clean(desc or ''); text=clean(raw or '')
    if not text:return d or None
    low=text.lower(); idx=low.find('odůvodnění'); basis=text[idx+11:] if idx>=0 else text
    sentences=[clean(x) for x in re.split(r'(?<=[.!?])\s+',basis) if len(clean(x))>35]; useful=[]
    for s in sentences:
        if any(k in s.lower() for k in ['navrhuje se','cílem','návrh','doplňuje','rozšiřuje','mění','umožňuje','stanoví','upřesňuje','ruší','zavádí']):useful.append(s)
    summary=' '.join((useful or sentences)[:2])[:700].strip()
    if d and d.lower() not in summary.lower():return (d.rstrip('.')+'. '+summary).strip()[:800]
    return summary or d or None

def status_from(text):
    t=text.lower()
    if 'odeslán k publikaci ve sbírce zákonů' in t or 'vyhlášen ve sbírce zákonů' in t:return 'Sbírka zákonů'
    if 'prezident zákon podepsal' in t:return 'Podepsán prezidentem'
    if 'zákon doručen prezidentovi' in t:return 'U prezidenta'
    if 'senát návrh schválil' in t:return 'Schválen Senátem'
    if 'senát návrh zamítl' in t:return 'Zamítnut Senátem'
    if 'postoupila dne' in t and 'senátu' in t:return 'V Senátu'
    if '3. čtení' in t and ('návrh zákona schválen' in t or 'sněmovna vyslovila souhlas' in t):return 'Schválen PSP'
    if re.search(r'3\.\s*čtení\s+proběhlo\s+\d{1,2}\.',t):return 'Po 3. čtení'
    if re.search(r'2\.\s*čtení.{0,160}?(?:proběhlo|obecnou rozpravou)\s+\d{1,2}\.',t):return 'Po 2. čtení'
    if 'přikázán k projednání výborům' in t:return 'Výbory po 1. čtení'
    if re.search(r'1\.\s*čtení.{0,160}?(?:proběhlo|obecné rozpravě)\s+\d{1,2}\.',t):return 'Po 1. čtení'
    return 'V PSP'

class HydrationBudget:
    def __init__(self,limit): self.limit=max(0,limit); self.used=0; self.lock=Lock()
    def reserve(self):
        with self.lock:
            if self.used>=self.limit:return False
            self.used+=1; return True


def document_priority(row):
    cells=row.find_all(['td','th'])
    link=cells[2].find('a',href=True) if len(cells)>=3 else row.find('a',href=True)
    return source_checked(urljoin(PSP,link['href'])) if link else 0


def print_priority(no,known):
    row=known.get(str(no),{})
    title=(row.get('title') or '').lower()
    needs_title=not title or title.startswith('stav projed')
    return (row.get('_history_priority',0),source_checked(f'{PSP}/sqw/historie.sqw?o=10&t={no}'),not needs_title)


def history_baseline_aligned(row,case):
    """A terminal registry row alone cannot reconcile an older public HTML view."""
    meta=row.get('metadata') or {};text=meta.get('page_text_excerpt') or ''
    if not text or meta.get('content_hash')!=hashlib.sha256(text.encode()).hexdigest():return False
    source=case['source_metadata'];last=source.get('latest_history_row') or []
    if len(last)>13 and last[11] and last[13]:
        published=parliamentary_date(last[11])
        if not published:return False
        date=datetime.fromisoformat(published).date()
        dates={datetime.fromisoformat(v).date()for token in re.findall(r'\d{1,2}\.\s*\d{1,2}\.\s*\d{4}',text)
               if (v:=parliamentary_date(token))}
        return (row.get('status')=='Sbírka zákonů' and date<=prague_today() and date in dates
                and re.search(r'\b'+re.escape(last[13])+r'\s*/\s*'+str(date.year)+r'\b',text)is not None)
    action=(source.get('registry_history') or [{}])[-1].get('action') or ''
    return bool(action and action.casefold()in text.casefold() and
                row.get('status')in {'Ukončeno','Vzato zpět','Vráceno','Zamítnuto'})


def history_inputs(known,snapshot,canonical,documents,current=()):
    """Existing source hashes drive selection, never processing_scope or closure alone."""
    saved={c['id']:c for c in canonical};saved_docs={}
    for d in documents:saved_docs.setdefault(d['case_id'],{})[d['id']]=d['metadata_hash']
    registry=snapshot.get('registry') or {};expected_docs={}
    for d in registry.get('documents',[]):expected_docs.setdefault(d['case_id'],{})[d['id']]=d['metadata_hash']
    cases={c['print_no']:c for c in registry.get('cases',[])}
    rows={str(r['print_no']):dict(r)for r in known};skip=set()
    for no,case in cases.items():
        old=saved.get(case['id'],{})
        same=(old.get('metadata_hash')==case['metadata_hash'] and old.get('lifecycle')==case['lifecycle']
              and expected_docs.get(case['id'],{})==saved_docs.get(case['id'],{}))
        if no not in rows and same:continue  # Already inventoried; not a new legacy backfill.
        row=rows.setdefault(no,{})
        reliable=(snapshot.get('state')=='CACHED_SNAPSHOT_ONLY' and not snapshot.get('refresh_error')
                  and not snapshot.get('process_metadata',{}).get(no,{}).get('issues'))
        if (reliable and same and case['lifecycle']=='closed' and no not in current
                and history_baseline_aligned(row,case)):
            skip.add(no)
        row['_history_priority']=int(reliable and same and case['lifecycle']=='open'
                                     and bool((row.get('metadata')or{}).get('page_text_excerpt'))and no not in current)
    return rows,skip


def publication_history_hints():
    # Reuse the independent publication parser. A head page is positive evidence,
    # never proof that the whole publication inventory has been traversed.
    from psp_publications import parse_page,PUBLICATIONS_URL
    page=parse_page(source_get(PUBLICATIONS_URL).text,PUBLICATIONS_URL)
    return {identity.rsplit(':',1)[1]:hint for identity,hint in page['case_hints'].items()}

def parse_print(no,fallback_title,existing_amendments=None,hydrate_budget=None,*,amendment_only=False,html=None):
    existing_amendments=existing_amendments or {}
    url=f'{PSP}/sqw/'+(f'ppn.sqw?o=10&ct={no}' if amendment_only else f'historie.sqw?o=10&t={no}')
    if html is None:html=fetch(url)
    main=content_root(html); text=clean(' '.join(main.stripped_strings)); h1=main.find('h1'); title=fallback_title or f'Sněmovní tisk {no}'
    if not re.search(r'sněmovní\s+tisk\s+'+re.escape(str(no))+r'\b',text,re.I) and 'písemné pozměňovací návrhy' not in text.lower():
        raise ValueError('Response does not identify a legislative history or amendment table')
    if not amendment_only:
        from source_html import document_links
        from content_completeness import observe
        for _,document_url,_ in document_links(html,url):
            # This adapter owns the legacy print/PN projection, not Foundation's
            # version store. Without that comparison a link is not a DB absence.
            observe('PSP:'+str(no),'legislative_document',document_url,
                    reason='Official publication link found; stored version not compared in this adapter',
                    repair='existing_foundation_discovery_or_manual_review')
    if h1:
        heading_title=re.sub(r'^sněmovní\s+tisk\s+'+re.escape(str(no))+r'\b\s*', '', clean(h1.get_text(' ',strip=True)),flags=re.I)
        if heading_title and heading_title!=clean(h1.get_text(' ',strip=True)):
            title=heading_title[:500]
    amendments=[]; heading=None
    for h in main.find_all(['h2','h3','h4']):
        if 'písemné pozměňovací návrhy' in clean(' '.join(h.stripped_strings)).lower():heading=h;break
    table=heading.find_next('table') if heading else None
    if not table:
        for candidate in main.find_all('table'):
            th=clean(' '.join(candidate.stripped_strings)).lower()
            if 'předkladatel' in th and 'dokument' in th and ('datum' in th or 'předloženo' in th):table=candidate;break
    rows=table.find_all('tr') if table else []
    if not rows and heading:
        rows=[]
        for node in heading.find_all_next(['tr','li','p','div']):
            if node.name in ['h2','h3','h4']:break
            txt=clean(' '.join(node.stripped_strings))
            if re.match(r'^\d+\s+',txt) and node.find('a',href=True):rows.append(node)
    # Rotate the bounded extraction budget through older documents as well.
    rows=sorted(rows,key=document_priority)
    for tr in rows:
        cells=tr.find_all(['td','th']); vals=[clean(' '.join(c.stripped_strings)) for c in cells]
        if len(vals)>=3:
            if not re.fullmatch(r'\d+',vals[0] if vals else ''):continue
            num=vals[0]; link=cells[2].find('a',href=True)
        else:
            txt=clean(' '.join(tr.stripped_strings)); mnum=re.match(r'^(\d+)\s+',txt)
            if not mnum:continue
            num=mnum.group(1); link=tr.find('a',href=True); vals=[num,clean(' '.join((link.find_previous('a') or link).stripped_strings)) if link else '','',txt,'']
        amendment_id=f'psp:amend:{no}:{num}'; doc_url=urljoin(PSP,link['href']) if link else None; old=existing_amendments.get(amendment_id) or {}; desc=vals[3] if len(vals)>3 and vals[3] else None
        # Reuse completed document extraction. Only new/incomplete PN consume the bounded hydration budget.
        same_doc=(old.get('document_url') or None)==doc_url
        raw=old.get('raw_text') if same_doc and old.get('raw_text') else None
        old_summary=old.get('summary') if same_doc else None
        hydrated=False
        if doc_url and hydrate_budget and hydrate_budget.reserve():
            try:
                fresh=extract_document_text(doc_url)
                if fresh:raw=fresh;hydrated=True
            except Exception as exc:
                record_failure(exc)
                print('WARN document extraction',doc_url,type(exc).__name__)
                # Preserve all previously successful fields after transient failures.
                if old:
                    amendments.append(old)
                    continue
        if old and not same_doc and not hydrated:
            # A new URL is not evidence that the last successfully read text disappeared.
            amendments.append({**old,'metadata':{**(old.get('metadata') or {}),
                'pending_document_url':doc_url,'document_status':'retry'}})
            continue
        summary=(old_summary if same_doc and old_summary and not hydrated else
                 summarize_amendment(raw,desc) if raw else (old_summary or summarize_amendment(None,desc)))
        amendments.append({'id':amendment_id,'institution':'PSP','print_no':str(no),'amendment_no':num,'proposer':vals[1] or None,'title':f'Pozměňovací návrh {num} – {vals[1]}' if vals[1] else f'Pozměňovací návrh {num}','summary':summary,'source_url':url,'submitted_at':parliamentary_date(vals[4] if len(vals)>4 else '') or old.get('submitted_at'),'document_url':doc_url,'raw_text':raw,'metadata':{**(old.get('metadata') or {}),'description':desc,'submitted_text':vals[4] if len(vals)>4 else None,'document_hydrated':bool(raw),'content_hash':hashlib.sha256(raw.encode()).hexdigest() if raw else None}})
        if old and same_doc and 'raw_text' not in old and not hydrated:
            # Discovery only updates identity/procedure. An omitted stored text
            # was not deleted or re-extracted; preserve its summary/hash state.
            amendments[-1].pop('raw_text')
            amendments[-1]['summary']=old.get('summary')
            for field in ('document_hydrated','content_hash'):
                if field in (old.get('metadata') or {}):
                    amendments[-1]['metadata'][field]=old['metadata'][field]
    return {'id':f'PSP:{no}','institution':'PSP','print_no':str(no),'title':title,'status':status_from(text),'summary':title,'source_url':url,'metadata':{'page_text_excerpt':text,'content_hash':hashlib.sha256(text.encode()).hexdigest(),'period':10}},amendments

def parse_central_amendment_prints(html):
    soup=BeautifulSoup(html,'html.parser'); main=soup.find('main') or soup.body or soup; found=set()
    heading=main.find('h1')
    if not heading or clean(heading.get_text(' ',strip=True)).casefold()!='písemné pozměňovací návrhy':
        raise ValueError('Unverified central PN inventory heading')
    for a in main.find_all('a',href=True):
        url=urlsplit(urljoin(PN_INDEX,a['href']));query=parse_qs(url.query)
        if (url.scheme=='https' and url.netloc=='www.psp.cz' and url.path=='/sqw/ppn.sqw'
                and query.get('o')==['10'] and len(query.get('ct',[]))==1 and query['ct'][0].isdigit()):
            if int(query['ct'][0])>0:found.add(str(int(query['ct'][0])))
    if not found:raise ValueError('Unverified empty central PN inventory')
    return found


def discover_central_amendment_prints():
    return parse_central_amendment_prints(fetch(PN_INDEX))


def save_print_history(api,key,no,print_row,amendments,now,process_snapshot):
    from urllib.parse import quote
    from psp_registry import merge_process_metadata
    prior=get(api,key,'legislative_prints?select=id,metadata&id=eq.'+quote(print_row['id'],safe=''))
    print_row['updated_at']=now
    print_row['metadata']={**((prior[0].get('metadata') or {}) if prior else {}),**print_row['metadata']}
    print_row['metadata']=merge_process_metadata(print_row['metadata'],process_snapshot,no)
    for row in amendments:row['updated_at']=now
    upsert(api,key,'legislative_prints',[print_row])
    if amendments:upsert(api,key,'amendments',amendments)


def stale_central_amendment_prints():
    # Reuse the existing public-source cache only; never refresh its timestamp.
    with runtime.cache_db() as db:
        row=db.execute('select body,content_type,checked,hash from sources where url=?',(PN_INDEX,)).fetchone()
    if (not row or not isinstance(row[0],bytes) or not isinstance(row[2],(int,float))
            or not 0<=time.time()-row[2]<=7*86400):return set(),None
    body,content_type,checked,digest=row
    if hashlib.sha256(body).hexdigest()!=digest or runtime.rejected_source(body):return set(),None
    try:ids=parse_central_amendment_prints(body.decode(runtime.source_encoding(body,content_type or '')))
    except (ValueError,UnicodeError):return set(),None
    return ids,{'state':'STALE','source_url':PN_INDEX,'checked_at':checked,
                'content_sha256':digest,'working_count':len(ids)}


def pn_source_failure(exc,url):
    from foundation_source_failure import source_failure
    message=str(exc)
    reason=('cooldown' if message.startswith('Source cooldown:') else
            'host_circuit' if message.startswith('Source host unavailable') else
            'time_reserve' if message.startswith('Source time reserve exhausted') else
            'request_or_time_budget' if 'budget exhausted' in message else
            'source_contract' if isinstance(exc,ValueError) else 'source_error')
    result={**source_failure(exc,url),'deferral':reason,
            'cause_type':type(exc.__cause__).__name__ if exc.__cause__ else None}
    diagnostic=getattr(exc.__cause__ or exc,'source_diagnostic',None)
    if isinstance(diagnostic,dict):
        result['network']={k:diagnostic[k]for k in ('transport','hostname','phase','elapsed_seconds','consecutive_failures','half_open_probe')if k in diagnostic}
    return result

def score(text,rule):
    from relevance import score as shared_score
    return shared_score(text,rule)


def hydrate_pending(api,key,rows,limit,verified=None,progress=None,acknowledged=None):
    """One fair global queue: an incomplete PN cannot starve behind old prints."""
    if (progress or {}).get('native_pn_handoff') or (progress or {}).get('monitoring_only'):
        return 0,0 # The same confirmed register now owns native content jobs.
    if progress is None and runtime._regular_active:progress=runtime.stage_progress()
    cutoff=(datetime.now(timezone.utc)-timedelta(days=7)).isoformat()
    candidates=[a for a in rows if a.get('document_url') and (not has_stored_text(a) or (a.get('metadata') or {}).get('pending_document_url') or (a.get('metadata') or {}).get('document_checked_at','')<cutoff)]
    candidates.sort(key=lambda a:(has_stored_text(a) and not bool((a.get('metadata') or {}).get('pending_document_url')),not bool(a.get('submitted_at') and a['submitted_at']>=cutoff),(a.get('metadata') or {}).get('document_attempt_at') or '',a['id']))
    from content_completeness import observe
    done=(progress or {}).get('hydration_done',[])
    candidates=[a for a in candidates if a['id']not in done]
    limit=max(0,limit-len(done))
    attempted=0
    processed=set()
    for a in candidates:
        if attempted>=limit:break
        # Admission/yield is checked before recording an attempt. A deferred
        # host/stage must not turn every old document into a metadata write.
        if runtime._regular_active:
            runtime.check_stage_source(20)
            retry_at=runtime.source_retry_at((a.get('metadata') or {}).get('pending_document_url') or a['document_url'])
            if retry_at and datetime.fromisoformat(retry_at).timestamp()>time.time():continue
        now=datetime.now(timezone.utc).isoformat();metadata={**(a.get('metadata') or {}),'document_attempt_at':now}
        url=metadata.get('pending_document_url') or a['document_url']
        try:
            attempted+=1
            raw=extract_document_text(url)
            if not raw or len(raw)<40:raise ValueError('No usable document text')
            metadata.update(document_hydrated=True,document_checked_at=now,document_status='read',content_hash=hashlib.sha256(raw.encode()).hexdigest())
            metadata['extraction_method']=document_info(url).get('method','text')
            metadata.pop('pending_document_url',None);metadata.pop('document_error',None)
            patch={**a,'document_url':url,'raw_text':raw,'summary':summarize_amendment(raw,metadata.get('description')),'metadata':metadata}
        except Exception as exc:
            if isinstance(exc,(DailyStageDeferred,runtime.SourceStageDeferred)):raise
            if isinstance(exc,runtime.DatabaseUnavailable):raise
            record_failure(exc)
            metadata['document_status']='retry';metadata['document_error']=type(exc).__name__
            metadata['document_http_status']=getattr(getattr(exc,'response',None),'status_code',None)
            patch={**a,'metadata':metadata}
            print('WARN document extraction',a['document_url'],type(exc).__name__)
        upsert(api,key,'amendments',[patch])
        # Only an acknowledged write may become the preimage for later history.
        if acknowledged is not None:acknowledged[a['id']]=patch
        processed.add(a['id'])
        if progress is not None:
            progress.setdefault('hydration_done',[]).append(a['id'])
            if metadata.get('document_status')=='read':
                ids=progress.setdefault('relevance_verified',{}).setdefault('amendment',[])
                if a['id']not in ids:ids.append(a['id'])
        observe(a['id'],'amendment_document',url,verified=metadata.get('document_status')=='read' or metadata.get('document_error')=='ValueError',published=True,
                stored=metadata.get('document_status')=='read',extracted=metadata.get('document_status')=='read',
                extraction_failed=metadata.get('document_error')=='ValueError' and metadata.get('document_status')!='read',
                reason=metadata.get('document_error'),repair='existing_hydrate_pending',checked_at=now)
        if verified is not None and metadata.get('document_status')=='read':verified.add(a['id'])
        if (progress or {}).get('_item_continuation'):break
    for a in candidates:
        if a['id']in processed:continue
        meta=a.get('metadata') or {};url=meta.get('pending_document_url') or a['document_url']
        retained=has_stored_text(a)
        gap=observe(a['id'],'amendment_document',url,verified=False,
                reason='stored_text_reverification_deferred' if retained and not meta.get('pending_document_url') else 'bounded_hydration_budget',
                repair='existing_hydrate_pending')
        gap.update(stored_text=retained,last_successful_at=meta.get('document_checked_at'),
                   retry_after=runtime.source_retry_at(url),queue_state='PENDING_REVERIFICATION' if retained else 'PENDING_EXTRACTION')
    return len(candidates),attempted

def _enrich_main(progress):
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1',''); key=os.environ['SUPABASE_SERVICE_ROLE_KEY']; now=datetime.now(timezone.utc).isoformat(); today=prague_today(); start=today-timedelta(days=int(os.getenv('LOOKBACK_DAYS','3'))); end=today+timedelta(days=int(os.getenv('LOOKAHEAD_DAYS','21')))
    events=get(api,key,f'events?select=id,event_date,event_time,organ_name,event_type&event_date=gte.{start.isoformat()}&event_date=lte.{end.isoformat()}&institution=eq.PSP&status=eq.active'); active_ids={e['id'] for e in events}; all_items=get(api,key,'agenda_items?select=id,event_id,title,print_no,categories,summary&print_no=not.is.null&status=eq.active'); items=[i for i in all_items if i.get('event_id') in active_ids]; by_no={}
    existing_rows=(list(progress['_amendment_rows'].values())if progress.get('_item_continuation')and '_amendment_rows'in progress else get(api,key,'amendments?select='+PN_STATE+'&institution=eq.PSP')); existing_amendments={a['id']:a for a in existing_rows}; hydration_budget=HydrationBudget(int(os.environ.get('PN_HYDRATION_LIMIT','12')))
    print('pn_incremental_state',{'existing':len(existing_amendments),'complete':sum(1 for a in existing_rows if a.get('raw_text')),'hydration_limit':hydration_budget.limit})
    # Source-scoped process facts do not require a successful HTML history.
    # The same progress object prevents another refresh on bounded continuation.
    import psp_registry
    if not progress.get('registry_process',{}).get('applied'):
        process_snapshot=(psp_registry.cached_process_snapshot(refresh=True)if runtime._regular_active
                          else psp_registry.cached_process_snapshot())
        progress['_pn_process_snapshot']=process_snapshot
        progress['registry_process']={k:v for k,v in process_snapshot.items() if k not in ('process_metadata','registry')}
        progress['registry_process']['available_prints']=len(process_snapshot.get('process_metadata',{}))
        progress['registry_process']['updated_prints']=[]
        if process_snapshot.get('process_metadata'):
            known=get(api,key,'legislative_prints?select=id,institution,period,print_no,title,status,source_url,metadata&institution=eq.PSP')
            updates=[]
            for row in known:
                if runtime._regular_active:runtime.check_stage_source(0)
                if row.get('period') not in (None,10):continue
                merged=psp_registry.merge_process_metadata(row.get('metadata') or {},process_snapshot,str(row['print_no']))
                if merged==(row.get('metadata') or {}):continue
                if (row.get('metadata') or {}).get('registry_process'):
                    progress.setdefault('_pn_process_changed',set()).add(str(row['print_no']))
                updates.append({**row,'metadata':merged})
            if updates:upsert(api,key,'legislative_prints',updates)
            progress['registry_process']['updated_prints']=[row['id']for row in updates]
        progress['registry_process']['applied']=True
    progress['_amendment_rows']=existing_amendments
    for i in items:
        no=str(i.get('print_no') or '')
        if no.isdigit():by_no.setdefault(no,[]).append(i)
    central=set();central_complete=False;inventory={'state':'UNAVAILABLE','source_url':PN_INDEX}
    if not progress.get('_item_continuation'):
        try:
            central=discover_central_amendment_prints()
            central_complete=True
            inventory={'state':'FRESH','source_url':PN_INDEX,'working_count':len(central)}
            for no in central:
                if str(no).isdigit():by_no.setdefault(str(no),[])
            print('central_amendment_prints',len(central),sorted(central,key=int))
        except runtime.DatabaseUnavailable:
            raise
        except Exception as e:
            if isinstance(e,(runtime.SourceStageDeferred,DailyStageDeferred)):raise
            record_failure(e)
            failure=pn_source_failure(e,PN_INDEX)
            from foundation_source_failure import expected_source_failure
            if runtime._regular_active and expected_source_failure(e):
                central,proof=stale_central_amendment_prints()
                if proof:inventory=proof
            inventory['failure']=failure
            print('WARN central amendment discovery',json.dumps(inventory,ensure_ascii=False))
        for no in central:by_no.setdefault(str(no),[])
        # Supplementary inventory can add/prioritize HTML checks, never replace
        # central discovery or turn a cached ZIP into live coverage evidence.
        import pn_inventory
        completed=progress.setdefault('confirmed_registers',[])
        previous={**progress.pop('pn_previous_pending',{}),**progress.get('pn_register_pending',{})}
        if previous:pn_inventory.restore_registers({n:v for n,v in previous.items()if n not in completed})
        # A restored old report cannot undo acknowledged HTML from this invocation.
        for no in set(completed)&set(pn_inventory.pending_registers()):pn_inventory.confirm_register(no)
        if 'pn_sd_inventory' not in progress:
            progress['pn_sd_inventory']=pn_inventory.plan(pn_inventory.load(), existing_rows)
        sd_inventory=progress['pn_sd_inventory']
        inventory['supplementary_sd']=sd_inventory
        priorities=sd_inventory.get('priority_prints',[])
        if not sd_inventory.get('sha256'):
            # A failed export does not erase previously observed discrepancies.
            priorities=sorted(set(priorities) | pn_inventory.unresolved_prints(), key=int)
        if progress.get('native_pn_handoff') and 'pn_foundation_pending'not in progress:
            from foundation_worker import BLOCKED_DAILY_PN
            from interpretation_refresh import CONTENT_HOLD_PN
            canonical={a['id']for a in get(api,key,'psp_amendments?select=id&period=eq.10')}
            excluded=BLOCKED_DAILY_PN|CONTENT_HOLD_PN
            progress['pn_foundation_pending']=sorted({str(a['print_no'])for a in existing_rows
                if str(a.get('amendment_no','')).isdigit() and str(a.get('print_no','')).isdigit()
                and 'psp:10:sd:'+str(a['amendment_no'])not in canonical|excluded},key=int)
        foundational=progress.get('pn_foundation_pending',[])
        current_central=set(central)
        due_registers=pn_inventory.pending_registers()
        central.update(priorities)
        central.update(foundational)
        central.update(due_registers)
        def checked_at(no):
            return source_checked(f'{PSP}/sqw/ppn.sqw?o=10&ct={no}')

        rolling_not_selected = 0
        closed_without_signal = set()
        if runtime._regular_active and progress.get('monitoring_only'):
            known_prints = set().union(*pn_inventory.local_inventory(existing_rows).values())
            active, closed, recently_closed = pn_inventory.process_priorities(
                progress.get('_pn_process_snapshot',{}), datetime.fromisoformat(now))
            active_prints = ({str(i['print_no']) for i in items} | active) & (
                current_central | known_prints | set(priorities))
            central.update(active_prints)
            signals = set(priorities) | (current_central-known_prints) | set(foundational)
            signals |= (recently_closed | progress.get('_pn_process_changed',set())) & central
            signals.update(no for no,item in due_registers.items()
                           if item.get('reason')=='foundation_admission_pending')
            closed_without_signal = (closed & central) - signals - active_prints
            eligible = central - closed_without_signal
            publications = {}
            if (len(active_prints)>=3 and central_complete and sd_inventory.get('state')=='OBSERVED'
                    and not set(active_prints)&set(completed)):
                publications = pn_inventory.load_rss_publications(datetime.fromisoformat(now))
            planned = pn_inventory.scheduled_prints(eligible, signals, checked_at,
                pending={no:item for no,item in due_registers.items() if no in eligible},
                current=active_prints, canonical_pending=foundational, publications=publications)
            rolling_not_selected = len(eligible) - len(planned)
            central = set(planned)
        else:
            planned = pn_inventory.ordered_prints(central, priorities, checked_at,
                pending=due_registers, current=current_central, canonical_pending=foundational)
        progress['pn_register_plan']=sorted(central,key=int)
        progress['_pn_register_order']=planned
        for no in priorities:by_no.setdefault(str(no),[])
        # Identity discovery is cheap and precedes bounded history/hydration. The
        # history limit must never truncate the official PN register's print list.
        register_failures=progress.setdefault('pn_register_failures',[])
        failed_registers={r['print_no']for r in register_failures}
        def sd_unresolved():
            return any(r.get('zip_only') or r.get('identity_conflicts')
                       for r in sd_inventory.get('html_comparisons',{}).values())
        def coverage():
            progress['pn_register_pending']=pn_inventory.pending_registers()
            done = len(central.intersection(completed))
            progress['pn_register_coverage'] = {
                'expected':len(central) if central_complete else None, 'checked':done,
                'incomplete':len(central)-done if central_complete else None,
                'source_complete':central_complete,
                'complete':central_complete and done==len(central) and not sd_unresolved(),
            }
            if progress.get('monitoring_only'):
                progress['pn_register_coverage'].update(
                    rolling_not_selected=rolling_not_selected,
                    plan_complete=progress['pn_register_coverage']['complete'])
                if closed_without_signal:
                    progress['pn_register_coverage']['closed_without_signal']=len(closed_without_signal)
                if rolling_not_selected or closed_without_signal:
                    progress['pn_register_coverage']['complete']=False
            progress['pn_inventory']=inventory
        coverage()
        for no in planned:
            if str(no)in completed or str(no)in failed_registers:continue
            try:
                _,observed=parse_print(no,'',existing_amendments,None,amendment_only=True)
            except Exception as exc:
                if isinstance(exc,runtime.DatabaseUnavailable):raise
                if isinstance(exc,(runtime.SourceStageDeferred,DailyStageDeferred)):
                    for unconfirmed in central-set(completed):pn_inventory.defer_register(unconfirmed,'time_reserve')
                    progress['pn_register_pending']=pn_inventory.pending_registers()
                    raise
                if isinstance(exc,DailyBudgetStop):
                    for unconfirmed in central-set(completed):pn_inventory.defer_register(unconfirmed,'request_or_time_budget')
                    progress['pn_register_pending']=pn_inventory.pending_registers()
                    raise
                record_failure(exc)
                failure={'print_no':str(no),**pn_source_failure(exc,f'{PSP}/sqw/ppn.sqw?o=10&ct={no}')}
                register_failures.append(failure)
                pn_inventory.defer_register(no,failure['deferral'])
                coverage() # Include trailing failures after the last successful register.
                print('WARN PN register',json.dumps(failure,ensure_ascii=False))
                if 'budget exhausted' in str(exc):break
                continue
            for a in observed:a['updated_at']=now
            if observed:upsert(api,key,'amendments',observed)
            if sd_inventory.get('sha256') or no in priorities:
                sd_inventory.setdefault('html_comparisons',{})[str(no)]=pn_inventory.confirm_html(no,observed)
            pn_inventory.confirm_register(no)
            existing_amendments.update({a['id']:a for a in observed})
            completed.append(str(no));coverage()
            runtime.handoff() # Native admission may consume this confirmed register.
        coverage()
        print('pn_register_coverage',progress['pn_register_coverage'])
        if progress.get('discovery_first') and not progress.get('continuation'):
            progress['resume_pending']=['history','hydration']
            return progress
    else:
        for no in progress.get('pn_register_plan',[]):by_no.setdefault(no,[])
    # Current/revised documents precede targeted histories; old unread backlog
    # cannot consume that opportunity. Reuse the existing seven-day freshness.
    # Keep both phases pending before admission; the existing hydration_done
    # allowance is shared with the final pass (including failed attempts).
    progress['resume_pending']=['history','hydration']
    cutoff=(datetime.now(timezone.utc)-timedelta(days=7)).isoformat()
    ready=[a for a in existing_amendments.values() if a.get('document_url') and
           ((a.get('metadata')or{}).get('pending_document_url') or
            (not has_stored_text(a) and (a.get('submitted_at')or'')>=cutoff))]
    early_verified=set();early_attempted=0
    if ready and not(progress.get('_item_continuation')and progress.get('_last_content')=='hydration'):
        _,early_attempted=hydrate_pending(api,key,ready,hydration_budget.limit,early_verified,progress,existing_amendments)
        proof=progress.setdefault('relevance_verified',{}).setdefault('amendment',[])
        proof.extend(identity for identity in sorted(early_verified)if identity not in proof)
        if progress.get('_item_continuation')and early_attempted:
            progress['_last_content']='hydration'
            return progress
    # History selection does not own PN discovery or the document extraction queue.
    current={str(i['print_no'])for i in items if str(i.get('print_no')or'').isdigit()}
    known=get(api,key,'legislative_prints?select=id,institution,print_no,title,status,metadata&institution=eq.PSP')
    for p in known:
        by_no.setdefault(str(p['print_no']),[])
    # The initial pass already refreshed/applied source-scoped facts. HTML can
    # still add newer fields without requiring ZIP availability.
    process_snapshot=psp_registry.cached_process_snapshot()
    process_facts=process_snapshot.get('process_metadata',{})
    progress['registry_process']['available_prints']=len(process_facts)
    progress['registry_process']['unverified_links']={n:f['issues'] for n,f in process_facts.items() if f['issues']}
    canonical=[];documents=[]
    if process_snapshot.get('registry'):
        canonical=get(api,key,'psp_cases?select=id,lifecycle,metadata_hash&period=eq.10')
        documents=get(api,key,'psp_documents?select=id,case_id,metadata_hash&document_kind=eq.print_document&case_id=like.psp:10:print:*')
    if runtime._regular_active and progress.get('continuation'):
        try:
            for no,hint in publication_history_hints().items():by_no.setdefault(no,[])
        except Exception as exc:
            from foundation_source_failure import expected_source_failure
            if isinstance(exc,runtime.SourceStageDeferred):pass
            elif isinstance(exc,DailyBudgetStop):raise
            elif not expected_source_failure(exc)and not isinstance(exc,ValueError):raise
            else:record_failure(exc)
    known_by_no,skip=history_inputs(known,process_snapshot,canonical,documents,current)
    for no,row in known_by_no.items():
        if row.get('_history_priority')==0:by_no.setdefault(no,[])
    eligible=[kv[0]for kv in sorted(by_no.items(),key=lambda kv:print_priority(kv[0],known_by_no))if kv[0]not in skip]
    chosen=progress.setdefault('history_ids',eligible[:int(os.getenv('PRINT_CHECK_LIMIT','15'))])
    attempted_history=progress.setdefault('history_attempted',[])
    confirmed_history={identity.rsplit(':',1)[-1]for identity in progress.get('relevance_verified',{}).get('print',[])}
    candidates=[(no,by_no.get(no,[]))for no in chosen if no not in attempted_history and no not in confirmed_history]
    # Preserve the outstanding phases before a late source/admission yield.
    progress['resume_pending']=['history','hydration']
    prints=[]; amendments=[]
    def check_histories(candidates):
        # Yield granularity only: the same history_ids/attempted prefix and
        # PRINT_CHECK_LIMIT are shared with later handoffs and final continuation.
        if progress.get('_item_continuation'):candidates=candidates[:1]
        jobs={}
        # Same acknowledged-write path for targeted and routine histories.
        with ThreadPoolExecutor(max_workers=int(os.environ.get('PN_PRINT_WORKERS','3'))) as pool:
            for no,its in candidates:
                fallback=max((clean(x.get('title') or '') for x in its),key=len,default=f'Sněmovní tisk {no}'); jobs[pool.submit(parse_print,no,fallback,existing_amendments,None)]=no
            for fut in as_completed(jobs):
                no=jobs[fut]
                try:
                    p,aa=fut.result()
                    save_print_history(api,key,no,p,aa,now,process_snapshot)
                    existing_amendments.update({a['id']:a for a in aa})
                    prints.append(p); amendments.extend(aa)
                    attempted_history.append(no)
                    proof=progress.setdefault('relevance_verified',{})
                    if p['id']not in proof.setdefault('print',[]):proof['print'].append(p['id'])
                    for a in aa:
                        if a.get('raw_text')and not(a.get('metadata')or{}).get('pending_document_url')and(a.get('metadata')or{}).get('document_status')!='retry' and a['id']not in proof.setdefault('amendment',[]):proof['amendment'].append(a['id'])
                except Exception as e:
                    if isinstance(e,(runtime.DatabaseUnavailable,DailyStageDeferred)):raise
                    if isinstance(e,runtime.SourceStageDeferred):continue
                    attempted_history.append(no)
                    record_failure(e)
                    print('WARN print',no,type(e).__name__)
    targeted=[item for item in candidates if known_by_no.get(item[0],{}).get('_history_priority',0)==0]
    routine=[item for item in candidates if known_by_no.get(item[0],{}).get('_history_priority',0)!=0]
    before_history=len(attempted_history)
    check_histories(targeted)
    if progress.get('_item_continuation')and len(attempted_history)>before_history:
        progress['_last_content']='history'
        return progress
    # Targeted history may supply revised URLs. Older pending documents use the
    # same allowance/progress and acknowledged preimages before routine history.
    older=[a for a in existing_amendments.values() if a.get('document_url') and
           (not has_stored_text(a) or (a.get('metadata')or{}).get('pending_document_url'))]
    middle_verified=set();middle_attempted=0
    if older:
        _,middle_attempted=hydrate_pending(api,key,older,hydration_budget.limit,middle_verified,progress,existing_amendments)
        proof=progress.setdefault('relevance_verified',{}).setdefault('amendment',[])
        proof.extend(identity for identity in sorted(middle_verified)if identity not in proof)
        if progress.get('_item_continuation')and middle_attempted:
            progress['_last_content']='hydration'
            return progress
    check_histories(routine)
    if progress.get('_item_continuation')and len(attempted_history)>before_history:
        progress['_last_content']='history'
        return progress
    confirmed_history={identity.rsplit(':',1)[-1]for identity in progress.get('relevance_verified',{}).get('print',[])}
    history_pending=any(no not in confirmed_history for no in eligible)
    progress['resume_pending']=(['history']if history_pending else[])+['hydration']
    all_amendments=dict(existing_amendments)
    verified={a['id'] for a in amendments if a.get('raw_text') and not (a.get('metadata') or {}).get('pending_document_url') and (a.get('metadata') or {}).get('document_status')!='retry'}
    hydration_args=(api,key,list(all_amendments.values()),hydration_budget.limit,verified,progress,all_amendments)
    before_hydration=set(verified)
    pending,attempted=hydrate_pending(*hydration_args)
    proof=progress.setdefault('relevance_verified',{}).setdefault('amendment',[])
    proof.extend(identity for identity in sorted(verified)if identity not in proof)
    print(json.dumps({'prints':len(prints),'amendments':len(amendments),'document_queue':pending,'hydrations_attempted':early_attempted+middle_attempted+attempted},ensure_ascii=False))
    progress['resume_pending']=['history']if history_pending else[]
    # An attempted/cooldown document is not a successful extraction. Its DB
    # metadata remains the durable retry queue, including across hosted runs.
    if not progress.get('native_pn_handoff') and (pending>len(verified-before_hydration) or any(a.get('document_url') and (not has_stored_text(a) or
           (a.get('metadata')or{}).get('pending_document_url') or
           (a.get('metadata')or{}).get('document_checked_at','')<cutoff)for a in all_amendments.values())):
        progress['resume_pending'].append('hydration')
    return progress


def priority_deferred_register(progress):
    deferred={row['print_no'] for row in progress.get('pn_register_failures',[])
              if row.get('deferral')=='host_circuit'}
    for no in progress.get('_pn_register_order',[]):
        if no in deferred:
            url=f'{PSP}/sqw/ppn.sqw?o=10&ct={no}'
            if runtime.reserve_source_probe(url):return no,url
    return None


def recover_registers(progress, limit, *, cooperative=False, only=None):
    """Optional continuation of the SAME plan; no central/ZIP reread.

    The initial allowance bounds attempts before the first verified success.
    After that success, existing global/stage budgets govern the remaining plan.
    Cooldowns are never bypassed. Successful HTML writes are not replayed.
    This mode needs separate production approval before enabling its env flag.
    """
    import pn_inventory
    if not 0<limit<=6:raise ValueError('Invalid PN recovery cap')
    prior=progress.get('pn_recovery',{})
    if prior and not prior.get('resumable'):return progress

    completed=progress.setdefault('confirmed_registers',[])
    failures=progress.setdefault('pn_register_failures',[])
    pn_inventory.restore_registers({n:v for n,v in progress.get('pn_register_pending',{}).items()if n not in completed})
    due=pn_inventory.pending_registers()
    plan=set(progress.get('pn_register_plan',[]))-set(completed)
    if only is not None:plan.intersection_update({only})
    eligible=[n for n in sorted(plan,key=lambda n:(
                  n not in progress.get('pn_foundation_pending',[]),
                  source_checked(f'{PSP}/sqw/ppn.sqw?o=10&ct={n}'),
                  due.get(n,{}).get('first_deferred_at',0),int(n)))
              if due.get(n,{}).get('reason')!='source_contract']
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    existing=progress.get('_amendment_rows');now=datetime.now(timezone.utc).isoformat();checked=list(prior.get('checked',[]))
    with runtime.bounded_source_attempts(limit) as ledger:
        ledger.update({k:prior[k]for k in ('limit','attempts')if k in prior})
        try:
            for no in eligible:
                if ledger['limit'] is not None and ledger['attempts']>=ledger['limit']:break
                url=f'{PSP}/sqw/ppn.sqw?o=10&ct={no}'
                if not runtime.source_ready(url):continue
                runtime.check_stage_source(sum(runtime.source_timeout(url,read=12)))
                if existing is None:
                    existing={a['id']:a for a in get(api,key,'amendments?select='+PN_STATE+'&institution=eq.PSP')}
                    progress['_amendment_rows']=existing
                try:
                    _,observed=parse_print(no,'',existing,None,amendment_only=True)
                except (runtime.SourceStageDeferred,DailyBudgetStop,runtime.DatabaseUnavailable):raise
                except Exception as exc:
                    record_failure(exc)
                    failure={'print_no':no,**pn_source_failure(exc,url)}
                    failures[:]=[f for f in failures if f['print_no']!=no]+[failure]
                    pn_inventory.defer_register(no,failure['deferral'])
                    continue
                for row in observed:row['updated_at']=now
                # Keep mutation outside source-error handling: unknown COMMIT
                # or CAS STOP must abort, never become a retryable source error.
                if observed:upsert(api,key,'amendments',observed)
                sd=progress.get('pn_sd_inventory',{})
                if sd.get('sha256') or no in pn_inventory.unresolved_prints():
                    sd.setdefault('html_comparisons',{})[no]=pn_inventory.confirm_html(no,observed)
                pn_inventory.confirm_register(no)
                existing.update({a['id']:a for a in observed})
                completed.append(no);checked.append(no)
                # Release only after validated HTML and acknowledged writes.
                ledger['limit']=None
                failures[:]=[f for f in failures if f['print_no']!=no]
                proof=progress.setdefault('relevance_verified',{}).setdefault('amendment',[])
                if not progress.get('native_pn_handoff'):
                    proof.extend(a['id']for a in observed if a['id']not in proof)
                if cooperative:break # A handoff boundary, not a per-run quota.
        finally:
            progress['pn_register_pending']=pn_inventory.pending_registers()
            if ledger['attempts']or checked:
                progress['pn_recovery']={**ledger,'initial_limit':limit,
                                     'budget_scope':'global_and_stage'if checked else'initial_attempt_allowance',
                                     'checked':checked,'unconfirmed':len(set(progress.get('pn_register_plan',[]))-set(completed)),
                                     'resumable':cooperative and (ledger['limit']is None or ledger['attempts']<ledger['limit']),
                                     'scope':'same_plan_only_no_documents'}
            cover=progress.get('pn_register_coverage',{})
            expected=cover.get('expected');sd=progress.get('pn_sd_inventory',{})
            unresolved=any(x.get('zip_only')or x.get('identity_conflicts')for x in sd.get('html_comparisons',{}).values())
            done=len(set(completed).intersection(progress.get('pn_register_plan',[])))
            plan_complete=bool(cover.get('source_complete') and expected==done and not unresolved)
            cover.update(checked=done,incomplete=expected-done if expected is not None else None,
                         complete=plan_complete and not (cover.get('rolling_not_selected') or cover.get('closed_without_signal')))
            if 'plan_complete' in cover:cover['plan_complete']=plan_complete
    return progress


def main():
    progress=runtime.stage_progress()if runtime._regular_active else {}
    if progress.get('_native_pn_requested'):progress['native_pn_handoff']=True
    try:return _enrich_main(progress)
    except (runtime.SourceStageDeferred,DailyStageDeferred):
        if not progress.get('resume_pending'):progress['resume_pending']=['unconfirmed_work']
        raise

if __name__=='__main__':main()
