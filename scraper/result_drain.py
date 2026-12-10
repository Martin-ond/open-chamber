"""Temporary selection of existing ready content and recorded result dependencies.

No jobs are created/reset here. The worker/RPC still enforces retry availability,
lease and budgets. General historical document extraction is not admitted.
"""


def selected_jobs(store):
    amendments=store.read('psp_amendments?select=committee:source_metadata->result_checks->committee->pending_jobs,'
                           'plenary:source_metadata->result_checks->plenary->pending_jobs')
    dependencies={identity for a in amendments
        for venue in ('committee','plenary') for identity in (a.get(venue) or [])}
    jobs=store.read('psp_processing_jobs?select=id,job_type,state,available_at,enqueued_at'
                    '&state=in.(pending,retry,running)&order=available_at.asc,enqueued_at.asc,id.asc')
    ready=[j['id'] for j in jobs if j['job_type']=='interpret_document']
    return ready+[j['id'] for j in jobs if j['id'] in dependencies and j['id'] not in ready]
