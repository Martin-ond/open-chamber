"""Exact, lease-local dependent updates to events created in this window.

Only the existing committee-document parser can add committee result metadata.
Identity, links and all other semantics stay guarded. Receipts are not authority
to trust arbitrary current rows or event payloads.
"""
from copy import deepcopy
import hashlib
import json
from urllib.parse import urlsplit
from bootstrap_execution import digest
from foundation_identity import canonical_source_url, source_reference_id


def text_hash(text):
    return hashlib.sha256(json.dumps(text,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def version_proof(store, identity, case_id):
    version=store.one('psp_document_versions',identity)
    doc=store.one('psp_documents',version['document_id'])
    if doc['case_id']!=case_id or version.get('extraction_state')!='read' or not version.get('content_sha256'):
        raise ValueError('Continuation version/case mismatch')
    url=canonical_source_url(version.get('metadata',{}).get('source_url',''))
    if urlsplit(url).hostname not in ('psp.cz','www.psp.cz'):
        raise ValueError('Continuation source is not official')
    sources=[]
    for link in store.rows('psp_source_links','version_id',identity):
        ref=store.one('psp_source_references',link['source_id'])
        if (ref.get('canonical_url')==url and canonical_source_url(ref['original_url'])==url
            and ref['id']==source_reference_id(ref['source_type'],ref['original_url'])
            and ref.get('parser_version') and ref.get('source_metadata',{}).get('content_sha256')==version['content_sha256']):
            sources.append(dict(source_id=ref['id'],source_type=ref['source_type'],canonical_url=url,
                parser_version=ref['parser_version'],source_sha256=version['content_sha256'],link=deepcopy(link)))
    if not sources:raise ValueError('Continuation lacks exact version/source chain')
    return dict(version_id=identity,document_id=doc['id'],case_id=case_id,
        content_sha256=version['content_sha256'],text_sha256=text_hash(version['extracted_text']),sources=sources)


def expected_result(before, outcomes, interpreter):
    from metadata_delta import contains_evidence
    result=deepcopy(before)
    old=result.get('metadata',{}).get('amendment_results',[])
    combined=old+[o for o in outcomes if not any(contains_evidence(o,k) for k in old)]
    states={}
    for outcome in combined:
        states.setdefault((outcome.get('sd_no'),outcome.get('label')),set()).add(outcome.get('state'))
    if any(len(s)>1 for s in states.values()):raise ValueError('Conflicting continuation outcome')
    prior=result['metadata'].get('interpreter_version')
    if prior not in (None,interpreter):raise ValueError('Continuation interpreter changed')
    result['metadata'].update(amendment_results=combined,interpreter_version=interpreter)
    return result


def prepare_result(audit, args, event, before):
    store=audit.store;job=audit.job
    if store is None or job['job_type']!='reconstruct_result_document':
        raise ValueError('Continuation lacks approved result consumer')
    if job.get('payload',{}).get('result_only') is not True:
        raise ValueError('Continuation requires result-only job')
    doc=store.one('psp_documents',job['document_id'])
    version=store.one('psp_document_versions',job['payload']['version_id'])
    if doc['case_id']!=audit.case_id or version['document_id']!=doc['id'] or doc.get('category')!='positions':
        raise ValueError('Continuation document scope mismatch')
    outputs=[store.one('psp_parliamentary_events',r['event_id']) for r in
             store.rows('psp_event_documents','document_id',doc['id']) if r['relationship']=='output']
    if not any(e['id']==event['id'] and digest(e)==digest(before) for e in outputs):
        raise ValueError('Continuation stale event/document baseline')
    links=store.rows('psp_event_cases','event_id',event['id'])
    if {l['case_id'] for l in links}!={audit.case_id}:raise ValueError('Continuation case association mismatch')
    if any(r.get('event_id')==event['id'] for t in ('psp_event_cases','psp_event_documents') for r in args['p_payload'].get(t,[])):
        raise ValueError('Continuation cannot introduce associations')
    from committee_document_evidence import parse
    from foundation_worker import INTERPRETER
    _,mapping,outcomes=parse(store,doc,deepcopy(version),outputs)
    expected=expected_result(before,outcomes,INTERPRETER)
    if event!=expected:raise ValueError('Continuation differs from exact parser result')
    versions={version['id']}|{m['version_id'] for m in mapping.values() if m.get('version_id')}
    context=[version_proof(store,v,audit.case_id) for v in sorted(versions)]
    from processing_input import stamp
    return stamp(dict(kind='result_continuation',event_id=event['id'],case_id=audit.case_id,
        job_id=job['id'],job_type=job['job_type'],input_version=job.get('input_version'),
        job_payload=deepcopy(job['payload']),document_id=doc['id'],version_id=version['id'],
        parser_version=INTERPRETER,parsed_outcomes=outcomes,source_versions=context,
        before_row=deepcopy(before),before_sha256=digest(before),supplied_event=deepcopy(event),
        event_payload_sha256=digest(event)),job)


def verify_result_step(step, after, cases):
    from foundation_worker import INTERPRETER
    job=next((j for j in after['psp_processing_jobs'] if j['id']==step['job_id']),{})
    from processing_input import verify
    verify(step,job,step['case_id'])
    if (step['case_id'] not in cases or job.get('job_type')!='reconstruct_result_document'
        or job.get('document_id')!=step['document_id']
        or job.get('input_version')!=step['input_version'] or step['parser_version']!=INTERPRETER
        or step['job_payload'].get('version_id')!=step['version_id'] or step['job_payload'].get('result_only') is not True):
        raise ValueError('Continuation confirmed job chain mismatch')
    event_id=step['event_id']
    if {r['case_id'] for r in after['psp_event_cases'] if r['event_id']==event_id}!={step['case_id']}:
        raise ValueError('Continuation persisted case mismatch')
    if not any(r['event_id']==event_id and r['document_id']==step['document_id'] and r['relationship']=='output'
               for r in after['psp_event_documents']):raise ValueError('Continuation output document missing')
    if not step.get('source_versions') or step['version_id'] not in {v['version_id'] for v in step['source_versions']}:
        raise ValueError('Continuation source versions missing')
    for proof in step['source_versions']:
        version=next((v for v in after['psp_document_versions'] if v['id']==proof['version_id']),{})
        doc=next((d for d in after['psp_documents'] if d['id']==proof['document_id']),{})
        if (version.get('document_id')!=doc.get('id') or doc.get('case_id')!=step['case_id']
            or version.get('content_sha256')!=proof['content_sha256'] or version.get('extraction_state')!='read'):
            raise ValueError('Continuation source version changed')
        text=version.get('extracted_text')
        sha=text.get('stored_json_sha256') if isinstance(text,dict) else text_hash(text)
        if sha!=proof['text_sha256']:raise ValueError('Continuation extracted evidence changed')
        if not proof['sources']:raise ValueError('Continuation missing source chain')
        for source in proof['sources']:
            ref=next((r for r in after['psp_source_references'] if r['id']==source['source_id']),{})
            if (ref.get('canonical_url')!=source['canonical_url'] or ref.get('parser_version')!=source['parser_version']
                or ref.get('source_metadata',{}).get('content_sha256')!=proof['content_sha256']
                or source['source_sha256']!=proof['content_sha256']
                or canonical_source_url(version.get('metadata',{}).get('source_url',''))!=source['canonical_url']
                or ref.get('id')!=source_reference_id(ref.get('source_type'),ref.get('original_url',''))
                or source['link'] not in after['psp_source_links']):
                raise ValueError('Continuation source provenance changed')
    expected=expected_result(step['before_row'],step['parsed_outcomes'],step['parser_version'])
    if expected!=step['after_row'] or step['supplied_event']!=expected:
        raise ValueError('Continuation result semantic conflict')
