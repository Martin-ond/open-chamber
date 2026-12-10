"""Bounded extraction of public-event invitations and their attached programmes."""
import runtime
from daily_budget import DailyStageDeferred
import hashlib
import os
import re
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import parse_qs, urlparse

from documents import document_lines,document_info
from runtime import source_get, upsert_changed, STATS, record_failure
from source_html import content_root, document_links
from content_completeness import observe, observations, forget, failure_reason
from invitation_metadata import (PROGRAMME_HEADING, apply_invitation, invitation_dates, invitation_details,
                                 invitation_times, occurrence_time_evidence)


def programme_lines(url):
    """One official PSP original-ID mirror after transport failure, never rejection."""
    try:return document_lines(url,preserve_layout=True),url
    except Exception as exc:
        import requests
        chain=exc;transport=False
        while chain:
            if type(chain).__name__=='SourceRejected':raise exc
            transport=transport or isinstance(chain,(requests.Timeout,requests.ConnectionError))
            chain=chain.__cause__
        transport=transport or 'host unavailable' in str(exc).lower() or 'cooldown: timeout' in str(exc).lower()
        parsed=urlparse(url);q=parse_qs(parsed.query)
        if not (transport and parsed.scheme=='https' and parsed.hostname in {'public.psp.cz','www.psp.cz'}
                and parsed.path=='/sqw/text/orig2.sqw' and len(q)==1 and len(q.get('idd',[]))==1 and q['idd'][0].isdigit()):raise
        host='www.psp.cz' if parsed.hostname=='public.psp.cz' else 'public.psp.cz'
        other='https://'+host+parsed.path+'?idd='+q['idd'][0]
        return document_lines(other,preserve_layout=True),other

CLOCK = r'(?:[01]?\d|2[0-3])[.:][0-5]\d'
TIME = re.compile(r'(?<!\d)('+CLOCK+r')(?:\s*(?:–|−|-|do)\s*('+CLOCK+r'))?')
STOP = re.compile(r'^(?:K účasti|Potvrzení účasti|Přihláš|Registrace na|Důležité informace|Svoji účast|Účast potvrďte|Pro vstup do budovy|Záměrem setkání|Kulatý stůl je určen|Těším|S úctou|Kontakt|V Praze dne)', re.I)


def public_programme(lines):
    heading = PROGRAMME_HEADING
    start = next((i for i, line in enumerate(lines) if heading.fullmatch(line)), None)
    if start is None:
        return []
    body = []
    remaining=lines[start+1:]
    for offset,line in enumerate(remaining):
        # Security boilerplate can be repeated between timed programme blocks.
        if re.match(r'^(?:Pro vstup do budovy|Při vstupu do budovy)',line,re.I) and any(TIME.match(x) for x in remaining[offset+1:]):continue
        if STOP.search(line) or re.match(r'^(?:II\.\s*Účastníci|Cílem\s+kulatého\s+stolu|Pozvání přijali)',line,re.I): break
        if heading.fullmatch(line):continue
        body.append(line)
    numbered=[re.match(r'^(\d{1,2})[.)]\s+(.+)',line) for line in body]
    numbered=[m for m in numbered if m]
    if numbered and [int(m[1]) for m in numbered]==list(range(1,len(numbered)+1)):
        # Speaker bullets and affiliations are not independent agenda items.
        return [{'position':int(m[1]),'title':m[2].strip()} for m in numbered]
    # Some designed PDFs serialize each title before its right-hand time column.
    trailing_times = any(TIME.fullmatch(x) for x in body)
    thematic_bullets=any(re.match(r'^Hlavní témata\s*:',x,re.I) for x in body)
    rows = []
    current = None
    for line in body:
        m = TIME.match(re.sub(r'^[IVX]+\.\s*','',line))
        if m and TIME.fullmatch(line) and trailing_times and rows:
            rows[-1]['title'] = line+' · '+rows[-1]['title']
            continue
        if m:
            if current: rows.append({'position':len(rows)+1, 'title':current})
            current = line
        elif trailing_times:
            rows.append({'position':len(rows)+1, 'title':line})
        elif thematic_bullets and re.match(r'^[•●·]\s*\S',line):
            if current:rows.append({'position':len(rows)+1,'title':current});current=None
            rows.append({'position':len(rows)+1,'title':line.lstrip('•●· ').strip()})
        elif thematic_bullets and current is None and rows and re.match(r'^Shrnutí\s+hlavních\s+závěrů',line,re.I):
            # An unmarked closing row can follow a completed thematic list.
            # Within a timed panel it is continuation text, not a new boundary.
            # Explicit timed/numbered closing items use the structural paths above.
            rows.append({'position':len(rows)+1,'title':line})
        elif current:
            current += ' '+line
        elif re.match(r'^(?:[•●·]|\d+[.)])\s*\S', line):
            rows.append({'position':len(rows)+1, 'title':line})
    if current: rows.append({'position':len(rows)+1, 'title':current})
    return rows


def programme_now():
    return datetime.now(timezone.utc)


def programme_pending(event):
    raw=event.get('raw') or {}
    return not raw.get('invitation_programme_checked_at') or raw.get('invitation_status')=='retry'


def programme_due(event,now=None):
    """Defer requests, never identities; a usable retained PDF has its own lane."""
    now=now or programme_now();raw=event.get('raw') or {}
    def stamp(value):
        try:
            parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
            return parsed if parsed.tzinfo else None
        except (ValueError,TypeError,AttributeError):return None
    retries={x['url']:stamp(x.get('retry_after')) for x in raw.get('invitation_retry_sources',[]) if x.get('url')}
    from sync_committee_originals import original_url
    resources=raw.get('invitation_sources') or [original_url(event.get('source_url') or '') or event.get('source_url')]
    if resources and all(retries.get(u) and retries[u]>now for u in resources):return False
    checked=stamp(raw.get('invitation_checked_at'))
    if raw.get('invitation_status')=='no_attachment' and checked:
        return now>=checked+timedelta(hours=2)
    if not programme_pending(event) and checked:
        return now>=checked+timedelta(hours=6)
    return True


def invitation_priority(event):
    from runtime import today
    raw = event.get('raw') or {}
    day = today().isoformat()
    # Current occurrences with a known gap precede distant future invitations.
    # Attempt timestamps rotate equal-priority sources, without bypassing cooldown.
    age_band=(0 if day<=event['event_date']<=(today()+timedelta(days=3)).isoformat() else
              1 if event['event_date']>=day else 2 if event['event_date']>=(today()-timedelta(days=3)).isoformat() else 3)
    return (not programme_pending(event), age_band,
            raw.get('invitation_checked_at') or '', event['event_date'], event['id'])


def invitation_batch(events,limit):
    """Reserve current capacity without dropping or starving the retained retry lane."""
    from runtime import today
    # Cooling identities remain in the returned tail for durable accounting, but
    # cannot consume the processing prefix. Callers use the same due predicate.
    ready=[e for e in events if programme_due(e)]
    cooling=[e for e in events if not programme_due(e)]
    ordered=sorted(ready,key=invitation_priority)
    current=[e for e in ordered if e['event_date']>=today().isoformat()]
    past=[e for e in ordered if e['event_date']<today().isoformat()]
    # Reserve a current retry slot across urgency bands. Otherwise continuously
    # arriving imminent invitations can starve an already published programme.
    def fair(e):
        raw=e.get('raw') or {}
        return (raw.get('invitation_checked_at') or raw.get('invitation_queued_at') or e['event_date'],e['id'])
    retries=sorted((e for e in current if programme_pending(e)),key=fair)
    if retries:
        current=[retries[0]]+[e for e in current if e['id']!=retries[0]['id']]
    # Old attempts outrank recent occurrences in the reserved historical lane.
    past_fair=sorted((e for e in past if programme_pending(e)),key=fair)
    if past_fair:
        past=[past_fair[0]]+[e for e in past if e['id']!=past_fair[0]['id']]
    if limit==1:
        pending=sorted((e for e in ready if programme_pending(e)),key=fair)
        ordered=pending+[e for e in ordered if e['id'] not in {x['id'] for x in pending}]
        return ordered+sorted(cooling,key=invitation_priority)
    if current and past and limit>1:
        slots=max(1,limit//5)
        chosen=current[:limit-slots]+past[:slots]
        selected={e['id'] for e in chosen}
        ordered=chosen+[e for e in ordered if e['id'] not in selected]
    return (ordered if current and past and limit>1 else current+past)+sorted(cooling,key=invitation_priority)


def retained_public_events(api,key,events,get):
    """No age horizon for discovered unfinished work or future publication probes."""
    query=('events?select=*&institution=eq.PSP&status=eq.active&or=('
           'raw->>invitation_status.eq.retry,raw->>invitation_status.eq.no_attachment,'
           'raw->>invitation_programme_checked_at.is.null,event_date.gte.'+programme_now().date().isoformat()+')')
    rows=list(events)+get(api,key,query)
    return list({e['id']:e for e in rows}.values())


def enrich_public_events(api, key, events, rules):
    from sync_committee_originals import original_url, replace_items
    eligible=[e for e in events if e.get('event_type') not in {'výbor','podvýbor','komise','plénum'} and e.get('source_url')]
    limit=int(os.getenv('PUBLIC_INVITATION_LIMIT','10'))
    now=programme_now();queued=0;started=time.monotonic();latencies=[]
    for event in eligible:
        if programme_pending(event) and not (event.get('raw') or {}).get('invitation_queued_at'):
            event['raw']={**(event.get('raw') or {}),'invitation_queued_at':(event.get('raw') or {}).get('invitation_checked_at') or now.isoformat()}
            queued+=1
    eligible=invitation_batch(eligible,limit)
    selected=[e for e in eligible if programme_due(e,now)][:limit]
    states={e['id']:e for e in eligible};completed=0;discovered=0
    def save(event):
        states[event['id']]=event
        upsert_changed(api,key,'events',[event])
    for event in selected:
        forget(event['id'],'programme')
        raw=dict(event.get('raw') or {})
        checked=programme_now().isoformat()
        try:
            direct=original_url(event['source_url'])
            web_details=raw.get('invitation_web_details');html_rows=[]
            retained=raw.get('invitation_sources',[])
            html_error=None
            if direct:
                urls=[direct]
            else:
                try:
                    response=source_get(event['source_url'])
                    root=content_root(response.text)
                    lines=root.get_text('\n',strip=True).splitlines()
                    fresh_web=invitation_details(event,lines,event['source_url'],attachment=False)
                    if fresh_web:
                        web_details=fresh_web
                        raw['invitation_web_details']=web_details
                    html_rows=public_programme(lines)
                    if html_rows:
                        raw['invitation_html']={'source_url':event['source_url'],'checked_at':checked,
                            'source_hash':hashlib.sha256(response.text.encode()).hexdigest()}
                    urls=[url for _,url,_ in document_links(response.text,event['source_url'])]
                except Exception as exc:
                    from runtime import DatabaseUnavailable
                    if isinstance(exc,(DatabaseUnavailable,runtime.SourceStageDeferred,DailyStageDeferred)) or not retained:raise
                    record_failure(exc);html_error=failure_reason(exc)
                    urls=[]
                # A failed/unrelated landing page is not an attachment veto.
                # Retain official discoveries even when a later page omits them.
                urls=list(dict.fromkeys(retained+urls))
            raw['invitation_discovery_error']=html_error
            # Persist discovery before bounded processing. Later runs retain the
            # exact official attachment inventory even after the event leaves the window.
            raw['invitation_sources']=list(dict.fromkeys(urls))
            discovered+=len(set(urls)-set(retained))
            raw['invitation_status']='retry'
            previous=[d.get('invitation_details') for d in raw.get('invitation_documents',[])]
            event={**event,**apply_invitation(event,raw,[web_details,*previous]),'raw':raw}
            save(event)
            known={d['url']:d for d in raw.get('invitation_documents',[])}
            urls=sorted(raw['invitation_sources'],key=lambda u:(u in known,known.get(u,{}).get('checked_at',''),u))
            deferred_urls=urls[3:]
            for deferred in deferred_urls:
                saved=known.get(deferred,{})
                observe(event['id'],'programme',deferred,verified=bool(saved.get('checked_at')),published=True,
                        stored=bool(saved),extracted=bool(saved.get('programme_verified')),
                        partial=bool(saved) and not saved.get('programme_verified',False),
                        reason='retained_attachment_evidence' if saved else 'bounded_attachment_budget',
                        repair='existing_public_invitation_retry',checked_at=saved.get('checked_at'))
            urls=urls[:3]
            gathered=[];programmes=[(event['source_url'],html_rows)] if html_rows else [];failures=[];retained_programme=False
            for url in urls:
                cached=known.get(url,{})
                try:
                    fresh=programme_now()-datetime.fromisoformat(cached.get('checked_at','').replace('Z','+00:00'))<timedelta(hours=6)
                except (ValueError,TypeError):
                    fresh=False
                if fresh and cached.get('programme_verified') and cached.get('invitation_details'):
                    retained_programme=True
                    observe(event['id'],'programme',url,verified=True,published=True,stored=True,extracted=True,checked_at=cached['checked_at'])
                    continue
                try:
                    lines,retrieved_url=programme_lines(url)
                except Exception as exc:
                    from runtime import DatabaseUnavailable
                    if isinstance(exc,(DatabaseUnavailable,runtime.SourceStageDeferred,DailyStageDeferred)):raise
                    record_failure(exc);failures.append(url)
                    observe(event['id'],'programme',url,verified=isinstance(exc,ValueError),published=True,
                            extraction_failed=isinstance(exc,ValueError),reason=failure_reason(exc),
                            repair='existing_public_invitation_retry',checked_at=checked)
                    continue
                # Explicit foreign dates are not applied to this occurrence.
                dates=invitation_dates(lines)
                if dates and event['event_date'] not in dates:
                    raise ValueError('Invitation date differs from calendar occurrence')
                rows=public_programme(lines)
                if rows:programmes.append((url,rows))
                gathered.append({'url':url,'retrieved_url':retrieved_url,'text':'\n'.join(lines),'hash':hashlib.sha256('\n'.join(lines).encode()).hexdigest(),'checked_at':checked,'programme_verified':bool(rows),
                                 'invitation_details':invitation_details(event,lines,retrieved_url,attachment=True),**document_info(retrieved_url)})
            for url,rows in programmes:
                replace_items(api,key,{**event,'_programme_complete':False},rules,rows,url)
                observe(event['id'],'programme',url,verified=True,published=True,stored=True,
                        extracted=True,checked_at=checked)
            for doc in gathered:
                if not any(url==doc['url'] for url,_ in programmes):
                    observe(event['id'],'programme',doc['url'],verified=True,published=True,
                            partial=True,reason='readable_attachment_without_verified_programme',
                            repair='manual_programme_review',checked_at=checked)
            if not urls and not html_rows:
                observe(event['id'],'programme',event['source_url'],verified=True,
                        reason='No attachment on observed page; inline programme not verified',checked_at=checked)
            # Never erase earlier successful documents during a partial refresh.
            docs={d['url']:d for d in raw.get('invitation_documents',[])}
            docs.update({d['url']:d for d in gathered})
            raw.update(invitation_checked_at=checked,invitation_status='retry' if html_error or failures or any(u not in known for u in deferred_urls) else 'read' if gathered or html_rows or retained_programme else 'no_attachment',invitation_documents=list(docs.values()))
            if programmes and not failures:
                raw['invitation_programme_checked_at']=checked
            raw['content_completeness']=observations(event['id'])
            from runtime import source_retry_at
            raw['invitation_retry_sources']=[{'url':u,'retry_after':source_retry_at(u)}
                for u in failures+([event['source_url']] if html_error else [])]
            observed_states={r['state'] for r in raw['content_completeness']}
            raw['programme_availability']='COMPLETE' if observed_states=={'COMPLETE'} else 'UNVERIFIED' if observed_states=={'UNVERIFIED'} else 'PARTIAL'
            if html_error and raw['programme_availability']=='COMPLETE':raw['programme_availability']='PARTIAL'
            proofs=[d.get('invitation_details') for d in docs.values()]
            patch={**event,**apply_invitation(event,raw,[web_details,*proofs]),'raw':raw}
            save(patch)
            if programmes and not failures:
                completed+=1
                try:latencies.append(max(0,(programme_now()-datetime.fromisoformat(raw['invitation_queued_at'].replace('Z','+00:00'))).total_seconds()))
                except (ValueError,TypeError,KeyError):pass
        except Exception as exc:
            from runtime import DatabaseUnavailable,SourceStageDeferred
            if isinstance(exc,(DatabaseUnavailable,SourceStageDeferred,DailyStageDeferred)):raise
            record_failure(exc)
            gap=observe(event['id'],'programme',event['source_url'],reason=failure_reason(exc),
                        repair='existing_public_invitation_retry',checked_at=checked)
            # Save attempt for fair rotation, never clear earlier successful fields.
            save({**event,'raw':{**raw,'invitation_checked_at':checked,'invitation_status':'retry','programme_availability':'UNVERIFIED','content_completeness':[gap]}})
            print('WARN public invitation',event['source_url'],type(exc).__name__)
        # All item state is acknowledged; callback exceptions must propagate.
        from runtime import handoff
        handoff()
    selected_ids={e['id'] for e in selected}
    deferred_states={}
    def defer(event):
        states[event['id']]=event
        deferred_states[event['id']]=event
    for event in eligible:
        if event['id'] in selected_ids:continue
        raw=event.get('raw') or {}
        if not programme_due(event,now):
            # Persist a newly admitted identity without erasing its cooldown or
            # claiming an attempt; successful evidence is not downgraded.
            if programme_pending(event):defer(event)
            continue
        gap=observe(event['id'],'programme',event['source_url'],reason='bounded_invitation_budget',
                repair='existing_public_invitation_retry')
        if not raw.get('invitation_programme_checked_at'):
            defer({**event,'raw':{**raw,'invitation_status':'retry',
                'programme_availability':'UNVERIFIED','content_completeness':[gap]}})
    # One owned-column preimage batch and identity catalogue for bookkeeping.
    # Selected source discoveries remain durable immediately above.
    # Identity matching can merge equal public occurrences within one batch.
    # Existing distinct IDs must retain the old per-row bookkeeping semantics.
    rounds=[];occurrences={}
    for event in deferred_states.values():
        occurrence=(event.get('institution') or 'PSP',event.get('event_date'),
                    event.get('event_time'),re.sub(r'\s+',' ',event.get('title','')).strip().casefold())
        turn=occurrences.get(occurrence,0);occurrences[occurrence]=turn+1
        if turn==len(rounds):rounds.append([])
        rounds[turn].append(event)
    for batch in rounds:upsert_changed(api,key,'events',batch)
    pending=[e for e in states.values() if programme_pending(e)]
    ready=[e for e in pending if programme_due(e,now)]
    ages=[]
    for e in ready:
        try:ages.append(max(0,(now-datetime.fromisoformat(e['raw']['invitation_queued_at'].replace('Z','+00:00'))).total_seconds()))
        except (KeyError,ValueError,TypeError):pass
    STATS['public_programmes']={'newly_queued':queued,'newly_discovered_sources':discovered,
        'selected':len(selected),'processed':completed,'waiting':len(pending),'ready':len(ready),
        'retry':sum(e['raw'].get('invitation_status')=='retry' for e in pending),
        'blocked_manual_review':sum(any(x.get('repair')=='manual_programme_review' for x in e['raw'].get('content_completeness',[])) for e in pending),
        'cooldown_or_probe_wait':sum(not programme_due(e,now) for e in pending),
        'oldest_ready_seconds':max(ages,default=None),
        'queue_to_storage_max_seconds':max(latencies,default=None),
        'processing_seconds':round(time.monotonic()-started,3),
        'publication_to_storage_seconds':None,'publication_latency_status':'UNVERIFIED_NO_OFFICIAL_TIMESTAMP'}


def main():
    from runtime import get_all,today
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    start=today()-timedelta(days=int(os.getenv('LOOKBACK_DAYS','3')))
    end=today()+timedelta(days=int(os.getenv('LOOKAHEAD_DAYS','21')))
    events=get_all(api,key,f'events?select=*&institution=eq.PSP&status=eq.active&event_date=gte.{start}&event_date=lte.{end}')
    events=retained_public_events(api,key,events,get_all)
    rules=get_all(api,key,'category_rules?select=name,keywords,enabled&enabled=eq.true')
    enrich_public_events(api,key,events,rules)
