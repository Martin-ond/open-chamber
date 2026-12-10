"""Explicit fingerprint snapshot; full REST snapshot remains available unchanged.

Receipts are immutable observations from the read-only RPC. Projection objects
are never seeded into CachedStore as complete rows. SHA256 substitution happens
only inside this module's guard adapter, never in processing/result inputs.
"""
from copy import deepcopy
import json
import hashlib
import time
from urllib.parse import quote
from foundation_pilot import LEGACY, FOUNDATION

HEAVY = ('psp_amendments', 'psp_document_versions')
RPC = 'psp_snapshot_fingerprints'


class Snapshot(dict):
    def __init__(self):
        super().__init__(); self.receipts = {}; self.targeted = {}; self.metrics = []; self.content_cache = {}


def full_row(api, table, receipt):
    response = api.rpc(RPC, dict(p_table=table,p_ids=[receipt['id']],p_limit=1,p_full=True))
    rows = response.get('rows', [])
    if response.get('contract') != 1 or response.get('table') != table or response.get('total') != 1 or len(rows) != 1:
        raise ValueError('Targeted snapshot identity missing')
    row = rows[0]
    if row['id'] != receipt['id'] or row['row_hash'] != receipt['row_hash']:
        raise ValueError('Targeted snapshot changed after receipt')
    if row['full_row']['id'] != receipt['id']:
        raise ValueError('Targeted snapshot wrong identity')
    return row['full_row']


def capture(api, previous=None, clock=time.monotonic):
    result = Snapshot()
    if previous is not None: result.content_cache = dict(previous.content_cache)
    for table, order in {**LEGACY, **FOUNDATION}.items():
        start = clock(); calls = api.calls; size = api.bytes; seconds = api.seconds
        wire=getattr(api,'wire_bytes',0);wire_calls=getattr(api,'wire_measured_calls',0)
        targets = 0
        if table in LEGACY:
            proof=api.rpc(RPC,dict(p_table=table))
            if proof.get('contract')!=1 or proof.get('table')!=table or proof.get('kind')!='table_digest':
                raise ValueError('Legacy snapshot digest contract mismatch')
            result[table]=[dict(row_count=proof['total'],row_sha256=proof['sha256'])]
        elif table not in HEAVY:
            result[table] = api.read(table+'?select=*&order='+order)
        else:
            prior = previous.receipts.get(table,{}) if previous is not None else {}
            receipts = {}; cursor = None; limit = 8; total = None
            # Only a bounded known-hash page is sent; membership is always server-enumerated.
            while True:
                known = dict((k,v['row_hash']) for k,v in sorted(prior.items()) if cursor is None or k > cursor)
                known = dict(list(known.items())[:limit])
                page = api.rpc(RPC,dict(p_table=table,p_after=cursor,p_limit=limit,p_known=known))
                if page.get('contract') != 1 or page.get('table') != table:
                    raise ValueError('Snapshot contract mismatch')
                if total is not None and page['total'] != total:
                    raise ValueError('Snapshot membership changed during pagination')
                total = page['total']; rows = page['rows']
                for receipt in rows:
                    identity = receipt['id']
                    if identity in receipts or (cursor is not None and identity <= cursor):
                        raise ValueError('Snapshot duplicate or unordered identity')
                    if 'projection' not in receipt:
                        if identity not in prior or prior[identity]['row_hash'] != receipt['row_hash']:
                            raise ValueError('Unknown snapshot hash-only receipt')
                        receipt = deepcopy(prior[identity])
                    elif previous is not None and (identity not in prior or prior[identity]['row_hash'] != receipt['row_hash']):
                        result.targeted[table,identity] = full_row(api,table,receipt); targets += 1
                        result.content_cache[table,identity,receipt['row_hash']] = result.targeted[table,identity]
                    receipts[identity] = receipt
                if page['complete']:
                    if page['next'] is not None or len(receipts) != total:
                        raise ValueError('Incomplete snapshot inventory')
                    break
                if not rows or page['next'] != rows[-1]['id']:
                    raise ValueError('Invalid snapshot continuation')
                cursor = page['next']
                byte_count = len(json.dumps(page,ensure_ascii=False).encode())
                # Hash-only responses are tiny even when the server must detoast
                # large PN history. Do not grow their page to 64 on wire size alone.
                ceiling=8 if table=='psp_amendments' else 64
                limit = max(1,min(ceiling,int(limit*1048576/max(byte_count,1))))
            result.receipts[table] = receipts
            result[table] = [deepcopy(v['projection']) for v in receipts.values()]
        result.metrics.append(dict(table=table,seconds=clock()-start,calls=api.calls-calls,
            bytes=api.bytes-size,http_seconds=api.seconds-seconds,targeted_heavy_reads=targets,
            wire_bytes=(getattr(api,'wire_bytes',0)-wire) if getattr(api,'wire_measured_calls',0)-wire_calls==api.calls-calls else None,
            wire_measured_calls=getattr(api,'wire_measured_calls',0)-wire_calls,
            rows=proof['total'] if table in LEGACY else len(result[table])))
    return result


class DeferredTextRow(dict):
    """Processing-only version projection; hydrate text only on actual access."""
    def __init__(self,row,loader):
        super().__init__(row); self.loader=loader

    def get(self,key,default=None):
        if key=='extracted_text' and key not in self:
            self['extracted_text']=self.loader()['extracted_text']
        return super().get(key,default)

    def __getitem__(self,key):
        if key=='extracted_text' and key not in self: self.get(key)
        return super().__getitem__(key)

    def __deepcopy__(self,memo):
        return DeferredTextRow(deepcopy(dict(self),memo),self.loader)


def processing_view(snapshot,api):
    view=dict(snapshot)
    doc_cases={d['id']:d['case_id'] for d in snapshot['psp_documents']}
    doc_categories={d['id']:d.get('category') for d in snapshot['psp_documents']}
    def load(receipt):
        key=('psp_document_versions',receipt['id'],receipt['row_hash'])
        if key not in snapshot.content_cache:
            # Manifest date parsing needs text, not complete version metadata.
            # Prefetch at most eight already-enumerated versions of this case.
            case=doc_cases[receipt['projection']['document_id']]
            category=doc_categories[receipt['projection']['document_id']]
            candidates=[r for r in snapshot.receipts['psp_document_versions'].values()
                if doc_cases[r['projection']['document_id']]==case
                and doc_categories[r['projection']['document_id']]==category
                and ('psp_document_versions',r['id'],r['row_hash']) not in snapshot.content_cache]
            batch=[receipt]+[r for r in candidates if r['id']!=receipt['id']][:7]
            wanted={r['id']:r for r in batch}
            rows=api.read('psp_document_versions?select=id,extracted_text&id=in.('+','.join(quote(i,safe='') for i in wanted)+')')
            if len(rows)!=len(wanted) or {r['id'] for r in rows}!=set(wanted):
                raise ValueError('Targeted text membership changed')
            for row in rows:
                p=wanted[row['id']]
                sha=hashlib.sha256(json.dumps(row['extracted_text'],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
                if sha!=p['text_hash']:raise ValueError('Targeted text changed after snapshot')
                snapshot.content_cache['psp_document_versions',row['id'],p['row_hash']]=row
        return snapshot.content_cache[key]
    view['psp_document_versions']=[DeferredTextRow(deepcopy(r),lambda p=snapshot.receipts['psp_document_versions'][r['id']]:load(p))
                                   for r in snapshot['psp_document_versions']]
    return view


def guard_view(snapshot):
    """Exact per-value digests replace only fields explicitly hashed by the RPC."""
    view = deepcopy(dict(snapshot))
    for row in view['psp_amendments']:
        receipt = snapshot.receipts['psp_amendments'][row['id']]
        if receipt['audit_present']:
            row['source_metadata']['result_check_audit'] = receipt['audit_entries']
    for row in view['psp_document_versions']:
        row['extracted_text'] = {'stored_json_sha256':snapshot.receipts['psp_document_versions'][row['id']]['text_hash']}
    return view


def verify(before, after, campaign, event_receipts=None):
    from run_bootstrap import verify_integrity
    from result_maintenance import verify_pass_c
    cases = {d['case_id'] for d in campaign['documents']}
    documents = {d['id'] for s in (before,after) for d in s['psp_documents'] if d['case_id'] in cases}
    # Never let projections conceal a change outside approved processing scope.
    for table in HEAVY:
        old = before.receipts[table]; new = after.receipts[table]
        if not set(old) <= set(new): raise ValueError('Snapshot source row removed')
        for identity, prior in old.items():
            row = prior['projection']
            scoped = row.get('case_id') in cases or row.get('document_id') in documents
            if prior['row_hash'] != new[identity]['row_hash']:
                if not scoped: raise ValueError('Unrelated heavy row changed')
                if (table,identity) not in after.targeted:
                    raise ValueError('Changed heavy row lacks targeted verification')
    old_view,new_view = guard_view(before),guard_view(after)
    result = verify_integrity(old_view,new_view,campaign,allow_new_case_documents=True,event_receipts=event_receipts or {})
    result.update(verify_pass_c(old_view,new_view,campaign))
    return {**result,'fingerprint_contract':1,'heavy_history_checked':True}
