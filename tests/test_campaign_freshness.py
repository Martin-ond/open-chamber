from copy import deepcopy
import hashlib
import pytest
from campaign_freshness import fingerprint,assess,propose,rebased_view


def fixture():
    before=dict(id="d",case_id="c",document_kind="print_document",full_reference="1/0",
        first_detected_at="2026-01-01T00:00:00Z",last_verified_at="2026-01-01T00:00:00Z",
        metadata_hash="old",source_metadata={"source_url":"https://www.psp.cz/source","registry_row":["1","2","20"]})
    after=deepcopy(before);after.update(metadata_hash="new",last_verified_at="2026-02-01T00:00:00Z")
    after["source_metadata"]["extra_evidence"]={"official":"value"}
    expected={k:before[k] for k in ("id","case_id","document_kind","metadata_hash")}
    return before,after,expected


def proof(before,after):
    from campaign_freshness import changes
    body=b"exact official source";sha=hashlib.sha256(body).hexdigest()
    receipt=dict(writer="approved-main",parser="parser-v1",job_or_run="run-1",entity_id="d",case_id="c",
        before=fingerprint(before),after=fingerprint(after),sources=[dict(url="https://www.psp.cz/source",sha256=sha)],
        claims={p:dict(value_hash=fingerprint(n),source_sha256=sha) for p,_,_,n in changes(before,after)})
    trust=dict(trusted_receipts={fingerprint(receipt)},writers={"approved-main"},parsers={"parser-v1"},source_bodies={sha:body})
    return receipt,trust


def test_legitimate_enrichment_proposal_preserves_original_and_scope():
    b,a,e=fixture();r,t=proof(b,a);c={"identity":"same","expires_at":"fixed","documents":[e]};original=deepcopy(c)
    p=propose(c,{"d":a},{"d":b},{"d":r},now="now",**t)
    assert p["eligible"]
    view=rebased_view(c,p,{"d":a},{"d":b},{"d":r},**t)
    assert c==original and view["documents"][0]["metadata_hash"]=="new"
    assert {k:v for k,v in view.items() if k!="documents"}=={k:v for k,v in c.items() if k!="documents"}
    p["rows"][0]["new_hash"]="forged"
    with pytest.raises(ValueError):rebased_view(c,p,{"d":a},{"d":b},{"d":r},**t)


def test_revalidation_only_monotone_timestamp_allowed_with_receipt():
    b,_,e=fixture();a=deepcopy(b);a["last_verified_at"]="2026-02-01T00:00:00Z";r,t=proof(b,a)
    assert assess(e,b,a,r,**t)["state"]=="SAFE"


def test_new_official_state_requires_typed_policy_and_exact_source():
    b,_,e=fixture();a=deepcopy(b);a["metadata_hash"]="new";a["source_metadata"]["registry_row"][2]="21";r,t=proof(b,a)
    assert assess(e,b,a,r,**t)["state"]=="AMBIGUOUS"
    assert assess(e,b,a,r,revision_paths={"/source_metadata/registry_row/2"},**t)["state"]=="SAFE"
    t["source_bodies"]={}
    assert assess(e,b,a,r,revision_paths={"/source_metadata/registry_row/2"},**t)["state"]=="AMBIGUOUS"


@pytest.mark.parametrize("kind",["identity","case","remove","wrong_writer","wrong_source","result","value_null","older_time"])
def test_unsafe_changes_denied_even_with_attested_receipt(kind):
    b,a,e=fixture()
    if kind=="identity":a["id"]="other"
    if kind=="case":a["case_id"]="other"
    if kind=="remove":del a["source_metadata"]["source_url"]
    if kind=="result":a["source_metadata"]["result"]="accepted"
    if kind=="value_null":a["source_metadata"]["source_url"]=None
    if kind=="older_time":a["last_verified_at"]="2025-01-01T00:00:00Z"
    r,t=proof(b,a)
    if kind=="wrong_writer":t["writers"]={"different"}
    if kind=="wrong_source":t["source_bodies"]={k:b"corrupt" for k in t["source_bodies"]}
    assert assess(e,b,a,r,**t)["state"]=="UNSAFE"


def test_untrusted_or_missing_before_never_rebased():
    b,a,e=fixture();r,t=proof(b,a);t["trusted_receipts"]=set()
    assert assess(e,b,a,r,**t)["state"]=="AMBIGUOUS"
    assert assess(e,None,a,r,**t)["state"]=="AMBIGUOUS"


def test_same_metadata_hash_does_not_hide_evidence_removal():
    b,a,e=fixture();a["metadata_hash"]=b["metadata_hash"];del a["source_metadata"]["source_url"];r,t=proof(b,a)
    assert assess(e,b,a,r,**t)["state"]=="UNSAFE"


def test_intervening_writers_must_form_unbroken_chain():
    from campaign_freshness import assess_chain
    b,a,e=fixture();r,t=proof(b,a)
    final=deepcopy(a);final["metadata_hash"]="last";final["source_metadata"]["later"]="official"
    r2,t2=proof(a,final);t["trusted_receipts"].update(t2["trusted_receipts"])
    chain=[dict(after=a,receipt=r),dict(after=final,receipt=r2)]
    assert assess_chain(e,b,final,chain,**t)["state"]=="SAFE"
    assert assess_chain(e,b,final,chain[1:],**t)["state"]=="UNSAFE"
    assert assess_chain(e,b,final,chain[:1],**t)["state"]=="UNSAFE"
