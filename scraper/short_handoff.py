"""Bounded Foundation admission for observations carried by collect-lite."""
from datetime import datetime
import hashlib
import re
from urllib.parse import parse_qs, quote, urlsplit

from foundation_identity import case_id, document_id
from foundation_store import FoundationStore, PUBLICATIONS_SCOPE, make_bundle
from processing_queue import make_job
from psp_registry import metadata_hash, publication_category
from source_html import content_root, document_links


def publication_heading(html,no):
    heading=content_root(html).find('h1')
    match = re.fullmatch(r'Sněmovní tisk '+no+r'(?:\s+(.+))?',
                         ' '.join(heading.stripped_strings) if heading else '', re.I)
    if not match:
        raise ValueError('History does not identify the selected print')
    return match[1]


def admit_publications(store, no, response, pending, now):
    """Match exact RSS identities to official history links before admission."""
    from foundation_worker import STOPPED_DISCOVERY_CASES
    identity=case_id(10,no)
    if identity in STOPPED_DISCOVERY_CASES:
        return set()
    url=f'https://www.psp.cz/sqw/historie.sqw?o=10&t={no}'
    title=publication_heading(response.text,no)
    linked = {}
    for label, href, context in document_links(response.text, url):
        parts = urlsplit(href)
        q = {k.lower(): v for k, v in parse_qs(parts.query).items()}
        suffix = q.get('ct1', [])
        if (parts.scheme == 'https' and parts.netloc in {'www.psp.cz','psp.cz','public.psp.cz'}
                and parts.path == '/sqw/text/tiskt.sqw' and q.get('o') == ['10']
                and q.get('ct') == [no] and len(suffix) == 1 and label == no+'/'+suffix[0]):
            linked[label] = ' '.join(context.split())
    cases = store.read('psp_cases?select=id,processing_scope&id=eq.'+quote(identity,safe=''))
    documents = []
    sha = hashlib.sha256(response.content).hexdigest()
    for ref, observed in pending.items():
        if ref not in linked:
            continue
        suffix = ref.split('/')[1]
        typ = ('Souhrn pozměňovacích návrhů' if observed.get('kind') == 'amendment_summary'
               else 'Usnesení' if re.search(r'usnesení',linked[ref],re.I) else 'Sněmovní tisk')
        stamp = datetime.fromisoformat(observed['published_at'])
        if stamp.tzinfo is None:
            continue
        row = dict(id=document_id(10,no,suffix),case_id=identity,document_kind='print_document',
                   full_reference=ref,title=(observed.get('title') or (title if suffix=='0' else None) or ref)[:500],
                   psp_type=typ,category=publication_category(typ,suffix=='0'),
                   published_on=None,published_at=stamp.isoformat(),published_precision='timestamp',
                   source_metadata={'source_url':url,
                       'document_url':f'https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct={no}&ct1={suffix}',
                       'publication_source_url':'https://www.psp.cz/rss/tisky.rss',
                       'publication_history_sha256':sha})
        row['metadata_hash'] = metadata_hash(row)
        documents.append(row)

    if not documents:
        return set()
    ids = ','.join(d['id'] for d in documents)
    known = store.read('psp_documents?select=id,case_id,full_reference,document_kind,published_on,published_at&id=in.'+quote('('+ids+')',safe=''))
    expected = {d['id']:d for d in documents}
    if any((row['case_id'],row['full_reference'],row['document_kind']) != (identity, expected[row['id']]['full_reference'],'print_document') for row in known):
        raise ValueError('Publication canonical identity STOP')
    confirmed={r['full_reference'] for r in known if r.get('published_on') or r.get('published_at')}
    undated={r['id'] for r in known if r['full_reference'] not in confirmed}
    admissions=[d for d in documents if d['full_reference'] not in confirmed]
    inserts=[d for d in admissions if d['id'] not in undated]
    if not admissions:
        return confirmed
    # The next full registry pass enriches an otherwise unknown new print. An
    # annex alone cannot create a case or infer its phase.
    new_cases = []
    if not cases:
        base = next((d for d in inserts if d['full_reference']==no+'/0'),None)
        if not base:
            return confirmed
        case = dict(id=identity,period=10,print_no=no,title=base['title'],psp_type='unknown',
                    lifecycle='unknown',processing_scope='active',scope_reasons=['new_publication'],
                    source_metadata={'history_url':url,'source_url':url})
        case['metadata_hash'] = metadata_hash(case)
        new_cases.append(case)
    # Reuse the publications scope and its worker; leave its full inventory
    # checkpoint, case metadata, and existing document versions untouched.
    if not store.read('psp_coverage_scopes?select=id&id=eq.'+quote(PUBLICATIONS_SCOPE,safe='')):
        return confirmed
    payload = make_bundle(new_cases,admissions,scope_id=PUBLICATIONS_SCOPE,category='publications',
                          checkpoint={},source_url=url,parser_version='short-publications-1',now=now)
    payload.pop('psp_coverage_scopes')
    for source in payload['psp_source_references']:
        if source['original_url']==url:
            source['source_metadata']['content_sha256']=sha
    payload['psp_documents']=[{key:d[key] for key in ('id','published_precision','published_at','last_verified_at')}
                              if d['id'] in undated else d for d in payload['psp_documents']]
    payload['psp_processing_jobs'] = [
        {**make_job(PUBLICATIONS_SCOPE,'document',d['id'],'discover_document',d['metadata_hash'],now),
         'attempts':0,'lease_owner':None,'lease_until':None,'completed_at':None,'last_error_code':None}
        for d in inserts if new_cases or cases[0]['processing_scope']=='active']
    expected_writes = sum(map(len,payload.values()))
    ack = store.apply(payload)
    if type(ack) is not int or ack != expected_writes:
        from sync_foundation import _daily_outcome
        _daily_outcome({'uncertain_write':True})
    return confirmed | {d['full_reference'] for d in admissions}


def publication_store(api,key):
    import runtime
    from run_sync import rpc
    return FoundationStore(lambda name,payload:rpc(api,key,name,payload),
                           lambda query:runtime.get_all(api,key,query,count_scoped=True))
