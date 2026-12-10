"""Bounded thematic continuation over already admitted official calendar data."""
import json
import re
import time
from collections.abc import Mapping
from datetime import timedelta
from urllib.parse import urlparse

import requests

import runtime
from daily_budget import DailyStageDeferred
from relevance import procedural
from thematic_relevance import assessment_record, context_fingerprint, evaluate_context

PSP_SOURCES = {'calendar', 'daily_event_calendar', 'plenary_html', 'psp_events_coverage'}
PSP_HOSTS = {'psp.cz', 'www.psp.cz', 'public.psp.cz'}
SENATE_HOSTS = {'senat.cz', 'www.senat.cz'}
BASE_FIELDS = 'id,institution,period,event_date,event_type,source_type,source_url,last_seen_at'
SENATE_PROOF = ',source_hash:raw->>source_hash,verified_at:raw->>verified_at'
ITEM_FIELDS = 'id,event_id,position,title,summary,print_no,print_institution,source_url,last_seen_at'
PROGRAMME_FIELDS = 'id,title,source_url,last_seen_at,print_no,print_institution'
PROGRAMME_LIMIT = 24
LANES = {'current': (10, 70), 'older': (3, 25)}


def _official(url, institution):
    p = urlparse(url or '')
    hosts = SENATE_HOSTS if institution == 'Senát' else PSP_HOSTS if institution == 'PSP' else ()
    return p.scheme == 'https' and p.hostname in hosts and not p.username and not p.password


def eligible_event(row):
    if not row.get('last_seen_at') or not _official(row.get('source_url'), row.get('institution')):
        return False
    if row['institution'] == 'PSP':
        return row.get('source_type') in PSP_SOURCES
    # A recent transport failure may leave a last-verified snapshot in place.
    # Its date and digest allow assessment of that snapshot, not fresh coverage.
    return row.get('source_type') == 'senat_week' and row.get('verified_at') and bool(
        re.fullmatch('[a-f0-9]{64}', row.get('source_hash') or ''))


def _item_eligible(item, parent):
    return (eligible_event(parent) and item.get('last_seen_at')
            and not item['id'].endswith(':public-event')
            and _official(item.get('source_url'), parent['institution']))


def _block(identity, url, text, basis):
    text = ' '.join((text or '').split())
    return {'id': identity, 'url': url, 'text': text, 'basis': basis} if text else None


def _event_blocks(event, prints):
    institution = event['institution']
    title = event.get('title') or ''
    structural = (event.get('event_type') in {'plénum','výbor','podvýbor','komise','odborná komise'}
                  and re.search(r'\b(?:schůze|schůzi|zasedání)\b',title,re.I))
    blocks = [] if structural else [_block(event['id'], event['source_url'], title, 'event_title')]
    # These are attributed to an event, never mixed with text from other meetings.
    if not structural:
        blocks.append(_block(event['id'], event['source_url'], event.get('public_context'), 'event_document'))
    invitation=event.get('invitation_details') or {}
    if invitation.get('date')==event['event_date'] and _official(invitation.get('source_url'),institution):
        blocks.append(_block(event['id'],invitation['source_url'],invitation.get('context'),'event_document'))
    for doc in (event.get('invitation_documents') or [])[:3]:
        url = doc.get('retrieved_url') or doc.get('url')
        if _official(url, institution) and re.fullmatch('[a-f0-9]{64}', doc.get('hash') or ''):
            blocks.append(_block(event['id'], url, (doc.get('text') or '')[:6000], 'event_document'))
    for item in (event.get('agenda_items') or [])[:PROGRAMME_LIMIT]:
        if _item_eligible(item, event) and not procedural(item.get('title')):
            blocks.append(_block(item['id'], item['source_url'], item.get('title'), 'programme'))
            blocks.append(_linked_block(item,event,prints))
    return [block for block in blocks if block]


def _print_key(item, parent):
    # A period on one chamber's meeting cannot identify another chamber's print.
    institution = item.get('print_institution') or parent.get('institution')
    if institution != parent.get('institution'):
        return None
    period = str(parent.get('period') or '')
    number = str(item.get('print_no') or '')
    if period.isdigit() and number.isdigit():
        return institution, period, number
    return None


def _linked_block(item,parent,prints):
    linked = prints.get(_print_key(item,parent))
    if linked and _official(linked.get('source_url'),parent['institution']):
        return _block(linked['id'],linked['source_url'],linked.get('title'),'related_print')
    return None


def _item_blocks(item, parent, prints):
    if procedural(item.get('title')):
        return []
    own = _block(item['id'], item['source_url'], ' '.join(filter(None,[item.get('title'),item.get('summary')])), 'item_source')
    related = _linked_block(item,parent,prints)
    return [block for block in (own, related) if block]


def _fetch_page(api, key, table, params):
    response=requests.get(api+'/rest/v1/'+table, headers=runtime.headers(key),params=params,timeout=40)
    response.raise_for_status()
    rows=response.json()
    if not isinstance(rows,list) or len(rows)>int(params['limit']):
        raise ValueError('Invalid calendar relevance page')
    return rows


def _page(read, kind, lane, cursor, today, limit):
    cutoff=(today-timedelta(days=2)).isoformat()
    current=lane=='current'
    if kind=='event':
        field='event_date'
        params={'select':BASE_FIELDS+SENATE_PROOF+',title,public_context:raw->>public_context,invitation_details:raw->invitation_details,invitation_documents:raw->invitation_documents,agenda_items('+PROGRAMME_FIELDS+')',
                'agenda_items.status':'eq.active','agenda_items.order':'position.asc,id.asc',
                'agenda_items.limit':str(PROGRAMME_LIMIT+1),
                'order':('event_date.asc' if current else 'event_date.desc')+',id.asc','status':'eq.active'}
        if cursor:
            day,identity=cursor
            relation='gt' if current else 'lt'
            params['or']=f'(event_date.{relation}.{day},and(event_date.eq.{day},id.gt.{json.dumps(identity)}))'
    else:
        field='events.event_date'
        params={'select':ITEM_FIELDS+',events!inner('+BASE_FIELDS+SENATE_PROOF+')','events.status':'eq.active',
                'status':'eq.active','order':'id.asc'}
        if cursor:params['id']='gt.'+cursor
    params[field]=('gte.' if current else 'lt.')+cutoff
    params['limit']=str(limit+1)
    rows=read('events' if kind=='event' else 'agenda_items',params)
    more=len(rows)>limit
    batch=rows[:limit]
    next_cursor=([batch[-1]['event_date'],batch[-1]['id']] if kind=='event' else batch[-1]['id']) if more else None
    return batch,next_cursor,more


def _valid_cursor(kind, cursor):
    if kind=='event':
        return (isinstance(cursor,list) and len(cursor)==2 and isinstance(cursor[0],str)
                and re.fullmatch(r'\d{4}-\d{2}-\d{2}',cursor[0]) and _valid_cursor('agenda_item',cursor[1]))
    return isinstance(cursor,str) and bool(re.fullmatch(r'[\w:.-]{1,200}',cursor))


def run(api,key,today,previous=None,*,reader=None,inventory=None,publish=None):
    """Keep both cursors in the ordinary stage receipt, only after acknowledged writes."""
    cursors=(previous or {}).get('cursors',{})
    cursors=cursors if isinstance(cursors,Mapping) else {}
    report={'state':'NO_WORK','selected':0,'assessed':0,'unchanged':0,'ineligible':0,'programme_truncated':0,
            'more_in_rotation':False,'cursors':{}}
    for lane in LANES:
        for kind in ('event','agenda_item'):
            name=lane+'_'+kind
            if _valid_cursor(kind,cursors.get(name)):
                report['cursors'][name]=cursors[name]
    reader=reader or (lambda table,params:_fetch_page(api,key,table,params))
    inventory=inventory or (lambda query:runtime.get_all(api,key,query,count_scoped=True))
    publish=publish or (lambda rows:runtime.upsert_changed(api,key,'monitor_alerts',rows))
    def room():
        if (runtime._stage_deadline is not None and runtime._stage_deadline-time.monotonic()<20
                or runtime._daily_budget is not None and runtime._daily_budget.read_remaining(True)<200_000):
            raise DailyStageDeferred('Calendar thematic stage allowance')
    events=[];items=[];next_cursors={}
    try:
        for lane,limits in LANES.items():
            for kind,limit in zip(('event','agenda_item'),limits):
                room()
                name=lane+'_'+kind
                batch,cursor,more=_page(reader,kind,lane,report['cursors'].get(name),today,limit)
                if cursor:next_cursors[name]=cursor
                report['more_in_rotation'] |= more
                report['selected']+=len(batch)
                for row in batch:
                    parent=(row.get('events') or {}) if kind=='agenda_item' else row
                    if not (eligible_event(row) if kind=='event' else _item_eligible(row,parent)):
                        report['ineligible']+=1
                    elif kind=='event':
                        truncated=len(row.get('agenda_items') or [])>PROGRAMME_LIMIT
                        report['programme_truncated']+=truncated
                        events.append((row,not truncated))
                    else:
                        items.append((row,parent))
        prints={}
        programme=[(item,row) for row,_ in events for item in (row.get('agenda_items') or [])[:PROGRAMME_LIMIT]
                   if _item_eligible(item,row) and not procedural(item.get('title'))]
        keys=sorted({k for row,parent in items+programme if not procedural(row.get('title')) and (k:=_print_key(row,parent))})
        for start in range(0,len(keys),100):
            room()
            grouped={}
            for institution,period,number in keys[start:start+100]:
                grouped.setdefault((institution,period),[]).append(number)
            clauses=[f'and(institution.eq.{institution},period.eq.{period},print_no.in.({",".join(numbers)}))'
                     for (institution,period),numbers in grouped.items()]
            from urllib.parse import quote
            rows=inventory('legislative_prints?select=id,institution,period,print_no,title,source_url&or='
                           +quote('('+','.join(clauses)+')',safe=''))
            for row in rows:
                identity=(row['institution'],str(row['period']),str(row['print_no']))
                prints[identity]=None if identity in prints else row
        pending=[('event',row,_event_blocks(row,prints),complete) for row,complete in events]
        pending.extend(('agenda_item',{**row,'institution':parent['institution'],'period':parent.get('period')},
                        _item_blocks(row,parent,prints),True) for row,parent in items)
        if pending:
            room()
            ids={r['id'] for _,r,_,_ in pending}
            old=runtime.get_entity_rows(api,key,'monitor_alerts',
                'id,entity_type,entity_id,detected_at,first_detected_at,input_hash:metadata->>input_hash',
                ids,reader=lambda q:inventory(q+'&alert_type=eq.thematic_assessment'))
            prior={(row['entity_type'],row['entity_id']):row for row in old}
            assessments=[]
            for kind,row,blocks,complete in pending:
                previous_row=prior.get((kind,row['id']))
                if not blocks and not previous_row:
                    report['ineligible']+=1
                    continue
                fingerprint=context_fingerprint(blocks,complete,calendar=True)
                if previous_row and fingerprint==previous_row.get('input_hash'):
                    report['unchanged']+=1
                    continue
                assessment=evaluate_context(blocks,complete=complete,calendar=True)
                assessments.append(assessment_record(kind,row['id'],assessment,row,previous_row))
            if assessments:
                room()
                publish(assessments)
                report['assessed']=len(assessments)
        report['cursors']=next_cursors
        report['state']='ASSESSED' if report['assessed'] else 'NO_WORK'
    except DailyStageDeferred:
        report['state']='DEFERRED'
    return report
