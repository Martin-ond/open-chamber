"""Content necessity assessment, not source removal or a queue executor."""
from processing_contract import document_scope

VERSION = 'metadata-bootstrap-1'


def assess(case, document, *, result_document_ids=()):
    base = document_scope(case, document, result_document_ids=result_document_ids)
    reason = 'existing_coverage_policy'
    if base == 'NEEDS_VERIFICATION':
        kind = document.get('psp_type')
        date = document.get('published_on') or (document.get('published_at') or '')[:10]
        if not date:
            base, reason = 'UNKNOWN', 'publication_date_missing_cannot_determine_historical_scope'
        elif date >= '2026-09-01':
            base, reason = 'REQUIRED_FOR_ACTIVE_CASE', 'publication_inside_full_content_coverage'
        elif case.get('processing_scope') != 'active':
            base, reason = 'UNKNOWN', 'case_activity_requires_verification'
        elif kind in ('Pozměňovací a jiné návrhy', 'Usnesení garančního výboru'):
            base, reason = 'REQUIRED_FOR_RESULT_RECONSTRUCTION', 'official_procedure_or_guarantor_output_for_active_case'
        elif kind == 'Usnesení výboru':
            base, reason = 'REQUIRED_FOR_ACTIVE_CASE', 'committee_output_needed_to_establish_active_case_history'
        elif kind in ('Stanovisko vlády', 'Stanovisko NKÚ'):
            base, reason = 'ON_DEMAND', 'historical_advisory_opinion_not_an_individual_PN_decision'
        else:
            base, reason = 'UNKNOWN', 'historical_document_role_not_safely_established'
    return dict(version=VERSION, classification=base, reason=reason, document_id=document['id'],
                metadata_hash=document.get('metadata_hash'), source_url=document.get('source_metadata', {}).get('document_url')
                or document.get('source_metadata', {}).get('source_url'), evidence_retained=True)
