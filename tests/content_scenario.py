"""Representative offline payload sequence using real PSP fixtures, never a DB client."""
from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy
import json
from test_foundation_worker import Memory
from test_foundation_pilot import plan
from foundation_pilot import bundle
from foundation_worker import Worker

def scenario(release=False):
    initial=bundle(plan(),'2026-09-24T12:00:00+00:00')
    store=Memory()
    store.tables={t:{r['id']:deepcopy(r) for r in rows} for t,rows in initial.items()}
    base=Path(__file__).parent/'fixtures/foundation'
    if release:
        from psp_registry import parse_registry
        names=['tisky.unl','tisky_za.unl','druh_tisku.unl','stavy.unl','hist.unl','typ_stavu.unl','typ_akce.unl','prechody.unl']
        registry=parse_registry({name:(base/name).read_text(encoding='utf8') for name in names})
        for case in initial['psp_cases']:
            source=next(c for c in registry['cases'] if c['id']==case['id'])
            case['source_metadata']=source['source_metadata']
        store.tables['psp_cases']={c['id']:deepcopy(c) for c in initial['psp_cases']}
    def fetch(url):
        if 'historie.sqw' in url:
            text=(base/'pilot-history145.html').read_text(encoding='utf8')
            return SimpleNamespace(content=text.encode(),text=text)
        sd={'270058':'1056','270231':'1081'}[url.rsplit('=',1)[1]]
        return SimpleNamespace(content=(base/f'pn-{sd}.docx').read_bytes())
    worker=Worker(store,fetch,now=lambda:'2026-09-24T12:00:00+00:00',follow_events=release)
    current=next(j for j in store.tables['psp_processing_jobs'].values() if j.get('case_id')=='psp:10:print:145')
    current['lease_owner']='00000000-0000-4000-8000-000000000123'
    worker.discover_case(current)
    for sd in ('1056','1081'):
        current=next(j for j in store.tables['psp_processing_jobs'].values() if j.get('document_id')==f'psp:10:sd:{sd}:document' and j['job_type']=='extract_document')
        current['lease_owner']='00000000-0000-4000-8000-000000000123'
        worker.extract_document(current)
        current=next(j for j in store.tables['psp_processing_jobs'].values() if j.get('document_id')==f'psp:10:sd:{sd}:document' and j['job_type']=='interpret_document')
        current['lease_owner']='00000000-0000-4000-8000-000000000123'
        worker.interpret_document(current)
    return {'initial':initial,'steps':store.commits}

if __name__=='__main__':print(json.dumps(scenario(),ensure_ascii=False))
