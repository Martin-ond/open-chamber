"""Lease-local lazy audit reads for result preparation, not a new audit model.

Current fields are the exact RPC projection. Historical values remain in the DB
and are loaded, with the original row receipt checked, if actually inspected.
Only append planning can avoid loading them. No lazy object is JSON serializable.
"""
from collections.abc import MutableMapping
from copy import deepcopy
from urllib.parse import quote, urlencode
from light_snapshot import full_row, RPC


class AuditBase:
    def __init__(self, api, receipt):
        self.api, self.receipt = api, deepcopy(receipt)
        self.keys = frozenset(receipt['audit_entries'])
        self.values = None

    def read(self):
        if self.values is None:
            self.values = full_row(self.api, 'psp_amendments', self.receipt)['source_metadata']['result_check_audit']
            if set(self.values) != self.keys:
                raise ValueError('Audit receipt membership mismatch')
        return self.values


class AuditHistory(MutableMapping):
    def __init__(self, base, appended=None):
        self.base, self.appended = base, appended or {}

    def __iter__(self):
        return iter(sorted(self.base.keys | self.appended.keys()))

    def __len__(self):
        return len(self.base.keys | self.appended.keys())

    def __contains__(self, key):
        return key in self.base.keys or key in self.appended

    def __getitem__(self, key):
        return deepcopy(self.base.read()[key] if key in self.base.keys else self.appended[key])

    def __setitem__(self, key, value):
        if key in self.base.keys:
            if self[key] != value:
                raise ValueError('Amendment audit mutation refused')
        else:
            self.appended[key] = deepcopy(value)

    def __delitem__(self, key):
        if key in self.base.keys:
            raise ValueError('Amendment audit removal refused')
        del self.appended[key]

    def __deepcopy__(self, memo):
        return AuditHistory(self.base, deepcopy(self.appended, memo))

    def __eq__(self, other):
        if isinstance(other, AuditHistory) and self.base is other.base:
            return self.appended == other.appended
        if not isinstance(other, (dict, AuditHistory)):
            return False
        return dict(self) == dict(other)


def audit_append(prior, proposed):
    """Exact append against the SAME immutable receipt, never hash/value equality."""
    if isinstance(prior, AuditHistory) and isinstance(proposed, AuditHistory) and prior.base is proposed.base:
        if any(k not in proposed.appended or proposed.appended[k] != v for k,v in prior.appended.items()):
            raise ValueError('Amendment audit mutation refused')
        return {k:deepcopy(v) for k,v in proposed.appended.items() if k not in prior.appended}
    if any(k not in proposed or proposed[k] != v for k,v in prior.items()):
        raise ValueError('Amendment audit mutation refused')
    return {k:deepcopy(v) for k,v in proposed.items() if k not in prior}


def preload_amendments(store, ids, *, case_id=None):
    """Load exact current PN projections with receipt-backed lazy audit history."""
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate amendment identity')
    missing = sorted(i for i in ids if ('psp_amendments',i) not in store.entities)
    for start in range(0,len(missing),8):
        batch = missing[start:start+8]
        response = store.api.rpc(RPC,dict(p_table='psp_amendments',p_ids=batch,p_limit=len(batch)))
        receipts = response.get('rows',[])
        if (response.get('contract') != 1 or response.get('table') != 'psp_amendments'
                or response.get('total') != len(batch) or not response.get('complete')
                or len(receipts) != len(batch) or {r['id'] for r in receipts} != set(batch)):
            raise ValueError('Incomplete preparation receipt batch')
        for receipt in receipts:
            row = deepcopy(receipt['projection'])
            if row['id'] != receipt['id'] or (case_id is not None and row['case_id'] != case_id):
                raise ValueError('Wrong preparation receipt identity/case')
            if receipt['audit_present']:
                row['source_metadata']['result_check_audit'] = AuditHistory(AuditBase(store.api,receipt))
            store.entities['psp_amendments',row['id']] = row


def preload(store, snapshot, case_id, *, include_versions=True):
    """Fresh bounded receipts; no stale snapshot projection promoted to full row.

The optional snapshot argument is reserved for the comparison harness. Production
uses the same current DB reads even after earlier jobs changed this case.
"""
    if not getattr(store, 'heavy_reuse', False):
        return
    rows = store.api.read('psp_amendments?select=id&case_id=eq.' + quote(case_id, safe=''))
    ids = [r['id'] for r in rows]
    if len(set(ids)) != len(ids):
        raise ValueError('Duplicate amendment identity')
    preload_amendments(store, ids, case_id=case_id)
    store.cache['psp_amendments?'+urlencode(dict(select='id',case_id='eq.'+case_id))]=rows
    if not include_versions:
        return
    # The existing parser visits ALL positions/proposals versions. Batch exactly
    # that same inventory; do not prune PN documents or infer applicability.
    documents=store.rows('psp_documents','case_id',case_id)
    document_ids=sorted(d['id'] for d in documents if d.get('category') in {'positions','proposals'})
    def cached_versions(identity):
        key='psp_document_versions?'+urlencode(dict(select='id',document_id='eq.'+identity))
        known=store.cache.get(key)
        return known is not None and all(('psp_document_versions',v['id']) in store.entities for v in known)
    document_ids=[i for i in document_ids if not cached_versions(i)]
    for start in range(0,len(document_ids),50):
        group=document_ids[start:start+50]
        values=','.join('"'+i+'"' for i in group)
        versions=store.api.read('psp_document_versions?select=*&document_id=in.'+quote('('+values+')',safe=''))
        if len({v['id'] for v in versions})!=len(versions) or any(v['document_id'] not in group for v in versions):
            raise ValueError('Unexpected transcript version membership')
        for v in versions:
            store.entities['psp_document_versions',v['id']]=deepcopy(v)
        for identity in group:
            key='psp_document_versions?'+urlencode(dict(select='id',document_id='eq.'+identity))
            store.cache[key]=[{'id':v['id']} for v in versions if v['document_id']==identity]
