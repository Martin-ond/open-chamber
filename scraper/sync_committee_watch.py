from __future__ import annotations
import os,re,hashlib,json
from datetime import datetime,timezone,timedelta,date
from io import BytesIO
from urllib.parse import urljoin,urlparse
import requests
from runtime import get_all, upsert_changed, source_get, today as prague_today, record_failure
from bs4 import BeautifulSoup
from docx import Document
from pypdf import PdfReader
from runtime import PRAGUE, STATS
from dates import parliamentary_date
from documents import document_text
UA='Parlament-Monitoring/4.0';PSP='https://www.psp.cz';WATCH_BACK_DAYS=35;LOOKAHEAD_DAYS=int(os.getenv('LOOKAHEAD_DAYS','21'))
def headers(key,prefer=None):
 h={'apikey':key,'Content-Type':'application/json'}
 if not key.startswith('sb_secret_'):h['Authorization']=f'Bearer {key}'
 if prefer:h['Prefer']=prefer
 return h
def get_json(api,key,path):
    return get_all(api,key,path)
def post(api,key,table,rows,conflict='id'):
    return upsert_changed(api,key,table,rows,conflict)
def clean(s):return re.sub(r'\s+',' ',s or '').strip()
def hid(s):return hashlib.sha1(s.encode()).hexdigest()[:20]
def fetch(url,binary=False):
 r=source_get(url,headers={'User-Agent':UA},timeout=25,allow_redirects=True);r.raise_for_status()
 if binary:return r.content,r.headers.get('content-type','')
 return r.text
def text_from_document(url):
 if 'tiskt.sqw' in url.lower():
  from legislative_evidence import read_print_document
  return read_print_document(url)[0]
 return document_text(url)
def doc_type(title,url):
 t=(title+' '+url).lower()
 if 'pozmě' in t or re.search(r'(^|[_\-\s])pn\d*',t):return 'amendment'
 if 'usnesen' in t:return 'resolution'
 if 'stanovisk' in t:return 'statement'
 if 'zápis' in t:return 'minutes'
 if 'prezent' in t:return 'presentation'
 return 'document'
def print_no(text):
 for pat in [r'(?:ST|sněmovní\s+tisk|tisk)\s*[_/\-:]?\s*(\d+)',r'\bST(\d+)\b']:
  m=re.search(pat,text,re.I)
  if m:return m.group(1)
 return None
def summary(raw,title):
 if not raw:return None
 low=raw.lower();basis=raw
 for key in ['odůvodnění','doporučuje poslanecké sněmovně','pozměňovací návrh']:
  i=low.find(key)
  if i>=0:basis=raw[i:i+5000];break
 ss=[clean(x) for x in re.split(r'(?<=[.!?])\s+',basis) if 45<=len(clean(x))<=800];useful=[]
 for s in ss:
  if any(k in s.lower() for k in ['navrhuje','doplňuje','mění','rozšiřuje','stanoví','doporučuje','ukládá','nahrazuje','zrušuje','nově']):useful.append(s)
 return (' '.join((useful or ss)[:2]) or clean(title))[:900]
def keyword_match(text,keyword):
 t=(text or '').lower();k=(keyword or '').lower().strip()
 if not k:return False
 if len(k)<=3:return re.search(r'(?<!\w)'+re.escape(k)+r'(?!\w)',t,re.UNICODE) is not None
 return k in t
def score(text,rule):
 from relevance import score as shared_score
 return shared_score(text,rule)
def event_dt(e):
 d=datetime.fromisoformat(e['event_date'])
 if e.get('event_time'):
  try:hh,mm=map(int,str(e['event_time'])[:5].split(':'));d=d.replace(hour=hh,minute=mm)
  except:pass
 return d.replace(tzinfo=PRAGUE)
def amendment_catalog(history_html,base):
 soup=BeautifulSoup(history_html,'html.parser');out={}
 for tr in soup.find_all('tr'):
  cells=[clean(' '.join(td.stripped_strings)) for td in tr.find_all(['td','th'])]
  if len(cells)<4 or not re.fullmatch(r'\d{3,5}',cells[0] or ''):continue
  num=cells[0];desc=cells[3] if len(cells)>3 else '';link=None
  for a in tr.find_all('a',href=True):
   if 'orig2.sqw' in a['href']:link=urljoin(base,a['href']);break
  out[num]={'description':desc,'url':link}
 return out
def recommendation_changes(raw,catalog):
 if not raw:return []
 mapping={}
 for m in re.finditer(r'\b([A-Z](?:\s*\.?\s*\d+)?)\.?\s*\(SD\s*(\d+)\b',raw):
  label=re.sub(r'\s+','',m.group(1)).rstrip('.')
  sd=m.group(2)
  mapping[label]=sd if label not in mapping or mapping[label]==sd else None
 out=[];seen=set()
 for m in re.finditer(r'(?:pozměňovací návrh(?:y)?\s+|\b)([A-Z](?:\s*\.?\s*\d+)?)\.?\s+(?:[-–—]\s*)?(nedoporučující|doporučující)',raw):
  label=re.sub(r'\s+','',m.group(1)).rstrip('.')
  if label in seen:continue
  seen.add(label);sd=mapping.get(label);meta=catalog.get(sd,{}) if sd else {};out.append({'label':label,'sd':sd,'position':m.group(2).lower(),'description':meta.get('description') or '','url':meta.get('url')})
 return out
def history_outcomes(print_no_value,event):
 url=f'{PSP}/sqw/historie.sqw?o=10&t={print_no_value}'
 html=fetch(url)
 soup=BeautifulSoup(html,'html.parser');out=[];organ=clean(event.get('organ_name') or '').lower();ed=date.fromisoformat(event['event_date'])
 for a in soup.find_all('a',href=True):
  href=urljoin(url,a['href'])
  if 'tiskt.sqw' not in href.lower() or not re.search(r'[?&]ct='+re.escape(str(print_no_value))+r'(?:&|$)',href,re.I):continue
  ctx=clean(' '.join((a.find_parent(['li','p','div']) or a).stripped_strings));low=ctx.lower();same_organ=organ and organ in low
  dates={parsed[:10] for match in re.finditer(r'\d{1,2}\.\s*\d{1,2}\.\s*\d{4}',ctx) if (parsed:=parliamentary_date(match.group()))}
  same_day=ed.isoformat() in dates
  if same_organ and same_day:out.append((ctx[:500],href,ctx))
 return list({x[1]:x for x in out}.values()),amendment_catalog(html,url)
def extract_links(html,base):
 from source_html import document_links
 return document_links(html,base)
def main():
 api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY'];now=datetime.now(timezone.utc)
 old_states={x['event_id']:x for x in get_json(api,key,'event_watch_state?select=*')}
 start=prague_today()-timedelta(days=14);end=prague_today()+timedelta(days=LOOKAHEAD_DAYS)
 # Existing watch state, not a rolling date window, owns unfinished work.
 events=get_json(api,key,f'events?select=id,event_date,event_time,event_type,source_url,organ_name&institution=eq.PSP&status=eq.active&event_date=lte.{end}')
 events=[e for e in events if e.get('event_type') in {'výbor','podvýbor','komise'} and e.get('source_url')]
 def unfinished(e):
  state=old_states.get(e['id'],{});meta=state.get('metadata') or {}
  return not state.get('last_checked_at') or meta.get('last_check_status')=='partial' or bool(meta.get('documents_deferred'))
 events=[e for e in events if e['event_date']>=start.isoformat() or unfinished(e)]
 events.sort(key=lambda e:(0 if unfinished(e)and e['event_date']>=start.isoformat()else 1 if unfinished(e)else 2,
  (old_states.get(e['id'],{}).get('metadata') or {}).get('last_attempt_at') or old_states.get(e['id'],{}).get('last_checked_at') or ''))
 events=events[:int(os.getenv('COMMITTEE_CHECK_LIMIT','6'))]
 # Topic screening uses the same local taxonomy, never portfolio records.
 existing={x['id']:x for x in get_json(api,key,'committee_documents?select=id,event_id,first_seen_at,first_seen_phase,metadata')}
 old_alerts={x['id']:x for x in get_json(api,key,'monitor_alerts?select=id,detected_at,first_detected_at')}
 agenda=get_json(api,key,'agenda_items?select=id,event_id,print_no&print_no=not.is.null&status=eq.active')
 rows=[];alerts=[];states=[]
 for e in events:
  previous=old_states.get(e['id'],{});edt=event_dt(e);state=previous.get('lifecycle_state') or ('pre_committee' if now<edt else 'waiting_outcome')
  def failed_state():
   return {**previous,'event_id':e['id'],'lifecycle_state':previous.get('lifecycle_state') or state,
    'last_checked_at':previous.get('last_checked_at'),
    'metadata':{**(previous.get('metadata') or {}),'last_attempt_at':now.isoformat(),'last_check_status':'partial'}}
  try:links=extract_links(fetch(e['source_url']),e['source_url'])
  except Exception as exc:
   record_failure(exc)
   print('WARN committee source',e['source_url'],type(exc).__name__)
   states.append(failed_state())
   continue
  catalogs={};failed=False
  if now>=edt:
   for pn in {a['print_no'] for a in agenda if a['event_id']==e['id']}:
    try:
     extra,cat=history_outcomes(pn,e);links.extend(extra);catalogs[str(pn)]=cat
    except Exception as exc:
     record_failure(exc);failed=True
     print('WARN committee history',pn,type(exc).__name__)
  from runtime import source_checked
  candidates=sorted({x[1]:x for x in links}.values(),key=lambda x:(
   'committee:'+hid(e['id']+'|'+x[1])in existing,source_checked(x[1])))
  from content_completeness import observe
  for title,url,ctx in candidates[int(os.getenv('COMMITTEE_DOCUMENT_LIMIT','8')):]:
   observe(e['id'],'committee_document',url,verified=not bool(existing.get('committee:'+hid(e['id']+'|'+url))),published=True,
           reason='bounded_committee_document_budget',repair='existing_committee_watch')
  for title,url,ctx in candidates[:int(os.getenv('COMMITTEE_DOCUMENT_LIMIT','8'))]:
   did='committee:'+hid(e['id']+'|'+url);old=existing.get(did,{})
   try:raw=text_from_document(url)
   except Exception as exc:
    from runtime import DatabaseUnavailable
    if isinstance(exc,DatabaseUnavailable):raise
    record_failure(exc);failed=True
    observe(e['id'],'committee_document',url,verified=True,published=True,
            extraction_failed=isinstance(exc,ValueError),reason=type(exc).__name__,repair='existing_committee_watch')
    print('WARN committee document',url,type(exc).__name__)
    continue
   if not raw:STATS['failed']+=1;failed=True;continue
   dtype=doc_type(title,url);pn=print_no(title+' '+ctx+' '+raw[:2000]);summ=summary(raw,title)
   recommendations=recommendation_changes(raw,catalogs.get(str(pn),{}))
   if recommendations:
    summ='; '.join('PN '+(x['sd'] or x['label'])+': '+x['position'] for x in recommendations)
   first=old.get('first_seen_at') or now.isoformat();digest=hashlib.sha256(raw.encode()).hexdigest()
   row={'id':did,'event_id':e['id'],'institution':'PSP','print_no':pn,'title':title or dtype,'document_url':url,'document_type':dtype,'summary':summ,'raw_text':raw,'first_seen_at':first,'last_seen_at':now.isoformat(),'first_seen_phase':old.get('first_seen_phase') or ('pre_committee' if now<edt else 'post_committee'),'metadata':{'context':ctx[:1200],'content_hash':digest}}
   row['metadata']['recommendations']=recommendations
   rows.append(row)
   match=re.search(r'usnesení.{0,120}?(?:ze dne|dne)\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',raw,re.I)
   occurred=parliamentary_date(match.group(1)) if match and dtype=='resolution' else None
   if dtype=='resolution' and occurred and now>=edt:state='outcome_published'
   if old and (old.get('metadata') or {}).get('content_hash')==digest:continue
   from thematic_relevance import evaluate_context
   topical=evaluate_context([{'id':did,'text':raw,'url':url,'content_hash':digest}],complete=True)
   row['metadata']['thematic_relevance']=topical
   value={'direct':9,'potential':6,'thematic':2,'none':0}.get(topical['regulatory_level'])
   best=(value,'high'if value==9 else 'medium'if value==6 else 'low'if value==2 else 'none'if value==0 else None,topical['reason'])
   # Only an explicitly dated resolution is an action date. Never use fetch time as a substitute.
   kind='new_committee_document' if not old else 'committee_document_changed'
   if old and recommendations!=(old.get('metadata') or {}).get('recommendations',[]) and recommendations:
    kind='committee_recommendation_changed'
   aid='alert:'+hid(kind+'|'+did+'|'+digest)
   before=old_alerts.get(aid,{})
   alerts.append({'id':aid,'change_key':aid,'alert_type':kind,'event_id':e['id'],'entity_type':'committee_document','entity_id':did,'institution':'PSP','period':10,'print_no':pn,'title':title or dtype,'summary':summ,'relevance_score':best[0],'relevance_level':best[1],'source_url':url,'occurred_at':occurred,'detected_at':before.get('detected_at') or now.isoformat(),'first_detected_at':before.get('first_detected_at') or now.isoformat(),'status':'active','metadata':{'reason':best[2],'content_hash':digest,'date_source':'dated resolution' if occurred else 'unknown'}})
  if not failed:
   stored={x['id']for x in list(existing.values())+rows if x['event_id']==e['id']}
   states.append({'event_id':e['id'],'lifecycle_state':state,'watch_until':(edt+timedelta(days=14)).isoformat(),'last_checked_at':now.isoformat(),'outcome_seen_at':previous.get('outcome_seen_at') or (now.isoformat() if state=='outcome_published' else None),'known_document_count':len(stored),'metadata':{'last_attempt_at':now.isoformat(),'last_check_status':'success','documents_deferred':sum('committee:'+hid(e['id']+'|'+x[1])not in stored for x in candidates)}})
  else:states.append(failed_state())
 post(api,key,'committee_documents',rows);post(api,key,'monitor_alerts',alerts);post(api,key,'event_watch_state',states,'event_id')
 from content_completeness import observe
 for row in rows:
  observe(row['event_id'],'committee_document',row['document_url'],verified=True,published=True,stored=True,extracted=True,
          reason='Document text verified; individual PN decisions require separate evidence')
 print({'committees_checked':len(events),'documents':len(rows),'alerts':len(alerts)})
if __name__=='__main__':main()
