"""Lease-local identity projection and confirmed-delta reuse. No source pruning.

Full before/after snapshots remain authoritative. This cache is enabled only
inside PASS C's exclusive lease, discarded at every window and on uncertainty.
Unknown/full writes invalidate affected entities; they never synthesize rows.
"""
from copy import deepcopy
from urllib.parse import parse_qsl, urlencode, quote

HEAVY_TABLES = {'psp_amendments', 'psp_document_versions'}
PASS_C_PAGE_SIZES = {'psp_amendments': 2, 'psp_document_versions': 8}


def seed(store, snapshot):
    store.heavy_reuse = True
    if not hasattr(store,'entities'):store.entities={}
    for table in HEAVY_TABLES:
        for row in snapshot[table]:
            store.entities[table, row['id']] = deepcopy(row)


def projected_read(store, query):
    table, _, raw = query.partition('?')
    params = parse_qsl(raw)
    if table not in HEAVY_TABLES or dict(params).get('select') != '*':
        return None
    conditions=dict(params)
    if set(conditions)=={'select','id'} and conditions['id'].startswith('eq.'):
        key=table,conditions['id'][3:]
        if key in store.entities:
            store.hits+=1
            return [deepcopy(store.entities[key])]
    if (getattr(store,'daily_version_reads',False) and table=='psp_document_versions'
            and set(conditions) in ({'select','id'},{'select','document_id'})
            and next(v for k,v in params if k!='select').startswith('eq.')):
        # The daily pass reads full data only for its selected document or
        # version. Fetch it directly, avoiding an identity scan plus N GETs.
        return None
    # Only identities decide membership. Never treat partial metadata as a full
    # entity, nor replace missing keys with null through a JSON projection.
    light = table + '?' + urlencode([(k, 'id' if k == 'select' else v) for k, v in params])
    if light not in store.cache:
        store.logical_reads += 1
        store.cache[light] = store.api.read(light)
    identities = [row['id'] for row in store.cache[light]]
    if len(identities) != len(set(identities)):
        raise ValueError('Duplicate identity in heavy read projection')
    if table == 'psp_amendments' and getattr(store, 'lazy_amendments', False):
        from transcript_read_context import preload_amendments
        preload_amendments(store, identities)
    result = []
    for identity in identities:
        key = table, identity
        if key not in store.entities:
            store.logical_reads += 1
            rows = store.api.read(table + '?select=*&id=eq.' + quote(identity, safe=''))
            if len(rows) != 1 or rows[0].get('id') != identity:
                raise ValueError('Heavy identity disappeared or changed during lease')
            store.entities[key] = deepcopy(rows[0])
        else:
            store.hits += 1
        result.append(deepcopy(store.entities[key]))
    return result


def retained_rows(store, name, args):
    """Plan cache updates before RPC, publish ONLY after confirmed transaction.

Mirrors the existing delta RPC's top-level merge and immutable audit append.
Full v2 upserts may normalize metadata, so require targeted authoritative read.
"""
    queue_only=name=='psp_apply_discovery' and set(args.get('p_payload',{}))=={'psp_processing_jobs'}
    if name not in ('psp_apply_processing_v2', 'psp_apply_processing_delta') and not queue_only:
        return {}
    payload = args['p_payload']
    retained = {k:v for k,v in store.entities.items() if k[0] in HEAVY_TABLES}
    for table in HEAVY_TABLES:
        for row in payload.get(table, []):
            retained.pop((table, row['id']), None)
    for delta in payload.get('psp_amendment_metadata_deltas', []):
        key = 'psp_amendments', delta['id']
        prior = retained.get(key)
        if prior is None:
            continue
        meta = prior.get('source_metadata', {})
        for field, value in delta['changes'].items():
            expected = delta['expected'][field]
            if field in meta and meta[field] == value:
                continue  # Exact replay, matching the SQL CAS contract.
            if (field in meta) != expected['present'] or (field in meta and meta[field] != expected['value']):
                raise ValueError('Stale cached amendment delta')
        history = meta.get('result_check_audit', {})
        if any(k in history and history[k] != v for k,v in delta['audit_append'].items()):
            raise ValueError('Cached audit append conflict')
        updated = deepcopy(prior)
        updated['source_metadata'].update(deepcopy(delta['changes']))
        if delta['audit_append']:
            updated['source_metadata']['result_check_audit'] = deepcopy(history)
            updated['source_metadata']['result_check_audit'].update(deepcopy(delta['audit_append']))
        retained[key] = updated
    return retained
