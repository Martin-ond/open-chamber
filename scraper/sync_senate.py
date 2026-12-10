from __future__ import annotations
import os,re,json,hashlib
from datetime import date,timedelta,datetime,timezone
from urllib.parse import urljoin,quote,urlparse
import requests
from runtime import get_all, upsert_changed, source_get, today as prague_today, record_failure
from bs4 import BeautifulSoup
from io import BytesIO
from pypdf import PdfReader
from docx import Document

BASE='https://www.senat.cz'
UA='Parlament-Monitoring/3.1'
LOOKAHEAD=int(os.getenv('LOOKAHEAD_DAYS','21'))
LOOKBACK=int(os.getenv('LOOKBACK_DAYS','3'))

def h(key,prefer=None):
    x={'apikey':key,'Content-Type':'application/json'}
    if not key.startswith('sb_secret_'):x['Authorization']=f'Bearer {key}'
    if prefer:x['Prefer']=prefer
    return x

def upsert(api,key,table,rows,conflict='id'):
    return upsert_changed(api,key,table,rows,conflict)

def request(url):
    # Shared source_get owns bounded retry, cache and rejection cooldown.
    r=source_get(url,headers={'User-Agent':UA},timeout=(5,15))
    r.raise_for_status()
    return r

def fetch(url):
    r=request(url)

    return r.text

def document_text(url):
    from documents import document_lines
    return '\n'.join(document_lines(url))

def clean(s):return re.sub(r'\s+',' ',s or '').strip()
def dig(s):return hashlib.sha1(s.encode()).hexdigest()[:18]

def infer_type(title):
    t=title.lower()
    if 'podvýbor' in t:return 'podvýbor'
    if 'komis' in t:return 'komise'
    if re.search(r'\bschůze senátu\b',t):return 'plénum'
    return 'výbor'

def parse_date(text):
    m=re.search(r'(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})',text)
    if not m:return None
    try:return date(int(m.group(3)),int(m.group(2)),int(m.group(1)))
    except:return None

def extract_items(event_url,event_id,now,expected_date=None,meeting_no=None,*,on_verified=None):
    text=document_text(event_url)
    lines=[clean(x) for x in text.splitlines() if clean(x)]
    if expected_date is not None:
        from sync_calendar import pdate
        dates={parse_date(x) or pdate(x) for x in lines[:12]}
        numbers=re.findall(r'(\d+)\.\s*schůz', ' '.join(lines[:12]),re.I)
        if expected_date not in dates or (meeting_no is not None and str(meeting_no) not in numbers):
            raise ValueError('Invitation does not identify the expected meeting and date')
    if on_verified:on_verified(lines)
    # Senate invitations differ by committee and file type. Extract the whole programme,
    # not only legislative-print rows.
    start=None
    for i,line in enumerate(lines):
        if re.search(r'^(?:čas\s+)?(?:návrh\s+)?(?:program|pořad)\b',line,re.I) or re.search(r'návrh\s+(?:programu|pořadu)',line,re.I):
            start=i+1;break
    if start is None:raise ValueError('Invitation has no identifiable programme section')
    stop_rx=re.compile(r'^(?:v\s+praze|předseda|místopředseda|senátor|vyřizuje|kontakt|za správnost)',re.I)
    boiler=re.compile(r'^(?:\d{1,2}:\d{2}\s*(?:hod\.)?|místo konání|pozvánka|schůze)',re.I)
    rows=[]
    source=lines[start:]; current=[]
    metadata=re.compile(r'^(?:přizván|zpravodaj|výbory|předkládá)\s*:',re.I)
    for line in source:
        if stop_rx.search(line) or re.search(r'\bv\.\s*r\.',line):break
        if metadata.search(line):
            if current:rows.append(' '.join(current));current=[]
            continue
        timed=re.match(r'^(?:\d{1,2}[.:]\d{2}\s*(?:hod\.)?|poté)\s+(.+)$',line,re.I)
        numbered=re.match(r'^\d+[.)]\s+(.+)$',line)
        if timed or numbered:
            if current:rows.append(' '.join(current))
            current=[(timed or numbered).group(1)];continue
        if boiler.search(line):continue
        cleanline=re.sub(r'^\s*\d+[.)]\s*','',line).strip()
        if not cleanline:continue
        current.append(cleanline)
    if current:rows.append(' '.join(current))
    seen=[];out={}
    for line in rows:
        if line.lower() in seen:continue
        seen.append(line.lower())
        m=re.search(r'(senátní|sněmovní)?\s*tisk\s*(?:č\.?\s*)?(\d+)',line,re.I)
        pn=m.group(2) if m else None
        pos=len(out)+1;iid=event_id+':item:'+dig((pn or '')+'|'+line.lower())
        out[iid]={'id':iid,'event_id':event_id,'position':pos,'title':line,'print_no':pn,
                  'print_institution':'PSP' if m and m.group(1)=='sněmovní' else 'Senát','categories':['Ostatní'],'suggested_relevance':'nízká','source_url':event_url,
                  'status':'active','last_seen_at':now,'summary':line[:500]}
    return out

def search_urls():
    # Official Senate event search has a more stable row structure than weekly calendar pages.
    for term in ['výbor','stálé','schůze Senátu']:
        yield f"{BASE}/zpravodajstvi/akce.php?cinnost=hledat&text={quote(term)}"

def event_programme(url,event,now,*,capture_invitation=False):
    def retain(lines):
        if not capture_invitation:return
        from invitation_metadata import apply_invitation, invitation_details
        source=invitation_details(event,lines,url,attachment=True)
        event.update(apply_invitation(event,event['raw'],[source]))
    meeting=re.search(r'(\d+)\.\s*schůze',event['title'],re.I)
    if meeting:
        return extract_items(url,event['id'],now,date.fromisoformat(event['event_date']),meeting.group(1),on_verified=retain)
    # Public events already have an explicit official calendar->programme link.
    # Still require the document's date; never attach a similarly named event.
    if url not in {s['url'] for s in (event.get('raw') or {}).get('programme_sources',[])}:
        raise ValueError('Programme is not linked by the official event')
    from documents import document_lines
    from public_agenda import public_programme
    from sync_calendar import pdate
    lines=document_lines(url,preserve_layout=True)
    expected=date.fromisoformat(event['event_date'])
    if expected not in {parse_date(x) or pdate(x) for x in lines[:15]}:
        raise ValueError('Programme does not identify expected event date')
    retain(lines)
    rows=public_programme(lines)
    if not rows:raise ValueError('Public event programme extraction unverified')
    return {event['id']+':item:'+dig(url+'|'+r['title']):dict(
        id=event['id']+':item:'+dig(url+'|'+r['title']),event_id=event['id'],
        position=r['position'],title=r['title'],print_no=None,categories=['Ostatní'],
        suggested_relevance='nízká',source_url=url,status='active',last_seen_at=now,
        summary=r['title'][:500]) for r in rows}


def main():
    from senate_sync import run
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    now=datetime.now(timezone.utc).isoformat()
    def programme(url,event):
        return event_programme(url,event,now,capture_invitation=True)
    report=run(api,key,fetch,now,prague_today(),programme,LOOKBACK,LOOKAHEAD)
    print(json.dumps(report,ensure_ascii=False))
    return report

if __name__=='__main__':main()
