from __future__ import annotations
import os,re,json
import requests
from bs4 import BeautifulSoup
import scrape
import policy

def headers(key, prefer=None):
    h={'apikey':key,'Content-Type':'application/json'}
    if not key.startswith('sb_secret_'):h['Authorization']=f'Bearer {key}'
    if prefer:h['Prefer']=prefer
    return h

def psp_url(href):
    u=scrape.urljoin(scrape.BASE,href or '')
    if u.startswith(scrape.BASE+'/text/'):u=scrape.BASE+'/sqw/'+u[len(scrape.BASE)+1:]
    return u

def load_rules(session, api_url=None, key=None):
    if api_url and key:
        r=session.get(api_url.rstrip('/')+'/rest/v1/category_rules?select=name,keywords,enabled&enabled=eq.true',headers=headers(key),timeout=20)
        if r.ok and r.json():return r.json()
    path=os.path.join(os.path.dirname(__file__),'..','config','category-rules.json');return json.load(open(path,encoding='utf-8'))

def patch(api_url,key,table,query,payload):
    if table=='events' and payload.get('status')=='removed' and 'event_type=' not in query:
        query += '&event_type=neq.pl%C3%A9num'
    r=requests.patch(api_url.rstrip('/')+f'/rest/v1/{table}?{query}',headers=headers(key,'return=minimal'),json=payload,timeout=60)
    if not r.ok:raise RuntimeError(f'{table} patch failed {r.status_code}: {r.text[:1000]}')

def upsert(api_url,key,table,rows,on_conflict='id'):
    if not rows:return
    r=requests.post(api_url.rstrip('/')+f'/rest/v1/{table}?on_conflict={on_conflict}',headers=headers(key,'resolution=merge-duplicates,return=minimal'),json=rows,timeout=60)
    if not r.ok:raise RuntimeError(f'{table} upsert failed {r.status_code}: {r.text[:1000]}')

def previous_organ(node):
    prev=node.find_previous('a')
    while prev:
        txt=' '.join(prev.stripped_strings).strip()
        if txt and not re.fullmatch(r'č\.\s*\d+',txt,re.I):return txt
        prev=prev.find_previous('a')
    return 'Orgán PSP'

def parse_week(html,url,rules):
    soup=BeautifulSoup(html,'html.parser');events=[];items=[];current_date=None;main=soup.find('main') or soup.body or soup
    for node in main.find_all(['h2','a']):
        txt=' '.join(node.stripped_strings).strip()
        if node.name=='h2':
            d=scrape.parse_czech_date(txt)
            if d:current_date=d
            continue
        if not current_date:continue
        if node.name=='a' and re.fullmatch(r'č\.\s*\d+',txt,re.I):
            no=re.search(r'\d+',txt).group();href=psp_url(node.get('href',''));parent=' '.join(node.parent.stripped_strings);tm=re.search(r'od\s*(\d{1,2}:\d{2})',parent,re.I);organ=previous_organ(node);status='cancelled' if re.search(r'zrušen|zrušena|odvolán',parent,re.I) else 'active';eid=scrape.event_id_from(href,organ,no,current_date);events.append(scrape.Event(eid,'calendar',scrape.infer_type(organ),f'{organ} – schůze č. {no}',organ,no,current_date.isoformat(),tm.group(1) if tm else None,href,status,{'calendar_text':parent}))
        if node.name=='a' and any(x in txt.lower() for x in ['kulatý stůl','seminář','konference','veřejné slyšení']):
            href=psp_url(node.get('href',''));parent=' '.join(node.parent.stripped_strings);tm=re.search(r'od\s*(\d{1,2})[.:](\d{2})',parent,re.I)
            if not tm:continue
            if txt.lower() in {'seminář','semináře','vzdělávací semináře'}:continue
            time=f'{int(tm.group(1)):02d}:{tm.group(2)}';eid=scrape.event_id_from(href,txt,None,current_date);ev=scrape.Event(eid,'calendar',scrape.infer_type(txt),txt,None,None,current_date.isoformat(),time,href,'active',{'calendar_text':parent})
            if not any(e.id==eid for e in events):
                events.append(ev);cats=policy.cat_for(txt,rules);items.append(scrape.Item(f'{eid}:item:{scrape.digest(txt)}',eid,1,txt,scrape.extract_print(txt),cats,policy.relevance(cats),href))
    return events,items

scrape.cat_for=policy.cat_for
scrape.relevance=policy.relevance
scrape.load_rules=load_rules
scrape.patch=patch
scrape.upsert=upsert
scrape.parse_week=parse_week
if __name__ == '__main__':
    raise SystemExit('Legacy full enrichment disabled. Use python scraper/run_sync.py --mode normal.')
