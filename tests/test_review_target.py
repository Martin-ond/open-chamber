import pytest

from review_target import check_database_environment


def test_missing_historical_operator_evidence_prevents_replay(monkeypatch, tmp_path):
    import foundation_history as history
    import foundation_history_retry as retry

    def prohibited(*args, **kwargs):
        pytest.fail('A missing local approval must stop before calls to GitHub')

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(history, 'gh', prohibited)
    monkeypatch.setattr(history, 'gh_post', prohibited)
    for read in (
        history.payment_addendum, history.billing_addendum, history.evidence_addendum,
        history.ci_resume_addendum, retry.addendum,
    ):
        with pytest.raises(FileNotFoundError):
            read()


@pytest.mark.parametrize('address',['http://127.0.0.1:54321','http://[::1]:54321','https://db.invalid'])
def test_review_targets(monkeypatch,address):
    monkeypatch.setenv('SUPABASE_URL',address)
    check_database_environment()


@pytest.mark.parametrize('address',['https://hosted-example.supabase.co','http://127.0.0.1@hosted-example.supabase.co','http://localhost.example.com'])
def test_hosted_or_credential_url_rejected(monkeypatch,address):
    monkeypatch.setenv('SUPABASE_URL',address)
    with pytest.raises(RuntimeError):
        check_database_environment()
