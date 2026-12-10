"""Persistent job contracts. Callers inject storage; importing does no IO."""
from datetime import datetime, timezone
import uuid

from foundation_identity import stable_key


def make_job(scope_id, entity_type, entity_id, job_type, input_version, now=None, payload=None):
    if entity_type not in {'case', 'document'}:
        raise ValueError('Unsupported job target')
    now = now or datetime.now(timezone.utc).isoformat()
    return {'id': stable_key('psp:job', entity_type, entity_id, job_type, input_version),
            'scope_id': scope_id, entity_type + '_id': entity_id, 'job_type': job_type,
            'input_version': input_version, 'state': 'pending', 'enqueued_at': now,
            'available_at': now, 'payload': payload or {}}


class JobIdentityConflict(ValueError):
    foundation_prewrite_stop=True
    foundation_write_not_started=True


def effective_jobs(persisted,proposed):
    """Mirror processing RPC ON CONFLICT(id) DO NOTHING during review.

    A rediscovered deterministic job is not a fresh pending dependency. Never
    reopen completed/held work in the in-memory view when SQL preserves it.
    """
    result=dict(persisted)
    for row in proposed:
        prior=result.get(row['id'])
        if prior is not None:
            if any(prior.get(k)!=row.get(k)for k in ('job_type','input_version','case_id','document_id')):
                raise JobIdentityConflict('PROCESSING_JOB_IDENTITY_CONFLICT')
        else:result[row['id']]=row
    return result


class ProcessingQueue:
    def __init__(self, rpc):
        self.rpc = rpc

    def claim(self, limit, job_types):
        if limit <= 0:
            return []
        if limit > 100 or not job_types:
            raise ValueError('Invalid claim bounds')
        return self.rpc('psp_claim_jobs', {'p_owner': str(uuid.uuid4()), 'p_limit': limit, 'p_types': list(job_types)})

    def finish(self, job, state, error_code=None):
        if state not in {'completed', 'retry', 'blocked'}:
            raise ValueError('Invalid completion state')
        if not self.rpc('psp_finish_job', {'p_id': job['id'], 'p_owner': job['lease_owner'],
                                         'p_state': state, 'p_error_code': error_code}):
            raise RuntimeError('Job lease lost; completion not recorded')

    def process(self, limit, handlers):
        # Claim one at a time: budget exhaustion cannot strand a preclaimed batch.
        processed = 0
        for _ in range(max(0, limit)):
            jobs = self.claim(1, handlers)
            if not jobs:
                break
            job = jobs[0]
            try:
                handlers[job['job_type']](job)
            except Exception as exc:
                self.finish(job, 'retry', type(exc).__name__)
            else:
                self.finish(job, 'completed')
            processed += 1
        return processed
