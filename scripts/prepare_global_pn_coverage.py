"""Prove zero from a complete official term inventory, never empty HTML."""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
sys.path.insert(0,str(Path(__file__).resolve().parent))
from pn_coverage import global_search_inventory
from foundation_identity import stable_key
from coverage import compare_coverage
from foundation_store import scope_row
from prepare_metadata_coverage import sql


def prepare(root):
    read=lambda name:json.loads((root/name).read_text(encoding='utf8'))
    directory=root/'metadata-sources-20260928'
    pages=[dict(url=f'https://www.psp.cz/sqw/sd.sqw?o=10&n={n}&k=3&ra=500&d=1',html=(directory/name).read_bytes())
           for n,name in ((1,'global-pn-search.html'),(2,'global-pn-search-2.html'))]
    inventory=global_search_inventory(pages,first_page_confirmation=(directory/'global-pn-search-1-confirm.html').read_bytes())
    if not inventory['complete']:raise ValueError(inventory['reason'])
    post=read('metadata-post.json'); snapshot=read('metadata-source-snapshot.json')
    checked=read('metadata-sources-20260928/global-pn-search-1-fetch.json')['checked_at']
    latest={}
    for c in sorted(post['coverage'],key=lambda c:c['checked_at'],reverse=True):latest.setdefault((c['scope_id'],c['dimension']),c)
    active={c['id'] for c in snapshot['cases'] if c['processing_scope']=='active'}
    official={k:v for k,v in inventory['identities'].items() if v in active}
    actual={a['id']:a['case_id'] for a in post['amendments'] if a['case_id'] in active}
    if official!=actual:raise ValueError('Global active PN identities differ from DB: reconcile before proving zero')
    checks=[]
    for path in directory.glob('*-audit.json'):
        observation=json.loads(path.read_text(encoding='utf8')); case=observation['case_id'];scope=case+':amendments'
        if case in inventory['identities'].values():raise ValueError('Not a zero scope: '+case)
        result=compare_coverage([],[],source_complete=True)
        result['details'].update(classification='DENOMINATOR_VERIFIED_ZERO',reason=inventory['reason'],
            previous_check_id=latest[(scope,'evidence')]['id'],period=10,global_records=len(inventory['identities']),
            active_records=len(official),global_expected_ids=[],
            evidence=[dict(source_url=p['url'],sha256=h) for p,h in zip(pages,inventory['page_hashes'])],
            paging=inventory['paging'],first_page_confirmation_sha256=inventory['page_hashes'][0],
            checked_at=checked,scope_reason='complete official written PN register for entire term; no entry for this exact case identity')
        checks.append(dict(id=stable_key('metadata-global-PN-zero',case,inventory['page_hashes']),scope_id=scope,
                           checked_at=checked,parser_version='pn-global-inventory-1',**result))
    if len(checks)!=176:raise ValueError('Unexpected authorized scope count')
    # PN UNKNOWN had masked additional absent document checks in the earlier
    # aggregate audit. Evidence rows exist; append their independent checks.
    registry=read('metadata-sources-20260928/registry.json')
    registry_fetch=read('metadata-sources-20260928/registry-fetch.json')
    documents=read('metadata-documents.json');scopes=[]
    for case in sorted(active):
        scope=case+':documents'
        if (scope,'evidence') in latest:continue
        expected=sorted(d['id'] for d in registry['documents'] if d['case_id']==case)
        actual=sorted(d['id'] for d in documents if d['case_id']==case and d['document_kind']=='print_document')
        if not expected or expected!=actual:raise ValueError('Document mismatch: '+case)
        result=compare_coverage(expected,actual,source_complete=True)
        result['details'].update(source=registry_fetch,expected_ids=expected,actual_ids=actual,previous_check_id=None,
                                reason='complete_official_print_document_registry')
        scopes.append(scope_row(scope,'case_documents',{},checked,case))
        checks.append(dict(id=stable_key('metadata-document-check',scope,registry_fetch['sha256']),scope_id=scope,
            checked_at=checked,parser_version='metadata-coverage-1',**result))
    payload=dict(scopes=scopes,checks=checks)
    (root/'metadata-global-zero-payload.json').write_text(json.dumps(payload,ensure_ascii=False),encoding='utf8')
    (root/'metadata-global-zero.sql').write_text(sql(payload),encoding='utf8')
    print('Official global PN',len(inventory['identities']),'active',len(official),'verified zeros',176,'additional document scopes',len(scopes))


if __name__=='__main__':prepare(Path(sys.argv[1]))
