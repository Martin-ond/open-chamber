"""Explicit shadow-only persistence; the RPC atomically saves jobs and checkpoint."""
from datetime import datetime, timezone
from urllib.parse import quote

from coverage import compare_coverage
from foundation_identity import source_reference_id, canonical_source_url, stable_key
from processing_queue import make_job

REGISTRY_SCOPE='psp:10:registry'
PUBLICATIONS_SCOPE='psp:10:publications'


class FoundationStore:
    def __init__(self, rpc, read):
        self.rpc, self.read = rpc, read

    def checkpoint(self, scope):
        rows=self.read('psp_coverage_scopes?select=checkpoint&id=eq.'+quote(scope,safe=''))
        return rows[0]['checkpoint'] if rows else {}

    def apply(self, payload):
        return self.rpc('psp_apply_discovery',{'p_payload':payload})


def scope_row(identity,category,checkpoint,now,case_id=None):
    return {'id':identity,'period':10,'category':category,'content_start':'2026-09-01','case_id':case_id,
            'definition':{'institution':'PSP','period':10,'category':category},'checkpoint':checkpoint,
            'first_detected_at':now,'last_verified_at':None}


def source_row(url,kind,parser,now):
    return {'id':source_reference_id(kind,url),'source_type':kind,'original_url':url,
            'canonical_url':canonical_source_url(url),'parser_version':parser,
            'first_detected_at':now,'last_verified_at':now,'source_metadata':{}}


def make_bundle(cases,documents,*,scope_id,category,checkpoint,source_url,parser_version,
                known_case_ids=(),expected_case_ids=None,known_document_ids=(),now=None):
    now=now or datetime.now(timezone.utc).isoformat()
    source=source_row(source_url,category,parser_version,now)
    payload={'psp_cases':[],'psp_documents':[],'psp_source_references':[source],
             'psp_source_links':[],'psp_coverage_scopes':[scope_row(scope_id,category,checkpoint,now)],
             'psp_coverage_checks':[],'psp_processing_jobs':[]}
    active=set()
    def link(entity,identity,ref=source):
        return {'id':stable_key('psp:source-link',ref['id'],entity,identity),'source_id':ref['id'],
                entity+'_id':identity,'relationship':'lists','evidence':{}}
    for case in cases:
        payload['psp_cases'].append({**case,'first_detected_at':now,'last_verified_at':now})
        payload['psp_source_links'].append(link('case',case['id']))
        if case['processing_scope']!='metadata_only':
            active.add(case['id'])
            payload['psp_processing_jobs'].append(make_job(scope_id,'case',case['id'],'discover_case',case['metadata_hash'],now))
    for document in documents:
        payload['psp_documents'].append({**document,'first_detected_at':now,'last_verified_at':now})
        urls={source_url,document['source_metadata'].get('publication_source_url') or document['source_metadata'].get('source_url',source_url)}
        if 'registry_row' in document['source_metadata']:
            urls.add('https://www.psp.cz/eknih/cdrom/opendata/tisky.zip')
        for url in sorted(urls):
            kind='registry' if url.endswith('/tisky.zip') else category
            ref=source_row(url,kind,parser_version,now)
            if ref['id'] not in {r['id'] for r in payload['psp_source_references']}:
                payload['psp_source_references'].append(ref)
            payload['psp_source_links'].append(link('document',document['id'],ref))
        if document['case_id'] in active:
            payload['psp_processing_jobs'].append(make_job(scope_id,'document',document['id'],'discover_document',document['metadata_hash'],now))
    # Explicit SQL record population needs defaults; conflicts never reset existing jobs.
    for job in payload['psp_processing_jobs']:
        job.update(attempts=0,lease_owner=None,lease_until=None,completed_at=None,last_error_code=None)
    if expected_case_ids is not None:
        result=compare_coverage(expected_case_ids,set(known_case_ids)|{c['id'] for c in cases},source_complete=True)
        payload['psp_coverage_checks'].append({'id':stable_key('psp:coverage',scope_id,checkpoint,result),
            'scope_id':scope_id,'checked_at':now,'parser_version':parser_version,**result})
    # Document evidence denominator is scoped per case, not falsely generalized to all PSP.
    if category=='registry':
        for case in cases:
            identity=case['id']+':documents'
            expected={d['id'] for d in documents if d['case_id']==case['id']}
            actual={d['id'] for d in known_document_ids
                    if d['case_id']==case['id'] and d.get('document_kind')=='print_document'}|expected
            payload['psp_coverage_scopes'].append(scope_row(identity,'case_documents',{},now,case['id']))
            result=compare_coverage(expected,actual,source_complete=True)
            payload['psp_coverage_checks'].append({'id':stable_key('psp:coverage',identity,result),
                'scope_id':identity,'checked_at':now,'parser_version':parser_version,**result})
    return payload
