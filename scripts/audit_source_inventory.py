"""Offline inventory/bootstrap projection. No network, workers or DB writes."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from bootstrap_assessment import assess
from phase_review import reconcile
from processing_contract import case_completion


def project(root):
    read=lambda name:json.loads((root/name).read_text(encoding='utf8'))
    snapshot=read('metadata-source-snapshot.json')
    for key in ('documents','amendments','jobs','versions','events','relations','event_cases'):
        snapshot[key]=read('metadata-'+key+'.json')
    registry=read('metadata-sources-20260928/registry.json')
    observation=read('metadata-sources-20260928/registry-fetch.json')
    latest_registry={c['id']:c for c in registry['cases']}
    now=observation['checked_at']
    new_pns=[]; changes=[]
    for case in snapshot['cases']:
        rows=[a for a in snapshot['amendments'] if a['case_id']==case['id']]
        if not rows:continue
        seed=deepcopy(rows)
        for a in seed:
            checks=a.setdefault('source_metadata',{}).setdefault('result_checks',{})
            for venue in ('committee','plenary'):checks.setdefault(venue,{})
        docs={d['id']:d for d in snapshot['documents'] if d['case_id']==case['id']}
        jobs=[j for j in snapshot['jobs'] if j.get('case_id')==case['id'] or j.get('document_id') in docs]
        # Explicit projection from freshly fetched official registry, not a write
        # to the stored case or a claim that ingestion updated its timestamp.
        current={**latest_registry[case['id']],'last_verified_at':now}
        reviewed=reconcile(seed,docs,{}, {e['id']:e for e in snapshot['events']},snapshot['relations'],jobs,
            snapshot['coverage'],now,case_event_ids=[r['event_id'] for r in snapshot['event_cases'] if r['case_id']==case['id']],case=current)
        by_id={a['id']:a for a in reviewed}
        for original in rows:
            row=by_id.get(original['id'],original)
            if any(c.get('verified_conflicts') for c in row['source_metadata'].get('result_checks',{}).values()):
                raise ValueError('Verified conflict: '+row['id'])
            new_pns.append(row)
            changes.append(dict(id=original['id'],before_metadata=original['source_metadata'],
                result_checks=row['source_metadata']['result_checks']))
    original=read('structural-after.json')
    original_cases={c['id']:c for c in original['cases']}
    original_read={v['document_id'] for v in original['versions'] if v['extraction_state']=='read'}
    original_results={s for a in original['amendments'] for c in (a.get('source_metadata',{}).get('result_checks') or {}).values() for s in c.get('required_sources',[])}
    from processing_contract import document_scope
    selected={d['id'] for d in original['documents'] if d['id'] not in original_read
        and original_cases[d['case_id']]['processing_scope']=='active'
        and document_scope(original_cases[d['case_id']],d,result_document_ids=original_results)=='NEEDS_VERIFICATION'}
    result_ids={s for a in new_pns for c in (a.get('source_metadata',{}).get('result_checks') or {}).values() for s in c.get('required_sources',[])}
    cases={c['id']:c for c in snapshot['cases']}
    assessments=[assess(cases[d['case_id']],d,result_document_ids=result_ids) for d in snapshot['documents'] if d['id'] in selected]
    read_ids={v['document_id'] for v in snapshot['versions'] if v['extraction_state']=='read'}
    all_assessments={d['id']:assess(cases[d['case_id']],d,result_document_ids=result_ids) for d in snapshot['documents']}
    required=[d for d in snapshot['documents'] if cases[d['case_id']]['processing_scope']=='active'
        and d['id'] not in read_ids and all_assessments[d['id']]['classification'].startswith('REQUIRED_')]
    inventory=Counter(c['result_source_inventory']['state'] for a in new_pns for c in a['source_metadata']['result_checks'].values())
    phases={v:Counter(a['source_metadata']['result_checks'][v]['state'] for a in new_pns) for v in ('committee','plenary')}
    payload=read('metadata-coverage-payload.json')
    case_states=[]
    for case in snapshot['cases']:
        if case['processing_scope']!='active':continue
        case_states.append(dict(id=case['id'],**case_completion(case,snapshot['documents'],snapshot['versions'],new_pns,
            snapshot['jobs'],snapshot['coverage']+payload['checks'],now)))
    report=dict(projection_only=True,registry_observed_at=now,inventory=inventory,phases=phases,
        original_needs_verification_count=len(selected),assessments=assessments,
        assessment_counts=Counter(a['classification'] for a in assessments),
        minimum_unread_documents=len(required),minimum_individual_PN=sum(d['document_kind']=='written_amendment' for d in required),
        minimum_cases=len({d['case_id'] for d in required}),
        case_states=case_states,case_matrix={k:Counter(c[k] for c in case_states) for k in ('evidence','content','result_interpretation','qa_readiness')})
    (root/'metadata-inventory-proposal.json').write_text(json.dumps(changes,ensure_ascii=False),encoding='utf8')
    (root/'metadata-inventory-audit.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('assessments','case_states')},ensure_ascii=False,indent=2))


if __name__=='__main__':project(Path(sys.argv[1]))
