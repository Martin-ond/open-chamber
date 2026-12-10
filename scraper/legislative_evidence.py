"""Source-backed committee positions and plenary votes, with a bounded queue."""
import hashlib
import os
import re
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlparse, parse_qs, urldefrag

from dates import parliamentary_date
from documents import document_text
from runtime import get_all, upsert_changed, source_get, STATS, record_failure
from source_html import content_root, document_links


def fetch(url):
    return source_get(url).text


def normalized(value):
    return re.sub(r'\s+', ' ', value).strip()


def statement_links(html, no):
    links=[]
    for title,url,context in document_links(html,f'https://www.psp.cz/sqw/historie.sqw?o=10&t={no}'):
        q={k.lower():v for k,v in parse_qs(urlparse(url).query).items()}
        if q.get('ct')==[str(no)] and q.get('ct1') and re.search(r'stanovisko|usnesení',context,re.I):
            links.append((int(q['ct1'][0]),url,context))
    return sorted(links,reverse=True)


def read_print_document(url):
    if 'tiskt.sqw' not in url:return document_text(url),url
    links=document_links(fetch(url),url)
    # Prefer text DOCX, then PDF, before a possible ZIP containing the whole print.
    links.sort(key=lambda x:0 if '.docx' in x[0].lower() else 1 if '.pdf' in x[0].lower() else 2)
    for title,doc,_ in links:
        if 'orig2.sqw' in doc and re.search(r'\.docx|\.pdf',title,re.I):
            return document_text(doc),doc
    raise ValueError('No identifiable print document attachment')


def debate_links(index_html,index_url,no):
    root=content_root(index_html);out=[]
    for a in root.find_all('a',href=True):
        q={k.lower():v for k,v in parse_qs(urlparse(a['href']).query).items()}
        if 'historie.sqw' not in a['href'] or q.get('t')!=[str(no)]:continue
        heading=a.find_parent('b')
        if not heading:continue
        for link in heading.find_all_next(['b','a']):
            if link.name=='b' and link.find('a',href=re.compile('historie.sqw')):break
            if link.name=='a' and link.get('href') and 'Projednávání' in link.get_text(' ',strip=True):
                out.append(urljoin(index_url,link['href']))
    return list(dict.fromkeys(out))


def transcript_link(day_html,day_url):
    root=content_root(day_html);anchor=urlparse(day_url).fragment
    node=root.find(id=anchor) or root.find('a',attrs={'name':anchor})
    if not node:raise ValueError('Missing debate anchor')
    for sibling in node.next_siblings:
        if getattr(sibling,'name',None)=='b':break
        if hasattr(sibling,'find_all'):
            link=sibling.find('a',class_='bqbs',href=True)
            if link:return urljoin(day_url,link['href'])
    raise ValueError('Missing official transcript link')


def resolve_transcript_link(day_html,day_url,case,occurred_on):
    """Recover only a missing day-index anchor, with exact print/date evidence.

    Never replace an existing anchor or assemble speech fragments into a debate.
    The returned proof supplements provenance; it is not proof of a PN result.
    """
    root=content_root(day_html);parsed=urlparse(day_url);anchor=parsed.fragment
    if root.find(id=anchor) or root.find('a',attrs={'name':anchor}):
        return transcript_link(day_html,day_url),None
    if (not re.fullmatch(r'q\d+',anchor) or parsed.scheme!='https'
        or parsed.hostname not in {'www.psp.cz','public.psp.cz','psp.cz'}
        or not re.fullmatch(r'/eknih/\d{4}ps/stenprot/\d{3}schuz/\d+-\d+\.html',parsed.path)
        or parsed.query or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',occurred_on or '')):
        raise ValueError('Missing debate anchor; exact source context unavailable')
    from sync_calendar import pdate
    heading=root.find('h1');title=heading.get_text(' ',strip=True) if heading else ''
    day=pdate(title)
    if not day or day.isoformat()!=occurred_on or occurred_on[:4] not in title:
        raise ValueError('Missing debate anchor; date mismatch')
    candidates=[]
    for block in root.find_all('b'):
        for a in block.find_all('a',href=True):
            u=urlparse(urljoin(day_url,a['href']));q={k.lower():v for k,v in parse_qs(u.query).items()}
            if (u.scheme=='https' and u.hostname==parsed.hostname and u.path=='/sqw/historie.sqw'
                and q.get('t')==[str(case.get('print_no'))] and q.get('o')==[str(case.get('period'))]):
                candidates.append(block);break
    if len(candidates)!=1:raise ValueError('Missing debate anchor; ambiguous print/day')
    block=candidates[0];replacement=None
    for node in block.previous_siblings:
        if getattr(node,'name',None)=='b':break
        if getattr(node,'name',None)=='a' and re.fullmatch(r'q\d+',node.get('id','')):
            replacement=node['id'];break
    if not replacement or len(root.find_all(id=replacement))!=1:
        raise ValueError('Missing debate anchor; ambiguous replacement')
    resolved=urldefrag(day_url)[0]+'#'+replacement
    target=transcript_link(day_html,resolved);u=urlparse(target)
    if (u.scheme!=parsed.scheme or u.netloc!=parsed.netloc or u.query or u.fragment
        or not u.path.startswith(parsed.path.rsplit('/',1)[0]+'/bqbs/') or not u.path.endswith('.htm')):
        raise ValueError('Unproved official aggregate transcript')
    return target,dict(contract='transcript-anchor-resolution-1',original_url=day_url,
        resolved_index_url=resolved,transcript_url=target,case_id=case['id'],period=case['period'],
        print_no=str(case['print_no']),occurred_on=occurred_on,
        heading_quote=block.get_text(' ',strip=True),reason='missing_anchor_exact_print_day')


def linked_transcript_aggregate(day_html,day_url,case,occurred_on,fetch):
    """Bounded index -> speech -> explicitly linked aggregate, never stitching.

    Narrow fallback for an existing exact index point with no aggregate link.
    A linked part is source evidence, not inventory closure or a PN result.
    """
    from sync_calendar import pdate
    from bs4 import Comment
    origin=urlparse(day_url);root=content_root(day_html)
    match=re.fullmatch(r'(/eknih/\d{4}ps/stenprot/(\d{3})schuz/)(\d+)-\d+\.html',origin.path)
    if (origin.scheme!='https' or origin.hostname not in {'www.psp.cz','public.psp.cz','psp.cz'}
        or origin.query or not match or int(match[2])!=int(match[3])
        or not re.fullmatch(r'q\d+',origin.fragment)):
        raise ValueError('Unproved official index identity')
    anchors=root.find_all(id=origin.fragment)
    if len(anchors)!=1:raise ValueError('Ambiguous index point')
    nodes=[]
    for n in anchors[0].next_siblings:
        if getattr(n,'name',None)=='a' and re.fullmatch(r'q\d+',n.get('id','')):break
        nodes.append(n)
    headings=[n for n in nodes if getattr(n,'name',None)=='b']
    if len(headings)!=1:raise ValueError('Ambiguous index heading')
    heading=headings[0];quote=heading.get_text(' ',strip=True)
    point=re.match(r'(\d+)\.',quote)
    def normalized_heading(node):
        return re.sub(r'\W','',node.get_text(' ',strip=True)).casefold()
    def date_ok(page):
        h=page.find('h1') or page.select_one('.document-nav .date')
        text=h.get_text(' ',strip=True) if h else ''
        d=pdate(text)
        return bool(d and d.isoformat()==occurred_on and occurred_on[:4] in text)
    def official_path(url,pattern):
        u=urlparse(url)
        if u.scheme!=origin.scheme or u.netloc!=origin.netloc or u.query or not re.fullmatch(pattern,u.path):
            raise ValueError('Foreign or mismatched transcript source')
        return u
    ids=[]
    for a in heading.find_all('a',href=True):
        u=urlparse(urljoin(day_url,a['href']));q={k.lower():v for k,v in parse_qs(u.query).items()}
        if u.netloc==origin.netloc and u.scheme=='https' and u.path=='/sqw/historie.sqw':ids.append(q)
    if not point or ids!=[{'t':[str(case['print_no'])],'o':[str(case['period'])]}] or not date_ok(root):
        raise ValueError('Index print/date mismatch')
    speeches=[]
    for n in nodes:
        if getattr(n,'name',None)=='a' and n.get('href'):
            u=official_path(urljoin(day_url,n['href']),re.escape(match[1])+r's'+match[2]+r'\d{3}\.htm')
            if not re.fullmatch(r'r\d+',u.fragment):raise ValueError('Missing speech anchor')
            speeches.append(u)
    if not speeches or len({u.path for u in speeches})!=1:raise ValueError('Unproved multi-page speech chain')
    speech_url=urldefrag(speeches[0].geturl())[0];response=fetch(speech_url);speech=content_root(response.text)
    hs=[b for b in speech.find_all('b') if re.match(r'^\d+\.',b.get_text(' ',strip=True))]
    if len(hs)!=1 or normalized_heading(hs[0])!=normalized_heading(heading) or not date_ok(speech):
        raise ValueError('Speech point/date mismatch')
    source_ids=[]
    for a in hs[0].find_all('a',href=True):
        u=urlparse(urljoin(speech_url,a['href']))
        if u.scheme!=origin.scheme or u.netloc!=origin.netloc or u.path!='/sqw/historie.sqw':
            raise ValueError('Speech canonical identity mismatch')
        source_ids.append({k.lower():v for k,v in parse_qs(u.query).items()})
    if source_ids!=ids:raise ValueError('Speech canonical identity mismatch')
    for u in speeches:
        hits=speech.find_all(id=u.fragment)
        if len(hits)!=1 or hs[0] not in hits[0].find_all_previous('b'):
            raise ValueError('Speech anchor outside proved point')
    links=speech.select('a.bqbs[href]')
    if len(links)!=1:raise ValueError('Missing or ambiguous aggregate link')
    target=urljoin(speech_url,links[0]['href'])
    u=official_path(target,re.escape(match[1])+r'bqbs/b\d{8}\.htm')
    if u.fragment:raise ValueError('Unexpected aggregate fragment')
    aggregate=fetch(target);page=content_root(aggregate.text)
    hs2=[b for b in page.find_all('b') if re.match(r'^\d+\.',b.get_text(' ',strip=True))]
    expected=f'nbx={int(match[2])}-{int(speeches[0].path[-7:-4])}-{int(point[1])}-'
    markers=[str(c) for c in page.find_all(string=lambda s:isinstance(s,Comment)) if str(c).startswith('nbx=')]
    back=page.select_one('.document-nav .date a[href]')
    if (len(hs2)!=1 or normalized_heading(hs2[0])!=normalized_heading(heading) or not date_ok(page)
        or len(markers)!=1 or not re.fullmatch(re.escape(expected)+r'\d+',markers[0])
        or not back or urljoin(target,back['href'])!=urldefrag(day_url)[0]):
        raise ValueError('Aggregate identity/date/provenance mismatch')
    return target,dict(contract='transcript-linked-aggregate-1',original_url=day_url,
        speech_url=speech_url,speech_anchors=[u.fragment for u in speeches],
        speech_content_sha256=hashlib.sha256(response.content).hexdigest(),
        transcript_url=target,aggregate_content_sha256=hashlib.sha256(aggregate.content).hexdigest(),
        case_id=case['id'],period=case['period'],print_no=str(case['print_no']),occurred_on=occurred_on,
        heading_quote=quote,part_identity=markers[0],coverage='linked_proceeding_part_not_phase_closure'),aggregate


def parse_votes(html,no,source_url,occurred_at,catalog,label_map=None):
    root=content_root(html)
    text=normalized(root.get_text(' ',strip=True))
    if not re.search(r'sněmovní tisk\s*'+re.escape(str(no))+r'\b',text[:2500],re.I):
        raise ValueError('Transcript does not identify requested print')
    context=[];out=[]
    for p in root.find_all('p'):
        sentence=normalized(p.get_text(' ',strip=True))
        if re.search(r'končím projednávání bodu|končím tento bod',sentence,re.I):break
        link=p.find('a',href=re.compile(r'hlasy\.sqw',re.I))
        if not link:
            context.append(sentence);continue
        before=' '.join(context)[-4500:];context=[]
        number=re.search(r'hlasování\s+(?:číslo|č\.)\s*(\d+)',sentence,re.I)
        yes=re.search(r'\bpro\s+(?:hlasovalo\s*)?(\d+)',sentence,re.I)
        against=re.search(r'proti\s+(\d+)|proti (?:nebyl nikdo|žádný|nikdo)',sentence,re.I)
        outcome=re.search(r'návrh (?:byl\s+(přijat|zamítnut)|(nebyl přijat))|(byl vysloven souhlas)',sentence,re.I)
        if not all((number,yes,against,outcome)):continue
        # A later reference to another PN does not overwrite the subject unless
        # the speaker actually identifies it as the next proposal with an SD.
        matches=list(re.finditer(r'pozměňovac\w*\s+návrh\w*\s+(?:(?:pod\s+)?písmenem\s+)?([A-Z](?:\s*\.?\s*\d+)?)\.?\s*,?\s*(?:to je\s+)?(?:sněmovní\s+(?:tisk|dokument)|SD)\s*(\d+)',before,re.I))
        subject=matches[-1] if matches else None
        whole=bool(re.search(r'návrh(?:u|em)? zákona jako celek|o celém návrhu zákona|sněmovna vyslovuje souhlas',before,re.I))
        sd=subject[2] if subject and not whole else None
        label=re.sub(r'\s+','',subject[1].upper()) if sd else None
        if not subject and not whole and label_map:
            named=list(re.finditer(r'(?:hlasujeme|hlasovat)\b[^.!?]{0,220}?pod písmenem\s+([A-Z](?:\s*\.?\s*\d+)?)(?:\s*\(správně:\s*([A-Z]\d*)\))?',before))
            if named:
                label=re.sub(r'[\s.]','',named[-1][2] or named[-1][1])
                sd=label_map.get(label)
        if not sd and not whole:continue
        # Explicit identifiers are required; no inference from the vote order.
        if sd and sd not in catalog:continue
        out.append({'vote_no':int(number[1]),'yes':int(yes[1]),'no':int(against[1] or 0),
                    'result':'zamítnut' if outcome[2] or outcome[1]=='zamítnut' else 'přijat','kind':'amendment' if sd else 'bill',
                    'sd':sd,'label':label,'description':catalog.get(sd,{}).get('description',''),
                    'source_url':urljoin(source_url,link['href']),'transcript_url':source_url,
                    'occurred_at':occurred_at,'evidence':before[-1800:]+' '+sentence})
    return out


def collect(print_row):
    from sync_committee_watch import amendment_catalog, recommendation_changes
    no=str(print_row['print_no']);url=print_row['source_url'];html=fetch(url)
    catalog=amendment_catalog(html,url)
    previous=dict(print_row.get('metadata') or {})
    statements={x['source_url']:x for x in previous.get('committee_positions',[])}
    for _,document_url,context in statement_links(html,no)[:2]:
        raw,attachment=read_print_document(document_url)
        recommendations=recommendation_changes(raw,catalog)
        if recommendations:
            statements[document_url]={'source_url':document_url,'attachment_url':attachment,'context':context,
                'recommendations':recommendations,'content_hash':hashlib.sha256(raw.encode()).hexdigest()}
    previous['committee_positions']=list(statements.values())
    label_map={}
    for statement in statements.values():
        for recommendation in statement.get('recommendations',[]):
            label=re.sub(r'[\s.]','',recommendation['label'])
            sd=recommendation.get('sd')
            label_map[label]=sd if label not in label_map or label_map[label]==sd else None
    text=normalized(content_root(html).get_text(' ',strip=True))
    reading=re.search(r'3\.\s*Čtení proběhlo\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})\s+na\s+(\d+)\.\s*schůzi',text,re.I)
    if reading:
        meeting=int(reading[2]);index=f'https://public.psp.cz/eknih/2025ps/stenprot/{meeting:03d}schuz/index.htm'
        votes={x['source_url']:x for x in previous.get('plenary_votes',[])}
        found=False
        for day_url in debate_links(fetch(index),index,no)[-2:]:
            day_html=fetch(urldefrag(day_url)[0])
            from sync_calendar import pdate
            heading=content_root(day_html).find('h1')
            day=pdate(heading.get_text(' ',strip=True)) if heading else None
            if not day or day.isoformat()!=parliamentary_date(reading[1])[:10]:continue
            transcript=transcript_link(day_html,day_url)
            for vote in parse_votes(fetch(transcript),no,transcript,parliamentary_date(reading[1]),catalog,label_map):
                vote['meeting_no']=meeting;votes[vote['source_url']]=vote
                found=True
        previous['plenary_votes']=list(votes.values())
        previous['plenary_status']='identified_votes' if found else 'pending_source'
    previous['evidence_checked_at']=datetime.now(timezone.utc).isoformat()
    previous['evidence_history_hash']=(print_row.get('metadata') or {}).get('content_hash')
    return previous


def evidence_priority(p, now=None):
    now=now or datetime.now(timezone.utc)
    meta=p.get('metadata') or {}
    changed=meta.get('content_hash')!=meta.get('evidence_history_hash')
    text=meta.get('page_text_excerpt','')
    dates=[parliamentary_date(m[1]) for m in re.finditer(r'3\.\s*Čtení proběhlo\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',text,re.I)]
    recent=any(d and (now-timedelta(days=14)).date().isoformat()<=d[:10]<=now.date().isoformat() for d in dates)
    # Urgency is used for one slot only; the remaining slots rotate fairly.
    due=(meta.get('evidence_attempt_at') or '')<(now-timedelta(hours=12)).isoformat()
    return (not (due and recent and changed),meta.get('evidence_attempt_at') or '',p['id'])


def select_evidence_prints(rows, rels, items, amendments, limit, now=None):
    """Bounded processing of supplied PSP prints, independent of relevance.

    Reserve at most one slot for urgency so repeated source failures or new
    approvals cannot starve the other prints. A failed fetch retains
    old evidence and rotates to the back of the queue after its attempt.
    Legacy relevance arguments are accepted for caller compatibility but ignored.
    Scope discovery and persistent work tracking are added by foundation stages.
    """
    now=now or datetime.now(timezone.utc)
    candidates=[]
    for p in rows:
        meta=p.get('metadata') or {}
        changed=meta.get('content_hash')!=meta.get('evidence_history_hash')
        pending=meta.get('evidence_status')=='retry' or meta.get('plenary_status')=='pending_source'
        hours=12 if changed or pending else 168
        attempt=meta.get('evidence_attempt_at')
        try:
            stamp=datetime.fromisoformat(attempt.replace('Z','+00:00')) if attempt else None
            if stamp and stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
        except (TypeError,ValueError):stamp=None
        if stamp and now-stamp<timedelta(hours=hours):continue
        candidates.append(p)
    candidates.sort(key=lambda p:((p.get('metadata') or {}).get('evidence_attempt_at') or '',p['id']))
    if limit<=0:return []
    # A single-slot budget must still guarantee oldest-attempt-first rotation.
    if limit>1:
        urgent=sorted((p for p in candidates if not evidence_priority(p,now)[0]),key=lambda p:evidence_priority(p,now))
        if urgent:
            first=urgent[0]
            candidates=[first]+[p for p in candidates if p['id']!=first['id']]
    return candidates[:limit]


def process_evidence_jobs(queue, load_case, save_evidence, limit):
    """Opt-in persistent worker; caller supplies storage and the shared run budget.

    Failed collect never saves a partial replacement; the queue retains the job.
    This adapter is not enabled by the legacy main() or production scheduler.
    """
    def handle(job):
        row=load_case(job['case_id'])
        metadata=collect(row)
        save_evidence(row,metadata)
    return queue.process(limit,{'case_evidence':handle})


def main():
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','');key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    rows=get_all(api,key,'legislative_prints?select=*&institution=eq.PSP')
    selected=select_evidence_prints(rows,[],[],[],int(os.getenv('EVIDENCE_PRINT_LIMIT','3')))
    print('legislative_evidence_queue',{'selected':[p['print_no'] for p in selected]})
    deferred=0;refreshed=0
    for index,p in enumerate(selected):
        metadata=dict(p.get('metadata') or {})
        from content_completeness import observe
        try:
            metadata=collect(p);metadata['evidence_status']='read'
        except Exception as exc:
            from runtime import DatabaseUnavailable,SourceStageDeferred
            if isinstance(exc,DatabaseUnavailable):raise
            if isinstance(exc,SourceStageDeferred):
                deferred=len(selected)-index;break # Do not stamp an unattempted source as checked.
            record_failure(exc);metadata['evidence_status']='retry'
            print('WARN legislative evidence',p['source_url'],type(exc).__name__)
        metadata['evidence_attempt_at']=datetime.now(timezone.utc).isoformat()
        upsert_changed(api,key,'legislative_prints',[{**p,'metadata':metadata}])
        read=metadata.get('evidence_status')=='read'
        refreshed+=bool(read)
        observe(p['id'],'legislative_evidence',p['source_url'],verified=read,published=read,
                stored=read,extracted=read,partial=read and metadata.get('plenary_status')=='pending_source',
                reason='Scoped evidence refresh, not proof of every document or PN outcome',
                repair='existing_legislative_evidence',checked_at=metadata['evidence_attempt_at'])
    return {'entities_deferred_unverified':deferred,'evidence_selected':len(selected),'evidence_refreshed':refreshed}
