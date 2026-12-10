from copy import deepcopy
import pytest
from audit_amendment_storage import audit, delta, restore


@pytest.mark.parametrize('before,after', [
    ({}, {'missing': None}), ({'value': 3}, {'value': None}),
    ({'list': [1, 2]}, {'list': [2]}),
    ({'nested': {'a': 1, 'b': 2}}, {'nested': {'a': 3}}),
    ({'unicode': 'český text'}, {'unicode': 'jiný text'}),
])
def test_lossless_reverse_delta_preserves_exact_history(before, after):
    original = deepcopy(after)
    assert restore(after, delta(after, before)) == before
    assert after == original


def test_analysis_does_not_modify_evidence_and_accounts_repeated_sources():
    source = {'url': 'https://www.psp.cz/example', 'citation': 'official evidence ' * 40}
    state = {'sources': [source], 'state': 'review_required'}
    rows = []
    for pn in range(3):
        rows.append({'id': str(pn), 'source_metadata': {
            'result_checks': {'plenary': state},
            'result_check_audit': {str(i): {'venue': 'plenary', 'changed_at': str(i),
                'previous': state, 'reason': 'historical check'} for i in range(3)}}})
    prior = deepcopy(rows)
    result = audit(rows)
    assert rows == prior
    assert result['delta_model']['exact_history_reconstruction']
    assert result['delta_model']['saved_bytes'] > 0
    assert result['shared_evidence_model']['repeated_ratio'] > .5
    assert result['shared_evidence_model']['shared_across_pn'] > 0
