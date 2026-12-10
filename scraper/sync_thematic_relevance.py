"""Daily topic assessment on existing evidence, progress and fenced alert writes."""
import os
import json
import re
from runtime import get_all,upsert_changed
from relevance import print_key
from thematic_inputs import canonical_inputs,materialize_context,calendar_sources,entities,verified_for_relevance
from thematic_relevance import evaluate_context,assessment_record
from pn_relevance import sync as sync_pn

def main(*,stage_status=None,verified_entities=None,canonical_case_ids=None,only_entities=None,api=None,key=None,
         calendar_checkpoint=None):
    if calendar_checkpoint is None and only_entities is not None and not only_entities:
        return {'pn_assessed':0,'relevance_changed':0,'entities_deferred_unverified':0}
    api=api if api is not None else os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=key if key is not None else os.environ['SUPABASE_SERVICE_ROLE_KEY']
    result=_assess(stage_status=stage_status,verified_entities=verified_entities,
                   canonical_case_ids=canonical_case_ids,only_entities=only_entities,api=api,key=key)
    if calendar_checkpoint is not None:
        from calendar_thematic import run
        from runtime import today
        result['calendar_relevance']=run(api,key,today(),calendar_checkpoint)
    return result


def _assess(*,stage_status,verified_entities,canonical_case_ids,only_entities,api,key):
    if only_entities is not None and not only_entities:
        return {'pn_assessed':0,'relevance_changed':0,'entities_deferred_unverified':0}
    if only_entities is not None:
        from urllib.parse import quote
        def selected(query,field,ids):
            result=[];ids=sorted(set(ids))
            for offset in range(0,len(ids),100):
                values=quote('('+','.join(json.dumps(i)for i in ids[offset:offset+100])+')',safe='')
                result.extend(get_all(api,key,query+'&'+field+'=in.'+values))
            return result
    if only_entities is not None and all(kind=='amendment'for kind,_ in only_entities):
        # Item handoffs publish confirmed PN, not the entire calendar/catalogue.
        # The same evidence/fingerprint engine still checks rules, versions and
        # outcomes, and explicit historical/full invocations remain unchanged.
        from urllib.parse import quote
        from legislative_enrich import PN_STATE
        rows=lambda table,field,ids,projection:selected(table+'?select='+projection,field,ids)
        am=rows('amendments','id',[identity for _,identity in only_entities],PN_STATE)
        am=[{**a,'_text_deferred':True}for a in am]
        # A confirmed canonical PN may not have a legacy projection yet. The
        # existing period-10 legacy key supplies query candidates only; source
        # rows, case/document linkage and version proofs remain authoritative.
        hints={}
        for _,identity in only_entities:
            match=re.fullmatch(r'psp:amend:(\d+):(\d+)',identity)
            if match:hints[identity]=(f'psp:10:print:{match[1]}',f'psp:10:sd:{match[2]}')
        case_ids={f"psp:{int(a.get('period')or 10)}:print:{a['print_no']}"for a in am if a.get('institution')=='PSP'}
        case_ids.update(case for case,_ in hints.values())
        if canonical_case_ids is not None:case_ids.intersection_update(canonical_case_ids)
        cases=rows('psp_cases','id',case_ids,'id')
        if cases:
            present={c['id']for c in cases}
            _,am=canonical_inputs(lambda q:get_all(api,key,q),[],am,[c['id']for c in cases],include_text=False,
                amendment_ids=[pn for case,pn in hints.values()if case in present]+
                    [f"psp:{int(a.get('period')or 10)}:sd:{a['amendment_no']}"for a in am if a.get('amendment_no') is not None
                     and f"psp:{int(a.get('period')or 10)}:print:{a['print_no']}"in present])
        def publish(records):
            upsert_changed(api,key,'monitor_alerts',records)
        result=sync_pn(lambda q:get_all(api,key,q),publish,am,only_entities=only_entities,
                    freshness=lambda pn:verified_for_relevance('amendment',pn,None,stage_status,verified_entities))
        missing={identity for _,identity in only_entities}-{a['id']for a in am
            if a.get('amendment_no') is not None and a.get('print_no') and a.get('institution','PSP')=='PSP'}
        result.update(relevance_changed=0,events_scored=0,
                      entities_deferred_unverified=len(missing)+result.get('pn_unverified',0)+result.get('pn_unverified_unchanged',0)+result.get('pn_pending_remaining',0)+result.get('pn_held',0))
        print(result)
        return result
    if only_entities is not None:
        from urllib.parse import quote
        from legislative_enrich import PN_STATE
        wanted=lambda kind:{identity for k,identity in only_entities if k==kind}
        event_query='events?select=id,institution,period,title,organ_name,event_type,source_url,raw&status=neq.removed'
        agenda_query='agenda_items?select=id,event_id,print_no,print_institution,title,summary,position,source_url&status=eq.active'
        ag=selected(agenda_query,'id',wanted('agenda_item'))
        ag+=selected(agenda_query,'event_id',wanted('event'))
        ag=list({a['id']:a for a in ag}.values())
        ev=selected(event_query,'id',wanted('event')|{a['event_id']for a in ag})
        direct_am=selected('amendments?select='+PN_STATE,'id',wanted('amendment'))
        print_query='legislative_prints?select=id,institution,period,print_no,title,summary,source_url'
        pr=selected(print_query,'id',wanted('print'))
        pr+=selected(print_query,'print_no',{a['print_no']for a in ag+direct_am if a.get('print_no')})
        pr=list({p['id']:p for p in pr}.values())
        am=direct_am+selected('amendments?select='+PN_STATE,'print_no',
                    {p['print_no']for p in pr if p.get('institution')=='PSP'})
        am=list({a['id']:a for a in am}.values())
        am=[{**a,'_text_deferred':True}for a in am]
        if canonical_case_ids is None:
            ids={f"psp:{int(p.get('period')or 10)}:print:{p['print_no']}"for p in pr if p.get('institution')=='PSP'}
            canonical_case_ids=[c['id']for c in selected('psp_cases?select=id','id',ids)]
        if canonical_case_ids:
            pr,am=canonical_inputs(lambda q:get_all(api,key,q),pr,am,canonical_case_ids,include_text=False)
        documents=selected('committee_documents?select='+(
            'id,title,summary,raw_text,document_url'
            if stage_status is None or stage_status.get('sync_committee_watch')=='success'else'id'),
            'id',wanted('committee_document'))
    else:
        event_query='events?select=id,institution,period,title,organ_name,event_type,source_url,raw&status=neq.removed'
        if stage_status is not None:
            from datetime import timedelta
            from runtime import today
            event_query+='&event_date=gte.'+(today()-timedelta(days=int(os.getenv('LOOKBACK_DAYS','3')))).isoformat()+'&event_date=lte.'+(today()+timedelta(days=int(os.getenv('LOOKAHEAD_DAYS','21')))).isoformat()
        ev=get_all(api,key,event_query)
        agenda_query='agenda_items?select=id,event_id,print_no,print_institution,title,summary,position,source_url&status=eq.active'
        if stage_status is None:ag=get_all(api,key,agenda_query)
        else:
            from urllib.parse import quote
            ag=[];ids=sorted(e['id']for e in ev)
            for start in range(0,len(ids),100):
                ag.extend(get_all(api,key,agenda_query+'&event_id=in.('+','.join(quote(i,safe='')for i in ids[start:start+100])+')'))
        pr=get_all(api,key,'legislative_prints?select=id,institution,period,print_no,title,summary,source_url')
        from legislative_enrich import PN_STATE
        am=get_all(api,key,'amendments?select='+PN_STATE)
        am=[{**a,'_text_deferred':True}for a in am]
        if canonical_case_ids is None:
            canonical_case_ids=[r['id'] for r in get_all(api,key,'psp_cases?select=id&period=eq.10')]
        if canonical_case_ids:
            pr,am=canonical_inputs(lambda path:get_all(api,key,path),pr,am,canonical_case_ids,include_text=False)
        # No committee document is eligible when its source stage is incomplete.
        # Defer the complete payload, not its interpretation or relevance criteria.
        documents=get_all(api,key,'committee_documents?select='+(
            'id,title,summary,raw_text,document_url'
            if stage_status is None or stage_status.get('sync_committee_watch')=='success'else'id'))

    prior_query='monitor_alerts?select=id,entity_type,entity_id,metadata&alert_type=eq.thematic_assessment'
    if only_entities is not None:
        prior=selected(prior_query,'entity_id',[identity for _,identity in only_entities])
    else:prior=get_all(api,key,prior_query)
    previous={(r['entity_type'],r['entity_id']):r for r in prior}
    pn_report=sync_pn(lambda q:get_all(api,key,q),lambda rows:upsert_changed(api,key,'monitor_alerts',rows),am,
        only_entities=only_entities,freshness=lambda p:verified_for_relevance('amendment',p,None,stage_status,verified_entities))
    event_by_id={e['id']:e for e in ev}
    needed={print_key(p) for p in pr if verified_for_relevance('print',p,None,stage_status,verified_entities)}
    am=materialize_context(lambda q:get_all(api,key,q),am,needed)
    sources=calendar_sources(ev,ag,pr,am)
    records={k:{r['id']:r for r in rows} for k,rows in [('event',ev),('agenda_item',ag),('print',pr),('amendment',am),('committee_document',documents)]}
    rows=[];deferred=0
    for kind,identity,text in entities(ev,ag,pr,am,documents):
        if kind=='amendment' or only_entities is not None and (kind,identity) not in only_entities:continue
        record=records[kind][identity];event=event_by_id.get(record.get('event_id'))
        fresh=verified_for_relevance(kind,record,event,stage_status,verified_entities)
        if not fresh:deferred+=1;continue
        blocks=sources.get((kind,identity)) or [{'id':identity,'text':text,'url':record.get('source_url') or record.get('document_url')}]
        assessment=evaluate_context(blocks,complete=not record.get('_canonical_unverified',False))
        row=assessment_record(kind,identity,assessment,record,previous.get((kind,identity)))
        if previous.get((kind,identity),{}).get('metadata',{}).get('input_hash')==row['metadata']['input_hash']:continue
        rows.append(row)
    changed=upsert_changed(api,key,'monitor_alerts',rows)
    return {**pn_report,'relevance_changed':changed,'events_scored':sum(r['entity_type']=='event' for r in rows),
            'entities_deferred_unverified':deferred+pn_report.get('pn_unverified',0)+pn_report.get('pn_pending_remaining',0)}


def publish_ready_content(api,key,document_ids):
    from urllib.parse import quote
    ids=','.join(quote(i,safe='') for i in sorted(set(document_ids)))
    if not ids:return {'pn_assessed':0}
    docs=get_all(api,key,'psp_documents?select=id,case_id&id=in.('+ids+')')
    pn=get_all(api,key,'psp_amendments?select=id,case_id,sd_no&document_id=in.('+ids+')')
    cases={d['case_id'] for d in docs}
    selected={('amendment','psp:amend:'+p['case_id'].split(':')[-1]+':'+str(p['sd_no'])) for p in pn}
    return {**main(canonical_case_ids=cases,only_entities=selected,api=api,key=key),'ready_entities':sorted(selected)}


if __name__=='__main__':main()
