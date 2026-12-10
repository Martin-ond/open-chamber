"""Read the current meeting's official changes within the existing short slot."""
import re
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urldefrag, urljoin, urlsplit

from foundation_content import PARSER, clean, event
from foundation_events import transcript_votes
from foundation_identity import case_id, canonical_source_url, stable_key
from foundation_store import REGISTRY_SCOPE, FoundationStore, source_row
from foundation_worker import Store, job, link
from source_html import content_root
from sync_calendar import pdate

BASE = 'https://www.psp.cz'
PERIOD = 10
STENO = '/eknih/2025ps/stenprot/'
HORIZON = 3
MAX_POINTS = 100
READINGS = {
    '1': 'První čtení',
    '2': 'Druhé čtení',
    '3': 'Třetí čtení',
}


def official(url, path):
    return url.scheme == 'https' and url.netloc in {'www.psp.cz', 'public.psp.cz', 'psp.cz'} and url.path == path


def relevant_meetings(rows, today, previous):
    meetings = dict(previous)
    for row in rows:
        day, stamp, identity = row.get('event_date'), row.get('event_time'), row.get('id', '')
        match = re.fullmatch(r'psp:plenary:10:([1-9]\d*)', identity)
        if not match or row.get('status') != 'active' or not day:
            continue
        if not (today - timedelta(days=HORIZON)).isoformat() <= day <= today.isoformat():
            continue
        if day == today.isoformat() and stamp and stamp[:5] > row['_local_time']:
            continue
        no = match[1]
        entry = meetings.setdefault(no, {})
        entry['calendar_day'] = max(entry.get('calendar_day', ''), day)
    lower = (today - timedelta(days=HORIZON)).isoformat()
    return {no: row for no, row in meetings.items()
            if re.fullmatch(r'[1-9]\d{0,3}', no) and row['calendar_day'] >= lower}


def meeting_path(no):
    return f'{STENO}{int(no):03d}schuz/'


def print_reference(block, url):
    numbers = set()
    for a in block.select('a[href]'):
        p = urlsplit(urljoin(url, a['href']))
        q = {k.lower(): values for k,values in parse_qs(p.query).items()}
        if official(p, '/sqw/historie.sqw') and q.get('o') == ['10']:
            number = q.get('t', [''])[0]
            if re.fullmatch(r'[1-9]\d*', number):
                numbers.add(number)
    return next(iter(numbers)) if len(numbers) == 1 else None


def day_from(text):
    if not re.search(r'\b20\d\d\b', text):
        return None
    return pdate(text)


def transcript_index(html, no, since, today):
    from reconcile import plenary_reading
    path = meeting_path(no)
    url = BASE + path + 'index.htm'
    root = content_root(html)
    if not any(re.search(rf'(?<!\d){no}\.\s*schůze\b', clean(h.get_text(' ', strip=True)), re.I)
               for h in root.select('h1,h2,h3,b')):
        raise ValueError('Unverified transcript meeting identity')
    points = {}
    for heading in root.select('b'):
        number = print_reference(heading, url)
        quote = clean(heading.get_text(' ', strip=True))
        if not number or not re.match(r'\d+\.', quote):
            continue
        reading = plenary_reading(quote)
        for node in heading.find_all_next(['b', 'a']):
            if node.name == 'b' and re.match(r'\d+\.', clean(node.get_text(' ', strip=True))):
                break
            if node.name != 'a' or not node.get('href'):
                continue
            text = clean(node.get_text(' ', strip=True))
            if not re.match(r'Projednávání\b', text, re.I):
                continue
            tail=node.next_sibling
            day=day_from(text) or (day_from(str(tail)) if isinstance(tail,str) else None)
            target = urlsplit(urljoin(url, node['href']))
            if not (day and since <= day <= today and
                    re.fullmatch(re.escape(path)+re.escape(no)+r'-\d+\.html', target.path)
                    and official(target, target.path) and re.fullmatch(r'q\d+', target.fragment) and not target.query):
                continue
            key = canonical_source_url(target.geturl())
            item = {'print_no': number, 'day': day.isoformat(), 'reading': reading,
                    'heading': quote[:1400], 'url': key, 'index': url}
            if key in points and points[key] != item:
                raise ValueError('Conflicting print at official transcript anchor')
            points[key] = item
    return points


def vote_index(html, no):
    path = '/sqw/hlasy.sqw'
    url = f'{BASE}/sqw/phlasa.sqw?o={PERIOD}&s={no}'
    root = content_root(html)
    if not re.search(rf'(?<!\d){no}\.\s*schůz', clean(root.get_text(' ', strip=True))[:2500], re.I):
        raise ValueError('Unverified vote list meeting identity')
    from foundation_events import date_in
    votes={}
    for row in root.select('tr'):
        cells=row.find_all('td',recursive=False)
        if len(cells)!=6:continue
        values=[clean(cell.get_text(' ',strip=True)) for cell in cells]
        if values[0]!=no or not values[1].isdigit():continue
        a=cells[1].find('a',href=True)
        if not a:continue
        p=urlsplit(urljoin(url,a['href']));q={k.lower():v for k,v in parse_qs(p.query).items()}
        identity=q.get('g',[''])[0]
        if not official(p,path) or not re.fullmatch(r'[1-9]\d*',identity):continue
        outcome={'Přijato':'adopted','Nepřijato':'rejected','Zamítnuto':'rejected',
                 'Zmatečné hlasování':'invalid_vote','Zrušeno':'invalid_vote','Zmatečné':'invalid_vote'}.get(values[5])
        occurred=date_in(values[4])
        if not outcome or not occurred:continue
        entry={'meeting_no':int(no),'vote_no':int(values[1]),'outcome':outcome,'occurred_on':occurred,
               'list_url':url,'vote_url':canonical_source_url(p.geturl()),'source_label':values[5]}
        key='vote:'+identity
        if key in votes and votes[key]!=entry:raise ValueError('Conflicting official vote list')
        votes[key]=entry
    return votes


def vote_signature(row):
    meta=row['metadata']
    subjects=sorted({(str(link.get('sd_no') or ''),str(link.get('procedure_step') or ''),bool(link.get('group_vote')))
                     for link in meta.get('amendment_links',[])})
    return stable_key('plenary-vote-evidence',str(meta.get('vote_no')),str(meta.get('yes')),str(meta.get('no')),
                      meta.get('outcome','unverified'),subjects,
                      *(['whole-bill'] if is_final_bill_vote(meta) else []))


def prior_vote_evidence(meta):
    evidence=meta.get('evidence') or {}
    history=list(evidence.get('prior_vote_evidence',[]))
    prior={key:meta.get(key) for key in ('outcome','yes','no','summary','vote_result','amendment_links')}
    prior['evidence']={key:value for key,value in evidence.items() if key!='prior_vote_evidence'}
    if prior not in history:history.append(prior)
    return history


def corroborate_vote(candidate, catalog, sha):
    """The list confirms the recorded result. Vote detail is required for PN attribution."""
    meta=candidate['metadata']
    if (not catalog or meta.get('amendment_links') or
        candidate['occurred_on']!=catalog['occurred_on'] or
        any(meta.get(key)!=catalog[key] for key in ('meeting_no','vote_no','outcome'))):
        return None
    if is_final_bill_vote(meta):
        return None  # Whole-bill totals come from the individual official result.
    summary,_=vote_description(meta,catalog['outcome'])
    return {**candidate,'metadata':{**meta,'summary':summary,'amendment_link_state':'unverified',
        'evidence':{**meta['evidence'],'vote_list_url':catalog['list_url'],'vote_list_sha256':sha,
                    'confirmed_list_outcome':catalog['outcome']}}}


def proceeding(point, now):
    phase = READINGS.get(point['reading'])
    row = event(PERIOD, point['url'], 'plenary_proceeding', now,
                body_id='PSP', body_name='Plénum PSP', on=point['day'],
                evidence={'source_url':point['index'], 'debate_url':point['url'], 'quote':point['heading']})
    row['first_detected_at']=point.get('discovered',now)
    row['metadata']['summary'] = 'Projednávání v plénu'+(' · '+phase.lower() if phase else '')
    return row


def point_material(html, point):
    """Only material within this actual day/point, never adjacent proceedings."""
    root = content_root(html)
    h = root.find('h1')
    day = day_from(clean(h.get_text(' ', strip=True))) if h else None
    if not day or day.isoformat() != point['day']:
        raise ValueError('Transcript day is not yet verified')
    nodes = root.find_all(id=urlsplit(point['url']).fragment)
    if len(nodes) != 1:
        raise ValueError('Transcript point is not yet available')
    scoped = []
    for node in nodes[0].next_siblings:
        if getattr(node,'name',None) == 'a' and re.fullmatch(r'q\d+', node.get('id', '')):
            break
        if getattr(node,'name',None):
            scoped.append(node)
    headings = [n for n in scoped if n.name == 'b' and re.match(r'\d+\.', clean(n.get_text(' ', strip=True)))]
    if len(headings) != 1 or print_reference(headings[0],point['url']) != point['print_no']:
        raise ValueError('Unverified actual print/point')
    path = urlsplit(point['url']).path.rsplit('/',1)[0] + '/'
    aggregates = set()
    for n in scoped:
        for a in ([n] if n.name == 'a' else n.select('a.bqbs[href]')):
            if 'bqbs' not in a.get('class',[]) or not a.get('href'):
                continue
            target=urlsplit(urljoin(point['url'],a['href']))
            if (official(target,target.path) and re.fullmatch(re.escape(path)+r'bqbs/b\d{8}\.htm',target.path)
                    and not target.query and not target.fragment):
                aggregates.add(target.geturl())
    return sorted(aggregates)


def transcript_annulments(root, votes, url, catalog):
    """Recognize the chair's explicit annulment and an exact official vote number."""
    paragraphs=root.select('p')
    observed={v['metadata']['official_id']:v['metadata']['vote_no'] for v in votes}
    numbers={}
    for key,entry in catalog.items():numbers.setdefault(entry['vote_no'],[]).append((key,entry))
    by_number={n:items[0] for n,items in numbers.items() if len(items)==1}
    votes_at={}
    for i,paragraph in enumerate(paragraphs):
        for a in paragraph.select('a[href]'):
            p=urlsplit(urljoin(url,a['href']));q={k.lower():v for k,v in parse_qs(p.query).items()}
            key='vote:'+q.get('g',[''])[0]
            if official(p,'/sqw/hlasy.sqw') and key in observed and observed[key] is not None:
                votes_at[i]=observed[key]
    chair=False
    changes={}
    for i,paragraph in enumerate(paragraphs):
        quoted=clean(paragraph.get_text(' ',strip=True))
        speaker=paragraph.find(['b','strong'])
        if speaker and paragraph.find('a',href=re.compile(r'/sqw/detail\.sqw\?',re.I)):
            chair=bool(re.match(r'^(?:místopředsedkyně|místopředseda|předsedkyně|předseda) PSP\b',speaker.get_text(' ',strip=True),re.I))
        if not chair:continue
        numbered=re.search(r'(?:prohlašuji|označuji) hlasování (?:číslo|č\.)\s*(\d+) za zmatečné',quoted,re.I)
        explicit=re.search(r'vyhlašuji zmatečné hlasování',quoted,re.I)
        if not numbered and not explicit:continue
        number=int(numbered[1]) if numbered else None
        before=next(((j,n) for j,n in reversed(list(votes_at.items())) if j<i),None)
        after=next(((j,n) for j,n in votes_at.items() if j>i),None)
        if number is None and before and after and after[1]-before[1]==2 and after[0]-before[0]<=20:
            text=lambda start,end:' '.join(p.get_text(' ',strip=True) for p in paragraphs[start:end])
            if re.search(r'zahajuji hlasování',text(before[0]+1,i),re.I) and re.search(r'zahajuji hlasování',text(i+1,after[0]),re.I):
                number=before[1]+1
        if number not in by_number:continue
        key,entry=by_number[number]
        changes[key]={**entry,'outcome':'invalid_vote','transcript_url':url,'transcript_quote':quoted[:1200]}
    return changes


def decisions(html, point, url, now, known_sd=(), *, vote_catalog=None, annulments=None):
    """Require the actual item heading and date before reusing vote extraction."""
    root = content_root(html)
    def heading_matches(node):
        value=clean(node.get_text(' ',strip=True))
        if not re.match(r'\d+\.',value):return False
        identity=print_reference(node,url)
        if identity:return identity==point['print_no']
        normalize=lambda text:re.sub(r'\W','',text).casefold()
        return normalize(value)==normalize(point['heading']) and bool(re.search(
            r'/sněmovní\s+tisk\s+'+re.escape(point['print_no'])+r'\s*/',value,re.I))
    headings = [h for h in root.select('b,h2,h3') if heading_matches(h)]
    h = root.find('h1') or root.select_one('.document-nav .date')
    day = day_from(clean(h.get_text(' ',strip=True))) if h else None
    if len(headings)!=1 or not day or day.isoformat()!=point['day']:
        raise ValueError('Transcript attachment has a different date or subject')
    case = {'id':case_id(PERIOD,point['print_no']), 'period':PERIOD, 'print_no':point['print_no']}
    # Some archives use bold for the formal title; the shared parser requires
    # a formal heading to establish scope. Only the exact validated heading is promoted.
    if headings[0].name == 'b':
        headings[0].name = 'h2'
    scoped = str(root)
    votes = [r for r in transcript_votes(scoped,case,url,now,point['day'],known_sd=known_sd)
             if r['metadata']['case_link']['state']=='verified']
    for vote in votes:
        meta=vote['metadata']
        if (meta['outcome']=='unverified' and is_final_bill_vote(meta) and re.search(
                r'\bs návrhem zákona byl vysloven souhlas\b',meta['case_link']['result_quote'],re.I)):
            meta['outcome']='adopted'
    if annulments is not None:
        annulments.update(transcript_annulments(root,votes,url,vote_catalog or {}))
    rows = []
    acts = (
        ('opened',r'\b(?:otevírám|zahajuji) (?:obecnou|podrobnou) rozpravu\b','Zahájena rozprava'),
        ('interrupted',r'\bpřerušuji (?:projednávání (?:tohoto )?bodu|(?:obecnou |podrobnou )?rozpravu)\b','Projednávání přerušeno'),
        ('closed',r'\b(?:končím|ukončuji) projednávání (?:tohoto )?bodu\b','Projednávání bodu ukončeno'),
    )
    for paragraph in root.select('p'):
        quote = clean(paragraph.get_text(' ',strip=True))
        # Chair's procedural act only. A speaker's prospective proposal is not an event.
        chair = paragraph.find(['b','strong'])
        if not chair or not re.match(r'^(?:místopředsedkyně|místopředseda|předsedkyně|předseda) PSP\b',
                                     clean(chair.get_text(' ',strip=True)),re.I):
            continue
        for code,pattern,label in acts:
            if re.search(pattern,quote,re.I):
                anchor = paragraph.find_previous('a',id=re.compile(r'^r\d+$'))
                key = stable_key('plenary-action',point['url'],url,anchor.get('id') if anchor else quote,code)
                row = event(PERIOD,key,'plenary_proceeding',now,body_id='PSP',body_name='Plénum PSP',
                            on=point['day'],evidence={'source_url':url,'debate_url':point['url'],'quote':quote[:1400]})
                row['metadata']['summary']=label
                rows.append(row)
    return rows,votes


def publish(store, point, rows):
    """Reuse the existing discovery, claim and atomic processing RPCs."""
    identity = case_id(PERIOD, point['print_no'])
    if store.read('psp_cases?select=id&id=eq.'+identity+'&limit=1') != [{'id':identity}]:
        return False
    rows = list({row['id']: row for row in rows}.values())
    if not rows:
        return True
    voted = [row for row in rows if row['change_type']=='vote']
    if voted:
        ids = ','.join(v['id'] for v in voted)
        for old in store.read('psp_event_cases?select=event_id,case_id&event_id=in.('+ids+')'):
            if old['case_id'] != identity:
                return False
        prior={r['id']:r.get('metadata',{}) for r in store.read('psp_parliamentary_events?select=id,metadata&id=in.('+ids+')')}
        accepted=[]
        for row in rows:
            before=prior.get(row['id'],{})
            revision=before.get('live_vote_revision')
            incoming=row['metadata']
            if revision and not incoming.get('live_vote_revision'):
                if revision['outcome']=='invalid_vote' or incoming.get('outcome')!=revision['outcome']:
                    continue
                if not incoming.get('vote_result'):
                    continue
                incoming['evidence']={**incoming['evidence'],'vote_revision':revision,
                    'prior_vote_evidence':before.get('evidence',{}).get('prior_vote_evidence',[])}
            old_counts=before.get('vote_result') or before
            if (incoming.get('vote_result') and all(isinstance(old_counts.get(k),int) for k in ('yes','no'))
                    and any(old_counts[k]!=incoming['vote_result'].get(k) for k in ('yes','no'))):
                verified=incoming['vote_result']
                witness={k:verified[k] for k in ('vote_no','meeting_no','outcome','yes','no')}
                witness['vote_url']=incoming['vote_url']
                incoming['live_vote_revision']=witness
                incoming['evidence']={**incoming['evidence'],'vote_revision':witness,
                    'prior_vote_evidence':prior_vote_evidence(before)}
            accepted.append(row)
        rows=accepted
        if not rows:return True
    version = stable_key('plenary-input', [
        (r['id'], r['occurred_on'], r['metadata']) for r in sorted(rows,key=lambda row:row['id'])])
    stamp = rows[0]['first_detected_at']
    task = job(REGISTRY_SCOPE,'case',identity,'monitor_plenary',version,stamp)
    applied = FoundationStore(store.rpc,store.read).apply({'psp_processing_jobs':[task]})
    if type(applied) is not int or applied<0:
        from runtime import DatabaseUnavailable
        error=DatabaseUnavailable('Unconfirmed plenary job registration');error.uncertain_write=True
        raise error
    claimed = store.rpc('psp_claim_scoped_job',{'p_owner':str(uuid.uuid4()),'p_ids':[task['id']],
                                                'p_types':['monitor_plenary']})
    if not isinstance(claimed,list) or len(claimed)>1 or claimed and claimed[0]['id']!=task['id']:
        from runtime import DatabaseUnavailable
        error=DatabaseUnavailable('Unconfirmed plenary job claim');error.uncertain_write=True
        raise error
    if not claimed:
        previous = store.read('psp_processing_jobs?select=state&id=eq.'+task['id'])
        return previous == [{'state':'completed'}]
    refs,links = {},[]
    for row in rows:
        proof=row['metadata']['evidence']
        for field in ('source_url','debate_url','vote_url','vote_list_url'):
            if not proof.get(field):
                continue
            kind='plenary_vote' if field in ('vote_url','vote_list_url') else 'plenary_transcript'
            ref=source_row(proof[field],kind,PARSER,stamp)
            if field=='vote_url' and proof.get('vote_sha256'):
                ref['source_metadata']['content_sha256']=proof['vote_sha256']
            if field=='vote_list_url' and proof.get('vote_list_sha256'):
                ref['source_metadata']['content_sha256']=proof['vote_list_sha256']
            if field=='source_url' and proof.get('source_sha256'):
                ref['source_metadata']['content_sha256']=proof['source_sha256']
            refs[ref['id']]=ref
            links.append({**link(ref,'event',row['id']),'evidence':proof})
    from daily_budget import DailyBudgetStop
    try:
        return commit_events(store,claimed[0],identity,rows,refs,links)
    except DailyBudgetStop as exc:
        if not getattr(exc,'foundation_rpc_unconfirmed',False):
            import runtime
            budget=runtime._daily_budget
            phase=budget.phase if budget else None
            try:
                if budget:budget.phase='reconcile'
                if store.fail(claimed[0],'retry','daily_budget_stop') is not True:
                    raise RuntimeError('Plenary lease release not confirmed') from exc
            finally:
                if budget:budget.phase=phase
        raise


def commit_events(store,current,identity,rows,refs,links):
    store.commit(current,{'psp_parliamentary_events':rows,
        'psp_event_cases':[{'event_id':r['id'],'case_id':identity} for r in rows],
        'psp_source_references':list(refs.values()),
        'psp_source_links':list({row['id']:row for row in links}.values())})
    return True


def is_final_bill_vote(meta):
    quote=clean(meta['evidence'].get('quote',''))
    return bool(re.search(
        r'(?:budeme hlasovat|hlasujeme|kdo je pro|přikročíme k hlasování)\s+(?:o\s+)?'
        r'(?:celém návrhu zákona|návrhu zákona jako celku)',quote,re.I))


def vote_description(meta,outcome):
    subject=clean(meta['evidence'].get('quote',''))
    links=meta.get('amendment_links',[])
    announcement=r'(?:budeme hlasovat|hlasujeme|kdo je pro)\s+(?:o\s+)?'
    phase_votes=(
        (r'(?:jeho |tohoto )?stažení', 'Hlasování o stažení pozměňovacího návrhu'),
        (r'přikázání', 'Hlasování o přikázání výboru'),
        (r'zkrácení lhůty', 'Hlasování o zkrácení lhůty'),
        (r'prodloužení lhůty', 'Hlasování o prodloužení lhůty'),
        (r'vrácení', 'Hlasování o vrácení návrhu'),
    )
    for pattern,label in phase_votes:
        if re.search(announcement+pattern,subject,re.I):
            return label,[]
    if is_final_bill_vote(meta):
        label='Sněmovna návrh zákona schválila' if outcome=='adopted' else 'Sněmovna návrh zákona neschválila'
        return label,[]
    return ('Hlasování o pozměňovacím návrhu' if links else meta['summary']),links


def verified_vote(candidate, response):
    from amendment_interpretation import vote_result
    from voting_scope import verify_vote_proof
    import hashlib
    meta=candidate['metadata']
    if meta['outcome'] not in {'adopted','rejected'}:
        raise ValueError('Vote needs review')
    target=response.url or meta['vote_url']
    if not official(urlsplit(target),'/sqw/hlasy.sqw'):
        raise ValueError('Not the official vote result')
    proof=vote_result(response.text)
    summary,links=vote_description(meta,proof['outcome'])
    final=is_final_bill_vote(meta) and not links and meta.get('case_link',{}).get('state')=='verified'
    tally={k:meta.get(k) for k in ('yes','no')}
    counts_differ=final and any(tally[k]!=proof[k] for k in tally)
    if final and meta.get('meeting_no')!=proof['meeting_no']:
        raise ValueError('Transcript and official vote meeting conflict')
    verify_vote_proof({**meta,'yes':proof['yes'],'no':proof['no']} if counts_differ else meta,proof,target)
    safe_meta={k:v for k,v in meta.items() if k not in ('amendment_links','sd_no','amendment_label','identity_quote')}
    if final:
        safe_meta.update(yes=proof['yes'],no=proof['no'])
    if links:
        safe_meta['amendment_links']=links
    return {**candidate,'metadata':{**safe_meta,'summary':summary,'vote_result':proof,
        'amendment_link_state':'verified' if links else 'unverified',
        'evidence':{**meta['evidence'],'vote_result':proof,
                    **({'transcript_tally':tally} if counts_differ else {}),
                    'vote_sha256':hashlib.sha256(response.content).hexdigest()}}}


def vote_revisions(store, catalog, checksum, now):
    """Match corrections to existing votes by immutable official ID and case link."""
    from urllib.parse import quote
    candidates={event(PERIOD,key,'vote',now,evidence={'source_url':entry['list_url']})['id']:{**entry,'official_id':key}
                for key,entry in catalog.items()}
    if not candidates:return []
    selected=quote('('+','.join(candidates)+')',safe='')
    query='psp_parliamentary_events?select=*&id=in.'+selected
    rows=store.read(query)
    changed=[]
    for old in rows:
        meta=old['metadata']
        entry=candidates[old['id']]
        if meta.get('official_id')!=entry['official_id']:continue
        if (old['occurred_on'] or (old.get('occurred_at') or '')[:10]) != entry['occurred_on']:
            continue
        if meta.get('vote_no') not in (None,entry['vote_no']) or meta.get('meeting_no') not in (None,entry['meeting_no']):
            continue
        witness={k:entry[k] for k in ('outcome','occurred_on','vote_no','meeting_no','list_url','vote_url','source_label',
                                       'transcript_url','transcript_quote') if k in entry}
        outcome=entry['outcome']
        if (meta.get('evidence',{}).get('vote_revision')==witness or
                outcome!='invalid_vote' and meta.get('outcome') not in ('adopted','rejected')):
            continue
        if outcome==meta.get('outcome'):continue
        changed.append((old,meta,entry,witness))
    if not changed:return []
    relations=store.read('psp_event_cases?select=event_id,case_id&event_id=in.'+
                         quote('('+','.join(old['id'] for old, *_ in changed)+')',safe=''))
    revisions=[]
    for old,meta,entry,witness in changed:
        case_ids={r['case_id'] for r in relations if r['event_id']==old['id']}
        if len(case_ids)!=1:continue
        identity=next(iter(case_ids))
        match=re.fullmatch(r'psp:10:print:([1-9]\d*)',identity)
        if not match:continue
        past=prior_vote_evidence(meta)
        invalid=entry['outcome']=='invalid_vote'
        new={**old,'last_verified_at':now,'metadata':{**meta,'outcome':outcome,'live_vote_revision':witness,
             'summary':'Hlasování zneplatněno' if invalid else 'Oficiální výsledek opraven · počty hlasů a vazba na PN neověřeny',
             'yes':None,'no':None,'vote_result':None,'amendment_links':[],
             'amendment_link_state':'revised',
             'evidence':{'source_url':entry.get('transcript_url',entry['list_url']),'vote_url':entry['vote_url'],'vote_revision':witness,
                         'quote':entry.get('transcript_quote',''),'source_sha256':entry.get('transcript_sha256'),
                         'vote_list_url':entry['list_url'],'vote_list_sha256':checksum,'prior_vote_evidence':past}}}
        revisions.append(({'print_no':match[1]},new))
    return revisions


def next_point(points, meetings):
    meetings={k:v if isinstance(v,dict) else {'last_work':v} for k,v in meetings.items()}
    rooms={}
    for point in points:
        rooms.setdefault(point['meeting'],[]).append(point)
    if not rooms:return None
    no=min(rooms,key=lambda key:(meetings.get(key,{}).get('last_work',''),
                                 min(p.get('visited','') for p in rooms[key]),-int(key)))
    waiting=rooms[no]
    # Within each meeting, two ready-first turns and one strictly oldest turn.
    turn=(meetings.get(no,{}).get('work_count',0)+1)%3
    return min(waiting,key=lambda p:(bool(turn) and not bool(p.get('votes_due') or p.get('parts_due')),
                                      p.get('visited',''),p['discovered'],p['url']))


def poll(live, *, today, now, fetch, save, report, known_amendments=lambda _: (),
         revisions=lambda *_: (), attempts=2):
    """Persist discovery and todo together in the existing collection receipt."""
    import hashlib
    state=live.setdefault('meetings',{})
    pending=live.setdefault('points',{})
    if not state and not pending:return
    oldest=(today-timedelta(days=HORIZON)).isoformat()
    # Do not silently drop today's deferred points when the meeting index rolls.
    for key in list(pending):
        if pending[key]['day']<oldest and not pending[key].get('parts_due') and not pending[key].get('votes_due') and pending[key].get('read'):
            pending.pop(key)
    no=min(state,key=lambda k:(state[k].get('polled_at',''),-int(k)),default=None)
    meeting=state.get(no,{})
    meeting['polled_at']=now
    remaining=attempts

    def request(url, parse, label):
        nonlocal remaining
        if not remaining:return None
        remaining-=1
        report['requests']+=1
        try:
            return parse(fetch(url))
        except Exception as exc:
            from foundation_source_failure import expected_source_failure
            if not (expected_source_failure(exc) or isinstance(exc,ValueError)):raise
            report['pending'][label]=type(exc).__name__
            return None

    # Independently sample both indices. A change in one never gates the other.
    order=sorted(('steno','votes') if no else (),key=lambda kind:meeting.get(kind+'_checked',''))
    for kind in order[:2 if not pending or live.get('signal_only') else 1]:
        address=(BASE+meeting_path(no)+'index.htm' if kind=='steno'
                 else f'{BASE}/sqw/phlasa.sqw?o={PERIOD}&s={no}')
        def parse(response):
            if kind=='steno':
                rows=transcript_index(response.text,no,today-timedelta(days=HORIZON),today)
                return rows,hashlib.sha256(response.content).hexdigest()
            return vote_index(response.text,no),hashlib.sha256(response.content).hexdigest()
        result=request(address,parse,kind+':'+no)
        meeting[kind+'_checked']=now
        if result is None:continue
        parsed,checksum=result
        if kind=='steno':
            for key,point in parsed.items():
                previous=pending.get(key)
                if previous and (previous['print_no'],previous['day'])!=(point['print_no'],point['day']):
                    report['pending'][key]='index_identity_conflict';continue
                if not previous:
                    if len(pending)>=MAX_POINTS:
                        report['pending'][key]='point_capacity';break
                    pending[key]={**point,'meeting':no,'discovered':now}
                elif previous['heading']!=point['heading']:
                    previous.update(heading=point['heading'],reading=point['reading'],read=False)
            if parsed:
                current=pending.get(next(reversed(parsed)),{})
                if current.get('day')==today.isoformat() and not current.get('parts_due') and not current.get('votes_due'):
                    current['read']=False  # Additional speech can accrue at the same official anchor.
        elif parsed!=meeting.get('vote_catalog'):
            meeting['revisions_pending']=True
            meeting['vote_catalog']=parsed
            for point in pending.values():
                if point['meeting']==no and point.get('read'):
                    point['read']=False
        meeting[kind+'_sha256']=checksum

    # Corrections precede new publications, even if an earlier slot ran out of budget.
    for number in sorted(state,key=lambda k:state[k].get('polled_at','')):
        entry=state[number]
        if not entry.get('revisions_pending'):continue
        corrections=revisions(entry['vote_catalog'],entry.get('votes_sha256'),now)
        for point,row in corrections:
            if not save(point,[row]):
                report['pending'][row['id']]='vote_revision_pending'
                break
            report['published']+=1
        else:entry.pop('revisions_pending',None)
        break

    for point in sorted(pending.values(),key=lambda p:p.get('visited','')):
        annulments=point.get('annulments_pending')
        if not annulments:continue
        digest=state.get(point['meeting'],{}).get('votes_sha256')
        for target,row in revisions(annulments,digest,now):
            if not save(target,[row]):
                report['pending'][row['id']]='vote_revision_pending'
                break
            report['published']+=1
        else:point.pop('annulments_pending',None)
        break

    # Publish index-proven print proceedings without waiting for attached
    # vote results. Every attached source is then visited as separate work.
    unposted=[p for p in pending.values() if not p.get('published')]
    for point in sorted(unposted,key=lambda p:(p.get('tried',''),p['discovered'],p['url']))[:4]:
        point['tried']=now
        if not save(point,[proceeding(point,now)]):
            report['pending'][point['url']]='canonical_case_or_write_not_ready';continue
        point['published']=True
        report['published']+=1

    report['unfinished']=sum(not p.get('read') or bool(p.get('parts_due') or p.get('votes_due'))
                             for p in pending.values())
    if not remaining:return
    available=[p for p in pending.values() if p.get('published')
               and (p.get('votes_due') or p.get('parts_due') or not p.get('read'))]
    if not available:return
    turns=live.setdefault('work_turns',{})
    point=next_point(available,turns)
    point['visited']=now
    previous=turns.get(point['meeting'],{})
    turns[point['meeting']]={'last_work':now,'work_count':previous.get('work_count',0)+1}
    if point.get('votes_due'):
        candidate=point['votes_due'][0]
        verified=request(candidate['metadata']['vote_url'],lambda response:verified_vote(candidate,response),candidate['id'])
        if verified and save(point,[verified]):
            if candidate['id'] not in point.setdefault('votes_done',[]):point['votes_done'].append(candidate['id'])
            point.setdefault('vote_signatures',{})[candidate['id']]=vote_signature(candidate)
            point['votes_due'].pop(0)
            report['published']+=1
        elif verified:report['pending'][candidate['id']]='canonical_case_or_write_not_ready'
        else:
            point['votes_due'].append(point['votes_due'].pop(0))
    elif point.get('parts_due'):
        part=point['parts_due'][0]
        prior=state.get(point['meeting'],{})
        catalog_hash=stable_key('plenary-vote-catalog',prior.get('vote_catalog') or {},'whole-bill-1')
        def parse_attachment(response):
            if not official(urlsplit(response.url or part),urlsplit(part).path):
                raise ValueError('Unexpected transcript attachment location')
            checksum=hashlib.sha256(response.content).hexdigest()
            if point.get('part_hashes',{}).get(part)==[checksum,catalog_hash]:
                return [],[],checksum,{}
            links=known_amendments(point) if re.search(r'\b(?:PN|SD|dokument)\s*\d+',response.text,re.I) else ()
            annulled={}
            rows,votes=decisions(response.text,point,part,now,links,vote_catalog=prior.get('vote_catalog'),annulments=annulled)
            for row in rows+votes:
                row['metadata']['evidence']['source_sha256']=checksum
            return rows,votes,checksum,{k:{**v,'transcript_sha256':checksum} for k,v in annulled.items()}
        result=request(part,parse_attachment,part)
        if result is not None:
            rows,votes,checksum,annulled=result
            point.setdefault('annulments_pending',{}).update(annulled)
            confirmed=[check for vote in votes if vote['id'] not in point.get('votes_done',[])
                       if (check:=corroborate_vote(vote,prior.get('vote_catalog',{}).get(vote['metadata']['official_id']),
                                                   prior.get('votes_sha256')))]
            rows.extend(confirmed)
            if not rows or save(point,rows):
                point.setdefault('votes_done',[]).extend(v['id'] for v in confirmed)
                signs=point.setdefault('vote_signatures',{})
                by_id={v['id']:v for v in votes}
                signs.update({v['id']:vote_signature(by_id[v['id']]) for v in confirmed})
                report['published']+=len(rows)
                point.setdefault('part_hashes',{})[part]=[checksum,catalog_hash]
                point['parts_due'].pop(0)
                for vote in votes:
                    if vote['metadata']['outcome'] not in {'adopted','rejected'}:
                        point.setdefault('votes_review',{})[vote['metadata']['official_id']]=vote['metadata']['outcome']
                point['votes_due']=sorted((vote for vote in votes if vote['metadata']['outcome'] in {'adopted','rejected'}
                    and (vote['id'] not in point['votes_done'] or signs.get(vote['id']) not in (None,vote_signature(vote)))),
                    key=lambda vote: not is_final_bill_vote(vote['metadata']))
        else:point['parts_due'].append(point['parts_due'].pop(0))
    else:
        address=urldefrag(point['url'])[0]
        parts=request(address,lambda response:point_material(response.text,point),address)
        if parts is not None:
            point['parts_due']=[p for p in parts if p not in point.get('part_hashes',{})]
            if parts and not point['parts_due'] and point['day']==today.isoformat():
                point['parts_due']=[parts[-1]]
            point['read']=bool(parts)
            if not parts:report['pending'][point['url']]='transcript_attachment_pending'
    report['unfinished']=sum(not p.get('read') or bool(p.get('parts_due') or p.get('votes_due'))
                             for p in pending.values())
