"""PN discovery disposition. Successful inspection is not a verified denominator."""
import hashlib
from urllib.parse import urlencode, urlsplit, parse_qs
from source_html import content_root
from foundation_identity import amendment_id

VERSION = 'pn-coverage-2'
NOT_APPLICABLE = {'Písemná interpelace'}


def retry_disposition(job, case, coverage, amendment_count=0):
    """Narrow administrative closure of the legacy inspected-UNKNOWN retry.

    A generic ValueError alone is insufficient. Require the durable unverified
    inventory checkpoint committed during the failed attempt, no PN to lose,
    and the exact discover_case retry state. No claim of zero or full coverage.
    """
    from datetime import datetime
    if job.get('job_type')!='discover_case' or job.get('state')!='retry' or job.get('last_error_code')!='ValueError':return None
    if amendment_count or coverage.get('status')!='unverified' or coverage.get('source_complete') is not False or coverage.get('expected_count') is not None:return None
    try:
        checked=datetime.fromisoformat(coverage['checked_at'].replace('Z','+00:00'))
        entered=datetime.fromisoformat(job['payload']['state_entered_at'].replace('Z','+00:00'))
        enqueued=datetime.fromisoformat(job['enqueued_at'].replace('Z','+00:00'))
        if checked<enqueued:return None
        if not 0<=(entered-checked).total_seconds()<=120:
            # A subsequent inspection can supersede an older duplicate retry,
            # but only with its explicit retained missing-table evidence/hash.
            d=coverage.get('details',{})
            if not (checked>=entered and d.get('reason')=='missing_or_ambiguous_pn_table'
                    and d.get('source_sha256') and d.get('source_url')==case.get('source_metadata',{}).get('history_url')):return None
    except (KeyError,ValueError,TypeError):return None
    details=coverage.get('details',{})
    if details.get('reason') not in (None,'missing_or_ambiguous_pn_table'):return None
    return dict(classification='PRINT_TYPE_NOT_APPLICABLE' if case.get('psp_type') in NOT_APPLICABLE else 'DENOMINATOR_UNKNOWN',
        reason='official_print_type_written_interpellation' if case.get('psp_type') in NOT_APPLICABLE else
            'legacy_discovery_committed_unknown_inventory_then_raised_ValueError',
        coverage_check_id=coverage['id'],last_source_check_at=coverage['checked_at'],
        source_evidence=details,scope_complete=False,administrative_job_closure=True,version=VERSION)


def search_url(case):
    return 'https://www.psp.cz/sqw/sd.sqw?' + urlencode(dict(
        o=case['period'], k=4, d=1, fq_ct=case['print_no'], ra=500))


def search_inventory(html, case, url):
    """Independently enumerate positive search results. Empty markup is UNKNOWN.

    sd.sqw returns an empty div without a count/filter echo for zero results;
    that response cannot establish zero. A filled page at its limit is also
    incomplete until pagination is verified.
    """
    q = parse_qs(urlsplit(url).query)
    expected = dict(o=str(case['period']), k='4', d='1', fq_ct=str(case['print_no']), ra='500')
    unknown = dict(complete=False, expected_ids=None, reason='search_scope_unverified')
    if any(q.get(k) != [v] for k, v in expected.items()) or set(q) != set(expected): return unknown
    root = content_root(html)
    tables = root.select('.search-results table')
    if len(tables) != 1: return {**unknown, 'reason':'search_empty_or_ambiguous_without_explicit_denominator'}
    rows = tables[0].find_all('tr')
    header = [' '.join(c.get_text(' ', strip=True).split()).casefold() for c in rows[0].find_all(['td','th'])]
    if header != ['číslo', 'název dokumentu', 'navrhovatel', 'popis']: return unknown
    identities = []
    for row in rows[1:]:
        cells = row.find_all('td', recursive=False)
        if len(cells) != 4: return unknown
        pn = cells[0].find('a', href=True); parent = cells[1].find('a', href=True)
        if not pn or not parent: return unknown
        p = parse_qs(urlsplit(pn['href']).query); c = parse_qs(urlsplit(parent['href']).query)
        if c.get('t') != [str(case['print_no'])] or c.get('o') != [str(case['period'])]: return unknown
        number = pn.get_text(strip=True)
        if not number.isdigit() or p.get('cd') != [number] or p.get('o') != [str(case['period'])]: return unknown
        if 'Písemné pozměňovací návrhy' not in cells[1].get_text(' ',strip=True): return unknown
        identities.append(amendment_id(case['period'], number))
    if not identities or len(identities) >= 500 or len(set(identities)) != len(identities): return unknown
    if root.select('.pagination, .pager, .paging'): return {**unknown, 'reason':'search_pagination_requires_verification'}
    return dict(complete=True, expected_ids=sorted(identities), reason='scoped_positive_search_inventory')


def global_search_inventory(pages, *, period=10, first_page_confirmation=None):
    """A fully enumerated official written-PN search can prove scoped absence.

    Follow the actual PSP paging links (k=3), validate every row's term/type,
    require contiguous pages and a short terminal page, and re-fetch page one.
    Never use a lone empty per-print search as proof of zero.
    """
    from urllib.parse import urljoin
    from foundation_identity import case_id
    unknown = dict(complete=False, reason='global_search_enumeration_unverified')
    if not pages or not first_page_confirmation or pages[0]['html'] != first_page_confirmation:
        return {**unknown, 'reason':'global_search_snapshot_changed_or_not_confirmed'}
    identities={}; links_by_page=[]; hashes=[]
    for number, page in enumerate(pages, 1):
        parsed=urlsplit(page['url']); query=parse_qs(parsed.query)
        if parsed.scheme!='https' or parsed.hostname!='www.psp.cz' or parsed.path!='/sqw/sd.sqw':return unknown
        expected={'o':[str(period)],'n':[str(number)],'k':['3'],'ra':['500'],'d':['1']}
        if query != expected:return unknown
        root=content_root(page['html']); tables=root.select('.search-results table')
        if len(tables)!=1:return unknown
        rows=tables[0].find_all('tr')
        header=[' '.join(c.get_text(' ',strip=True).split()).casefold() for c in rows[0].find_all(['td','th'])]
        if header!=['číslo','název dokumentu','navrhovatel','popis']:return unknown
        if (number<len(pages) and len(rows)-1!=500) or (number==len(pages) and not 0<len(rows)-1<500):return unknown
        paging=root.select('.paging .pages')
        if len(paging)!=1 or [x.get_text(strip=True) for x in paging[0].find_all('strong')]!=[str(number)]:return unknown
        neighbours=set()
        for link in paging[0].find_all('a',href=True):
            target=urlsplit(urljoin(page['url'],link['href']))
            if target.scheme!='https' or target.hostname!='www.psp.cz' or target.path!='/sqw/sd.sqw':return unknown
            q=parse_qs(target.query)
            if {k:v for k,v in q.items() if k!='n'}!={k:v for k,v in expected.items() if k!='n'}:return unknown
            try:n=int(q['n'][0])
            except (KeyError,ValueError):return unknown
            if not 1<=n<=len(pages):return unknown
            neighbours.add(n)
        if number<len(pages) and number+1 not in neighbours:return unknown
        if number>1 and number-1 not in neighbours:return unknown
        links_by_page.append(sorted(neighbours))
        for row in rows[1:]:
            cells=row.find_all('td',recursive=False)
            if len(cells)!=4:return unknown
            pn=cells[0].find('a',href=True); parent=cells[1].find('a',href=True)
            if not pn or not parent:return unknown
            if urlsplit(pn['href']).path!='sd.sqw' or urlsplit(parent['href']).path!='historie.sqw':return unknown
            number_text=pn.get_text(strip=True); p=parse_qs(urlsplit(pn['href']).query); c=parse_qs(urlsplit(parent['href']).query)
            if not number_text.isdigit() or p!={'cd':[number_text],'o':[str(period)]}:return unknown
            if set(c)!={'t','o'} or c['o']!=[str(period)] or len(c['t'])!=1 or not c['t'][0].isdigit():return unknown
            if 'Písemné pozměňovací návrhy' not in cells[1].get_text(' ',strip=True):return unknown
            identity=amendment_id(period,number_text)
            if identity in identities:return {**unknown,'reason':'duplicate_global_search_identity'}
            identities[identity]=case_id(period,c['t'][0])
        hashes.append(hashlib.sha256(page['html']).hexdigest())
    return dict(complete=True,period=period,identities=identities,page_hashes=hashes,paging=links_by_page,
                reason='complete_official_term_written_PN_register_contiguous_pages_confirmed')


def fetch_global_inventory(fetch, *, period=10, max_pages=4):
    """Metadata only; caller enforces the normal request/runtime budget."""
    pages=[]; observations=[]
    for number in range(1,max_pages+1):
        url=f'https://www.psp.cz/sqw/sd.sqw?o={period}&n={number}&k=3&ra=500&d=1'
        response=fetch(url)
        if getattr(response,'url',None) and response.url!=url:
            return dict(complete=False,reason='global_search_redirect_scope_unverified')
        pages.append(dict(url=url,html=response.content))
        observations.append(dict(source_url=url,sha256=hashlib.sha256(response.content).hexdigest()))
        root=content_root(response.content); next_page=root.select('.paging a.next')
        if len(root.select('.search-results table'))!=1:
            return dict(complete=False,reason='global_search_table_missing',evidence=observations)
        if not next_page:
            confirmation=fetch(pages[0]['url'])
            result=global_search_inventory(pages,period=period,first_page_confirmation=confirmation.content)
            return {**result,'evidence':observations,'confirmation_sha256':hashlib.sha256(confirmation.content).hexdigest()}
    return dict(complete=False,reason='global_search_bounded_page_limit',evidence=observations)


def disposition(found, case, now, url, data, *, search=None, search_error=None):
    result = dict(version=VERSION, checked_at=now, source_url=url,
                  source_sha256=hashlib.sha256(data).hexdigest(),
                  observation='PN_TABLE_PRESENT' if found['complete'] or found.get('table_count',0)>0 else 'PN_TABLE_ABSENT',
                  classification='DENOMINATOR_UNKNOWN', reason=found.get('reason','table_parsed'))
    if found['complete']:
        result['classification'] = 'PN_TABLE_PRESENT' if found['expected_ids'] else 'DENOMINATOR_VERIFIED_ZERO'
    elif case.get('psp_type') in NOT_APPLICABLE:
        result.update(classification='PRINT_TYPE_NOT_APPLICABLE', reason='official_print_type_written_interpellation')
    if search is not None: result['independent_search'] = search
    if search_error: result['independent_search'] = dict(classification='FETCH_FAILED', reason=search_error)
    if search and search['complete']:
        if found['complete'] and found['expected_ids'] != search['expected_ids']:
            result.update(classification='DENOMINATOR_UNKNOWN', reason='official_source_inventory_conflict')
        elif not found['complete']:
            result.update(classification='DENOMINATOR_UNKNOWN', reason='search_inventory_requires_document_evidence')
    return result
