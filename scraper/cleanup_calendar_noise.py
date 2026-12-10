from __future__ import annotations
import os
from urllib.parse import urlparse, parse_qs, quote
import requests


def headers(key):
    h={'apikey':key,'Content-Type':'application/json','Prefer':'return=minimal'}
    if not key.startswith('sb_secret_'):
        h['Authorization']=f'Bearer {key}'
    return h


def valid_public_event(row):
    """Keep only links that can actually identify a PSP calendar event.

    The PSP daily page nests site-wide navigation under some sections. The
    calendar parser used to interpret those navigation anchors as events and
    attach the nearest heading/person to all of them. A real public event is
    currently backed by a PSP news/event page, a document id, or a dedicated
    committee seminar page with td+cu identifiers.
    """
    u=row.get('source_url') or ''
    p=urlparse(u)
    q=parse_qs(p.query)
    if p.path.startswith('/zprava/') and p.path.rstrip('/').split('/')[-1].isdigit():
        return True
    if p.path.endswith(('/text2.sqw', '/orig2.sqw')) and q.get('idd'):
        return True
    if p.path.endswith('/hp.sqw') and q.get('td') and q.get('cu'):
        return True
    return False


def main():
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    h=headers(key)
    r=requests.get(api+'/rest/v1/events?select=id,title,organ_name,source_url,event_type&id=like.psp:public:*',headers=h,timeout=60)
    r.raise_for_status()
    rows=r.json()
    bad=[x for x in rows if not valid_public_event(x)]
    print({'public_events_checked':len(rows),'review_candidates':len(bad),'removed':0})


if __name__=='__main__':
    main()
