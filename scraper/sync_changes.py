from __future__ import annotations
import os,re,hashlib
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
from dates import parliamentary_date
import requests
from runtime import get_all, get_entity_rows, upsert_changed, source_get, today as prague_today


def hdr(key,prefer=None):
    h={'apikey':key,'Content-Type':'application/json'}
    if not key.startswith('sb_secret_'):h['Authorization']=f'Bearer {key}'
    if prefer:h['Prefer']=prefer
    return h

def get(api,key,path):
    return get_all(api,key,path)

def upsert(api,key,rows):
    return upsert_changed(api,key,'monitor_alerts',rows)

def iso_date(s):
    return parliamentary_date(s)

def add(out,seen,no,kind,date_text,summary,url,score,level):
    dt=iso_date(date_text)
    if not dt:return
    discriminator=summary if 'výbor' in kind.lower() else '';raw=f'PSP|10|{no}|{kind}|{dt[:10]}|{discriminator}';aid='psp:change:'+hashlib.sha1(raw.encode()).hexdigest()[:20]
    if aid in seen:return
    seen.add(aid);out.append({'id':aid,'alert_type':kind,'entity_type':'legislative_print','entity_id':f'PSP:{no}','print_no':str(no),'title':f'ST {no} · {kind}','summary':summary,'relevance_score':score,'relevance_level':level,'source_url':url,'institution':'PSP','period':10,'status':'active','occurred_at':dt,'first_detected_at':datetime.now(timezone.utc).isoformat(),'detected_at':datetime.now(timezone.utc).isoformat(),'change_key':aid,'metadata':{'date_source':'PSP history','generated_from':'legislative_prints.metadata.page_text_excerpt'}})

def relevance_for_print(no,rels,items,amends):
    ids={f'PSP:{no}',f'PSP:10:{no}'}|{i['id'] for i in items if str(i.get('print_no') or '')==str(no)}|{a['id'] for a in amends if str(a.get('print_no') or '')==str(no)}
    values=[r.get('score') for r in rels if r.get('entity_id') in ids]
    known=[int(v) for v in values if v is not None]
    best=max(known or [0])
    if not values or not best and any(v is None for v in values):return None,None
    return best,('high' if best>=8 else 'medium' if best>=6 else 'low' if best>0 else 'none')

def registry_process_alert(p,score,level):
    """One source-scoped assessment per print, not duplicate lifecycle events."""
    registry=(p.get('metadata') or {}).get('registry_process') or {}
    facts=registry.get('facts') or {}
    if (registry.get('authority')!='historical_snapshot_only' or facts.get('issues')
            or facts.get('period')!=10 or str(facts.get('print_no'))!=str(p.get('print_no'))):return []
    from psp_registry import psp_date
    history=[]
    for step in facts.get('history',[]):
        if not step.get('date'):continue
        stamp,_=psp_date(step['date'])
        if stamp:history.append((stamp,step))
    if not history:return []
    stamp,step=max(history,key=lambda item:(item[0],int(item[1]['id'])))
    no=str(p['print_no']);kind='Procesní metadata tisku'
    identity='psp:change:'+hashlib.sha1(f'PSP|10|{no}|{kind}'.encode()).hexdigest()[:20]
    action=' · '.join(v for v in (step.get('from_state'),step.get('action'),step.get('to_state'))if v)
    assignments=facts.get('committee_assignments')
    summary=f'Evidence PSP: {len(facts.get("history",[]))} procesních kroků. Poslední datovaný krok: {action or "údaj bez popisu"}.'
    if assignments is not None:summary+=f' Výborové vazby: {len(assignments)}.'
    now=datetime.now(timezone.utc).isoformat()
    return [{'id':identity,'change_key':identity,'alert_type':kind,'entity_type':'legislative_print',
        'entity_id':p['id'],'print_no':no,'institution':'PSP','period':10,'status':'active',
        'title':f'ST {no} · {kind}','summary':summary,'source_url':registry['source_url'],
        'relevance_score':score,'relevance_level':level,'occurred_at':stamp,
        'detected_at':now,'first_detected_at':now,
        'metadata':{'generated_from':'legislative_prints.metadata.registry_process',
            'snapshot_hash':registry['snapshot_hash'],'snapshot_modified':registry['snapshot_modified'],
            'row_hash':facts['row_hash'],'history_id':step['id'],'source_complete':False}}]


def events_from_text(p,score,level,amendment_summaries=None):
    text=(p.get('metadata') or {}).get('page_text_excerpt') or '';no=str(p.get('print_no') or '');url=p.get('source_url');out=[];seen=set()
    simple=[
      ('1. čtení',r'(?:(?:1\s+)?1\.\s*Čtení[^.]{0,160}?(?:obecné rozpravě|Čtení proběhlo)|1\s+Čtení proběhlo)\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',f'Proběhlo první čtení ST {no}.'),
      ('2. čtení',r'(?:2\s+)?2\.\s*Čtení[^.]{0,100}?obecnou rozpravou\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',f'Proběhlo druhé čtení ST {no}.'),
      ('Rozeslání návrhů po 2. čtení',r'Podané pozměňovací návrhy zpracovány jako tisk\s+\d+/\d+\s*, který byl rozeslán\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',f'Byly rozeslány pozměňovací a jiné návrhy po druhém čtení ST {no}.'),
      ('3. čtení',r'(?:3\s+)?3\.\s*Čtení proběhlo\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',f'Proběhlo třetí čtení ST {no}.'),
      ('Postoupení Senátu',r'Poslanecká sněmovna postoupila dne\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})\s+návrh zákona Senátu',f'ST {no} byl postoupen Senátu.'),
      ('Projednání návrhu vráceného Senátem',r'O návrhu zákona vráceném Senátem hlasováno\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',f'Sněmovna hlasovala o ST {no} vráceném Senátem.'),
      ('Doručení prezidentovi',r'Zákon doručen prezidentovi k podepsání\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',f'Zákon vycházející ze ST {no} byl doručen prezidentovi k podpisu.'),
      ('Podpis prezidenta',r'Prezident zákon podepsal\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',f'Prezident podepsal zákon vycházející ze ST {no}.')]
    for kind,pat,summary in simple:
        for m in re.finditer(pat,text,re.I):add(out,seen,no,kind,m.group(1),summary,url,score,level)
    for m in re.finditer(r'((?:Garanční\s+)?[^.]{2,100}?výbor) projednal návrh zákona a vydal\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})\s+usnesení[^.]*?\(([^)]{2,80})\)',text,re.I):
        add(out,seen,no,'Usnesení výboru',m.group(2),f'{m.group(1).strip()} vydal usnesení ({m.group(3).strip()}).',url,score,level)
    for m in re.finditer(r'([A-ZÁ-Ž][^.]{2,100}?výbor) vydal usnesení garančního výboru, které bylo\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})\s+doručeno poslancům[^.]*?\(([^)]{2,80})\)',text,re.I):
        add(out,seen,no,'Stanovisko garančního výboru',m.group(2),f'{m.group(1).strip()} vydal stanovisko garančního výboru ({m.group(3).strip()}).',url,score,level)
        reference=re.search(r'tisk\s+(\d+/\d+)',m.group(),re.I)
        if reference and out:out[-1]['metadata']['statement_ref']=reference[1]
    for alert in out:
        if 'výbor' not in alert['alert_type'].lower():continue
        for position in (p.get('metadata') or {}).get('committee_positions',[]):
            query=parse_qs(urlparse(position['source_url']).query)
            suffix=(query.get('ct1') or [''])[0]
            if not suffix or alert['metadata'].get('statement_ref')!=no+'/'+suffix:continue
            recommendations=position.get('recommendations') or []
            if recommendations:
                alert['metadata']['committee_positions']=recommendations
                alert['metadata']['attachment_url']=position.get('attachment_url')
                alert['summary']+=' '+ '; '.join('PN '+str(r.get('sd') or r['label'])+' ('+r['label']+'): '+r['position'] for r in recommendations)+'.'
    for vote in (p.get('metadata') or {}).get('plenary_votes',[]):
        vote={**vote,'description':vote.get('description') or (amendment_summaries or {}).get(str(vote.get('sd')),'')}
        identity='psp:vote:'+hashlib.sha256((str(no)+'|'+vote['source_url']).encode()).hexdigest()[:20]
        subject=f"PN {vote['sd']} ({vote['label']})" if vote['kind']=='amendment' else f'ST {no} jako celek'
        now=datetime.now(timezone.utc).isoformat()
        out.append({'id':identity,'change_key':identity,'alert_type':'Hlasování o PN' if vote['kind']=='amendment' else 'Hlasování o zákonu',
            'entity_type':'legislative_print','entity_id':f'PSP:{no}','print_no':no,'institution':'PSP','period':10,'status':'active',
            'title':subject+' · '+vote['result'],'summary':f"{subject}: {vote['result']}. Hlasování {vote['vote_no']}: pro {vote['yes']}, proti {vote['no']}. "+vote.get('description',''),
            'relevance_score':score,'relevance_level':level,'source_url':vote['source_url'],'occurred_at':vote['occurred_at'],
            'detected_at':now,'first_detected_at':now,'metadata':{'vote':vote,'date_source':'PSP stenographic record'}})
    return out+registry_process_alert(p,score,level)

def main(*, print_nos=None):
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    if print_nos is not None and (not print_nos or any(not re.fullmatch(r'[1-9][0-9]*',n) for n in print_nos)):
        raise ValueError('Scoped feed requires verified print numbers')
    scope='' if print_nos is None else '&print_no=in.('+','.join(sorted(print_nos,key=int))+')'
    # Read the four evidence fields used below, not the complete print audit.
    fields=('page_text_excerpt','committee_positions','plenary_votes','registry_process')
    prints=get(api,key,'legislative_prints?select=id,print_no,source_url,'+
        ','.join(k+':metadata->'+k for k in fields)+'&institution=eq.PSP'+scope)
    prints=[{**p,'metadata':{k:p[k]for k in fields if p.get(k)is not None}}for p in prints]
    items=get(api,key,'agenda_items?select=id,print_no,events!inner(institution)&events.institution=eq.PSP&status=eq.active&print_no=not.is.null'+scope)
    amends=get(api,key,'amendments?select=id,print_no,amendment_no,summary&institution=eq.PSP'+scope)
    rows=[]
    existing=get(api,key,'monitor_alerts?select=id,alert_type,entity_type,entity_id,print_no,title,summary,status,relevance_score,relevance_level,detected_at,first_detected_at,occurred_at,change_key&or=(entity_type.in.(legislative_print,committee_document),alert_type.eq.source_content_changed)'+scope)
    identities={prefix+str(p['print_no'])for p in prints for prefix in ('PSP:','PSP:10:')}
    identities.update(r['id']for r in items+amends)
    canonical_ids={f"psp:10:sd:{a['amendment_no']}":a['id'] for a in amends if a.get('amendment_no') is not None}
    identities.update(canonical_ids)
    identities.update(a.get('entity_id')for a in existing if a.get('alert_type')=='source_content_changed'or a.get('entity_type')=='committee_document')
    rels=get_entity_rows(api,key,'monitor_alerts','entity_type,entity_id,relevance_score',identities,reader=lambda path:get(api,key,path+'&metadata->>relevance_model=eq.thematic-v1&alert_type=in.(thematic_assessment,pn_relevance_assessment)'))
    rels=[{**r,'entity_id':canonical_ids.get(r['entity_id'],r['entity_id']),'score':r.get('relevance_score')} for r in rels]
    for p in prints:
        score,level=relevance_for_print(p.get('print_no'),rels,items,amends)
        summaries={str(a['amendment_no']):a.get('summary') or '' for a in amends if str(a['print_no'])==str(p['print_no'])}
        rows.extend(events_from_text(p,score,level,summaries))
    for old in existing:
        from source_html import NOISE
        if old.get('entity_type')=='committee_document' and NOISE.fullmatch((old.get('title') or '').strip()):
            if old.get('status')!='superseded':
                from urllib.parse import quote
                prior=get(api,key,'monitor_alerts?select=id,metadata&id=eq.'+quote(old['id'],safe=''))
                if len(prior)!=1:raise ValueError('Alert identity disappeared')
                upsert(api,key,[{'id':old['id'],'status':'superseded','metadata':{**(prior[0].get('metadata') or {}),'superseded_reason':'navigation link parsed as document'}}])
            continue
        if old.get('alert_type')!='source_content_changed' and old.get('entity_type')!='committee_document':continue
        values=[r.get('score') for r in rels if r['entity_id']==old.get('entity_id') and r['entity_type']==old.get('entity_type')]
        known=[int(v) for v in values if v is not None]
        value=max(known or [0])
        value=None if not values or not value and any(v is None for v in values) else value
        level=None if value is None else 'high' if value>=8 else 'medium' if value>=6 else 'low' if value>0 else 'none'
        if value!=old.get('relevance_score') or level!=old.get('relevance_level'):
            upsert(api,key,[{'id':old['id'],'relevance_score':value,'relevance_level':level}])
    for row in rows:
        # Reuse bootstrap and previous IDs; a wording correction must not duplicate a lifecycle event.
        matches=[x for x in existing if str(x.get('print_no'))==row['print_no'] and x['alert_type']==row['alert_type'] and str(x.get('occurred_at') or x.get('detected_at'))[:10]==row['occurred_at'][:10] and ('výbor' not in row['alert_type'].lower() or x.get('summary')==row['summary'])]
        exact=[x for x in existing if x['id']==row['id'] or x.get('change_key')==row['change_key']]
        if (row.get('metadata') or {}).get('vote'):matches=exact
        if exact:matches=exact
        if len(matches)==1:
            old=matches[0];row['id']=old['id'];row['change_key']=old.get('change_key') or row['change_key'];row['detected_at']=old['detected_at'];row['first_detected_at']=old.get('first_detected_at')
    changed=upsert(api,key,rows)
    feed={'status':'COMPLETE' if print_nos is None else 'SCOPED',
          'prints_checked':len(prints),'observed_events':len(rows),'changed_alerts':changed}
    print('change_feed',feed)
    return {'feed':feed}

if __name__=='__main__':main()
