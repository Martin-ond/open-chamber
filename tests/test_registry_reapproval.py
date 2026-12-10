from copy import deepcopy
import pytest
import registry_reapproval as module
from test_provenance_enrichment import fixture


def prepared(monkeypatch):
    b,a,k=fixture()
    b['source_metadata']['registry_row']=['1','2','20']+['']*15
    a['source_metadata']['registry_row']=deepcopy(b['source_metadata']['registry_row'])
    a['source_metadata']['registry_row'][2]='21'
    b['metadata_hash']='old';a['metadata_hash']='new'
    monkeypatch.setattr(module,'registry_files',lambda body:body)
    monkeypatch.setattr(module,'parse_registry',lambda files:{'documents':[a]})
    cases=k.pop('approved_cases')
    e={key:b[key] for key in ('id','case_id','document_kind','metadata_hash')}
    return b,a,e,k,cases


def test_manual_reapproval_combines_separately_verified_registry_and_provenance(monkeypatch):
    b,a,e,k,c=prepared(monkeypatch)
    v=module.assess(e,b,a,registry_zip=b'official',provenance=k,approved_cases=c)
    p=module.proposal({'documents':[e]},[v],authorization='Explicit user instruction',timestamp='2026-10-03T00:00:00Z')
    assert p['kind']=='explicit_manual_current_state_reapproval'
    assert e['metadata_hash']=='old' and v['new_hash']=='new'


def test_new_drift_after_approval_is_rejected():
    e=dict(id='d',case_id='c',document_kind='print_document',metadata_hash='approved')
    module.assert_fresh({'documents':[e]},[e])
    with pytest.raises(ValueError):module.assert_fresh({'documents':[e]},[{**e,'metadata_hash':'new'}])


@pytest.mark.parametrize('change',['registry_identity','result','version','scope','source_removal'])
def test_strict_manual_reapproval_rejects_semantic_changes(monkeypatch,change):
    b,a,e,k,c=prepared(monkeypatch)
    if change=='registry_identity':a['source_metadata']['registry_row'][0]='other'
    elif change=='result':a['source_metadata']['result']='accepted'
    elif change=='version':k['after_versions'][0]['id']='different'
    elif change=='scope':a['case_id']='outside'
    elif change=='source_removal':k['after_links']=k['after_links'][1:]
    with pytest.raises(ValueError):module.assess(e,b,a,registry_zip=b'official',provenance=k,approved_cases=c)
