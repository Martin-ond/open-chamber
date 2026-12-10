"""Conservative alias matching; never fuzzy-merge separate meetings."""
import re
from urllib.parse import urlparse, parse_qs


def source_identity(url):
    parsed=urlparse(url or '');query=parse_qs(parsed.query)
    if query.get('idd'):return 'idd:'+query['idd'][0]
    if '/zprava/' in parsed.path:return 'news:'+parsed.path.rstrip('/').split('/')[-1]
    return parsed.path+'?'+parsed.query


def preserve_event_ids(rows,existing):
    out={}
    known={x['id']:x for x in existing}
    for row in sorted(rows,key=lambda r:(r['id'] not in known,r['id'])):
        row=dict(row)
        if 'raw' in row:row['raw']=dict(row.get('raw') or {})
        public=row.get('event_type') not in {'výbor','podvýbor','komise','plénum'}
        # Preserve an already-known identity before considering alternative URLs.
        if public and not any(x['id']==row['id'] for x in existing):
            candidates=[x for x in existing if (x.get('institution') or 'PSP')==(row.get('institution') or 'PSP') and
                source_identity(row.get('source_url')) in {source_identity(u) for u in [x.get('source_url')]+(x.get('raw') or {}).get('source_aliases',[])}]
            if len(candidates)==1 and sum(source_identity(x.get('source_url'))==source_identity(row.get('source_url')) for x in rows)==1:
                row['id']=candidates[0]['id']
                aliases=(candidates[0].get('raw') or {}).get('source_aliases',[])
                if aliases:row['raw']={**(row.get('raw') or {}),'source_aliases':aliases}
        previous=known.get(row['id'])
        if public and previous:
            aliases=(previous.get('raw') or {}).get('source_aliases',[])
            if aliases:
                raw=row.setdefault('raw',{})
                raw['source_aliases']=sorted(set(aliases+raw.get('source_aliases',[])))
        # Same occurrence linked both as a news story and an invitation.
        title=re.sub(r'\s+',' ',row.get('title','')).strip().casefold()
        key=(row.get('institution') or 'PSP',row.get('event_date'),row.get('event_time'),title, '' if public else row['id'])
        prior=out.get(key)
        if prior and row.get('event_type') not in {'výbor','podvýbor','komise','plénum'}:
            prior.setdefault('raw',{})['source_aliases']=sorted(set((prior.get('raw') or {}).get('source_aliases',[])+[row['source_url'],prior['source_url']]))
            continue
        out[key]=row
    return list(out.values())
