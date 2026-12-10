from __future__ import annotations
import os,re,json,hashlib,time
from datetime import date,timedelta,datetime,timezone
from urllib.parse import urlparse,parse_qs,urljoin
from concurrent.futures import ThreadPoolExecutor,as_completed
import requests
from runtime import get_all, upsert_changed, source_get, SourceUnavailable, today as prague_today
from bs4 import BeautifulSoup
import scrape
import policy
from reconcile import identify, plenary_reading
BASE='https://public.psp.cz'; PERIOD=int(os.getenv('PSP_PERIOD','10')); LOOKAHEAD=int(os.getenv('LOOKAHEAD_DAYS','21')); UA='PSP-Monitoring/1.0 (+internal monitoring; source PSP.cz)'; OVERVIEW=f'{BASE}/sqw/text/hp.sqw?k=1002'
def headers(key,prefer=None):
 h={'apikey':key,'Content-Type':'application/json'}
 if not key.startswith('sb_secret_'):h['Authorization']=f'Bearer {key}'
 if prefer:h['Prefer']=prefer
 return h
def fetch(url):
 last=None
 for attempt in range(3):
  try:
   r=source_get(url,headers={'User-Agent':UA},timeout=(5,18));r.raise_for_status();return r.text
  except requests.RequestException as ex:
   last=ex
   if attempt<2:time.sleep(1.5*(attempt+1))
 raise SourceUnavailable('Plenary source failed after bounded retries') from last
def get_json(api,key,path):
    return get_all(api,key,path)
def upsert(api,key,table,rows,conflict='id'):
    return upsert_changed(api,key,table,rows,conflict)
def active_meetings():
 soup=BeautifulSoup(fetch(OVERVIEW),'html.parser');main=soup.find('main') or soup.body or soup;found={}
 for a in main.find_all('a',href=True):
  href=urljoin(OVERVIEW,a.get('href',''));parsed=urlparse(href)
  if parsed.hostname!=urlparse(BASE).hostname or parsed.path!='/sqw/text/ischuze.sqw':continue
  q=parse_qs(parsed.query);vals=q.get('s') or q.get('S')
  if q.get('o')!=[str(PERIOD)]:continue
  if not vals or not str(vals[0]).isdigit():continue
  no=str(vals[0])
  # Preserve the official proposed-order link until an approved order exists.
  # Dropping pozvanka=1 returns HTTP 200 "Schůze nenalezena" for future meetings.
  previous=found.get(int(no))
  if previous is None or (parse_qs(urlparse(previous[1]).query).get('pozvanka')==['1'] and q.get('pozvanka')!=['1']):
   found[int(no)]=(no,href)
 if not found:raise ValueError('No identified plenary source links in official index')
 return [found[n] for n in sorted(found,reverse=True)[:8]]
def parse_next_time(text):
 m=re.search(r'přerušen[oa]?\s+(?:do\s+)?(\d{1,2})\.\s*(\d{1,2})\.?\s*(\d{4})?\s*(\d{1,2}:\d{2})?',text,re.I)
 if m:return date(int(m.group(3) or prague_today().year),int(m.group(2)),int(m.group(1))),m.group(4)
 m=re.search(r'(?:od\s+)?(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4}),?\s*(\d{1,2}:\d{2})',text,re.I)
 if m:return date(int(m.group(3)),int(m.group(2)),int(m.group(1))),m.group(4)
 return None,None
def print_from_node(node,text):
 for a in node.find_all('a',href=True):
  if 'historie.sqw' in a['href'].lower():
   q=parse_qs(urlparse(a['href']).query)
   for k in ('t','T'):
    if q.get(k) and str(q[k][0]).isdigit():return str(q[k][0])
 m=re.search(r'/sněmovní\s+tisk\s+(\d+)(?:/\d+)?/',text,re.I);return m.group(1) if m else scrape.extract_print(text)
def detail(no,url,rules,start,end,eid):
 soup=BeautifulSoup(fetch(url),'html.parser');main=soup.find('main') or soup.body or soup;alltext=' '.join(main.stripped_strings);d,t=parse_next_time(alltext)
 if re.search(r'schůze\s+nenalezena',alltext,re.I):raise ValueError('Official plenary source says meeting not found')
 if not d or not(start<=d<=end):return None,[]
 event={'id':eid,'source_type':'plenary_html','event_type':'plénum','title':f'{no}. schůze Poslanecké sněmovny','organ_name':'Poslanecká sněmovna','meeting_no':no,'event_date':d.isoformat(),'event_time':t,'source_url':url,'status':'active','raw':{'status_text':alltext[:4000]}};items=[];seen=set();pos=0
 # PSP nests each description inside a numbered li. Reading both produces
 # two different titles with the same print identity and unsafe reconciliation.
 nodes=main.select('ol.boxed-list > li > p.desc')
 structured=bool(nodes)
 if not nodes:
  nodes=[node for node in main.find_all(['li','div','p']) if not node.find(['li','div','p'])]
 for node in nodes:
  text=re.sub(r'\s+',' ',' '.join(node.stripped_strings)).strip()
  if len(text)<20 or len(text)>2500:continue
  pn=print_from_node(node,text)
  if not structured and not pn and not re.search(r'interpelace|zpráva|volba|návrh',text,re.I):continue
  if pn and not re.search(rf'(?:sněmovní\s+tisk|tisk)\s*{re.escape(pn)}|/{re.escape(pn)}/',text,re.I):continue
  clean=re.sub(r'^\s*\d+[.)]\s*','',text)
  low=clean.lower()
  if any(x in low for x in ('hlavní menu','sněmovní tisky nově přidané','poskytování informací informace dle zákona')):continue
  key=(pn or '',low)
  if key in seen:continue
  seen.add(key);pos+=1;clean=re.sub(r'^\s*\d+[.)]\s*','',text);cats=policy.cat_for(clean,rules);stable=f'print:{pn}' if pn else 'title:'+hashlib.sha1(low.encode()).hexdigest()[:16]
  reading=plenary_reading(clean)
  if pn and reading:stable+=f':reading:{reading}'
  items.append({'id':f'{eid}:html:{stable}','event_id':eid,'position':pos,'title':clean,'print_no':pn,'categories':cats,'suggested_relevance':policy.relevance(cats),'source_url':url,'status':'active'})
 event['raw']['agenda_source_items']=len(nodes) if structured else None
 event['raw']['agenda_parsed_items']=len(items)
 event['raw']['agenda_extraction_complete']=structured and len(items)==len(nodes)
 if parse_qs(urlparse(url).query).get('pozvanka')==['1']:
  event['title']+=' – navržený pořad'
  event['raw']['agenda_state']='proposed'
  from invitation_metadata import apply_invitation, invitation_details
  details=invitation_details(event,main.get_text('\n',strip=True).splitlines(),url,attachment=False)
  event.update(apply_invitation(event,event['raw'],[details]))
 return event,items
def main():
 api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY'];now=datetime.now(timezone.utc).isoformat().replace('+00:00','Z');start=prague_today()-timedelta(days=int(os.getenv('LOOKBACK_DAYS','3')));end=prague_today()+timedelta(days=LOOKAHEAD);rules=get_json(api,key,'category_rules?select=name,keywords,enabled&enabled=eq.true');meetings=active_meetings();events=[];items=[]
 existing=get_json(api,key,"events?select=id,meeting_no&institution=eq.PSP&event_type=eq.pl%C3%A9num")
 by_no={str(x.get('meeting_no')):x['id'] for x in existing if x.get('meeting_no')}
 def one(m):
  no,url=m;eid=by_no.get(no) or f'psp:plenary:{PERIOD}:{no}'
  try:return no,url,*detail(no,url,rules,start,end,eid),None
  except Exception as ex:return no,url,None,[],ex
 with ThreadPoolExecutor(max_workers=min(4,max(1,len(meetings)))) as pool:
  futures=[pool.submit(one,m) for m in meetings]
  for fut in as_completed(futures):
   no,url,ev,its,err=fut.result()
   if err:
    from runtime import record_failure
    record_failure(err)
    print('WARN plenary',no,url,type(err).__name__);continue
   if ev:
    # Reject ambiguous source identities before any writes for this meeting.
    # Other independently parsed programmes can still be saved. DB failures
    # remain fatal: do not catch them as source/reconciliation exceptions.
    try:identify(ev['id'],its,[])
    except ValueError:
     from runtime import STATS
     STATS['failed']+=1
     print('WARN plenary',no,url,'ambiguous_programme_identity');continue
    ev['last_seen_at']=now;ev['source_updated_at']=now
    for x in its:x['last_seen_at']=now
    upsert(api,key,'events',[ev]);upsert(api,key,'agenda_items',its)
    events.append(ev)
    items.extend(its)
 print(json.dumps({'recent_meetings_checked':len(meetings),'plenary_events':len(events),'plenary_items':len(items),'merged_existing':sum(1 for no,_ in meetings if no in by_no)},ensure_ascii=False))
if __name__=='__main__':main()
