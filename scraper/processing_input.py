"""Processing identity excludes only queue-owned operational payload fields.

Unknown parameters fail closed: they remain part of the identity. The three
excluded keys are written by psp_fail_processing, never read by result parsers.
Timestamps inside evidence, source hashes and parser revisions are not ignored.
"""
from copy import deepcopy
from bootstrap_execution import digest
from pathlib import Path
import hashlib
from functools import lru_cache

QUEUE_FIELDS = frozenset({'state_entered_at', 'first_retry_at', 'blocked_since'})
RESULT_CODE = ('foundation_content.py','foundation_events.py',
    'amendment_interpretation.py','procedural_mapping.py','conditional_reconstruction.py',
    'phase_review.py','voting_scope.py','committee_document_evidence.py')


def code_bytes(raw):
    # Git checkout line endings are transport representation, not parser code.
    return raw.replace(b'\r\n',b'\n')


def semantic_payload(payload):
    return {k:deepcopy(v) for k,v in (payload or {}).items() if k not in QUEUE_FIELDS}


@lru_cache(maxsize=1)
def revisions():
    from foundation_content import PARSER
    from amendment_interpretation import VERSION
    from phase_review import REVIEW_VERSION
    return dict(parser=PARSER, result=VERSION, review=REVIEW_VERSION,
        code={f:hashlib.sha256(code_bytes((Path(__file__).parent/f).read_bytes())).hexdigest() for f in RESULT_CODE})


def processing_input(job, sources, case_id):
    if not job.get('id') or not job.get('job_type'):raise ValueError('Missing processing job identity')
    return dict(contract=1, job_id=job['id'], job_type=job['job_type'],
        case_id=case_id, scope_id=job.get('scope_id'), document_id=job.get('document_id'),
        amendment_id=job.get('amendment_id'), input_version=job.get('input_version'),
        payload=semantic_payload(job.get('payload')), revisions=deepcopy(revisions()),
        sources=deepcopy(sources))


def stamp(proof, job):
    value=processing_input(job,proof.get('sources',proof.get('source_versions',[])),proof['case_id'])
    value['processing_sources']=deepcopy(proof.get('processing_sources',[]))
    proof.update(processing_input=value,processing_input_sha256=digest(value))
    return proof


def verify(proof, job, case_id):
    value=proof.get('processing_input')
    if not value or proof.get('processing_input_sha256')!=digest(value):
        raise ValueError('Missing or corrupt canonical processing input receipt')
    current=processing_input(job,proof.get('sources',proof.get('source_versions',[])),case_id)
    current['processing_sources']=deepcopy(proof.get('processing_sources',[]))
    if value!=current:
        raise ValueError('Canonical processing input changed; receipt reuse refused')


def source_inputs(refs):
    sources={}
    for r in refs:
        if not r.get('source_metadata',{}).get('content_sha256'):continue
        value=dict(source_id=r['id'],canonical_url=r['canonical_url'],parser_version=r['parser_version'],
            source_sha256=r['source_metadata']['content_sha256'])
        if r['id'] in sources and sources[r['id']]!=value:
            raise ValueError('Conflicting canonical processing source identity')
        sources[r['id']]=value
    return [sources[k] for k in sorted(sources)]
