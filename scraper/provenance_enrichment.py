"""Fail-closed document provenance enrichment validator; no DB/manifest writes.

Publication membership is replayed from exact official response bytes. This is
current-source corroboration, never an assertion about a historical writer.
"""
from datetime import datetime
from urllib.parse import urlsplit
from campaign_freshness import changes, fingerprint
from foundation_identity import source_reference_id, canonical_source_url, stable_key
from psp_publications import parse_page


def validate(before, after, *, before_links, after_links, before_sources,
             after_sources, before_versions, after_versions, source_bodies,
             approved_cases):
    def deny(reason):
        return dict(state='REVIEW_REQUIRED', reason=reason)
    identity = before['id']
    if before['case_id'] not in approved_cases:
        return deny('out-of-scope case')
    for key in ('id', 'case_id', 'document_kind', 'full_reference'):
        if before.get(key) != after.get(key):
            return deny('identity/linkage changed: '+key)
    if before_versions != after_versions:
        return deny('version/content/interpretation changed')
    # Registry changes are a separate contract, not implicitly allowed here.
    allowed = {'/source_metadata/publication_source_url', '/last_verified_at'}
    for path, kind, old, new in changes(before, after):
        if path not in allowed:
            return deny('non-provenance field changed: '+path)
        if path == '/last_verified_at':
            try:
                if datetime.fromisoformat(new.replace('Z','+00:00')) < datetime.fromisoformat(old.replace('Z','+00:00')):
                    return deny('verification time regressed')
            except (ValueError, TypeError, AttributeError):
                return deny('invalid verification time')
    prior = {x['id']:x for x in before_links}
    current = {x['id']:x for x in after_links}
    if len(prior)!=len(before_links) or len(current)!=len(after_links):
        return deny('duplicate link identity')
    if any(current.get(k)!=v for k,v in prior.items()):
        return deny('original provenance removed or changed')
    old_refs={x['id']:x for x in before_sources}
    refs={x['id']:x for x in after_sources}
    for key,old in old_refs.items():
        new=refs.get(key)
        if new is None:return deny('original source removed')
        for path,kind,v,w in changes(old,new):
            if path!='/last_verified_at':return deny('source identity/evidence changed')
            try:
                if datetime.fromisoformat(w.replace('Z','+00:00'))<datetime.fromisoformat(v.replace('Z','+00:00')):
                    return deny('source verification regressed')
            except (ValueError,TypeError,AttributeError):return deny('invalid source time')
    old_url=before.get('source_metadata',{}).get('publication_source_url')
    new_url=after.get('source_metadata',{}).get('publication_source_url')
    def linked(url,links):
        return any(x.get('document_id')==identity and refs.get(x['source_id'],{}).get('original_url')==url for x in links)
    if old_url!=new_url and (not old_url or not new_url or not linked(old_url,after_links) or not linked(new_url,after_links)):
        return deny('source replacement without preserved history')
    proofs=[]
    for key,link in current.items():
        if key in prior:continue
        if link.get('document_id')!=identity or any(link.get(k) is not None for k in ('case_id','version_id','amendment_id','event_id')):
            return deny('out-of-scope link target')
        ref=refs.get(link['source_id'],{});url=ref.get('original_url','');u=urlsplit(url)
        if (u.scheme!='https' or u.hostname!='www.psp.cz' or u.path!='/sqw/tisky.sqw'
            or ref.get('source_type')!='publications' or link.get('relationship')!='lists'
            or ref.get('canonical_url')!=canonical_source_url(url)
            or ref.get('id')!=source_reference_id('publications',url)
            or key!=stable_key('psp:source-link',ref['id'],'document',identity)):
            return deny('unsupported/conflicting source identity')
        body=source_bodies.get(url)
        if not isinstance(body,bytes):return deny('exact official source body unavailable')
        try:page=parse_page(body.decode('cp1250'),url)
        except (ValueError,UnicodeError):return deny('publication source cannot be replayed')
        matches=[d for d in page['documents'] if d['id']==identity and d['case_id']==after['case_id'] and d['full_reference']==after['full_reference']]
        if len(matches)!=1:return deny('source does not uniquely list canonical document')
        if canonical_source_url(matches[0]['source_metadata']['document_url'])!=canonical_source_url(after.get('source_metadata',{}).get('document_url','')):
            return deny('source points to different document URL')
        import hashlib
        proofs.append(dict(link_id=key,source_id=ref['id'],url=url,sha256=hashlib.sha256(body).hexdigest(),parser='publications-1',document_id=identity))
    if old_url!=new_url and not proofs:
        return deny('URL normalization requires explicit source membership proof')
    return dict(state='SAFE',classification='MONOTONIC_PROVENANCE_ENRICHMENT',
                before=fingerprint(before),after=fingerprint(after),diff=changes(before,after),proofs=proofs)
