"""Explicit, versioned same-case cross-document evidence; no fuzzy identities."""
import re
from phase_review import day,resolution_date
from amendment_interpretation import procedure_map

VERSION='procedure-map-v1'


def transcript_definition_map(document, version, amendments, transcript, case_id, occurred_on):
    """All typography variants require the same exact proceeding evidence."""
    if document.get('case_id') != case_id or version.get('document_id') != document['id']: return {}
    if version.get('extraction_state') != 'read' or not version.get('content_sha256'): return {}
    reference = document.get('full_reference')
    if not reference or not re.search(r'\btisk\w*\s+'+re.escape(reference).replace('/',r'\s*/\s*')+r'(?!\d)',transcript,re.I):return {}
    text=version.get('extracted_text','')
    defined=definition_date(text) or resolution_date(text)
    if not defined or not occurred_on or defined>occurred_on:return {}
    # The document must establish a second/third-reading procedure, not merely
    # happen to contain reusable labels from a different parliamentary stage.
    if not re.search(r'(?:ve|po)\s+druhém\s+čtení|ve\s+třetím\s+čtení',text,re.I):return {}
    known={str(a['sd_no']):a for a in amendments if a.get('case_id')==case_id}
    mapping=procedure_map(text,set(known),version['metadata']['source_url'],version['id'])
    return {label:item for label,item in mapping.items()
            if day(known[item['sd_no']].get('submitted_at') or known[item['sd_no']].get('submitted_on'))
            and day(known[item['sd_no']].get('submitted_at') or known[item['sd_no']].get('submitted_on'))<=defined}


def definition_date(text):
    from phase_review import official_date
    dates=[]
    for m in re.finditer(r'(?:V\s+Praze\s+dne|ve druhém čtení dne)\s+(\d{1,2}\.\s*(?:\d{1,2}\.|[a-záčďéěíňóřšťúůýž]+)\s*\d{4})',text,re.I):
        value=official_date(m[1])
        if value:dates.append(value.isoformat())
    return max(dates) if dates else None


def cross_document_map(target,tv,event,definition,dv,amendments,definition_bodies=()):
    """A guarantor explicitly references the exact second-reading compilation.

    The neutral compilation has no committee of its own; if an output body is
    known it must match. Unknown phase/date/body or competing identity fails closed.
    """
    if target['case_id']!=definition['case_id']:return {}
    if tv.get('document_id')!=target['id'] or dv.get('document_id')!=definition['id']:return {}
    if any(v.get('extraction_state')!='read' or not v.get('content_sha256') for v in (tv,dv)):return {}
    body=event.get('body_id');name=event.get('body_name','').lower()
    if not body or body=='PSP' or not name:return {}
    if definition_bodies and set(definition_bodies)!={body}:return {}
    text=tv['extracted_text'];source=dv['extracted_text']
    # Exact inflection alternatives, not similarity matching of committee names.
    body_pattern=re.escape(name).replace('ý\\ výbor',r'(?:ý|ého)\s+výbor(?:u)?')
    if not re.search(body_pattern,text,re.I):return {}
    if not re.search(r'po\s+druhém\s+čtení',text,re.I) or not re.search(r've\s+druhém\s+čtení',source,re.I):return {}
    ref=definition.get('full_reference','')
    reference=re.search(r'podle\s+sněmovního\s+tisku\s+'+re.escape(ref)+r'(?!\d)',text,re.I) if ref else None
    if not reference:return {}
    occurred=resolution_date(text);defined=definition_date(source)
    if not occurred or not defined or defined>occurred:return {}
    if event.get('occurred_on') and day(event['occurred_on'])!=occurred:return {}
    known={str(a['sd_no']):a for a in amendments}
    mapping=procedure_map(source,set(known),dv['metadata']['source_url'],dv['id'])
    result={}
    for label,identity in mapping.items():
        submitted=day(known[identity['sd_no']].get('submitted_at') or known[identity['sd_no']].get('submitted_on'))
        if not submitted or submitted>defined:continue
        result[label]={**identity,'definition_document_id':definition['id'],
            'definition_sha256':dv['content_sha256'],'definition_on':defined,
            'result_document_id':target['id'],'result_version_id':tv['id'],
            'result_sha256':tv['content_sha256'],'result_source_url':tv['metadata']['source_url'],
            'reference_quote':reference[0],'case_id':target['case_id'],
            'body_id':body,'phase':'committee_recommendation','occurred_on':occurred,
            'canonical_event_id':event['id'],'mapping_version':VERSION}
    return result
