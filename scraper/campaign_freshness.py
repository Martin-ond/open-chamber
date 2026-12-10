"""Offline, fail-closed campaign rebase proposals. Never writes DB or a manifest.

Trusted receipt digests must come from independently verified writer/source audit
artifacts, NOT source_metadata or a boolean supplied by a candidate row. Production
inventory guard remains unchanged; adoption requires explicit review of a proposal.
"""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from urllib.parse import urlparse


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()


def changes(before, after, path=""):
    if isinstance(before,dict) and isinstance(after,dict):
        out=[]
        for key in sorted(before.keys() | after.keys()):
            p=path+"/"+key.replace("~","~0").replace("/","~1")
            if key not in before:out.append((p,"added",None,after[key]))
            elif key not in after:out.append((p,"removed",before[key],None))
            else:out.extend(changes(before[key],after[key],p))
        return out
    if isinstance(before,list) and isinstance(after,list):
        if len(before)==len(after):
            return [x for i,v in enumerate(before) for x in changes(v,after[i],path+"/"+str(i))]
        return [] if before==after else [(path,"changed",before,after)]
    return [] if type(before)==type(after) and before==after else [(path,"changed",before,after)]


def assess(expected, before, after, receipt, *, trusted_receipts, writers, parsers,
           source_bodies, revision_paths=()):
    """Classify one drift; no supplied provenance is trusted by its mere presence."""
    def result(state,reason):return dict(state=state,reason=reason)
    if after is None:return result("UNSAFE","approved identity missing")
    for key in ("id","case_id","document_kind"):
        if after.get(key)!=expected.get(key):return result("UNSAFE","scope identity changed: "+key)
    if after.get("metadata_hash")==expected["metadata_hash"] and before==after:
        return result("UNCHANGED","approved identity/hash match")
    if before is None or before.get("metadata_hash")!=expected["metadata_hash"]:
        return result("AMBIGUOUS","missing approved before state")
    for key in ("id","case_id","document_kind","full_reference","first_detected_at"):
        if before.get(key)!=after.get(key):return result("UNSAFE","immutable field changed: "+key)
    delta=changes(before,after)
    if any(kind=="removed" or (old is not None and new is None and kind=="changed") for _,kind,old,new in delta):return result("UNSAFE","evidence removed")
    if not receipt or fingerprint(receipt) not in trusted_receipts:
        return result("AMBIGUOUS","missing independently verified writer receipt")
    if receipt.get("writer") not in writers or receipt.get("parser") not in parsers:
        return result("UNSAFE","wrong writer/parser")
    if (receipt.get("before")!=fingerprint(before) or receipt.get("after")!=fingerprint(after)
        or receipt.get("entity_id")!=after["id"] or receipt.get("case_id")!=after["case_id"]
        or not receipt.get("job_or_run")):
        return result("UNSAFE","broken before/writer/after chain")
    sources=receipt.get("sources",[])
    if not sources:return result("AMBIGUOUS","no exact official source")
    for source in sources:
        u=urlparse(source.get("url",""));body=source_bodies.get(source.get("sha256"))
        if u.scheme!="https" or not (u.hostname=="psp.cz" or (u.hostname or "").endswith(".psp.cz")):
            return result("UNSAFE","nonofficial source")
        if body is None:return result("AMBIGUOUS","source bytes unavailable")
        if hashlib.sha256(body).hexdigest()!=source["sha256"]:return result("UNSAFE","source hash mismatch")
    claims=receipt.get("claims",{})
    for path,kind,old,new in delta:
        if path=="/metadata_hash":continue
        if path=="/last_verified_at":
            try:
                if datetime.fromisoformat(new.replace("Z","+00:00"))<datetime.fromisoformat(old.replace("Z","+00:00")):
                    return result("UNSAFE","verification timestamp regressed")
            except (TypeError,ValueError,AttributeError):return result("UNSAFE","invalid verification time")
            continue
        # Result fields and associations can never be authorized by a rebase.
        if not path.startswith("/source_metadata/") or any(x in path.lower() for x in
                ("outcome","result","case_id","amendment_id","source_url","document_url")):
            return result("UNSAFE","semantic/provenance change requires separate contract: "+path)
        if kind!="added" and path not in revision_paths:
            return result("AMBIGUOUS","non-additive change without typed source-revision policy: "+path)
        claim=claims.get(path)
        if not claim or claim.get("value_hash")!=fingerprint(new) or claim.get("source_sha256") not in {s["sha256"] for s in sources}:
            return result("AMBIGUOUS","missing exact parser/source claim: "+path)
    return dict(state="SAFE",reason="verified writer/source transition",receipt_sha256=fingerprint(receipt),
        previous_hash=expected["metadata_hash"],new_hash=after["metadata_hash"],diff=delta)


def assess_chain(expected, before, after, transitions, **trust):
    if not transitions:return dict(state="AMBIGUOUS",reason="empty writer chain")
    cursor=before; anchor=deepcopy(expected); proofs=[]
    for transition in transitions:
        target=transition.get("after")
        verdict=assess(anchor,cursor,target,transition.get("receipt"),**trust)
        if verdict["state"] not in ("SAFE","UNCHANGED"):return verdict
        proofs.append(verdict);cursor=target;anchor["metadata_hash"]=cursor["metadata_hash"]
    if cursor!=after:return dict(state="UNSAFE",reason="writer chain does not reach current row")
    return dict(state="SAFE",reason="complete verified writer chain",transitions=proofs,
        previous_hash=expected["metadata_hash"],new_hash=after["metadata_hash"])


def propose(campaign, current, before_rows, receipts, *, now, **trust):
    """All-or-nothing proposal; original campaign and original approval stay intact."""
    rows=[]
    for expected in campaign["documents"]:
        identity=expected["id"]
        proof=receipts.get(identity)
        validator=assess_chain if isinstance(proof,list) else assess
        verdict=validator(expected,before_rows.get(identity),current.get(identity),proof,**trust)
        rows.append(dict(id=identity,**verdict))
    eligible=all(r["state"] in ("SAFE","UNCHANGED") for r in rows)
    return dict(contract=1,original_campaign_sha256=fingerprint(campaign),created_at=now,
        eligible=eligible,rows=rows,scope_sha256=fingerprint([(d["id"],d["case_id"],d["document_kind"]) for d in campaign["documents"]]))


def rebased_view(campaign, proposal, current, before_rows, receipts, **trust):
    # Revalidate every receipt and current row; editing proposal.eligible is no bypass.
    fresh=propose(campaign,current,before_rows,receipts,now=proposal["created_at"],**trust)
    if fresh!=proposal or not fresh["eligible"]:raise ValueError("Campaign rebase requires complete exact proof")
    view=deepcopy(campaign)
    for row in view["documents"]:row["metadata_hash"]=current[row["id"]]["metadata_hash"]
    return view
