"""Lease-local receipts for new PASS C evidence. Never infer parliamentary links.

Admission comes from the result manifest, sources from the actual job fetches,
and event hashes from confirmed RPC rows. Receipts are checkpointed in the run
artifact; row metadata cannot grant itself authorization.
"""
from copy import deepcopy
from datetime import datetime
import hashlib
from bootstrap_execution import digest
from foundation_identity import canonical_source_url, source_reference_id
from processing_input import stamp, verify as verify_input


OUTPUTS = {
    'discover_debate': {'vote', 'plenary_proceeding'},
    'discover_case': {'vote', 'plenary_proceeding', 'resolution',
                      'guarantor_position', 'committee_proceeding', 'document_publication', 'lifecycle'},
    'discover_document': {'document_publication'},
}

# These nullable parser outputs are stripped on INSERT but retained by the
# existing RPC's metadata merge on UPDATE. This is not general null equality.
NULL_REVALIDATION_FIELDS = {'yes', 'no', 'present', 'vote_no'}


def assert_revalidation(before, after, supplied):
    old = deepcopy(before)
    if not before.get('last_verified_at') or not after.get('last_verified_at'):
        raise ValueError('Revalidation timestamp missing')
    start = datetime.fromisoformat(before['last_verified_at'].replace('Z', '+00:00'))
    end = datetime.fromisoformat(after['last_verified_at'].replace('Z', '+00:00'))
    if start.utcoffset() is None or end.utcoffset() is None or end < start:
        raise ValueError('Revalidation timestamp is not monotonic')
    old['last_verified_at'] = after['last_verified_at']
    for key in NULL_REVALIDATION_FIELDS:
        if key not in old.get('metadata', {}) and key in after.get('metadata', {}):
            if after['metadata'][key] is not None or key not in supplied.get('metadata', {}) or supplied['metadata'][key] is not None:
                raise ValueError('Revalidation is not deterministic missing-to-null')
            old['metadata'][key] = None
    if old != after:
        raise ValueError('Semantic event change requires separate authorization')


def job_case(job, view):
    document = next((d for d in view['psp_documents'] if d['id']==job.get('document_id')), None)
    if document and job.get('case_id') not in (None, document['case_id']):
        raise ValueError('Job document/case identity mismatch')
    return job.get('case_id') or (document or {}).get('case_id')


class EvidenceAudit:
    def __init__(self, before, campaign):
        self.cases = {d['case_id'] for d in campaign['documents']}
        self.existing = {e['id'] for e in before['psp_parliamentary_events']}
        self.rows = {e['id']: deepcopy(e) for e in before['psp_parliamentary_events']}
        self.before_refs = {r['id']: deepcopy(r) for r in before['psp_source_references']}
        self.before_links = deepcopy(before['psp_source_links'])
        # Print-linked processing retains its existing semantic scope contract.
        self.scoped = {r['event_id'] for r in before['psp_event_cases'] if r['case_id'] in self.cases}
        self.receipts = {}
        self.reused_receipts = []
        self.job = None

    def admit(self, job, view, store=None):
        self.store=store
        self.case_id=job_case(job,view)
        if self.case_id not in self.cases:
            raise ValueError('Evidence job outside approved case scope')
        stored = next((r for r in view['psp_processing_jobs'] if r['id'] == job['id']), None)
        if stored is None or any(stored.get(k) != job.get(k) for k in
                                 ('case_id', 'document_id', 'job_type', 'input_version', 'payload')):
            raise ValueError('Evidence admission does not match durable job')
        if stored.get('state') not in ('pending','retry'):
            raise ValueError('Evidence admission requires runnable job state')
        self.job = deepcopy(job)
        self.fetched = {}
        self.roots = set()
        kind = job['job_type']
        if kind == 'discover_debate':
            self.roots.add(canonical_source_url(job['payload']['url']))
        elif kind == 'discover_case':
            case = next(c for c in view['psp_cases'] if c['id'] == job['case_id'])
            self.roots.add(canonical_source_url(case['source_metadata']['history_url']))
            from psp_registry import REGISTRY_URL
            registry=canonical_source_url(REGISTRY_URL)
            # Registry events reuse the case's existing official registry row.
            references={r['id']:r for r in view['psp_source_references']}
            if any(l.get('case_id')==case['id'] and references.get(l['source_id'],{}).get('canonical_url')==registry
                   for l in view['psp_source_links']):
                self.fetched[registry]=digest(case)
        elif kind == 'discover_document':
            doc = next(d for d in view['psp_documents'] if d['id'] == job['document_id'])
            if doc['case_id'] != self.case_id:
                raise ValueError('Evidence document belongs to another case')
            meta = doc['source_metadata']
            self.roots.add(canonical_source_url(meta.get('document_url') or meta['source_url']))

    def fetched_source(self, url, response):
        canonical = canonical_source_url(url)
        if canonical not in self.roots:
            return  # Secondary fetch is not automatically an authorized root.
        self.fetched[canonical] = hashlib.sha256(response.content).hexdigest()
        if self.job['job_type'] == 'discover_debate':
            from legislative_evidence import transcript_link
            try:
                target = transcript_link(response.text, url)
            except ValueError:
                target = url
            self.roots.add(canonical_source_url(target))

    def prepare(self, args):
        payload = args['p_payload']
        new = [e for e in payload.get('psp_parliamentary_events', []) if e['id'] not in self.scoped]
        if not new:
            return []
        job = self.job
        if not job or args.get('p_job') != job['id']:
            raise ValueError('New event lacks approved job provenance')
        refs = {r['id']: r for r in payload.get('psp_source_references', [])}
        links = payload.get('psp_source_links', [])
        proofs = []
        for event in new:
            root=self.receipts.get(event['id']) if event['id'] not in self.existing else None
            prior = self.rows.get(event['id']) if event['id'] in self.existing or root else None
            if root:
                tail=root.get('updates',[root])[-1]
                if not tail.get('rpc_confirmed') or tail.get('row_sha256')!=digest(prior):
                    raise ValueError('Continuation stale confirmed receipt')
                if root.get('case_id')!=self.case_id:raise ValueError('Continuation wrong job case')
                if job['job_type']=='reconstruct_result_document':
                    from event_continuity import prepare_result
                    proofs.append(prepare_result(self,args,event,prior))
                    continue
            if prior is not None:
                projected = {**deepcopy(prior), **{k:deepcopy(v) for k,v in event.items() if v is not None}}
                projected['first_detected_at'] = prior['first_detected_at']
                projected['metadata'] = {**prior.get('metadata', {}), **event.get('metadata', {})}
                assert_revalidation(prior, projected, event)
            if event['change_type'] not in OUTPUTS.get(job['job_type'], set()):
                raise ValueError('Event type is not an allowed job output')
            meta = event.get('metadata', {})
            association = meta.get('case_link', {})
            if association.get('case_id') not in (None, self.case_id):
                raise ValueError('Event provenance belongs to another case')
            attached = [x['case_id'] for x in payload.get('psp_event_cases', []) if x['event_id'] == event['id']]
            if any(c != self.case_id for c in attached):
                raise ValueError('Event attached to another case')
            if event['change_type'] == 'vote' and attached and (job['job_type']=='discover_debate' or association) and association.get('state') != 'verified':
                raise ValueError('Unverified voting-print association cannot authorize event')
            source_url = canonical_source_url(meta.get('evidence', {}).get('source_url', ''))
            matched = []
            for link in links:
                if link.get('event_id') != event['id']:
                    continue
                ref = refs.get(link['source_id'])
                if not ref or ref['canonical_url'] != source_url or source_url not in self.fetched:
                    continue
                if ref['id'] != source_reference_id(ref['source_type'], ref['original_url']):
                    raise ValueError('Noncanonical event source identity')
                if canonical_source_url(ref['original_url']) != source_url or not ref.get('parser_version'):
                    raise ValueError('Incomplete event parser/source provenance')
                if link.get('evidence') != meta.get('evidence'):
                    continue
                sha = ref.get('source_metadata', {}).get('content_sha256')
                if sha and sha != self.fetched[source_url]:
                    raise ValueError('Event source content fingerprint mismatch')
                matched.append(dict(source_id=ref['id'], canonical_url=source_url,
                                    source_sha256=self.fetched[source_url], parser_version=ref['parser_version'],
                                    link=deepcopy(link)))
            if not matched:
                raise ValueError('New event lacks exact job/source chain')
            if prior is not None:
                if attached and (not root or sorted(attached)!=root.get('case_links')):
                    raise ValueError('Revalidation cannot introduce case association')
                for source in matched:
                    if root:
                        if source not in root['sources']:
                            raise ValueError('Continuation revalidation source changed')
                        continue
                    old_ref = self.before_refs.get(source['source_id'], {})
                    if (old_ref.get('source_metadata', {}).get('content_sha256') != source['source_sha256']
                        or old_ref.get('canonical_url') != source['canonical_url']
                        or old_ref.get('parser_version') != source['parser_version']
                        or prior.get('parser_version') != event.get('parser_version')
                        or not any(all(l.get(k)==v for k,v in source['link'].items()) for l in self.before_links)):
                        raise ValueError('Revalidation source differs from confirmed before evidence')
            proofs.append(dict(event_id=event['id'], job_id=job['id'], case_id=self.case_id,
                               job_type=job['job_type'], input_version=job.get('input_version'),
                               job_payload=deepcopy(job.get('payload')), sources=matched,
                               case_links=sorted(attached),
                               event_payload_sha256=digest(event)))
            from processing_input import source_inputs
            proofs[-1]['processing_sources']=source_inputs(refs.values())
            stamp(proofs[-1],job)
            if prior is not None:
                proofs[-1].update(before_row=deepcopy(prior), before_sha256=digest(prior),
                                  supplied_event=deepcopy(event), kind='continuation_revalidation' if root else 'revalidation')
        return proofs

    def confirmed(self, proofs, rows):
        for proof in proofs:
            identity=proof['event_id']
            receipt={**proof, 'row_sha256': digest(rows[identity]), 'rpc_confirmed': True}
            if proof.get('kind') in ('result_continuation','continuation_revalidation'):
                root=self.receipts.get(identity,{})
                tail=root.get('updates',[root])[-1]
                if tail.get('row_sha256')!=proof['before_sha256'] or digest(self.rows[identity])!=proof['before_sha256']:
                    raise ValueError('Continuation confirmation lost baseline')
                if proof['kind']=='result_continuation':
                    if rows[identity]!=proof['supplied_event']:raise ValueError('Continuation confirmed row differs from parser output')
                else:assert_revalidation(proof['before_row'],rows[identity],proof['supplied_event'])
                receipt['after_row']=deepcopy(rows[identity])
                root.setdefault('updates',[]).append(receipt)
            elif proof.get('kind')=='revalidation':
                assert_revalidation(proof['before_row'], rows[identity], proof['supplied_event'])
                receipt['after_row']=deepcopy(rows[identity])
                previous=self.receipts.get(identity, {}).get('revalidations', [])
                self.receipts[identity]={'revalidations':previous+[receipt]}
            else:
                receipt['after_row']=deepcopy(rows[identity])
                self.receipts[identity]=receipt
        self.rows.update(deepcopy(rows))


def verified_new_events(before, after, cases, receipts):
    old = {r['id'] for r in before['psp_parliamentary_events']}
    jobs = {r['id']: r for r in after['psp_processing_jobs']}
    refs = {r['id']: r for r in after['psp_source_references']}
    allowed = set()
    for event in after['psp_parliamentary_events']:
        if event['id'] in old:
            continue
        proof = receipts.get(event['id'], {})
        if proof.get('updates'):
            root_row=proof.get('after_row',{})
            root_proof={k:v for k,v in proof.items() if k!='updates'}
            verified_new_events(before,{**after,'psp_parliamentary_events':[root_row]},cases,{event['id']:root_proof})
            row=root_row
            for step in proof['updates']:
                if (not step.get('rpc_confirmed') or step.get('event_id')!=event['id']
                    or step.get('before_row')!=row or step.get('before_sha256')!=digest(row)
                    or step.get('row_sha256')!=digest(step.get('after_row'))
                    or step.get('event_payload_sha256')!=digest(step.get('supplied_event'))):
                    raise ValueError('Continuation exact before/after chain broken')
                if step.get('kind')=='result_continuation':
                    from event_continuity import verify_result_step
                    verify_result_step(step,after,cases)
                elif step.get('kind')=='continuation_revalidation':
                    assert_revalidation(row,step['after_row'],step['supplied_event'])
                    if step['sources']!=proof['sources']:raise ValueError('Continuation revalidation source chain changed')
                    verified_new_events(before,{**after,'psp_parliamentary_events':[step['after_row']]},cases,{event['id']:step})
                else:raise ValueError('Unknown dependent event update')
                row=step['after_row']
            if row!=event:raise ValueError('Continuation final row differs from last confirmation')
            allowed.add(event['id'])
            continue
        job = jobs.get(proof.get('job_id'), {})
        if not proof.get('rpc_confirmed') or proof.get('row_sha256') != digest(event):
            raise ValueError('New event lacks confirmed exact-row provenance')
        if proof.get('case_id') not in cases or job_case(job,after)!=proof.get('case_id') or any(job.get(k) != proof.get(k) for k in
                                                  ('job_type', 'input_version')):
            raise ValueError('New event has wrong job/case provenance')
        verify_input(proof,job,job_case(job,after))
        from processing_input import source_inputs
        for source in proof.get('processing_sources',[]):
            if source_inputs([refs.get(source['source_id'],{})])!=[source]:
                raise ValueError('Processing input source hash/parser changed')
        if event['change_type'] not in OUTPUTS.get(job.get('job_type'), set()):
            raise ValueError('New event job input/output provenance mismatch')
        if sorted(r['case_id'] for r in after['psp_event_cases'] if r['event_id']==event['id']) != proof.get('case_links'):
            raise ValueError('New event print links differ from confirmed processing evidence')
        for source in proof.get('sources', []):
            ref = refs.get(source['source_id'], {})
            if (ref.get('canonical_url') != source['canonical_url'] or
                ref.get('id') != source_reference_id(ref.get('source_type'), ref.get('original_url', '')) or
                not any(all(link.get(k) == v for k, v in source['link'].items()) for link in after['psp_source_links'])):
                raise ValueError('New event persisted source chain missing')
        if not proof.get('sources'):
            raise ValueError('New event missing source provenance')
        allowed.add(event['id'])
    return allowed


def verified_revalidations(before, after, cases, receipts):
    old={r['id']:r for r in before['psp_parliamentary_events']}
    current={r['id']:r for r in after['psp_parliamentary_events']}
    old_refs={r['id']:r for r in before['psp_source_references']}
    new_refs={r['id']:r for r in after['psp_source_references']}
    allowed=set()
    for identity, envelope in receipts.items():
        steps=envelope.get('revalidations')
        if steps is None:
            continue
        if not steps or identity not in old or identity not in current:
            raise ValueError('Revalidation lacks existing before/after receipt')
        row=old[identity]
        for proof in steps:
            if (proof.get('kind')!='revalidation' or proof.get('event_id')!=identity
                or proof.get('before_sha256')!=digest(row) or proof.get('before_row')!=row):
                raise ValueError('Revalidation before receipt mismatch')
            result=proof.get('after_row', {})
            assert_revalidation(row,result,proof.get('supplied_event', {}))
            if proof.get('event_payload_sha256')!=digest(proof.get('supplied_event')):
                raise ValueError('Revalidation supplied parser payload mismatch')
            # Reuse exact approved-job/canonical-source checks, without granting
            # a print association to this existing event.
            verified_new_events({'psp_parliamentary_events':[]},
                {**after,'psp_parliamentary_events':[result]},cases,{identity:proof})
            for source in proof['sources']:
                first=old_refs.get(source['source_id'], {})
                last=new_refs.get(source['source_id'], {})
                if (first.get('source_metadata',{}).get('content_sha256')!=source['source_sha256']
                    or last.get('source_metadata',{}).get('content_sha256')!=source['source_sha256']
                    or first.get('parser_version')!=source['parser_version']
                    or first.get('canonical_url')!=source['canonical_url']
                    or {k:v for k,v in first.items() if k!='last_verified_at'}!={k:v for k,v in last.items() if k!='last_verified_at'}):
                    raise ValueError('Revalidation source hash/identity changed')
                # Source timestamps are checked explicitly too, not discarded
                # by a global fingerprint normalization.
                first_time=first.get('last_verified_at')
                last_time=last.get('last_verified_at')
                if not first_time or not last_time:
                    raise ValueError('Revalidation source timestamp missing')
                start=datetime.fromisoformat(first_time.replace('Z','+00:00'))
                end=datetime.fromisoformat(last_time.replace('Z','+00:00'))
                if start.utcoffset() is None or end.utcoffset() is None or end<start:
                    raise ValueError('Revalidation source timestamp is not monotonic')
            for table,field in (('psp_source_links','event_id'),('psp_event_cases','event_id'),('psp_event_documents','event_id')):
                left=[r for r in before[table] if r.get(field)==identity]
                right=[r for r in after[table] if r.get(field)==identity]
                if sorted(left,key=digest)!=sorted(right,key=digest):
                    raise ValueError('Revalidation provenance/association changed')
            row=result
        if row!=current[identity]:
            raise ValueError('Revalidation final confirmed row mismatch')
        allowed.add(identity)
    return allowed
