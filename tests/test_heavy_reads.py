from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import parse_qs
import pytest
from bootstrap_io import CachedStore
from heavy_reads import seed, PASS_C_PAGE_SIZES
from metadata_delta import compact_amendments


def backend(count):
    rows=[dict(id=f'pn{i}',case_id='c',source_metadata={'result_checks':{'committee':{'state':'pending'}},
        'result_check_audit':{'old':{'source':'official','evidence':'preserve'}},'unknown_key':None}) for i in range(count)]
    calls=[]
    def read(query):
        calls.append(query);q=parse_qs(query.partition('?')[2]);selected=rows
        if 'id' in q:selected=[r for r in rows if r['id']==q['id'][0][3:]]
        return deepcopy([{'id':r['id']} for r in selected] if q['select']==['id'] else selected)
    api=SimpleNamespace(read=read,rpc=lambda *args:True)
    store=CachedStore(api);seed(store,{'psp_amendments':rows,'psp_document_versions':[]})
    return store,rows,calls


@pytest.mark.parametrize('count',[16,23,42,152])
def test_heavy_case_projection_preserves_complete_rows(count):
    store,rows,calls=backend(count)
    assert store.rows('psp_amendments','case_id','c')==rows
    assert len(calls)==1 and 'select=id&' in calls[0]
    returned=store.rows('psp_amendments','case_id','c');returned[0]['source_metadata'].clear()
    assert store.one('psp_amendments','pn0')==rows[0]
    assert len(calls)==1


def test_confirmed_delta_reuses_full_audit_without_heavy_refetch():
    store,rows,calls=backend(152)
    updated=deepcopy(rows[0]);updated['source_metadata']['result_checks']={'committee':{'state':'review'}}
    updated['source_metadata']['result_check_audit']['new']={'source':'official2'}
    payload=compact_amendments({'psp_amendments':[updated]},{rows[0]['id']:rows[0]})
    store.rpc('psp_apply_processing_delta',{'p_payload':payload})
    assert store.one('psp_amendments','pn0')==updated
    assert store.rows('psp_amendments','case_id','c')[0]==updated
    assert all('select=id' in q for q in calls)
    store.rpc('psp_apply_processing_delta',{'p_payload':payload})
    assert store.one('psp_amendments','pn0')==updated  # SQL's identical replay


def test_full_update_invalidates_only_affected_heavy_row():
    store,rows,calls=backend(42)
    store.rpc('psp_apply_processing_v2',{'p_payload':{'psp_amendments':[rows[0]]}})
    store.rows('psp_amendments','case_id','c')
    assert len(calls)==2
    assert 'select=id' in calls[0] and 'id=eq.pn0' in calls[1]


def test_queue_only_manifest_insert_preserves_seeded_heavy_entities():
    store,rows,calls=backend(152)
    store.api.rpc=lambda *args:1
    store.rpc('psp_apply_discovery',{'p_payload':{'psp_processing_jobs':[{'id':'j'}]}})
    assert store.one('psp_amendments','pn0')==rows[0] and not calls


def test_failed_chunk_discards_cache_and_resume_reads_authoritative_row():
    store,rows,calls=backend(2)
    def fail(*args):raise RuntimeError('injected chunk failure')
    store.api.rpc=fail
    with pytest.raises(RuntimeError):store.rpc('psp_apply_processing_delta',{'p_payload':{}})
    assert not store.entities
    assert store.one('psp_amendments','pn0')==rows[0]
    assert any('id=eq.pn0' in q for q in calls)


def test_stale_delta_and_audit_mutation_fail_before_rpc():
    store,rows,calls=backend(1)
    update=deepcopy(rows[0]);update['source_metadata']['result_checks']={}
    payload=compact_amendments({'psp_amendments':[update]},{'pn0':rows[0]})
    payload['psp_amendment_metadata_deltas'][0]['expected']['result_checks']['value']={'wrong':True}
    store.api.rpc=lambda *args:pytest.fail('stale cache must not write')
    with pytest.raises(ValueError,match='Stale'):store.rpc('psp_apply_processing_delta',{'p_payload':payload})


def test_unexpected_projection_identity_or_missing_row_fails_closed():
    store,_,_=backend(1);store.entities.clear()
    store.api.read=lambda q:[{'id':'absent'}] if 'select=id' in q else []
    with pytest.raises(ValueError,match='disappeared'):store.rows('psp_amendments','case_id','c')


def test_noop_unchanged_pn_and_bounded_full_snapshot_pages():
    _,rows,_=backend(152)
    assert compact_amendments({'psp_amendments':rows},{r['id']:r for r in rows})=={'psp_amendments':[]}
    assert PASS_C_PAGE_SIZES['psp_amendments']==2
