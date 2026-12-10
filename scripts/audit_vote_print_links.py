"""Read-only case-edge reconciliation against captured official PSP pages."""
import json,sys
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from foundation_events import transcript_votes,history_events

def audit(rows,sources,folder):
    sources={s['url']:s for s in sources};out=[]
    for item in rows:
        r=item.get('row',item);e=r['event'];m=e['metadata'];url=m.get('evidence',{}).get('source_url')
        source=sources.get(url,{})
        row={'vote':m['official_id'],'case_id':r['case_id'],'source_url':url,'status':'unverifiable'}
        if m['official_id']=='vote:87221' and r['case_id']=='psp:10:print:116':
            row.update(status='invalid',reason='Retrospective 2019 reference links official 2026 state final account timetable vote; no ST116 relationship',official_url=m['vote_url'])
        elif not source.get('file'):
            row['reason']=source.get('error','Source unavailable')
        else:
            raw=(folder/source['file']).read_bytes()
            try:html=raw.decode('utf8')
            except UnicodeDecodeError:html=raw.decode('cp1250')
            case={'id':r['case_id'],'period':e['period'],'print_no':str(r['print_no']),'source_metadata':{'history_url':url}}
            row['source_sha256']=source['sha256']
            try:
                events=history_events(html,case,'2026-09-27T00:00:00Z')[0] if 'historie.sqw' in url else transcript_votes(html,case,url,'2026-09-27T00:00:00Z')
                match=next((x for x in events if x['id']==e['id']),None)
                if match and ('historie.sqw' in url or match['metadata'].get('case_link',{}).get('state')=='verified'):
                    row.update(status='verified',proof=match['metadata'].get('case_link',match['metadata'].get('evidence')))
                else:row.update(status='suspicious',reason='Captured page does not establish unique live procedural subject under strict scope parser')
            except ValueError as exc:row.update(status='suspicious',reason=str(exc))
        out.append(row)
    return {'counts':dict(Counter(r['status'] for r in out)),'rows':out}

if __name__=='__main__':
    rows=json.loads(Path(sys.argv[1]).read_text(encoding='utf8'))
    folder=Path(sys.argv[2]);sources=json.loads((folder/'sources.json').read_text(encoding='utf8'))
    report=audit(rows,sources,folder)
    Path(sys.argv[3]).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(report['counts']))
