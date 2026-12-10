"""Targeted PSP collection inside the ordinary sync lease and transport."""
from datetime import datetime, timedelta, timezone
from time import monotonic
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
import re
from zipfile import BadZipFile

import requests

import legislative_enrich as pn
import pn_inventory as inventory
import psp_registry
import runtime
import sync_calendar as calendar
import sync_changes
from foundation_source_failure import expected_source_failure


ZIP_MAX_AGE = timedelta(hours=36)
MAX_OBSERVATIONS = 100


def latest_receipt_field(api,key,mode,field):
    response = requests.get(api+'/rest/v1/sync_runs', headers=runtime.headers(key), timeout=15,
        params={'select': f'value:stats->{field}', 'message': 'eq.'+mode,
                f'stats->{field}': 'not.is.null',
                'order': 'id.desc', 'limit': 1})
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError('Invalid short-collection receipt')
    return rows[0]['value'] if rows else {}


def previous_checkpoint(api,key):
    state=latest_receipt_field(api,key,'collect-lite','short_collect').get('checkpoint',{})
    full=latest_receipt_field(api,key,'collect','coverage_checkpoint')
    if not full:return state
    if full.get('plenary_checked_at','')>state.get('plenary_checked_at',''):
        state.update(plenary=full['plenary'],plenary_checked_at=full['plenary_checked_at'])
    checked_at=datetime.fromisoformat(full['finished_at']).timestamp()
    def apply_pending(values,failures):
        for identity,failure in failures.items():
            earlier=values.get(identity,{})
            if earlier.get('last_deferred_at',0)<=failure['last_deferred_at']:
                values[identity]={**failure,'first_deferred_at':min(failure['first_deferred_at'],
                                 earlier.get('first_deferred_at',failure['first_deferred_at']))}

    def stamp(failure):
        return {'first_deferred_at':checked_at,'last_deferred_at':checked_at,**failure}

    apply_pending(state.setdefault('register_pending',{}),
                  {no:stamp(failure) for no,failure in full.get('register_pending',{}).items()})
    apply_pending(state.setdefault('calendar_pending',{}),
                  {day:stamp({'reason':'full_collect_unverified'}) for day in full.get('calendar_pending',[])})
    for kind in ('registers','calendar'):
        values=state.setdefault(kind,{})
        pending=state['register_pending' if kind=='registers' else 'calendar_pending']
        for identity in full[kind]:
            old=values.get(identity,{})
            if old.get('checked_at',0)>=checked_at:continue
            values[identity]={'checked_at':checked_at, **({'events':old.get('events',{})} if kind=='calendar' else {})}
            if pending.get(identity,{}).get('last_deferred_at',0)<=checked_at:
                pending.pop(identity,None)
        # A newer confirmed short check also supersedes an older full failure.
        for identity in list(pending):
            if values.get(identity,{}).get('checked_at',0)>pending[identity].get('last_deferred_at',0):
                pending.pop(identity)
    return state


def attempt(report, source, fetch):
    """Keep independent sources running. Database and ambiguous writes abort."""
    try:
        with runtime.bounded_source_attempts(1):
            return fetch()
    except Exception as exc:
        if not (expected_source_failure(exc) or isinstance(exc, ValueError)):
            raise
        runtime.record_failure(exc)
        report['unverified'][source] = type(exc).__name__
        return None


def recent_archive(snapshot, now):
    try:
        age = now-parsedate_to_datetime(snapshot.get('last_modified') or '')
        return snapshot.get('state') == 'OBSERVED' and timedelta(0) <= age <= ZIP_MAX_AGE
    except (TypeError, ValueError, OverflowError):
        return False


def archive_baseline():
    try:
        response, proof = runtime.cached_source_response(inventory.URL)
        return inventory.parse(response.content), proof['source_hash']
    except (runtime.SourceUnavailable, ValueError, BadZipFile):
        return {}, None


def pn_observation(no, sd, source, now, **details):
    return {'id': f'psp:10:sd:{sd}', 'kind': 'individual_amendment', 'period': 10,
            'print_no': no, 'sd_no': sd, 'detection_source': source,
            'verification': 'registry_observed' if source == 'html_register' else 'export_only',
            'content_analysis': 'not_checked', 'observed_at': now.isoformat(), **details}


def observe_archive(report, snapshot, baseline, now):
    previous_rows, baseline_hash = baseline
    state = report['checkpoint']
    pending=state['archive_pending']
    if not recent_archive(snapshot, now):
        report['unverified']['sd_zip'] = 'stale_or_unavailable'
        return {r['print_no'] for r in pending.values()}
    state['archive_sha256'] = snapshot['sha256']
    if not baseline_hash:
        # A first snapshot or lost cache is an inventory baseline, not news.
        report['sources']['sd_zip'] = 'baseline_only'
        return {r['print_no'] for r in pending.values()}
    changed = [r for sd, r in snapshot['rows'].items() if r != previous_rows.get(sd)]
    changed.sort(key=lambda r: (r['source_timestamp'] or '', int(r['sd_no'])), reverse=True)
    if len(changed) > MAX_OBSERVATIONS:
        report['unverified']['sd_zip_delta'] = 'full_collect_required'
    for row in changed[:MAX_OBSERVATIONS]:
        old = previous_rows.get(row['sd_no'])
        observation = pn_observation(row['print_no'],row['sd_no'],'sd_zip',now,
            source_url=inventory.URL, source_sha256=snapshot['sha256'],
            official_sd_id=row['official_sd_id'], source_edited_at=row['source_timestamp'],
            change_kind='export_row_changed' if old else 'new_to_export')
        # Register evidence may resolve a version difference, but never silently
        # resolves contradictory identities. The ordinary full admission still owns that.
        if old and (old['print_no'],old['official_sd_id']) != (row['print_no'],row['official_sd_id']):
            observation['verification'] = 'identity_conflict'
            observation['previous_print_no'] = old['print_no']
        if row['sd_no'] not in pending and len(pending)>=MAX_OBSERVATIONS:
            report['unverified']['archive_pending']='full_collect_required'
            continue
        earlier=pending.get(row['sd_no'],{})
        if earlier.get('verification')=='identity_conflict' or earlier and earlier['print_no']!=row['print_no']:
            observation['verification']='identity_conflict'
        for field in ('observed_at','attempted_at'):
            if field in earlier:observation[field]=earlier[field]
        pending[row['sd_no']] = observation
        report['pn_observations'].append(observation)
    return {r['print_no'] for r in state['archive_pending'].values()}


def register_url(no):
    return f'{pn.PN_INDEX}?o=10&ct={no}'


def read_register(no):
    html = pn.fetch(register_url(no))
    heading = pn.content_root(html).find('h1')
    title = pn.clean(heading.get_text(' ',strip=True)).casefold() if heading else ''
    if not re.search(r'písemné pozměňovací návrhy k sněmovnímu tisku\s+'+no+r'(?![\d/])',title):
        raise ValueError('Registry heading does not bind to requested print')
    return html


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def print_preimages(api,key,no):
    return {r['id']:r for r in pn.get(api,key,'amendments?select='+pn.PN_STATE+
                                     '&institution=eq.PSP&print_no=eq.'+no)}


def collect_register(api,key,no,now,report,html):
    state = report['checkpoint']
    checksum = digest(html)
    changed=checksum != state['registers'].get(no,{}).get('sha256')
    waiting=state['archive_pending']
    seen=set()
    if changed or any(p['print_no']==no for p in waiting.values()):
        # An already acknowledged identical page can corroborate an export
        # arrival without re-reading or rewriting the legacy table.
        existing = print_preimages(api,key,no) if changed else {}
        _, rows = pn.parse_print(no,'',existing,amendment_only=True,html=html)
        if changed:
            for row in rows:row['updated_at'] = now.isoformat()
            # The existing discovery writer preserves content fields.
            pn.upsert(api,key,'amendments',rows)
        for row in rows:
            sd = row['amendment_no']
            seen.add(sd)
            pending = waiting.get(sd,{})
            match = pending.get('print_no') == no and pending.get('verification') in {'export_only','registry_observed'}
            fresh = changed and row['id'] not in existing and not pending
            if fresh or match:
                verified=pn_observation(no,sd,'html_register',now,source_url=register_url(no),
                    source_sha256=checksum,registry_reported_at=row.get('submitted_at'))
                if fresh or pending['verification']=='export_only':
                    report['pn_observations'].append(verified)
                if pending or len(waiting)<MAX_OBSERVATIONS:
                    waiting[sd]={**verified, 'registry_observed_at':pending.get('registry_observed_at',now.isoformat()),
                                 **{k:pending[k] for k in ('observed_at','attempted_at') if k in pending}}
                else:
                    report['unverified']['archive_pending']='full_collect_required'
        comparison=inventory.confirm_html(no,rows)
        if comparison and (comparison['zip_only'] or comparison['identity_conflicts']):
            report['unverified']['PN:'+no]='export_registry_mismatch'
    if any(p['print_no']==no and (sd not in seen or p['verification']=='identity_conflict') for sd,p in waiting.items()):
        report['unverified']['PN:'+no]='export_registry_mismatch'
    state['registers'][no]={**state['registers'].get(no,{}),'sha256':checksum}
    if 'PN:'+no in report['unverified']:
        return False
    inventory.confirm_register(no)
    state['registers'][no] = {'sha256':checksum,'checked_at':now.timestamp()}
    report['registers_verified'].append(no)
    return True


def verify_calendar(api,key,day,now,report,html):
    state = report['checkpoint']
    rows = calendar.parse_day(day,html=html)
    checksum = digest(html)
    identity = day.isoformat()
    prior=state['calendar'].get(identity,{})
    if checksum != prior.get('sha256'):
        calendar.save_events(rows,now.isoformat())  # shared alias reconciliation and CAS
        events={r['id']:[r.get('event_time'),r.get('status')] for r in rows}
        before=prior.get('events',{})
        report['calendar_changes'][identity]={'added':sorted(events.keys()-before.keys()),
            'changed':sorted(i for i in events.keys()&before.keys() if events[i]!=before[i]),
            # Absence on a validated page is an observation, not a cancellation.
            'no_longer_listed':sorted(before.keys()-events.keys())}
    else:
        events=prior.get('events',{})
    state['calendar'][identity] = {'sha256':checksum,'checked_at':now.timestamp(),'events':events}
    report['days_verified'].append(identity)


def check_calendar(api,key,day,now,report):
    identity=day.isoformat()
    source='calendar:'+identity
    report['calendar_plan'].append(identity)
    pending=report['checkpoint']['calendar_pending']
    # A validated page remains pending until its changes have been acknowledged.
    defer(pending,identity,'calendar_confirmation_pending',now)
    def checked_page():
        html=calendar.fetch(calendar.day_url(day))
        calendar.validate_calendar(html,day)
        return html
    html=attempt(report,source,checked_page)
    if html is not None:
        verify_calendar(api,key,day,now,report,html)
        pending.pop(identity,None)
    else:
        defer(pending,identity,report['unverified'][source],now)


def defer(pending,identity,reason,now):
    observed=now.timestamp()
    pending[identity]={'reason':reason,'last_deferred_at':observed,
                       'first_deferred_at':pending.get(identity,{}).get('first_deferred_at',observed)}


def check_register(api,key,no,now,report,pending):
    html=attempt(report,'PN:'+no,lambda:read_register(no))
    if html is not None and collect_register(api,key,no,now,report,html):
        pending.pop(no,None)
        return True
    defer(pending,no,'short_collect_deferred',now)
    return html is not None


def choose_registers(central, active, closed, signals, pending, state, now):
    def checked(no):
        return state.get(no,{}).get('checked_at',0)
    eligible=(central | active | signals | set(pending)) - (closed-signals)
    # A previously confirmed unchanged register only returns when due or newer evidence arrives.
    due={n for n in eligible if n in signals or n in pending or now-checked(n)>=86400}
    ordered=inventory.scheduled_prints(due,signals & due,checked,
        pending={n:v for n,v in pending.items() if n in due},current=active & due,routine_limit=2)
    signalled=next((no for no in ordered[1:] if no in signals),None)
    if signalled is not None:return [ordered[0],signalled]
    return ordered[:2]


def choose_days(local, state, changed, weekly_today=(), pending=None):
    today=local.date()
    now_time=local.strftime('%H:%M')
    known=state.get(today.isoformat(),{}).get('events',{}).values()
    upcoming_today=any(at and at>=now_time and status!='cancelled'
                       for at,status in [*known,*weekly_today])
    near=today+timedelta(days=int(local.hour>=18 and not upcoming_today))
    horizon=[today+timedelta(days=i) for i in range(22)]
    pending=pending or {}
    secondary=min((d for d in horizon if d!=near),key=lambda d:(
        d.isoformat() not in pending,d not in changed,
        pending.get(d.isoformat(),{}).get('first_deferred_at',state.get(d.isoformat(),{}).get('checked_at',0)),d))
    return near,secondary


def collect_plenary(api,key,local,report,*,feed_reserve=0):
    from plenary_live import poll, relevant_meetings
    from foundation_worker import Store
    from plenary_live import publish, vote_revisions
    from run_sync import rpc
    from time import monotonic

    live=report['checkpoint'].setdefault('plenary',{})
    today=local.date()
    rows=runtime.get_all(api,key,'events?select=id,event_date,event_time,status&institution=eq.PSP'
        '&event_type=eq.pl%C3%A9num&status=eq.active&event_date=gte.'+(today-timedelta(days=3)).isoformat()+
        '&event_date=lte.'+today.isoformat()+'&limit=30',count_scoped=True)
    live['meetings']=relevant_meetings([{**r,'_local_time':local.strftime('%H:%M')} for r in rows],
                                       today,live.get('meetings',{}))
    if not live['meetings'] and not live.get('points'):return False
    live['turn']=(live.get('turn',0)+1)%3
    report['checkpoint']['plenary_checked_at']=local.astimezone(timezone.utc).isoformat()
    if live['turn']==0:return False

    current={'requests':0,'published':0,'pending':{}}
    report['plenary']=current
    store=Store(lambda name,payload:rpc(api,key,name,payload),
                lambda query:runtime.get_all(api,key,query,count_scoped=True),'psp_apply_processing_v2')
    def fetch(url):
        runtime.check_stage_source(13+feed_reserve)
        with runtime.bounded_source_attempts(1):
            response=runtime.source_get(url,timeout=(4,9))
            response.raise_for_status()
            return response
    def save(point,rows):
        budget=runtime._daily_budget
        reserve=(sum(budget.active_write_timeout) if budget and budget.active_write_timeout else 60)+6
        deadline=runtime._stage_deadline
        if (budget and budget.active_seconds-(monotonic()-budget.started)<=reserve
                or deadline is not None and deadline-monotonic()<=reserve+feed_reserve):
            return False
        return publish(store,point,rows)
    from foundation_identity import case_id
    from interpretation_refresh import CONTENT_HOLD_PN
    def known_amendments(point):
        return {r['sd_no'] for r in store.read('psp_amendments?select=id,sd_no&case_id=eq.'+case_id(10,point['print_no']))
                if r['id'] not in CONTENT_HOLD_PN}
    poll(live,today=today,now=local.isoformat(),fetch=fetch,save=save,report=current,
         known_amendments=known_amendments,revisions=lambda *args:vote_revisions(store,*args))
    for identity,reason in current['pending'].items():
        report['unverified']['plenary:'+identity]=reason
    if current['published'] and not report.get('feed'):
        report['feed']={'status':'SCOPED','canonical_plenary_events':current['published']}
    return True


def publication_reference(identity):
    match=re.fullmatch(r'psp:10:print:([1-9]\d*)/(\d+)',identity)
    return (match[1],match[1]+'/'+match[2]) if match else None


def choose_handoff(state,active):
    from foundation_worker import BLOCKED_DAILY_PN, STOPPED_DISCOVERY_CASES
    from interpretation_refresh import CONTENT_HOLD_PN
    waiting=[]
    for sd,item in state['archive_pending'].items():
        if (item['verification'] in {'export_only','registry_observed'}
                and 'psp:10:sd:'+sd not in BLOCKED_DAILY_PN|CONTENT_HOLD_PN
                and 'psp:10:print:'+item['print_no'] not in STOPPED_DISCOVERY_CASES):
            waiting.append(('pn',sd,item['print_no'],item))
    for identity,item in state['publication_pending'].items():
        if (ref:=publication_reference(identity)) and 'psp:10:print:'+ref[0] not in STOPPED_DISCOVERY_CASES:
            waiting.append(('rss',identity,ref[0],item))
    if not waiting:
        return None
    turn=(state.get('handoff_turn',0)+1)%3
    state['handoff_turn']=turn
    def order(entry):
        kind,key,no,item=entry
        first=datetime.fromisoformat(item.get('first_seen_at') or item.get('observed_at') or item['published_at']).timestamp()
        priority=(no not in active,kind!='pn') if turn else ()
        return (*priority,item.get('attempted_at',0),first,key)
    return min(waiting,key=order)


def perform_handoff(api,key,selection,now,report,pending):
    kind,identity,no,item=selection
    state=report['checkpoint']
    report['unverified']['handoff:'+identity]='foundation_confirmation_pending'
    report['handoff_selected']=identity
    item['attempted_at']=now.timestamp()
    if kind=='pn':
        if not check_register(api,key,no,now,report,pending):
            return
        from sync_foundation import continue_pn
        if state['archive_pending'][identity]['verification']!='registry_observed':
            return
        target='psp:10:sd:'+identity
        result=continue_pn(api,key,{'confirmed_registers':[no]},runtime._stage_deadline or monotonic()+60,
                           admission_only=True,targets={target})
        if target not in result.get('confirmed_amendments',[]):
            return
        state['archive_pending'].pop(identity)
        confirmed=[target]
    else:
        from short_handoff import admit_publications,publication_store,publication_heading
        url=f'{pn.PSP}/sqw/historie.sqw?o=10&t={no}'
        def history():
            response=runtime.source_get(url,timeout=runtime.source_timeout(url,read=12))
            response.raise_for_status()
            publication_heading(response.text,no)
            return response
        response=attempt(report,'history:'+no,history)
        if response is None:
            return
        group={ref[1]:(key_,row) for key_,row in state['publication_pending'].items()
               if (ref:=publication_reference(key_)) and ref[0]==no}
        refs=admit_publications(publication_store(api,key),no,response,{ref:row for ref,(_,row) in group.items()},now.isoformat())
        confirmed=[group[ref][0] for ref in sorted(refs)]
        for key_ in confirmed:
            state['publication_pending'].pop(key_)
        if len(confirmed)==len(group):
            state['history_due'].pop(no,None)
        if not confirmed:
            return
    report['canonical_handoff']=confirmed
    if kind=='pn' or identity in confirmed:
        report['unverified'].pop('handoff:'+identity,None)


def main():
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    now=datetime.now(timezone.utc)
    local=now.astimezone(psp_registry.PRAGUE)
    today=local.date()
    state=previous_checkpoint(api,key)
    for field in ('registers','calendar','calendar_pending','rss_seen','history_due','feed_due','archive_pending','week_days'):
        state.setdefault(field,{})
    if 'publication_pending' not in state:
        state['publication_pending']={identity:{'published_at':at}
            for identity,at in state['rss_seen'].items()
            if (ref:=publication_reference(identity)) and ref[0] in state['history_due']}
    # One report, under the existing bounded pipeline and confirmed receipt.
    report={'checkpoint':state,'scope':'selected_only','complete':False,'sources':{},'unverified':{},
            'pn_observations':[],'registers_verified':[],'days_verified':[],'calendar_changes':{},
            'calendar_plan':[]}
    runtime.STATS['short_collect']=report

    def rss_rows():
        rows=inventory.rss_documents(runtime.source_get(inventory.PRINT_RSS_URL).content,now)
        if rows is None:raise ValueError('Invalid PSP RSS')
        return rows

    publications=attempt(report,'print_rss',rss_rows)
    report['sources']['print_rss']='verified' if publications is not None else 'unverified'
    history_due=state['history_due']
    for row in publications or ():
        no,suffix=row['print_no'],row['suffix']
        identity=f'psp:10:print:{no}/{suffix}' if suffix is not None else f'psp:10:print:{no}'
        if row['published_at'] <= state['rss_seen'].get(identity,''):continue
        state['rss_seen'][identity]=row['published_at']
        if suffix is not None:
            history_due[no]=max(row['published_at'],history_due.get(no,''))
            previous=state['publication_pending'].get(identity,{})
            state['publication_pending'][identity]={**previous,'kind':row['kind'],'title':row.get('title'),
                'first_seen_at':previous.get('first_seen_at',row['published_at']),'published_at':row['published_at']}
        if row['kind']=='amendment_summary':
            report['pn_observations'].append({**row,'id':identity,'period':10,'detection_source':'print_rss',
                'verification':'print_publication','content_analysis':'not_applicable','observed_at':now.isoformat()})
    cutoff=(now-timedelta(days=7)).isoformat()
    state['rss_seen']={i:t for i,t in state['rss_seen'].items() if t>=cutoff}

    baseline=archive_baseline()
    snapshot=attempt(report,'sd_zip',inventory.load) or {}
    report['sources']['sd_zip']=snapshot.get('state','unverified').lower()
    zip_signals=observe_archive(report,snapshot,baseline,now)
    central=attempt(report,'central_registry',pn.discover_central_amendment_prints)
    report['sources']['central_registry']='verified' if central is not None else 'unverified'
    if central is None:central=pn.stale_central_amendment_prints()[0]

    week_url=next(calendar.weeks(today,today))
    week=attempt(report,'weekly_calendar',lambda:calendar.fetch(week_url))
    report['sources']['weekly_calendar']='observed' if week is not None else 'unverified'
    changed_days=set()
    weekly_today=[]
    if week is not None:
        by_day={}
        for row in calendar.parse(week,week_url,today,today+timedelta(days=6)):
            raw=row.get('raw') or {}
            by_day.setdefault(row['event_date'],[]).append((row['id'],row['event_time'],row['status'],raw.get('calendar_text')))
            if row['event_date']==today.isoformat():
                weekly_today.append((row['event_time'],row['status']))
        hashes={d:digest(json.dumps(sorted(items,key=lambda item:item[0]))) for d,items in by_day.items()}
        changed_days={datetime.fromisoformat(d).date() for d in hashes.keys()|state['week_days'].keys()
                      if hashes.get(d)!=state['week_days'].get(d) and d>=today.isoformat()}
        state['week_days']=hashes

    process=psp_registry.cached_process_snapshot()
    active,closed,_=inventory.process_priorities(process,now)
    pending=inventory.pending_registers()
    # A missing cache cannot erase receipt evidence.
    pending={**pending,**state.get('register_pending',{})}
    signals={n for n in zip_signals if any(p['print_no']==n and
        datetime.fromisoformat(p['observed_at']).timestamp()>state['registers'].get(n,{}).get('checked_at',0)
        for p in state['archive_pending'].values())}
    handoff=choose_handoff(state,active)
    registers=choose_registers(central,active,closed,signals,pending,state['registers'],now.timestamp())
    if handoff:
        kind,_,no,_=handoff
        routine=next((x for x in registers if kind!='pn' or x!=no),None)
        registers=([no] if kind=='pn' else [])+([routine] if routine else [])
    report['register_plan']=registers
    near,secondary=choose_days(local,state['calendar'],changed_days,weekly_today,state['calendar_pending'])
    state['register_pending']=pending
    for no in registers:
        if no not in pending:defer(pending,no,'short_collect_deferred',now)
    if handoff:
        perform_handoff(api,key,handoff,now,report,pending)
    elif registers:
        check_register(api,key,registers[0],now,report,pending)
    check_calendar(api,key,near,now,report)
    plenary=collect_plenary(api,key,local,report)
    if plenary:
        day=secondary.isoformat()
        report['calendar_plan'].append(day)
        defer(state['calendar_pending'],day,'plenary_priority',now)
    else:
        for no in (registers[1:] if not handoff or handoff[0]=='pn' else registers):
            check_register(api,key,no,now,report,pending)
        check_calendar(api,key,secondary,now,report)
    if state['feed_due']:
        no=min(state['feed_due'],key=state['feed_due'].get)
        report['feed']=sync_changes.main(print_nos={no})['feed']
        if report['feed'].get('status') in {'COMPLETE','SCOPED'}:
            state['feed_due'].pop(no)
    state['calendar']={d:v for d,v in state['calendar'].items() if d>=today.isoformat()}
    state['calendar_pending']={d:v for d,v in state['calendar_pending'].items() if d>=today.isoformat()}
    if report.get('canonical_handoff') and not report.get('feed'):
        report['feed']={'status':'SCOPED','canonical_handoff':report['canonical_handoff']}
    def coverage(planned,verified):
        return {'scope':'selected_only','complete':False,'plan_complete':set(planned)==set(verified),
                'selected':planned,'verified':verified,'unverified':sorted(set(planned)-set(verified))}
    return {'feed':report.get('feed',{'status':'NOT_REQUESTED'}),
            'pn_register_coverage':coverage(registers,report['registers_verified']),
            'calendar_coverage':coverage(report['calendar_plan'],report['days_verified']),
            'entities_deferred_unverified':len(report['unverified'])+report.get('plenary',{}).get('unfinished',0)}
