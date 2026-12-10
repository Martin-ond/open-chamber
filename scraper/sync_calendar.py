from __future__ import annotations
import os,re,hashlib,json,time
from datetime import date,timedelta,datetime,timezone
from urllib.parse import urljoin,urlparse,parse_qs
from concurrent.futures import ThreadPoolExecutor,as_completed
import requests
import runtime
from runtime import get_all, upsert_changed, source_get, memo, today as prague_today
from bs4 import BeautifulSoup

BASE='https://public.psp.cz'; LOOKAHEAD=int(os.getenv('LOOKAHEAD_DAYS','21')); UA='PSP-Monitoring/1.0 (+internal monitoring; source PSP.cz)'
MONTHS={'ledna':1,'února':2,'března':3,'dubna':4,'května':5,'června':6,'července':7,'srpna':8,'září':9,'října':10,'listopadu':11,'prosince':12}
def pdate(text):
 for m in re.finditer(r'(\d{1,2})\.\s*([a-zá-ž]+)\s*(\d{4})?',text.lower()):
  if m.group(2) in MONTHS:return date(int(m.group(3) or prague_today().year),MONTHS[m.group(2)],int(m.group(1)))
 return None
def psp_url(href):
 u=urljoin(BASE,href or ''); return BASE+'/sqw/'+u[len(BASE)+1:] if u.startswith(BASE+'/text/') else u
def eid(url,name,no,d):
 q=parse_qs(urlparse(url).query); return f'psp:invite:{q["idd"][0]}' if q.get('idd') else 'psp:event:'+hashlib.sha1((url or f'{name}|{no}|{d}').encode()).hexdigest()[:16]
def etype(name):
 n=name.lower()
 for k,v in [('podvýbor','podvýbor'),('komis','komise'),('slyšení','slyšení'),('seminář','seminář'),('kulatý stůl','kulatý stůl'),('konference','konference')]:
  if k in n:return v
 return 'výbor'
def weeks(start,end):
 seen=set();d=start
 while d<=end:
  y,w,_=d.isocalendar()
  if (y,w) not in seen:seen.add((y,w));yield f'{BASE}/sqw/hp.sqw?c={w}&k=202&r={y}'
  d+=timedelta(days=7)
def fetch(url):
 last=None
 for attempt in range(3):
  try:
   r=source_get(url,headers={'User-Agent':UA},timeout=(4,10));r.raise_for_status();return r.text
  except requests.RequestException as exc:
   last=exc
   if attempt<2:time.sleep(.5*(attempt+1))
 raise last
def previous_organ(node):
 prev=node.find_previous('a')
 while prev:
  txt=' '.join(prev.stripped_strings).strip()
  if txt and not re.fullmatch(r'č\.\s*\d+',txt,re.I):return txt
  prev=prev.find_previous('a')
 return 'Orgán PSP'
def parse(html,source_url,start,end):
 soup=BeautifulSoup(html,'html.parser');main=soup.find('main') or soup.body or soup;current=None;out=[]
 for node in main.find_all(['h2','a']):
  text=' '.join(node.stripped_strings).strip()
  if node.name=='h2':
   x=pdate(text);current=x or current;continue
  if not current or not(start<=current<=end):continue
  if re.fullmatch(r'č\.\s*\d+',text,re.I):
   no=re.search(r'\d+',text).group();href=psp_url(node.get('href',''));ptxt=' '.join(node.parent.stripped_strings);tm=re.search(r'od\s*(\d{1,2})[.:](\d{2})',ptxt,re.I);organ=previous_organ(node)
   out.append({'id':eid(href,organ,no,current),'source_type':'calendar','event_type':etype(organ),'title':f'{organ} – schůze č. {no}','organ_name':organ,'meeting_no':no,'event_date':current.isoformat(),'event_time':f'{int(tm.group(1)):02d}:{tm.group(2)}' if tm else None,'source_url':href,'status':'cancelled' if re.search(r'zrušen|zrušena|odvolán',ptxt,re.I) else 'active','raw':{'calendar_text':ptxt,'calendar_url':source_url}})
 return out
def clean(node):return re.sub(r'\s+',' ',' '.join(node.stripped_strings)).strip()
def public_type(title,section):
 s=(title+' '+section).lower()
 if 'slyšení' in s:return 'slyšení'
 if 'kulat' in s:return 'kulatý stůl'
 if 'seminář' in s:return 'seminář'
 if 'konferenc' in s:return 'konference'
 if 'mezinárodní' in s:return 'mezinárodní akce'
 return 'akce'
def is_detail(href):
 p=urlparse(href);q=parse_qs(p.query);return (p.path.endswith(('text2.sqw','orig2.sqw')) and bool(q.get('idd'))) or (p.path.startswith('/zprava/') and p.path.rstrip('/').split('/')[-1].isdigit())
def parse_daily_page(html,d,url):
 from calendar_coverage import parse_day as public_parse
 soup=BeautifulSoup(html,'html.parser'); out={x['id']:x for x in public_parse(html,d,url)[0]}
 for a in soup.find_all('a',href=True):
  if not re.fullmatch(r'č\.\s*\d+',' '.join(a.stripped_strings),re.I):continue
  href=psp_url(a['href']);q=parse_qs(urlparse(href).query)
  if not q.get('idd'):continue
  section=a.find_previous(['h2','h3']);section=clean(section) if section else ''
  if not any(x in section.lower() for x in ('výbor','komis','podvýbor')):continue
  parent=a.find_parent(['li','tr','p']) or a.parent;ctx=clean(parent)
  no=re.search(r'\d+',' '.join(a.stripped_strings)).group();organ=re.sub(r'č\.\s*'+no+r'.*$','',ctx).strip(' –-:')
  mt=re.search(r'(?:od|začátek:?)\s*(\d{1,2})[.:](\d{2})',ctx,re.I)
  identity='psp:invite:'+q['idd'][0]
  out[identity]={'id':identity,'institution':'PSP','source_type':'calendar','event_type':etype(organ),
    'title':f'{organ} – schůze č. {no}','organ_name':organ,'meeting_no':no,'event_date':d.isoformat(),
    'event_time':f'{int(mt.group(1)):02d}:{mt.group(2)}' if mt else None,'source_url':href,
    'status':'cancelled' if re.search(r'zrušen|odvolán',ctx,re.I) else 'active','raw':{'daily_calendar_url':url,'daily_context':ctx}}
 return list(out.values())
def day_url(d):
 return f'{BASE}/sqw/hp.sqw?k=699&dx={d.strftime("%Y%m%d")}'

def parse_day(d,html=None):
 url=day_url(d)
 if html is None:html=fetch(url)
 validate_calendar(html,d)
 rows=memo('calendar-day-3:'+str(d)+':'+hashlib.sha256(html.encode()).hexdigest(),lambda:parse_daily_page(html,d,url))
 # Complete official day observation; absent source records are never deleted.
 proof={'url':url,'date':d.isoformat(),'sha256':hashlib.sha256(html.encode()).hexdigest(),
        'observed_at':datetime.now(timezone.utc).isoformat(),
        'invitation_ids':sorted(set('psp:invite:'+parse_qs(urlparse(psp_url(a['href'])).query)['idd'][0]
            for a in BeautifulSoup(html,'html.parser').find_all('a',href=True)
            if re.fullmatch(r'https://(?:public|www)\.psp\.cz/sqw/text/text2\.sqw\?idd=\d+',psp_url(a['href']))))}
 return [{**r,'raw':{**(r.get('raw') or {}),'calendar_observation':proof}} for r in rows]

def validate_calendar(html,d):
 heading=BeautifulSoup(html,'html.parser').find('h1')
 if not heading or pdate(heading.get_text(' ',strip=True))!=d:
  raise ValueError('Calendar response does not identify the requested day')
def headers(key):
 h={'apikey':key,'Content-Type':'application/json','Prefer':'resolution=merge-duplicates,return=minimal'}
 if not key.startswith('sb_secret_'):h['Authorization']=f'Bearer {key}'
 return h
def merge_day(rows,daily):
 for r in daily:
  old=rows.get(r['id'])
  if old is not None:
   old['raw']={**(old.get('raw') or {}),**(r.get('raw') or {})}
   old['event_time']=old.get('event_time') or r.get('event_time')
  else:rows[r['id']]=r

def save_events(rows,now):
 for r in rows:r['last_seen_at']=now;r['source_updated_at']=now
 api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
 upsert_changed(api,key,'events',rows)

def priority_deferred_day(progress):
 today=prague_today()
 for d in sorted(progress.get('_calendar_deferred',()), key=lambda day:(day<today,abs(day-today))):
  url=day_url(d)
  if runtime.reserve_source_probe(url):return d,url
 return None

def recover_day(progress,d):
 """One already planned day, using the same validation and confirmed writer."""
 from daily_budget import DailyStageDeferred
 runtime.check_stage_source(14) # same source timeout envelope as fetch()
 with runtime.bounded_source_attempts(1) as ledger:
  try:daily=parse_day(d)
  except (runtime.SourceStageDeferred,DailyStageDeferred,runtime.DatabaseUnavailable):raise
  except (runtime.SourceUnavailable,requests.RequestException,ValueError) as exc:
   return {'status':'unverified','error_type':type(exc).__name__,'requests':ledger['attempts']}
 previous=progress.get('_calendar_rows',{})
 rows={r['id']:dict(previous[r['id']]) for r in daily if r['id'] in previous}
 merge_day(rows,daily)
 if rows:save_events(list(rows.values()),datetime.now(timezone.utc).isoformat())
 # Confirm only after the normal upsert succeeded. An empty validated day
 # is still evidence, but must never trigger deletion or cancellation.
 coverage=progress['calendar_coverage']
 coverage['days_verified']=sorted(set(coverage['days_verified'])|{d.isoformat()})
 if 'days_unverified' in coverage:
  coverage['days_unverified']=[day for day in coverage['days_unverified'] if day!=d.isoformat()]
 return {'status':'verified','requests':ledger['attempts']}

def main():
 start=prague_today()-timedelta(days=int(os.getenv('LOOKBACK_DAYS','3')));end=prague_today()+timedelta(days=LOOKAHEAD);now=datetime.now(timezone.utc).isoformat().replace('+00:00','Z');rows={};fail=[];deferred=[]
 days=[start+timedelta(days=i) for i in range((end-start).days+1)]
 if runtime._regular_active:
  runtime.stage_progress()['calendar_coverage']={'days_requested':len(days),'days_verified':[],
      'days_unverified':[d.isoformat() for d in days]}
 for url in weeks(start,end):
  try:
   html=fetch(url)
   parsed=memo('calendar-week-3:'+str(start)+':'+str(end)+':'+hashlib.sha256(html.encode()).hexdigest(),lambda:parse(html,url,start,end))
   for r in parsed:rows[r['id']]=r
  except Exception as e:fail.append(('week',url,str(e)))
 with ThreadPoolExecutor(max_workers=4) as pool:
  futs={pool.submit(parse_day,d):d for d in days}
  for fut in as_completed(futs):
   try:
    merge_day(rows,fut.result())
   except Exception as e:
    day=futs[fut]
    fail.append(('day',day.isoformat(),str(e)))
    if getattr(e,'host_circuit_deferred',False) and e.__cause__ is None:deferred.append(day)
 # Do not throw away all successfully fetched calendar data because one future PSP page timed out.
 # Report a partial run; the independent weekly watchdog checks bounded coverage.
 if fail:
  from runtime import STATS
  STATS['failed']+=len(fail)
 save_events(list(rows.values()),now)
 unverified={identity for kind,identity,_ in fail if kind=='day'}
 coverage={'days_requested':len(days),'days_verified':[d.isoformat() for d in days
           if d.isoformat() not in unverified],'days_unverified':sorted(unverified)}
 if runtime._regular_active:
  runtime.stage_progress().update(calendar_coverage=coverage,_calendar_rows=rows,_calendar_deferred=deferred)
 print(json.dumps({'calendar_events':len(rows),**coverage,'fetch_failures':len(fail),'failures':fail},ensure_ascii=False))
if __name__=='__main__':main()
