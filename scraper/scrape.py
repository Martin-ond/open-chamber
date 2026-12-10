from __future__ import annotations
import os,re,hashlib,json,zipfile,io
from dataclasses import dataclass,asdict
from datetime import date,datetime,timedelta,timezone
from urllib.parse import urljoin,urlparse,parse_qs
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
import requests
from bs4 import BeautifulSoup

BASE='https://public.psp.cz'
PERIOD=int(os.getenv('PSP_PERIOD','10'))
LOOKAHEAD=int(os.getenv('LOOKAHEAD_DAYS','21'))
UA='PSP-Monitoring/1.0 (+internal monitoring; source PSP.cz)'

@dataclass
class Event:
    id:str; source_type:str; event_type:str; title:str; organ_name:str|None; meeting_no:str|None
    event_date:str; event_time:str|None; source_url:str; status:str='active'; raw:dict|None=None
@dataclass
class Item:
    id:str; event_id:str; position:int|None; title:str; print_no:str|None; categories:list[str]
    suggested_relevance:str|None; source_url:str|None; status:str='active'

def slug(s):
    s=re.sub(r'\s+',' ',s.strip().lower())
    return re.sub(r'[^a-z0-9á-ž]+','-',s).strip('-')[:80]
def digest(s): return hashlib.sha1(s.encode('utf-8')).hexdigest()[:16]
def extract_print(text):
    m=re.search(r'(?:sněmovní\s+tisk|tisk)\s*(?:č\.?\s*)?(\d+)(?:/\d+)?',text,re.I)
    return m.group(1) if m else None
def cat_for(text,rules):
    t=text.lower(); out=[]
    for r in rules:
        if r.get('enabled',True) and any(k.lower() in t for k in r.get('keywords',[])): out.append(r['name'])
    return out or ['Ostatní']
def relevance(cats):
    high={'DSA / digitální služby','Digitální regulace','Hazard','Obaly','Tabák / nikotin'}
    medium={'Daně','Hospodářství','Média','Energetika','Spotřebitel'}
    if high.intersection(cats): return 'vysoká'
    if medium.intersection(cats): return 'střední'
    return 'nízká'

def get(url,session=None):
    s=session or requests.Session(); r=s.get(url,headers={'User-Agent':UA},timeout=30)
    r.raise_for_status();  return r

def weekly_urls(start,end):
    d=start
    seen=set()
    while d<=end:
        y,w,_=d.isocalendar(); key=(y,w)
        if key not in seen:
            seen.add(key); yield f'{BASE}/sqw/hp.sqw?c={w}&k=202&r={y}'
        d+=timedelta(days=7)

def parse_czech_date(text,year_hint=None):
    months={'ledna':1,'února':2,'března':3,'dubna':4,'května':5,'června':6,'července':7,'srpna':8,'září':9,'října':10,'listopadu':11,'prosince':12}
    m=re.search(r'(\d{1,2})\.\s*([a-zá-ž]+)\s*(\d{4})?',text.lower())
    if not m:return None
    return date(int(m.group(3) or year_hint or date.today().year),months[m.group(2)],int(m.group(1)))

def infer_type(name):
    n=name.lower()
    if 'podvýbor' in n:return 'podvýbor'
    if 'komis' in n:return 'komise'
    if 'kulatý stůl' in n:return 'kulatý stůl'
    if 'seminář' in n:return 'seminář'
    if 'slyšení' in n:return 'slyšení'
    if 'poslanecké sněmovny' in n:return 'plénum'
    return 'výbor'

def event_id_from(url,name,no,d):
    q=parse_qs(urlparse(url).query)
    if q.get('idd'): return f'psp:invite:{q["idd"][0]}'
    return f'psp:event:{digest(url or name+str(no)+str(d))}'

def parse_week(html,url,rules):
    soup=BeautifulSoup(html,'html.parser'); events=[]; items=[]; current_date=None
    main=soup.find('main') or soup.body or soup
    for node in main.find_all(['h2','h3','a','p','li','div']):
        txt=' '.join(node.stripped_strings)
        if node.name=='h2':
            d=parse_czech_date(txt)
            if d: current_date=d
            continue
        if not current_date: continue
        if node.name=='a' and re.fullmatch(r'č\.\s*\d+',txt,re.I):
            no=re.search(r'\d+',txt).group(); href=urljoin(BASE,node.get('href',''))
            parent=' '.join(node.parent.stripped_strings)
            tm=re.search(r'od\s*(\d{1,2}:\d{2})',parent,re.I)
            links=node.parent.find_all('a'); organ=next((' '.join(a.stripped_strings) for a in links if a is not node), 'Orgán PSP')
            status='cancelled' if re.search(r'zrušen|zrušena|odvolán',parent,re.I) else 'active'
            eid=event_id_from(href,organ,no,current_date)
            events.append(Event(eid,'calendar',infer_type(organ),f'{organ} – schůze č. {no}',organ,no,current_date.isoformat(),tm.group(1) if tm else None,href,status,{'calendar_text':parent}))
        if node.name=='a' and any(x in txt.lower() for x in ['kulatý stůl','seminář','konference','veřejné slyšení']):
            href=urljoin(BASE,node.get('href','')); parent=' '.join(node.parent.stripped_strings)
            tm=re.search(r'od\s*(\d{1,2})[.:](\d{2})',parent,re.I); time=f'{int(tm.group(1)):02d}:{tm.group(2)}' if tm else None
            eid=event_id_from(href,txt,None,current_date)
            ev=Event(eid,'calendar',infer_type(txt),txt,None,None,current_date.isoformat(),time,href,'active',{'calendar_text':parent})
            if not any(e.id==eid for e in events):
                events.append(ev); cats=cat_for(txt,rules); items.append(Item(f'{eid}:item:{digest(txt)}',eid,1,txt,extract_print(txt),cats,relevance(cats),href))
    return events,items

def parse_invite(html,event,rules):
    soup=BeautifulSoup(html,'html.parser'); main=soup.find('main') or soup.body or soup
    text='\n'.join(s.strip() for s in main.stripped_strings if s.strip())
    candidates=[]
    for line in text.splitlines():
        l=re.sub(r'\s+',' ',line).strip()
        if len(l)<15: continue
        if re.search(r'(^|\s)\d+[.)]\s|sněmovní\s+tisk|návrh\s+zákona|informace\s+o|projednání',l,re.I): candidates.append(l)
    for a in main.find_all('a'):
        t=' '.join(a.stripped_strings); h=a.get('href','')
        if t and ('historie.sqw' in h or extract_print(t)): candidates.append(t)
    cleaned=[]
    for c in candidates:
        c=re.sub(r'^\d+[.)]\s*','',c)
        if c not in cleaned and not c.lower().startswith(('hlavní menu','poslanecká sněmovna')): cleaned.append(c)
    out=[]
    for i,title in enumerate(cleaned[:80],1):
        pn=extract_print(title); cats=cat_for(title,rules)
        stable=f'print:{pn}' if pn else f'title:{digest(title.lower())}'
        out.append(Item(f'{event.id}:{stable}',event.id,i,title,pn,cats,relevance(cats),event.source_url))
    return out

def unl_split(line):
    out=[]; buf=[]; esc=False
    for ch in line.rstrip('\r\n'):
        if esc:
            buf.append({'n':'\n','r':'\r','t':'\t'}.get(ch,ch)); esc=False
        elif ch=='\\': esc=True
        elif ch=='|': out.append(''.join(buf) or None); buf=[]
        else: buf.append(ch)
    out.append(''.join(buf) or None)
    return out

def zip_table(z,name_options):
    names=z.namelist(); low={Path(n).name.lower():n for n in names}
    for opt in name_options:
        if opt.lower() in low:
            raw=z.read(low[opt.lower()]); return raw.decode('cp1250',errors='replace').splitlines()
    return []

def structured_plenary(session,rules,start,end):
    events=[]; items=[]
    try:
        rz=get(BASE+'/eknih/cdrom/opendata/schuze.zip',session)
        tz=get(BASE+'/eknih/cdrom/opendata/tisky.zip',session)
        zs=zipfile.ZipFile(io.BytesIO(rz.content)); zt=zipfile.ZipFile(io.BytesIO(tz.content))
    except Exception as e:
        print('WARN structured downloads',e); return events,items
    tmap={}
    for line in zip_table(zt,['tisky.unl','tisk.unl']):
        f=unl_split(line)
        if len(f)>=6 and f[0] and f[3]: tmap[f[0]]=f[3]
    meetings={}
    for line in zip_table(zs,['schuze.unl']):
        f=unl_split(line)
        if len(f)<7 or not f[0] or not f[3]: continue
        try: d=datetime.strptime(f[3][:10],'%Y-%m-%d').date()
        except Exception: continue
        if not(start<=d<=end): continue
        rec={'id':f[0],'organ':f[1],'no':f[2],'start':f[3],'end':f[4],'updated':f[5],'invite':f[6]}
        prev=meetings.get(f[0]);
        if prev is None or (prev['invite'] is not None and rec['invite'] is None): meetings[f[0]]=rec
    states={}
    for line in zip_table(zs,['schuze_stav.unl']):
        f=unl_split(line)
        if len(f)>=5 and f[0]: states[f[0]]=f
    for mid,m in meetings.items():
        dt=datetime.strptime(m['start'][:13],'%Y-%m-%d %H')
        st=states.get(mid,[]); status='cancelled' if len(st)>1 and st[1]=='2' else 'active'
        eid=f'psp:plenary:{PERIOD}:{mid}'
        url=f'https://www.psp.cz/sqw/ischuze.sqw?o={PERIOD}&s={m["no"]}'
        events.append(Event(eid,'schuze.zip','plénum',f'{m["no"]}. schůze Poslanecké sněmovny','Poslanecká sněmovna',m['no'],dt.date().isoformat(),dt.strftime('%H:00'),url,status,{'id_schuze':mid,'state':st}))
    for line in zip_table(zs,['bod_schuze.unl']):
        f=unl_split(line)
        if len(f)<15 or not f[0] or not f[1] or f[1] not in meetings: continue
        title=(f[5] or '') + ((' '+f[6]) if f[6] else '')
        if not title.strip(): continue
        pn=tmap.get(f[2]) if f[2] else extract_print(title)
        cats=cat_for(title,rules); eid=f'psp:plenary:{PERIOD}:{f[1]}'
        status='inactive' if len(f)>8 and f[8]=='3' else 'active'
        try: pos=int(f[4]) if f[4] else None
        except: pos=None
        items.append(Item(f'psp:plenary-item:{PERIOD}:{f[0]}',eid,pos,title.strip(),pn,cats,relevance(cats),next((e.source_url for e in events if e.id==eid),None),status))
    return events,items

def load_rules(session,api_url=None,key=None):
    if api_url and key:
        r=session.get(api_url.rstrip('/')+'/rest/v1/category_rules?select=name,keywords,enabled&enabled=eq.true',headers={'apikey':key,'Authorization':f'Bearer {key}'},timeout=20)
        if r.ok and r.json(): return r.json()
    path=os.path.join(os.path.dirname(__file__),'..','config','category-rules.json')
    return json.load(open(path,encoding='utf-8'))

def patch(api_url,key,table,query,payload):
    headers={'apikey':key,'Authorization':f'Bearer {key}','Content-Type':'application/json','Prefer':'return=minimal'}
    r=requests.patch(api_url.rstrip('/')+f'/rest/v1/{table}?{query}',headers=headers,json=payload,timeout=60)
    if not r.ok: raise RuntimeError(f'{table} patch failed {r.status_code}: {r.text[:1000]}')

def upsert(api_url,key,table,rows,on_conflict='id'):
    if not rows:return
    headers={'apikey':key,'Authorization':f'Bearer {key}','Content-Type':'application/json','Prefer':'resolution=merge-duplicates,return=minimal'}
    r=requests.post(api_url.rstrip('/')+f'/rest/v1/{table}?on_conflict={on_conflict}',headers=headers,json=rows,timeout=60)
    if not r.ok: raise RuntimeError(f'{table} upsert failed {r.status_code}: {r.text[:1000]}')

def run():
    sync_started=datetime.now(timezone.utc)
    today=date.today(); end=today+timedelta(days=LOOKAHEAD); s=requests.Session()
    api=(os.getenv('SUPABASE_URL') or '').rstrip('/').replace('/rest/v1',''); key=os.getenv('SUPABASE_SERVICE_ROLE_KEY'); rules=load_rules(s,api,key)
    all_events={}; all_items={}
    pe,pi=structured_plenary(s,rules,today,end)
    for e in pe: all_events[e.id]=e
    for i in pi: all_items[i.id]=i
    for url in weekly_urls(today,end):
        try: evs,its=parse_week(get(url,s).text,url,rules)
        except Exception as e:
            print('WARN week',url,e); continue
        for e in evs:
            if today<=date.fromisoformat(e.event_date)<=end: all_events[e.id]=e
        for i in its: all_items[i.id]=i
    detail_events=[e for e in all_events.values() if e.event_type!='plénum']
    def fetch_detail(e):
        try: return e,parse_invite(get(e.source_url).text,e,rules),None
        except Exception as ex: return e,[],ex
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures=[pool.submit(fetch_detail,e) for e in detail_events]
        for fut in as_completed(futures):
            e,detail,ex=fut.result()
            if ex: print('WARN detail',e.source_url,ex)
            for i in detail: all_items[i.id]=i
    now=sync_started.isoformat().replace('+00:00','Z')
    evrows=[]
    for e in all_events.values():
        d=asdict(e); d['last_seen_at']=now; d['source_updated_at']=now; d['raw']=d['raw'] or {}; evrows.append(d)
    itrows=[]
    for i in all_items.values(): d=asdict(i); d['last_seen_at']=now; itrows.append(d)
    if api and key:
        start_iso=sync_started.isoformat().replace('+00:00','Z')
        upsert(api,key,'events',evrows); upsert(api,key,'agenda_items',itrows)
        # A partial weekly source cannot retire events owned by other sources.
        # Explicit source cancellation remains supported; absence is not deletion.
    os.makedirs(os.path.join(os.path.dirname(__file__),'..','seed'),exist_ok=True)
    json.dump({'generated_at':now,'events':evrows,'items':itrows},open(os.path.join(os.path.dirname(__file__),'..','seed','latest.json'),'w',encoding='utf-8'),ensure_ascii=False,indent=2)
    print(json.dumps({'events':len(evrows),'items':len(itrows)},ensure_ascii=False))

if __name__=='__main__': raise SystemExit('Legacy full scrape disabled. Use run_sync.py (dry run by default).')
