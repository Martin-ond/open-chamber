"""Audited applicability of an existing PN phase source; never a PN outcome."""
import hashlib
import re

ROLES = {'DIRECT_RESULT_EVIDENCE', 'CONDITIONAL_DEPENDENCY', 'PROCEDURAL_REQUIRED',
         'PRINT_ONLY', 'IRRELEVANT_TO_PN_CHECK', 'UNRESOLVED'}
NON_BLOCKING = {'PRINT_ONLY', 'IRRELEVANT_TO_PN_CHECK'}


def procedure_vote(context, result_text):
    """A live vote on a procedure, not a past mention of its approval.

    The caller supplies only paragraphs since the previous vote. An objection,
    repeated vote or competing substantive subject leaves the result unresolved.
    """
    tail = context[-1200:]
    if re.search(r'zmatečn|námitk|opakovan', tail + result_text, re.I):
        return False
    announcements = list(re.finditer(
        r'(?:hlasovat|hlasujeme|hlasování)\s+o\s+(?:té\s+|takové\s+)?'
        r'(?:návrhu\s+)?procedu(?:ře|ry|ru)', tail, re.I))
    if not announcements:
        return bool(re.search(r'návrh na proceduru byl přijat', result_text, re.I))
    rest = tail[announcements[-1].end():]
    if re.search(r'hlasovat\s+(?:o\s+)?(?:pozměňovac|zamítnut|návrhu zákona)', rest, re.I):
        return False
    return bool(re.search(r'návrh byl (?:přijat|zamítnut)|návrh nebyl přijat', result_text, re.I))


def scoped_rule_effect(rule, decision, scope):
    """Evaluate a proven rule, never a same-print/nearby-vote association.

    Returns an evidence disposition for the existing result-check metadata.
    It does not persist a parliamentary outcome or complete a PN check.
    """
    required = ('case_id', 'body_id', 'phase', 'proceeding_id')
    if any(not scope.get(k) or rule.get(k) != scope[k] or decision.get(k) != scope[k]
           for k in required):
        return 'UNRESOLVED'
    if not rule.get('target_part') or not rule.get('target_amendment_id'):
        return 'UNRESOLVED'
    if rule.get('source_decision_id') != decision.get('id') or decision.get('verification') != 'verified':
        return 'UNRESOLVED'
    if not rule.get('procedure_approved') or decision.get('suitability') in {
        'CONFUSED / INVALIDATED', 'SOURCE_UNAVAILABLE', 'REVIEW_REQUIRED'}:
        return 'UNRESOLVED'
    if not rule.get('provenance') or not all(
        p.get('quote') and p.get('source_url', '').startswith('https://www.psp.cz/')
        and hashlib.sha256(p['quote'].encode()).hexdigest() == p.get('quote_sha256')
        for p in rule['provenance']):
        return 'UNRESOLVED'
    if rule.get('condition') != 'source_adopted' or rule.get('effect') != 'target_unvotable':
        return 'UNRESOLVED'
    if decision.get('outcome') == 'adopted':
        return 'CONDITION_MET_UNVOTABLE'
    if decision.get('outcome') == 'rejected':
        # Other conditions can still prevent voting. Never assert adoption,
        # rejection, or unconditional votability of the target amendment.
        return 'CONDITION_NOT_MET'
    return 'UNRESOLVED'


def mapped_scope(amendment, venue, source):
    """Audited indirect scope survives refresh without becoming a direct vote."""
    if assessed_role(amendment, venue, source) != 'PROCEDURAL_REQUIRED':
        return None
    m = source['dependency_assessment'].get('procedure_mapping', {})
    if (m.get('target_amendment_id') != amendment['id']
            or m.get('case_id') != amendment.get('case_id')
            or m.get('body_id') != source.get('body_id')
            or m.get('phase') != source.get('phase')
            or m.get('source_entity') not in source.get('event_ids', [])
            or m.get('source_entity') != source['dependency_assessment']['evidence'].get('event_id')
            or m.get('occurred_on') != source.get('occurred_on')
            or not m.get('proceeding_id') or not m.get('target_part')):
        return None
    chain=m.get('provenance',[])
    if len(chain)<2 or any(not p.get('quote') or not p.get('source_url','').startswith('https://www.psp.cz/')
            or hashlib.sha256(p['quote'].encode()).hexdigest()!=p.get('quote_sha256') for p in chain):
        return None
    return m


def confirmed_conditional_nonvote(rule, decision, scope, declaration):
    """Return evidence for the existing canonical non-vote event contract.

    A rule alone is insufficient. Require the actual declaration that the target
    became unvotable, in the same proceeding after the verified source decision.
    Input offsets are extracted from one transcript, never from separate pages.
    """
    if scoped_rule_effect(rule, decision, scope) != 'CONDITION_MET_UNVOTABLE':
        return None
    if any(declaration.get(k) != scope.get(k) for k in ('case_id','body_id','phase','proceeding_id')):
        return None
    if (declaration.get('source_url') != decision.get('transcript_url')
            or declaration.get('transcript_sha256') != decision.get('transcript_sha256')
            or not declaration.get('transcript_sha256')):
        return None
    start,end=decision.get('paragraph_index'),declaration.get('paragraph_index')
    if not isinstance(start,int) or not isinstance(end,int) or not 0 < end-start <= 6:
        return None
    target=rule['target_part'];quote=declaration.get('quote','')
    if hashlib.sha256(quote.encode()).hexdigest()!=declaration.get('quote_sha256'):
        return None
    # Actual assertions only. Do not convert a future/conditional sentence or a
    # declaration about some other label into an outcome.
    if re.search(r'pokud|jestli|bude[- ]li|stane se',quote,re.I):
        return None
    label=re.escape(target)+r'(?![A-Z0-9])'
    direct=re.search(r'pozměňovací návrh\s+'+label+r'(?:,\s*sněmovní (?:tisk|dokument)\s+\d+[^.!?]{0,65})?\s+se stal nehlasovatelným',quote,re.I)
    reverse=re.search(r'je nehlasovatelný pozměňovací návrh\s+'+label,quote,re.I)
    if not (direct or reverse):
        return None
    return dict(state='unvotable',target_amendment_id=rule['target_amendment_id'],
                label=target,dependency_label=rule['source_part'],
                dependency_event_id=decision['id'],position_quote=quote,
                evidence_chain=dict(rule=rule,decision=decision,declaration=declaration))

def assessed_role(amendment, venue, source):
    a = source.get('dependency_assessment', {})
    if (a.get('amendment_id') != amendment['id'] or a.get('venue') != venue
            or a.get('role') not in ROLES or not a.get('reason') or not a.get('reviewed_at')):
        return None
    proof = a.get('evidence', {})
    quote = proof.get('quote', '')
    if not quote or not proof.get('source_url', '').startswith('https://www.psp.cz/'):
        return None
    if hashlib.sha256(quote.encode()).hexdigest() != proof.get('quote_sha256'):
        return None
    return a['role']

def preserve_assessed_sources(amendment, venue, sources, prior):
    # Keep a reviewed indirect dependency even when the direct PN-vote matcher
    # cannot link it. A metadata classification never asserts a verified result.
    for key, value in prior.items():
        if assessed_role(amendment, venue, value):
            if key not in sources:
                sources[key] = value
            else:
                sources[key] = {**sources[key], 'dependency_assessment': value['dependency_assessment']}
    return sources
