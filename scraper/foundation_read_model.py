"""Body-free canonical projection; filters never change inventory counts."""
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from foundation_identity import stable_key
from foundation_content import content_complete

PRAGUE=ZoneInfo('Europe/Prague')


def day(value):
    if not value:return None
    return datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(PRAGUE).date() if 'T' in value or ' ' in value else datetime.fromisoformat(value).date()


def in_window(value,now,days):
    date=day(value)
    today=now.astimezone(PRAGUE).date()
    return date is not None and today-timedelta(days=days-1)<=date<=today


def relevance_for(versions):
    candidates=[v for v in versions if v.get('extraction_state')=='read' and v.get('metadata',{}).get('relevance',{}).get('state')!='unevaluated']
    latest=max(candidates,key=lambda v:(v.get('last_verified_at') or v['first_detected_at'],v['id']),default=None)
    return latest.get('metadata',{}).get('relevance',{'state':'unevaluated','score':None,'topics':[],'reasons':[]}) if latest else {'state':'unevaluated','score':None,'topics':[],'reasons':[]}


def project(tables,now,days=14):
    if days not in (7,14,21):raise ValueError('Unsupported lookback')
    checks=sorted(tables.get('psp_coverage_checks',[]),key=lambda x:x.get('checked_at',''),reverse=True)
    latest={}
    for check in checks:latest.setdefault((check['scope_id'],check['dimension']),check)
    docs=[]
    for d in tables.get('psp_documents',[]):
        versions=[v for v in tables.get('psp_document_versions',[]) if v['document_id']==d['id']]
        parts=d.get('source_metadata',{}).get('required_parts',[])
        rel=relevance_for(versions)
        if parts:
            per_part=[relevance_for([v for v in versions if p['url'] in v.get('metadata',{}).get('source_urls',[v.get('metadata',{}).get('source_url')])]) for p in parts]
            rel=max(per_part,key=lambda r:r.get('score') or 0)
            rel={**rel,'topics':sorted({t for r in per_part for t in r.get('topics',[])}),
                 'reasons':[reason for r in per_part for reason in r.get('reasons',[])],
                 'partial':any(r['state']=='unevaluated' for r in per_part)}
            if rel['partial'] and (rel.get('score') or 0)<6:rel['state']='unevaluated'
        if not content_complete(d,versions) and any(v.get('extraction_state')=='read' for v in versions):
            rel={**rel,'partial':True}
            if (rel.get('score') or 0)<6:rel['state']='unevaluated'
        docs.append({k:d.get(k) for k in ('id','case_id','document_kind','full_reference','title','psp_type','category','published_on','published_at','first_detected_at')}|
            {'relevance':rel,'source_url':d.get('source_metadata',{}).get('document_url') or d.get('source_metadata',{}).get('source_url'),
             'summaries':[v['metadata']['summary'] for v in versions if v.get('extraction_state')=='read' and v.get('metadata',{}).get('summary',{}).get('state')=='verified_extract'],
             'extraction_state':'read' if content_complete(d,versions) else 'pending',
             'content_state':'complete' if content_complete(d,versions) else 'partial' if any(v.get('extraction_state')=='read' for v in versions) else 'unread',
             'required_parts':parts,
             'versions':[{k:v.get(k) for k in ('id','media_type','content_sha256','extraction_state')} for v in versions],
             'formats':d.get('source_metadata',{}).get('formats',[]),
             'in_window':in_window(d.get('published_at') or d.get('published_on'),now,days)})
    amendments=[]
    for a in tables.get('psp_amendments',[]):
        doc=next((d for d in docs if d['id']==a['document_id']),None)
        amendments.append({k:a.get(k) for k in ('id','case_id','document_id','sd_no','proposer','submitted_on','submitted_at')}|
            {'document':doc,'relevance':doc['relevance'] if doc else {'state':'unevaluated','score':None},
             'outcomes':a.get('source_metadata',{}).get('outcomes',[]),'outcome_state':a.get('source_metadata',{}).get('outcome_state','unverified')})
    events=[]
    for e in tables.get('psp_parliamentary_events',[]):
        if e.get('metadata',{}).get('date_conflict'):
            e={**e,'occurred_on':None,'occurred_at':None}
        links=[l for l in tables.get('psp_event_cases',[]) if l['event_id']==e['id']]
        meta=e.get('metadata',{})
        events.append({k:e.get(k) for k in ('id','change_type','body_id','body_name','occurred_on','occurred_at','first_detected_at','lifecycle_stage','interpretation_state')}|
            {'summary':meta.get('summary') or e['change_type'],'evidence':meta.get('evidence',{}),
             'published_on':meta.get('published_on'),'published_at':meta.get('published_at'),
             'time_conflict':bool(meta.get('date_conflict')),
             'case_ids':[l['case_id'] for l in links],
             'document_ids':[l['document_id'] for l in tables.get('psp_event_documents',[]) if l['event_id']==e['id']],
             'venue':'plenary' if e.get('body_id')=='PSP' else 'committee' if e.get('body_id') else 'publication' if e['change_type']=='document_publication' else 'unknown',
             'vote':{k:meta.get(k) for k in ('vote_url','yes','no','outcome','amendment_link_state')} if e['change_type']=='vote' else None,
             'in_window':in_window(e.get('occurred_at') or e.get('occurred_on'),now,days),
             'late_discovery':bool(day(e.get('occurred_at') or e.get('occurred_on')) and day(e['first_detected_at'])>day(e.get('occurred_at') or e.get('occurred_on'))+timedelta(days=1))})
    cases=[];cards=[]
    for c in tables.get('psp_cases',[]):
        children=[d for d in docs if d['case_id']==c['id']]
        pn=sorted((a for a in amendments if a['case_id']==c['id']),key=lambda a:(-(a['relevance'].get('score') or 0),int(a['sd_no'])))
        timeline=sorted((e for e in events if c['id'] in e['case_ids']),key=lambda e:(e.get('occurred_at') or e.get('occurred_on') or '',e['id']),reverse=True)
        own=c.get('source_metadata',{}).get('relevance',{})
        score=max([own.get('score') or 0]+[d['relevance'].get('score') or 0 for d in children])
        case={k:c.get(k) for k in ('id','period','print_no','title','psp_type','lifecycle')}|{
            'documents':children,'amendments':pn,'timeline':timeline,'score':score,
            'pn_total':len(pn),'pn_relevant':sum((a['relevance'].get('score') or 0)>=6 for a in pn),
            'pn_unevaluated':sum(a['relevance']['state']=='unevaluated' for a in pn),
            'pn_coverage':latest.get((c['id']+':amendments','evidence'),{'status':'unverified','expected_count':None}),
            'topics':sorted(set(own.get('topics',[]))|{topic for d in children for topic in d['relevance'].get('topics',[])}),
            'reasons':own.get('reasons',[])+[r for d in children for r in d['relevance'].get('reasons',[])],
            'coverage':[x for x in latest.values() if x['scope_id'].startswith(c['id']+':')],
            'lifecycle_detail':c.get('source_metadata',{}).get('lifecycle'),
            'sources':[s for s in tables.get('psp_source_references',[]) if any(l['source_id']==s['id'] and
                (l.get('case_id')==c['id'] or l.get('document_id') in {d['id'] for d in children} or l.get('event_id') in {e['id'] for e in timeline}) for l in tables.get('psp_source_links',[]))]}
        from processing_contract import case_completion
        case['completion']=case_completion(c,tables.get('psp_documents',[]),tables.get('psp_document_versions',[]),
            tables.get('psp_amendments',[]),tables.get('psp_processing_jobs',[]),checks,now)
        cases.append(case)
        by_day={}
        for e in timeline:
            if e['in_window']:by_day.setdefault(str(day(e.get('occurred_at') or e.get('occurred_on'))),[]).append(e)
        for date,items in by_day.items():cards.append({'id':stable_key('psp:card',c['id'],date),'case_id':c['id'],'date':date,'events':items,'score':score})
    categories=[]
    for name in ('new_print','proposals','positions','other'):
        selected=[d for d in docs if d['category']==name and d['in_window']]
        if name=='other' and not selected:continue
        categories.append({'category':name,'total':len(selected),'relevant':sum((d['relevance'].get('score') or 0)>=6 for d in selected),
            'individual_pn':sum(d['document_kind']=='written_amendment' for d in selected),
            'other_documents':sum(d['document_kind']!='written_amendment' for d in selected),'documents':selected})
    return {'generated_at':now.isoformat(),'lookback_days':days,'cases':cases,'publications':categories,
        'cards':sorted(cards,key=lambda c:(c['date'],c['id']),reverse=True),
        'coverage':tables.get('psp_coverage_checks',[]),'unknown_event_dates':sum(e['change_type']!='document_publication' and not(e.get('occurred_at') or e.get('occurred_on')) for e in events)}
