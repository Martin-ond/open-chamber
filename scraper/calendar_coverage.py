from __future__ import annotations
import hashlib, os, re, time, json
from datetime import date, timedelta, datetime, timezone
from urllib.parse import urljoin, urlparse, parse_qs
from concurrent.futures import ThreadPoolExecutor,as_completed
import requests
from runtime import get_all, upsert_changed, source_get, today as prague_today
from bs4 import BeautifulSoup
BASE='https://public.psp.cz';UA='PSP-Monitoring/1.0 (+internal monitoring; source PSP.cz)';LOOKAHEAD=int(os.getenv('LOOKAHEAD_DAYS','30'))
PUBLIC_SECTION_STEMS=('seminář','konferenc','kulat','slyšen','další akce');EXCLUDED_SECTION_STEMS=('vernisáž','výstav');GENERIC={'program','více','detail','zde','pozvánka','informace','dokument'}
def clean(node):return re.sub(r'\s+',' ',' '.join(node.stripped_strings)).strip()
def fetch(url):
 last=None
 for attempt in range(3):
  try:
   r=source_get(url,headers={'User-Agent':UA},timeout=(4,10));r.raise_for_status();return r.text
  except Exception as exc:
   last=exc
   if attempt<2:time.sleep(.6*(attempt+1))
 raise last
def canonical(href):
 u=urljoin(BASE+'/sqw/',href or '')
 if u.startswith(BASE+'/text/'):u=BASE+'/sqw/'+u[len(BASE)+1:]
 return u
def is_event_href(url):
 p=urlparse(url);q=parse_qs(p.query);return ((p.path.endswith('/text2.sqw') or p.path.endswith('/orig2.sqw')) and bool(q.get('idd'))) or (p.path.startswith('/zprava/') and p.path.rstrip('/').split('/')[-1].isdigit()) or (p.path.endswith('/hp.sqw') and bool(q.get('td')) and bool(q.get('cu')))
def kind(title,section):
 # The PSP groups seminars/conferences/roundtables under shared headings. The
 # event's own title is authoritative; using the section first misclassified
 # every seminar in a mixed section as a roundtable.
 t=title.lower()
 if 'kulat' in t:return 'kulatý stůl'
 if 'seminář' in t:return 'seminář'
 if 'konferenc' in t:return 'konference'
 if 'slyšen' in t:return 'slyšení'
 if 'mezinárodní' in t:return 'mezinárodní akce'
 s=section.lower()
 if 'mezinárodní' in s:return 'mezinárodní akce'
 return 'akce'
def nearest_section(a):
 h=a.find_previous(['h2','h3','h4']);return clean(h) if h else ''
def event_container(a):
 for p in a.parents:
  if getattr(p,'name',None) in ('li','tr','article'):return p
  if getattr(p,'name',None) in ('p','div','section'):
   txt=clean(p)
   if 20<=len(txt)<=1800:return p
 return a.parent
def title_from_container(a,container):
 at=clean(a)
 if at and at.lower() not in GENERIC and len(at)>5:return at
 for n in container.find_all(['h4','h5','strong','b'],recursive=True):
  t=clean(n)
  if t and t.lower() not in GENERIC and len(t)>5:return t
 text=re.sub(r'\b(?:pozvánka|program|dokument|více|detail)\b',' ',clean(container),flags=re.I);text=re.sub(r'\s+',' ',text).strip(' –-:');mt=re.search(r'(?:od|začátek:?|zahájení:?)\s*\d{1,2}[.:]\d{2}',text,re.I)
 if mt:text=text[:mt.start()].strip(' –-:') or text
 return text[:500]
def parse_day(html,d,source):
 soup=BeautifulSoup(html,'html.parser');main=soup.find('main') or soup.body or soup;rows={};source_links=[]
 for a in main.find_all('a',href=True):
  href=canonical(a.get('href'))
  if not is_event_href(href):continue
  section=nearest_section(a);low=section.lower()
  if any(x in low for x in EXCLUDED_SECTION_STEMS):continue
  if not (any(x in low for x in PUBLIC_SECTION_STEMS) or 'mezinárodní vztah' in low):continue
  q=parse_qs(urlparse(href).query);stable=('idd:'+q['idd'][0]) if q.get('idd') else href;source_links.append(stable)
  container=event_container(a);context=clean(container);title=title_from_container(a,container)
  if not title or len(title)<5:continue
  mt=re.search(r'(?:od|začátek:?|zahájení:?)\s*(\d{1,2})[.:](\d{2})',context,re.I);tm=f'{int(mt.group(1)):02d}:{mt.group(2)}' if mt else None;q=parse_qs(urlparse(href).query);stable=('idd:'+q['idd'][0]) if q.get('idd') else href;eid='psp:public:'+hashlib.sha1((stable+'|'+d.isoformat()).encode()).hexdigest()[:16]
  row={'id':eid,'institution':'PSP','source_type':'psp_events_coverage','event_type':kind(title,section),'title':title,'organ_name':None,'meeting_no':None,'event_date':d.isoformat(),'event_time':tm,'source_url':href,'status':'active','raw':{'calendar_url':source,'section':section,'public_context':context[:1800],'coverage_key':stable}}
  old=rows.get(eid)
  if not old or len(row['title'])>len(old['title']):rows[eid]=row
 expected=set(source_links);actual={x['raw']['coverage_key'] for x in rows.values()};missing=expected-actual
 if missing:raise RuntimeError(f'daily parser lost {len(missing)} event links: {sorted(missing)[:8]}')
 return list(rows.values()),expected
def headers(key):
 h={'apikey':key,'Content-Type':'application/json','Prefer':'resolution=merge-duplicates,return=minimal'}
 if not key.startswith('sb_secret_'):h['Authorization']=f'Bearer {key}'
 return h
def get_day(d):
 from sync_calendar import validate_calendar
 url=f'{BASE}/sqw/hp.sqw?k=699&dx={d.strftime("%Y%m%d")}';html=fetch(url)
 validate_calendar(html,d)
 return d,parse_day(html,d,url)
def main():
 api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY'];now=datetime.now(timezone.utc).isoformat().replace('+00:00','Z');start=prague_today()-timedelta(days=int(os.getenv('LOOKBACK_DAYS','7')));rows={};failed=[];checked=0;expected_total=0;days=[start+timedelta(days=n) for n in range(LOOKAHEAD+int(os.getenv('LOOKBACK_DAYS','7'))+1)]
 with ThreadPoolExecutor(max_workers=4) as pool:
  futs={pool.submit(get_day,d):d for d in days}
  for fut in as_completed(futs):
   try:
    d,(day_rows,expected)=fut.result();checked+=1;expected_total+=len(expected)
    for row in day_rows:rows[row['id']]=row
   except Exception as exc:failed.append((futs[fut].isoformat(),str(exc)))
 if failed:raise RuntimeError('PSP events coverage incomplete; failed days: '+repr(failed[:8]))
 for row in rows.values():row['last_seen_at']=now;row['source_updated_at']=now
 if rows:
  upsert_changed(api,key,'events',list(rows.values()))
  lo=start.isoformat();hi=(prague_today()+timedelta(days=LOOKAHEAD)).isoformat()
  observed=get_all(api,key,f'events?select=id,source_url,event_date,raw&institution=eq.PSP&event_date=gte.{lo}&event_date=lte.{hi}')
  from identity import source_identity
  actual={(source_identity(url),x['event_date']) for x in observed for url in [x['source_url']]+(x.get('raw') or {}).get('source_aliases',[])}
  missing=[x for x in rows.values() if (source_identity(x['source_url']),x['event_date']) not in actual]
  if missing:raise RuntimeError(f'Coverage missing {len(missing)} events after write')
 print(json.dumps({'psp_event_pages_checked':checked,'source_event_links':expected_total,'public_events_found':len(rows)},ensure_ascii=False))
if __name__=='__main__':main()
