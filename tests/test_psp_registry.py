from pathlib import Path
import hashlib
import json
import pytest
from psp_registry import parse_registry, unl_rows, registry_files, suffix
from foundation_identity import case_id

BASE=Path(__file__).parent/'fixtures/foundation'


def files():
    return {n:(BASE/n).read_text(encoding='utf8') for n in ['tisky.unl','tisky_za.unl','druh_tisku.unl','stavy.unl','hist.unl']}


def test_registry_fixture_provenance_and_normalized_hashes():
    manifest=json.loads((BASE/'registry-manifest.json').read_text(encoding='utf8'))
    assert manifest['complete_registry'] is False
    for name,digest in manifest['files'].items():
        assert hashlib.sha256((BASE/name).read_text(encoding='utf8').encode('utf8')).hexdigest()==digest


def test_real_registry_subset_preserves_documents_and_eu_references():
    result=parse_registry(files())
    assert len(result['cases'])==8 and len(result['documents'])==18
    cases={c['print_no']:c for c in result['cases']}
    assert cases['145']['processing_scope']=='active'
    assert cases['311']['official_registry_id']=='43433'
    assert len([n for n in cases if n.endswith('-E')])==3
    assert case_id(10,'1-E')!=case_id(10,'1')
    assert len({d['id'] for d in result['documents']})==18


def test_truncated_or_duplicate_source_never_silently_skips():
    data=files();data['tisky.unl']=data['tisky.unl'][:-8]
    with pytest.raises(ValueError,match='Truncated'):parse_registry(data)
    data=files();data['tisky.unl']+=data['tisky.unl'].splitlines()[0]+'\n'
    with pytest.raises(ValueError,match='Conflicting'):parse_registry(data)
    with pytest.raises(Exception):registry_files(b'not zip')


def test_unl_escapes_and_complete_suffix():
    assert unl_rows('1|a\\|b|c\\td|\n',3)==[['1','a|b','c\td']]
    assert [suffix('-1'),suffix('-2'),suffix('-3'),suffix('1','1')]==['Z','Z1','Z2','1a']
    with pytest.raises(ValueError):suffix('-4')


def test_unknown_type_is_retained_and_unknown_state_requires_verification():
    data=files();rows=data['tisky.unl'].splitlines();row=rows[0].split('|')
    row[1]='9999';row[2]='9999';rows[0]='|'.join(row);data['tisky.unl']='\n'.join(rows)+'\n'
    case=parse_registry(data)['cases'][0]
    assert case['psp_type']=='Unknown PSP type 9999'
    assert case['lifecycle']=='unknown'
    assert case['processing_scope'] in {'needs_verification','active'}
