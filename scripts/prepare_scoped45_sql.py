"""Exact-scope offline SQL for audited PN checks and two explicit non-votes.

No schema changes, no worker/job execution, no event deletion or replacement.
"""
import json
from pathlib import Path


def sql(payload):
    updates=payload['updates'];patches=[]
    assert len(updates)==24 and len(payload['new_events'])==2
    scope=json.loads((Path(__file__).resolve().parents[1]/'docs/PN_PROCEDURE45_DEPENDENCIES.json').read_text(encoding='utf8'))
    assert {u['id'] for u in updates}=={d['amendment_id'] for d in scope}
    added={u['id'] for u in updates if u.get('appended_outcomes')}
    assert added=={'psp:10:sd:1437','psp:10:sd:866'}
    event_ids={e['id'] for e in payload['new_events']}
    assert event_ids=={o['canonical_event_id'] for u in updates for o in u.get('appended_outcomes',[])}
    assert len(payload['versions'])==1 and payload['versions'][0]['document_id']=='psp:10:print:77:document:5'
    assert {r['case_id'] for r in payload['event_cases']}=={'psp:10:print:77','psp:10:print:83'}
    assert all(l.get('event_id') in event_ids or l.get('amendment_id') in added
        or l.get('document_id') in {'psp:10:print:77:document:5','psp:10:print:83:document:5'} for l in payload['links'])
    assert all(r['original_url'].startswith('https://www.psp.cz/') for r in payload['references'])
    for u in updates:
        old=u['before']['source_metadata'];new=u['checks']['plenary']
        sources={k:v for k,v in new['sources'].items() if v!=old['result_checks']['plenary']['sources'][k]}
        assert set(new['sources'])==set(old['result_checks']['plenary']['sources'])
        audits={k:v for k,v in u['audit'].items() if k not in old.get('result_check_audit',{})}
        assert len(audits)==1
        audits={k:{f:v for f,v in a.items() if f!='previous'} for k,a in audits.items()}
        patches.append(dict(id=u['id'],review={k:v for k,v in new.items() if k!='sources'},
            sources=sources,audits=audits,appended_outcomes=u.get('appended_outcomes',[])))
    compact={**payload,'updates':patches}
    raw=json.dumps(compact,ensure_ascii=False)
    assert '$scope45_payload$' not in raw
    return (Path(__file__).parent/'corrections/scoped45.sql').read_text(encoding='utf8').replace('__PAYLOAD__',raw)
