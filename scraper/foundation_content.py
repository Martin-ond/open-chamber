"""Pure PSP content contracts. No network, database or automatic interpretation."""
from datetime import datetime
import hashlib
import re
from urllib.parse import urljoin, urlsplit, parse_qs
from zoneinfo import ZoneInfo

from foundation_identity import amendment_id, stable_key, canonical_source_url, document_version_id
from source_html import content_root, document_links

PARSER = 'foundation-content-1'


def clean(value):
    return ' '.join(value.split())


def publication_date(value):
    match = re.fullmatch(r'(\d+)\.\s*(\d+)\.\s*(\d{4})(?:\s+(?:v\s+)?(\d+):(\d+):(\d+))?', clean(value))
    if not match:
        raise ValueError('Unrecognized official publication date')
    day, month, year, hour, minute, second = match.groups()
    dt = datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0), int(second or 0), tzinfo=ZoneInfo('Europe/Prague'))
    return ('timestamp', None, dt.isoformat()) if hour else ('date', dt.date().isoformat(), None)


def discover_amendments(html, case, now):
    """An absent or malformed table is unknown, never evidence of zero PN/removal."""
    root=content_root(html)
    candidates=[]
    for table in root.find_all('table'):
        first=table.find('tr')
        header=[clean(c.get_text(' ',strip=True)).casefold() for c in first.find_all(['td','th'])] if first else []
        if header[:4]==['číslo','předkladatel','dokument','popis'] and len(header)==5 and header[4] in {'datum','předloženo'}:
            candidates.append(table)
    if len(candidates)!=1:
        return {'complete':False,'expected_ids':None,'documents':[],'amendments':[],
                'table_count':len(candidates),'reason':'missing_or_ambiguous_pn_table'}
    docs=[]; amendments=[]; ids=set()
    for tr in candidates[0].find_all('tr')[1:]:
        cells=tr.find_all('td',recursive=False)
        if len(cells)!=5:
            raise ValueError('Incomplete PN row')
        values=[clean(c.get_text(' ',strip=True)) for c in cells]
        if not re.fullmatch(r'\d+',values[0]):
            raise ValueError('Missing PN identity')
        identity=amendment_id(case['period'],values[0])
        if identity in ids:raise ValueError('Duplicate PN identity in source')
        ids.add(identity)
        links=cells[2].find_all('a',href=True)
        if not links:raise ValueError('PN document identity is ambiguous')
        parts={}
        for a in links:
            source=canonical_source_url(urljoin('https://www.psp.cz/sqw/',a['href']))
            if urlsplit(source).path!='/sqw/text/orig2.sqw' or not re.fullmatch(r'[1-9][0-9]*',parse_qs(urlsplit(source).query).get('idd',[''])[0]):
                raise ValueError('Unexpected PN document source')
            parts[source]={'url':source,'label':clean(a.get_text(' ',strip=True))}
        url=next(iter(parts))
        precision,on,at=publication_date(values[4])
        doc_id=identity+':document'
        docs.append({'id':doc_id,'case_id':case['id'],'document_kind':'written_amendment',
            'full_reference':'SD '+values[0], 'title':values[3] or 'Písemný pozměňovací návrh '+values[0],
            'psp_type':'Písemný pozměňovací návrh','category':'proposals','published_precision':precision,
            'published_on':on,'published_at':at,'first_detected_at':now,'last_verified_at':now,
            'metadata_hash':hashlib.sha256('|'.join(values+list(parts)).encode()).hexdigest(),
            'source_metadata':{'source_url':url,'description':values[3],'relevance':{'state':'unevaluated'},'interpretation_state':'pending',
                **({'required_parts':list(parts.values())} if len(parts)>1 else {})}})
        amendments.append({'id':identity,'case_id':case['id'],'document_id':doc_id,'period':case['period'],
            'sd_no':values[0],'official_sd_id':None,'proposer':values[1] or None,
            'submitted_on':on,'submitted_at':at,'source_metadata':{'source_url':url,'description':values[3],
                'outcome_state':'unverified','interpretation_state':'pending','relevance':{'state':'unevaluated'}}})
    return {'complete':True,'expected_ids':sorted(ids),'documents':docs,'amendments':amendments}


def content_complete(document,versions):
    read=[v for v in versions if v['extraction_state']=='read']
    parts=document.get('source_metadata',{}).get('required_parts',[])
    urls={u for v in read for u in v.get('metadata',{}).get('source_urls',[v.get('metadata',{}).get('source_url')])}
    if parts:return bool(read) and all(p['url'] in urls for p in parts)
    # A wrapper can list independent annexes as well as equivalent formats.
    # Reading t032600.pdf does not cover t0326a0.pdf; DOC/PDF of t032600
    # are alternative representations of the same part, not two obligations.
    groups={}
    for item in document.get('source_metadata',{}).get('formats',[]):
        label=item.get('label','').strip().casefold()
        match=re.fullmatch(r'(.+)\.(?:docx|doc|pdf)',label)
        if match and item.get('url'):
            groups.setdefault(match[1],set()).add(item['url'])
    if len(groups)>1:return bool(read) and all(urls & alternatives for alternatives in groups.values())
    return bool(read)


def formats(html, base):
    """Discover all explicit usable representations; never treat wrapper HTML as content."""
    result=[]
    for title,url,context in document_links(html,base):
        if urlsplit(url).path != '/sqw/text/orig2.sqw':continue
        ext=re.search(r'\.(pdf|docx|doc)\b',title,re.I)
        if ext:result.append({'url':canonical_source_url(url),'format':ext[1].lower(),'label':title})
    if not result:raise ValueError('No explicit document representation')
    return sorted(result,key=lambda x:({'docx':0,'pdf':1,'doc':2}[x['format']],x['url']))


def relevance(text, complete, *, proofs=()):
    from thematic_relevance import evaluate, evaluate_context
    if proofs:return evaluate(text,proofs,fresh=complete)
    return evaluate_context([],complete=False)




def version(document, data, media_type, now):
    sha=hashlib.sha256(data).hexdigest()
    return {'id':document_version_id(document,media_type,sha),'document_id':document,'media_type':media_type,
        'content_sha256':sha,'extraction_state':'pending','parser_version':PARSER,'extracted_text':None,
        'first_detected_at':now,'last_verified_at':now,'metadata':{}}


def event(period, official_id, kind, now, *, body_id=None, body_name=None, on=None, evidence=None):
    if not official_id or not evidence:raise ValueError('Canonical event requires official identity and evidence')
    if kind not in {'plenary_proceeding','committee_proceeding','resolution','guarantor_position','lifecycle','vote','document_publication'}:
        raise ValueError('Unknown parliamentary event type')
    if kind in {'committee_proceeding','resolution','guarantor_position'} and not body_id:
        raise ValueError('Committee event requires official body identity')
    return {'id':stable_key('psp:event',period,kind,official_id),'period':period,'change_type':kind,'institution':'PSP',
        'body_id':body_id,'body_name':body_name,'occurred_on':on,'occurred_at':None,
        'occurred_precision':'date' if on else 'unknown','first_detected_at':now,'last_verified_at':now,
        'parent_event_id':None,'interpretation_state':'verified','lifecycle_stage':None,'parser_version':PARSER,
        'metadata':{'official_id':str(official_id),'evidence':evidence}}


def amendment_outcome(state, venue, evidence, *, vote_id=None, exact_link=False):
    allowed={'committee_recommends_adopt','committee_recommends_reject','adopted','rejected','unvotable','withdrawn','not_voted','group_vote','repeated','invalid_vote'}
    if state not in allowed or venue not in {'committee','plenary'} or not evidence:
        raise ValueError('Outcome requires official evidence and explicit venue')
    if state.startswith('committee_') != (venue=='committee') and state in {'committee_recommends_adopt','committee_recommends_reject','adopted','rejected'}:
        raise ValueError('Committee recommendation is not plenary adoption')
    return {'state':state,'venue':venue,'evidence':evidence,'vote_id':vote_id if exact_link else None,
        'link_state':'verified' if exact_link else 'unverified','candidate_vote_id':vote_id}
