"""Read-only official vote-page comparison. Input is an exported event snapshot.

No database credentials or writes; one request per event, no retries. Raw official
responses and SHA256 evidence are saved to the explicitly supplied output folder.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import io
import zipfile
from urllib.parse import urlparse, parse_qs
import requests
from bs4 import BeautifulSoup

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from sync_calendar import pdate
from phase_review import day


def official_date(html):
    soup=BeautifulSoup(html,'html.parser')
    headings=[' '.join(e.get_text(' ',strip=True).split()) for e in soup.select('h1,h2')]
    matches=[]
    for heading in headings:
        match=re.search(r'\d+\.\s*schůze,?\s*\d+\.\s*hlasování\s*,\s*(\d+\.\s*[a-zá-ž]+\s+\d{4})',heading,re.I)
        if match:
            parsed=pdate(match[1])
            if parsed:matches.append((parsed.isoformat(),heading))
    dates={x[0] for x in matches}
    if len(dates)!=1:raise ValueError('Official voting header date missing/ambiguous')
    return matches[0]


def inspect(event,folder):
    meta=event['metadata'];url=meta.get('vote_url') or meta.get('evidence',{}).get('vote_url')
    identity=meta.get('official_id','')
    stored=day(event.get('occurred_at')) or event.get('occurred_on')
    row={'id':event['id'],'official_id':identity,'stored_date':stored,'url':url,'status':'unverifiable'}
    try:
        parsed=urlparse(url or '')
        query={k.lower():v for k,v in parse_qs(parsed.query).items()}
        if parsed.scheme!='https' or parsed.hostname!='www.psp.cz' or parsed.path!='/sqw/hlasy.sqw' or query.get('g')!=[identity.removeprefix('vote:')]:
            raise ValueError('Official vote URL/identity mismatch')
        response=requests.get(url,timeout=(5,15),headers={'User-Agent':'PSP-Monitoring-readonly-vote-date-audit/1.0'})
        response.raise_for_status()
        raw=response.content
        (folder/(identity.replace(':','-')+'.html')).write_bytes(raw)
        date,quote=official_date(raw)
        row.update(official_date=date,quote=quote,sha256=hashlib.sha256(raw).hexdigest(),
                   fetched_at=datetime.now(timezone.utc).isoformat(),
                   status='match' if stored==date else 'conflict' if stored else 'unverifiable')
        if not stored:row['reason']='Stored date unknown'
    except Exception as exc:row['reason']=type(exc).__name__+': '+str(exc)
    return row


def reconcile_archive(report,raw):
    """Offline reconciliation against PSP hl2025s.unl; preserve page evidence."""
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        content=archive.read('hl2025s.unl')
    index={}
    for line in content.decode('cp1250').splitlines():
        fields=line.split('|')
        if len(fields)<17:raise ValueError('Unexpected hl_hlasovani row')
        if fields[0] in index:raise ValueError('Duplicate official vote identity')
        index[fields[0]]=fields
    for row in report['rows']:
        fields=index.get(row['official_id'].removeprefix('vote:'))
        row['page_check']={k:v for k,v in row.items() if k not in ('id','official_id','stored_date','url')}
        if not fields:continue
        date=datetime.strptime(fields[5],'%d.%m.%Y').date().isoformat()
        row['archive_evidence']={'file':'hl2025s.unl','sha256':hashlib.sha256(content).hexdigest(),
            'url':'https://www.psp.cz/eknih/cdrom/opendata/hl-2025ps.zip','row':'|'.join(fields),'date':date}
        if row.get('official_date') and row['official_date']!=date:
            row.update(status='unverifiable',reason='Official page/archive date conflict');continue
        row.update(official_date=date,status='match' if row['stored_date']==date else 'conflict' if row['stored_date'] else 'unverifiable')
        row.pop('reason',None)
        if not row['stored_date']:row['reason']='Stored date unknown'
    report['counts']=dict(Counter(r['status'] for r in report['rows']))
    report['archive_sha256']=hashlib.sha256(raw).hexdigest()
    return report


def main():
    parser=argparse.ArgumentParser();parser.add_argument('snapshot');parser.add_argument('output')
    args=parser.parse_args();folder=Path(args.output);folder.mkdir(parents=True,exist_ok=True)
    events=[r['event'] for r in json.loads(Path(args.snapshot).read_text(encoding='utf8'))]
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows=list(pool.map(lambda e:inspect(e,folder),events))
    report={'at':datetime.now(timezone.utc).isoformat(),'total':len(rows),
            'counts':dict(Counter(r['status'] for r in rows)),'rows':rows}
    (folder/'audit.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({'total':report['total'],'counts':report['counts'],'exceptions':[r for r in rows if r['status']!='match']},ensure_ascii=True))


if __name__=='__main__':main()
