"""Read-only release audit. Network and storage are dependency-injected.

This module never invokes an RPC, worker, discovery persistence or queue claim.
The registry is authoritative only for registry document evidence, not all PN.
"""
from coverage import compare_coverage
from psp_registry import discover_registry


def inspect(read,fetch):
    registry=discover_registry(fetch)
    cases=read('psp_cases?select=id,metadata_hash')
    docs=read('psp_documents?select=id,case_id,document_kind,metadata_hash')
    known={c['id']:c for c in cases}
    documents={d['id']:d for d in docs if d['document_kind']=='print_document'}
    return {'writes':False,'registry_snapshot_sha256':registry['snapshot_hash'],
        'cases':compare_coverage([c['id'] for c in registry['cases']],known,source_complete=True),
        'documents':compare_coverage([d['id'] for d in registry['documents']],documents,source_complete=True),
        'changed_case_ids':[c['id'] for c in registry['cases'] if known.get(c['id'],{}).get('metadata_hash')!=c['metadata_hash']],
        'changed_document_ids':[d['id'] for d in registry['documents'] if documents.get(d['id'],{}).get('metadata_hash')!=d['metadata_hash']],
        'pn_coverage':'Requires each print history denominator; not inferred from registry counts',
        'deletion_authorized':False}


def main(argv=None):
    import argparse,json,os
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--read-only',action='store_true',help='Explicitly allow PSP fetch and authenticated DB SELECTs')
    args=parser.parse_args(argv)
    if not args.read_only:
        print(json.dumps({'writes':False,'network':False,'mode':'shadow_plan'}))
        return 0
    import runtime
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    result=inspect(lambda q:runtime.get_all(api,key,q),runtime.source_get)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__':raise SystemExit(main())
