"""Offline, read-only projection of a production snapshot. Never runs processing."""
import json,sys
from collections import Counter,defaultdict
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from processing_contract import case_completion
from phase_review import future_phase_from_registry
from pn_coverage import retry_disposition


def audit(snapshot):
    cases={c['id']:c for c in snapshot['cases']}; latest={}
    for c in sorted(snapshot['coverage'],key=lambda x:x['checked_at'],reverse=True):latest.setdefault((c['scope_id'],c['dimension']),c)
    retries=[]
    for j in snapshot['jobs']:
        if j['job_type']!='discover_case' or j['state']!='retry':continue
        c=cases[j['case_id']];check=latest.get((c['id']+':amendments','evidence'),{})
        detail=check.get('details',{})
        disposition=retry_disposition(j,c,check,sum(a['case_id']==c['id'] for a in snapshot['amendments']))
        # Classify evidence we actually have, not the generic ValueError name.
        if c['psp_type']=='Písemná interpelace':kind='not_applicable'
        elif check.get('status')=='verified' and check.get('expected_count')==0:kind='verified_zero'
        elif disposition:kind='unknown_review_required'
        elif j.get('last_error_code') in ('ReadTimeout','ConnectTimeout','TimeoutError','HTTPError','SourceUnavailable'):kind='transient_retry'
        else:kind='processing_error_requires_diagnosis'
        retries.append(dict(id=j['id'],case_id=c['id'],classification=kind,previous_error=j.get('last_error_code'),
            source_check_at=check.get('checked_at'),source_details=detail,disposition=disposition))
    matrices={k:Counter() for k in ('evidence','content','result_interpretation','qa_readiness')}
    records=[];scopes=Counter();required_cases=set();waiting=Counter();pn=Counter()
    read={v['document_id'] for v in snapshot['versions'] if v['extraction_state']=='read'}
    for c in cases.values():
        if c['processing_scope']!='active':continue
        value=case_completion(c,snapshot['documents'],snapshot['versions'],snapshot['amendments'],snapshot['jobs'],snapshot['coverage'],snapshot['observed_at'])
        records.append(dict(case_id=c['id'],**value))
        for k in matrices:matrices[k][value[k]]+=1
        for identity,scope in value['document_scope'].items():
            if identity not in read:
                scopes[scope]+=1
                if scope.startswith('REQUIRED_'):required_cases.add(c['id'])
        for a in snapshot['amendments']:
            if a['case_id']!=c['id']:continue
            for venue in ('committee','plenary'):
                if future_phase_from_registry(c,a,venue,snapshot['observed_at']):waiting[venue]+=1
        check=latest.get((c['id']+':amendments','evidence'),{})
        kind=('verified_zero' if check.get('expected_count')==0 else 'verified_denominator') if check.get('status')=='verified' else 'not_applicable' if c['psp_type']=='Písemná interpelace' else 'fetch_failed' if check.get('status')=='failed' else 'unknown'
        pn[kind]+=1
    revisions=defaultdict(list)
    for j in snapshot['jobs']:
        if j['job_type']=='discover_debate':revisions[(j['case_id'],j['payload'].get('url'))].append(j['id'])
    return dict(observed_at=snapshot['observed_at'],pn_coverage_projection=pn,
        retry_classification=Counter(r['classification'] for r in retries),retries=retries,
        case_completion=matrices,cases=records,unread_scope=scopes,required_content_cases=len(required_cases),
        evidenced_future_phase_projection=waiting,
        multiple_debate_revision_groups=[dict(case_id=k[0],url=k[1],jobs=v) for k,v in revisions.items() if len(v)>1])


if __name__=='__main__':
    result=audit(json.loads(Path(sys.argv[1]).read_text(encoding='utf8')))
    if len(sys.argv)>2:Path(sys.argv[2]).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('cases','retries','multiple_debate_revision_groups')},ensure_ascii=False,indent=2))
    print('Multiple debate revision groups:',len(result['multiple_debate_revision_groups']))
