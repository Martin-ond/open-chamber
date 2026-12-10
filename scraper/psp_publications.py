"""Bounded, resumable read-only publication discovery; persistence is external."""
import re
import hashlib
from copy import deepcopy
from foundation_source_failure import expected_source_failure, source_failure
from urllib.parse import urljoin, parse_qs, urlsplit

from foundation_identity import case_id, document_id, canonical_source_url
from psp_registry import publication_category, metadata_hash
from source_html import content_root
from sync_calendar import pdate

PUBLICATIONS_URL='https://www.psp.cz/sqw/tisky.sqw?tx=1'
PARSER_VERSION='publications-2'


def parse_page(html, url=PUBLICATIONS_URL):
    root=content_root(html)
    text=root.get_text(' ',strip=True)
    match=re.search(r'Celkem nalezeno\s+(\d+)\s+tisků\.\s*\((\d+)\. strana, celkem stran:\s*(\d+)\)',text)
    if not match:raise ValueError('Missing publication paging contract')
    total,page,pages=map(int,match.groups())
    if not 1<=page<=pages or total<1:raise ValueError('Invalid publication page counts')
    documents=[];published=None;case_hints={}
    page_text_sha256=hashlib.sha256(html.encode('utf8')).hexdigest()
    for row in root.find_all('tr'):
        cells=row.find_all('td',recursive=False)
        if len(cells)==1 and cells[0].get('colspan')=='4':
            label=cells[0].get_text(' ',strip=True)
            if not re.search(r'\b\d{4}\b',label):raise ValueError('Publication year missing')
            published=pdate(label)
            if published is None:raise ValueError('Publication date unrecognized')
        elif len(cells)==4:
            anchor=cells[1].find('a',href=True)
            if not anchor or published is None:raise ValueError('Incomplete publication row')
            link=urljoin(url,anchor['href']);canonical_source_url(link)
            q={k.lower():v for k,v in parse_qs(urlsplit(link).query).items()}
            if q.get('o')!=['10'] or len(q.get('ct',[]))!=1 or len(q.get('ct1',[]))!=1:
                raise ValueError('Ambiguous publication identity')
            no,sub=q['ct'][0],q['ct1'][0]
            # Visible reference is authoritative for alphabetic suffixes.
            visible=re.sub(r'\s+','',cells[0].get_text('',strip=True))
            if visible!=no+'/'+sub:raise ValueError('Publication reference/link disagreement')
            typ=cells[2].get_text(' ',strip=True)
            doc={'id':document_id(10,no,sub),'case_id':case_id(10,no),'document_kind':'print_document',
                 'full_reference':visible,'title':anchor.get_text(' ',strip=True),'psp_type':typ,
                 'category':publication_category(typ,sub=='0'),'published_on':published.isoformat(),
                 'published_at':None,'published_precision':'date',
                 'source_metadata':{'source_url':url,'document_url':link,'published_index_date':published.isoformat()}}
            doc['metadata_hash']=metadata_hash(doc)
            documents.append(doc)
            # Case type comes only from the base print, never a committee annex.
            history=cells[0].find('a',href=True)
            if sub=='0' and history and typ and typ.casefold()!='unknown':
                history_url=canonical_source_url(urljoin(url,history['href']))
                h=urlsplit(history_url);hq={k.lower():v for k,v in parse_qs(h.query).items()}
                if (h.scheme!='https' or h.netloc!='www.psp.cz' or h.path!='/sqw/historie.sqw'
                        or hq.get('o')!=['10'] or hq.get('t')!=[no]
                        or history.get_text(strip=True)!=no):
                    raise ValueError('Publication history identity disagreement')
                case_hints[doc['case_id']]={'history_url':history_url,'psp_type':typ,
                    'title':history.get('title') or doc['title'],'source_url':url,
                    'document_id':doc['id'],'parser_version':PARSER_VERSION,
                    'page_text_sha256':page_text_sha256}
    if not documents or len({d['id'] for d in documents})!=len(documents):raise ValueError('Empty/duplicate publication page')
    next_link=root.find('a',class_='next',href=True)
    next_url=urljoin(url,next_link['href']) if next_link else None
    if page<pages:
        if not next_url:raise ValueError('Missing next publication page')
        canonical_source_url(next_url)
        q={k.lower():v for k,v in parse_qs(urlsplit(next_url).query).items()}
        if q.get('str')!=[str(page+1)] or q.get('o')!=['10'] or q.get('tx')!=['1']:
            raise ValueError('Invalid next publication page')
    elif next_url:raise ValueError('Unexpected page after last page')
    return {'documents':documents,'case_hints':case_hints,'total':total,'page':page,'pages':pages,'next_url':next_url}


def discover_publications(fetch, checkpoint=None, max_pages=3):
    if max_pages<1:raise ValueError('At least one page required')
    try:
        response=fetch(PUBLICATIONS_URL)
    except Exception as exc:
        if not expected_source_failure(exc):raise
        return {'documents':[], 'checkpoint':deepcopy(checkpoint or {}),
                'source_complete':False, 'expected_count':None, 'observed_ids':[],
                'error':type(exc).__name__, 'technical_error':False, 'head_unavailable':True,
                'failure':source_failure(exc,PUBLICATIONS_URL),
                'source_url':PUBLICATIONS_URL, 'parser_version':PARSER_VERSION}
    first=parse_page(response.text)
    fingerprint=metadata_hash([first['total'],first['pages'],[(d['id'],d['published_on']) for d in first['documents']]])
    previous=checkpoint or {}
    cursor=previous.get('next_url')
    query={k.lower():v for k,v in parse_qs(urlsplit(cursor).query).items()} if cursor else {}
    resumed=bool(cursor and query.get('o')==['10'] and query.get('tx')==['1']
                 and query.get('str',[''])[0].isdigit()
                 and 2<=int(query['str'][0])<=first['pages'])
    if resumed:canonical_source_url(cursor)
    moved=bool(resumed and (previous.get('fingerprint')!=fingerprint or previous.get('moved')))
    seen=set(previous.get('seen_ids',[])) if resumed else set()
    # Always refresh the head, but do not starve the durable tail when new items arrive.
    # A moving index cannot certify an exact denominator for this traversal.
    documents={d['id']:d for d in first['documents']}
    case_hints=dict(first.get('case_hints',{}))
    seen.update(documents)
    next_url=previous['next_url'] if resumed else first['next_url']
    count=1;error=None;technical_error=False;failure=None
    while next_url and count<max_pages:
        try:
            page=parse_page(fetch(next_url).text,next_url)
            expected_page=int(parse_qs(urlsplit(next_url).query)['str'][0])
            if page['page']!=expected_page:raise ValueError('Unexpected publication page identity')
            if page['total']!=first['total'] or page['pages']!=first['pages']:
                raise ValueError('Publication index moved during scan')
            if not moved and seen.intersection(d['id'] for d in page['documents']):
                raise ValueError('Publication pages overlap during scan')
            for identity,hint in page.get('case_hints',{}).items():
                if identity in case_hints and any(hint[k]!=case_hints[identity][k] for k in ('psp_type','history_url')):
                    raise ValueError('Publication case metadata changed during scan')
        except Exception as exc:
            expected=expected_source_failure(exc) or (
                type(exc) is ValueError and str(exc) in {'Publication index moved during scan','Publication pages overlap during scan','Publication case metadata changed during scan'})
            technical_error=not expected
            error=type(exc).__name__;failure=source_failure(exc,next_url);break
        documents.update((d['id'],d) for d in page['documents']);seen.update(d['id'] for d in page['documents'])
        case_hints.update(page.get('case_hints',{}))
        next_url=page['next_url'];count+=1
    complete=next_url is None and len(seen)==first['total'] and error is None and not moved
    # A mismatch keeps a durable restart checkpoint; never treat omissions as deletion.
    checkpoint={'fingerprint':fingerprint,'next_url':next_url,'seen_ids':sorted(seen),'moved':moved}
    if next_url is None and not complete:checkpoint={}
    return {'documents':list(documents.values()),'case_hints':case_hints,'checkpoint':checkpoint,'source_complete':complete,
            'expected_count':first['total'],'observed_ids':sorted(seen),'error':error,'technical_error':technical_error,
            'source_url':PUBLICATIONS_URL,'parser_version':PARSER_VERSION,'failure':failure}
