"""Finite approved content inventory. Pure selection; no new queue or writes."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from foundation_content import content_complete
from bootstrap_assessment import assess
from bootstrap_execution import digest


def inventory(snapshot, campaign):
    cases={c['id']:c for c in snapshot['psp_cases']}
    docs={d['id']:d for d in snapshot['psp_documents']}
    versions=defaultdict(list)
    for v in snapshot['psp_document_versions']:versions[v['document_id']].append(v)
    jobs=defaultdict(list)
    for j in snapshot['psp_processing_jobs']:
        if j.get('document_id'):jobs[j['document_id']].append(j)
    required={k for a in snapshot['psp_amendments'] for c in a.get('source_metadata',{}).get('result_checks',{}).values() for k in c.get('required_sources',[])}
    now=datetime.now(timezone.utc);rows=[]
    for expected in campaign['documents']:
        d=docs.get(expected['id'])
        if not d or d['case_id']!=expected['case_id'] or d['metadata_hash']!=expected['metadata_hash']:
            raise ValueError('Approved campaign evidence changed: '+expected['id'])
        category=assess(cases[d['case_id']],d,result_document_ids=required)['classification']
        if cases[d['case_id']]['processing_scope']!='active' or not category.startswith('REQUIRED_'):
            raise ValueError('Approved campaign policy changed: '+d['id'])
        vs=versions[d['id']]
        extracted=content_complete(d,vs)
        interpreted=extracted and all(v.get('metadata',{}).get('interpreter_version') for v in vs if v['extraction_state']=='read')
        blocked=d['id'] in campaign.get('excluded_blockers',[]) or any(j['state']=='blocked' for j in jobs[d['id']])
        runnable=any(j['state'] in ('pending','retry') and j['job_type'] in ('discover_document','extract_document','interpret_document') and datetime.fromisoformat(j['available_at'].replace('Z','+00:00'))<=now for j in jobs[d['id']])
        rows.append(dict(**{k:expected[k] for k in ('id','case_id','metadata_hash','document_kind')},classification=category,
            extracted=extracted,interpreted=bool(interpreted),blocked=blocked,runnable=runnable))
    return rows


def choose(snapshot,campaign):
    if campaign.get('mode')!='approved_campaign' or len(campaign['documents'])!=675 or len({d['id'] for d in campaign['documents']})!=675:
        raise ValueError('Campaign must be the explicitly approved 675 unique documents')
    if 'psp:10:print:149:document:0' not in campaign.get('excluded_blockers',[]):raise ValueError('Explicit blocker exclusion missing')
    if datetime.now(timezone.utc)>=datetime.fromisoformat(campaign['expires_at']):raise ValueError('Campaign expired')
    rows=inventory(snapshot,campaign)
    candidates=[d for d in rows if not d['interpreted'] and not d['blocked'] and d['runnable']]
    def priority(d):
        return 0 if d['classification']=='REQUIRED_FOR_RESULT_RECONSTRUCTION' else 1 if d['document_kind']=='written_amendment' else 2 if d['classification']=='REQUIRED_FOR_ACTIVE_CASE' else 3
    groups=defaultdict(list)
    for d in candidates:groups[d['case_id']].append(d)
    selected=[];used=0
    # Finish cases with ready interpretation or partial content before opening
    # equally ranked new ones. Stable IDs are tie breakers, never relevance.
    order=sorted(groups,key=lambda c:(min(priority(d) for d in groups[c]),
        not any(d['case_id']==c and d['extracted'] for d in rows),len(groups[c]),c))
    for c in order:
        if used==8 or len(selected)==30:break
        selected.extend(sorted(groups[c],key=lambda d:(not d['extracted'],priority(d),d['id']))[:30-len(selected)])
        used+=1
    manifest=dict(mode='bootstrap',expires_at=campaign['expires_at'],campaign_sha256=digest(campaign),documents=[
        {k:d[k] for k in ('id','case_id','metadata_hash','document_kind','classification')} for d in selected])
    return manifest,dict(total=len(rows),extracted=sum(d['extracted'] for d in rows),interpreted=sum(d['interpreted'] for d in rows),
        blocked=sum(d['blocked'] and not d['interpreted'] for d in rows),runnable=len(candidates),
        incomplete=[d['id'] for d in rows if not d['interpreted']])


def global_metrics(snapshot):
    from processing_contract import case_completion
    now=datetime.now(timezone.utc)
    cases=[c for c in snapshot['psp_cases'] if c['processing_scope']=='active']
    matrices=[case_completion(c,snapshot['psp_documents'],snapshot['psp_document_versions'],snapshot['psp_amendments'],
        snapshot['psp_processing_jobs'],snapshot['psp_coverage_checks'],now) for c in cases]
    read={v['document_id'] for v in snapshot['psp_document_versions'] if v['extraction_state']=='read'}
    pn=snapshot['psp_amendments']
    return dict(queue=dict(Counter(j['state'] for j in snapshot['psp_processing_jobs'])),
        queue_by_type={t:dict(Counter(j['state'] for j in snapshot['psp_processing_jobs'] if j['job_type']==t)) for t in {j['job_type'] for j in snapshot['psp_processing_jobs']}},
        retry_reasons=dict(Counter(j.get('last_error_code') for j in snapshot['psp_processing_jobs'] if j['state']=='retry')),
        pn_extracted=sum(a['document_id'] in read for a in pn),
        phase_states={phase:dict(Counter(a.get('source_metadata',{}).get('result_checks',{}).get(phase,{}).get('state','NO_CHECK') for a in pn)) for phase in ('committee','plenary')},
        case_states={key:dict(Counter(m[key] for m in matrices)) for key in ('content','result_interpretation','qa_readiness')})
