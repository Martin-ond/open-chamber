"""Bounded reprocessing of existing extracted versions through the standard queue."""
from datetime import datetime,timezone
from foundation_worker import job
from foundation_identity import stable_key
from foundation_store import REGISTRY_SCOPE
from amendment_interpretation import VERSION
from procedural_mapping import VERSION as MAPPING_VERSION


def official_url(value):
    """Same official-source predicate without a local inventory dependency."""
    from urllib.parse import urlsplit
    try:
        u=urlsplit(value or '')
        return u.scheme in ('https','http') and u.hostname in ('psp.cz','www.psp.cz','public.psp.cz') and not u.username and not u.password and not u.port
    except (ValueError,TypeError):return False

# Immutable installed HOLD43 descriptor e1f3657add6a05eb67951361e97e878a
# 7837872cd6b770dd544d3b971c39bbd8. Recognition only; never admission/rebinding.
# Production reconciliation must still verify the installed descriptor.
CONTENT_HOLD_PN=frozenset('psp:10:sd:'+str(n) for n in (
    822,824,867,868,870,871,872,873,874,876,877,1316,1317,1319,1324,1325,
    1343,1367,1382,1383,1420,1433,1550,1729,1737,1989,2041,2054,2064,
    2066,2072,2073,2074,2075,2077,2079,2081,2082,2091,2112,2114,2115,2116))


def content_identity(document,version,amendments,*,held=CONTENT_HOLD_PN,source_references=(),source_links=(),historical_reading=False):
    """Content identity, independent of lifecycle/phase certification.

    No authority to fetch, write, lift HOLD or accept changed CAS. Caller owns
    fresh transaction CAS and single-writer admission. Reject ambiguous mappings.
    """
    import re,hashlib
    from foundation_identity import canonical_source_url,document_version_id
    if len(amendments)!=1:raise ValueError('CONTENT_PN_IDENTITY_STOP')
    a=amendments[0];match=re.fullmatch(r'psp:10:sd:(\d+)',a.get('id',''))
    if (not match or str(a.get('sd_no'))!=match[1] or a.get('period')!=10
        or document.get('id')!=a['id']+':document'
        or a.get('document_id')!=document['id'] or a.get('case_id')!=document.get('case_id')
        or document.get('document_kind')!='written_amendment'
        or version.get('document_id')!=document['id']):
        raise ValueError('CONTENT_PN_IDENTITY_STOP')
    if a['id'] in held:raise ValueError('CONTENT_ROW_HOLD_STOP')
    urls=[a.get('source_metadata',{}).get('source_url'),
          document.get('source_metadata',{}).get('source_url'),
          version.get('metadata',{}).get('source_url')]
    try:canonical=[canonical_source_url(u) for u in urls]
    except (ValueError,TypeError,AttributeError):raise ValueError('CONTENT_SOURCE_IDENTITY_STOP')from None
    # A document may list several official attachments. Its primary URL is not
    # necessarily the URL of every immutable read version. Require the existing
    # binary-bound content reference and both explicit links, never URL guessing.
    attachment_proved=any(
        ref.get('source_type')=='document_content'
        and ref.get('source_metadata',{}).get('content_sha256')==version.get('content_sha256')
        and official_url(ref.get('canonical_url'))
        and canonical_source_url(ref['canonical_url'])==canonical[-1]
        and any(s.get('source_id')==ref['id'] and s.get('version_id')==version['id'] and s.get('relationship')=='lists' for s in source_links)
        and any(s.get('source_id')==ref['id'] and s.get('document_id')==document['id'] and s.get('relationship')=='lists' for s in source_links)
        for ref in source_references)
    if canonical[0]!=canonical[1] or (canonical[1]!=canonical[-1] and not attachment_proved):
        raise ValueError('CONTENT_SOURCE_IDENTITY_STOP')
    inputs=[version.get('metadata',{}).get('input_version'),*version.get('metadata',{}).get('input_versions',[])]
    if not document.get('metadata_hash') or document['metadata_hash'] not in inputs:
        # A recovered immutable source may use its byte hash as input_version,
        # not the discovery metadata hash. Verify the actual source evidence;
        # never invent a document-revision binding to make that convention fit.
        # A historical analytical reading describes this immutable source, not
        # the document's latest discovery revision. Never rewrite its inputs.
        proved=historical_reading and attachment_proved
        for ref in source_references:
            if (ref.get('source_metadata',{}).get('content_sha256')==version.get('content_sha256')
                and canonical_source_url(ref.get('canonical_url'))==canonical[-1]
                and version.get('content_sha256') in inputs
                and any(s.get('source_id')==ref['id'] and s.get('version_id')==version['id']for s in source_links)
                and any(s.get('source_id')==ref['id'] and s.get('document_id')==document['id']for s in source_links)):
                proved=True
        if not proved:raise ValueError('CONTENT_DOCUMENT_REVISION_STOP')
    if (version.get('extraction_state')!='read' or not version.get('extracted_text','').strip()
        or version.get('id')!=document_version_id(document['id'],version.get('media_type'),version.get('content_sha256'))):
        raise ValueError('CONTENT_VERSION_IDENTITY_STOP')
    return dict(amendment_id=a['id'],case_id=a['case_id'],document_id=document['id'],
                version_id=version['id'],content_sha256=version['content_sha256'],
                text_sha256=hashlib.sha256(version['extracted_text'].encode('utf8')).hexdigest(),source_url=urls[-1])


def content_admission(entry,observed,expected,*,held=CONTENT_HOLD_PN):
    """Pure per-version admission; does not activate cases or release HOLD.

    Fresh observed hashes are PostgreSQL full-row hashes, never a replacement
    baseline. The actual write must lock/recheck these same pins atomically.
    """
    from foundation_identity import canonical_source_url,source_reference_id
    if observed['amendment_id'] in held or entry.get('row_hold'):
        raise ValueError('CONTENT_ROW_HOLD_STOP')
    for k in ('PN_sha256','document_sha256'):
        if observed.get(k)!=expected.get(k) or not expected.get(k):
            raise ValueError('CONTENT_PARENT_CAS_STOP')
    if any(entry[k]!=observed[k] for k in ('amendment_id','case_id','document_id')):
        raise ValueError('CONTENT_PN_IDENTITY_STOP')
    v=entry['new_version'];url=v['metadata']['source_url']
    if v['metadata'].get('content_analysis')!=entry['analysis']:
        raise ValueError('CONTENT_ANALYSIS_BINDING_STOP')
    refs=entry['source_reference_rows'];links=entry['source_link_rows']
    if len(refs)!=1 or len(links)!=2:raise ValueError('CONTENT_SOURCE_LINK_STOP')
    ref=refs[0]
    if (ref.get('source_type')!='document_content'
        or canonical_source_url(ref.get('original_url'))!=canonical_source_url(url)
        or canonical_source_url(ref.get('canonical_url'))!=canonical_source_url(url)
        or ref.get('id')!=source_reference_id('document_content',url)
        or ref.get('source_metadata',{}).get('content_sha256')!=v['content_sha256']):
        raise ValueError('CONTENT_SOURCE_LINK_STOP')
    wanted={(kind,identity)for kind,identity in [('document',entry['document_id']),('version',v['id'])]}
    for link in links:
        targets=[(kind,link[kind+'_id'])for kind in ('document','version','case','event')if link.get(kind+'_id')]
        if (len(targets)!=1 or targets[0]not in wanted or link.get('source_id')!=ref['id']
            or link.get('relationship')!='lists'
            or link.get('id')!=stable_key('psp:source-link',ref['id'],*targets[0])):
            raise ValueError('CONTENT_SOURCE_LINK_STOP')
        wanted.remove(targets[0])
    if wanted:raise ValueError('CONTENT_SOURCE_LINK_STOP')
    if canonical_source_url(url)!=canonical_source_url(observed['document_source']['source_url']):
        raise ValueError('CONTENT_SOURCE_IDENTITY_STOP')
    identity=content_identity({'id':entry['document_id'],'case_id':entry['case_id'],
        'document_kind':'written_amendment','source_metadata':observed['document_source'],
        'metadata_hash':observed['document_metadata_hash']},v,
        [{'id':observed['amendment_id'],'case_id':observed['case_id'],'document_id':observed['document_id'],
          'period':10,'sd_no':observed['sd_no'],'source_metadata':observed['source_metadata']}],held=held,
        source_references=entry['source_reference_rows'],source_links=entry['source_link_rows'])
    if identity['text_sha256']!=entry['text_sha256'] or identity['content_sha256']!=entry['content_sha256']:
        raise ValueError('CONTENT_SOURCE_HASH_STOP')
    checked=validate_content_analysis(entry['analysis'],v['extracted_text'],v['id'],v['content_sha256'],url)
    if checked['review_reasons']:raise ValueError('CONTENT_ANALYSIS_REVIEW_STOP')
    prior=observed.get('versions') or []
    if prior:raise ValueError('CONTENT_EXISTING_VERSION_RECONCILIATION_REQUIRED')
    return {'state':'READY_CONTENT_ONLY','pins':{**identity,**{k:expected[k] for k in ('PN_sha256','document_sha256')}},
            'case_scope_unchanged':observed['scope'],'payload':{
                'psp_document_versions':[v],'psp_source_references':entry['source_reference_rows'],
                'psp_source_links':entry['source_link_rows']}}


def validate_content_analysis(analysis,text,version_id,content_sha256,source_url):
    """Audit source spans, not a claim of exhaustive legal/impact validation."""
    import hashlib,re
    from amendment_interpretation import CONTENT_VERSION
    if (analysis.get('version')!=CONTENT_VERSION or analysis.get('state')!='draft_source_extract'
        or analysis.get('document_version_id')!=version_id
        or analysis.get('text_sha256')!=hashlib.sha256(text.encode('utf8')).hexdigest()
        or not official_url(source_url)
        or analysis.get('sources')!=[{'url':source_url,'version_id':version_id,'content_sha256':content_sha256}]):
        raise ValueError('CONTENT_REVISION_BINDING_STOP')
    warnings=[];observations=[]
    for name in ('proposed_changes','affected_subjects','financial_impacts','regulatory_impacts','effectiveness'):
        field=analysis[name]
        if field['state']not in ('source_statements','not_stated_in_extract'):
            raise ValueError('CONTENT_FIELD_STATE_STOP')
        if bool(field['statements'])!=(field['state']=='source_statements'):
            raise ValueError('CONTENT_UNKNOWN_FIELD_STOP')
        if field['truncated']:warnings.append(name+':truncated')
        for q in field['statements']:
            if (not isinstance(q['start'],int)or not isinstance(q['end'],int)
                or not 0<=q['start']<q['end']<=len(text)
                or text[q['start']:q['end']]!=q['quote']
                or q['section']not in ('proposal','rationale')
                or(name in ('proposed_changes','effectiveness')and q['section']!='proposal')):
                raise ValueError('CONTENT_QUOTE_STOP')
            observations.append({'field':name,'start':q['start'],'end':q['end'],
                'attribution':'proposer_rationale'if q['section']=='rationale'else 'proposed_wording',
                'numeric_literals':re.findall(r'\d+(?:[\s.,]\d+)*(?:\s*%|\s*Kč)?',q['quote']),
                'date_literals':re.findall(r'\d{1,2}\.\s*(?:\d{1,2}\.|[A-Za-zÀ-ž]+)\s*\d{4}',q['quote'])})
            # Validate unambiguous calendar literals only; never infer a commencement
            # date from a vote, submission date or publication-relative condition.
            months=('ledna','února','března','dubna','května','června','července','srpna','září','října','listopadu','prosince')
            from datetime import date
            for value in observations[-1]['date_literals']:
                match=re.fullmatch(r'(\d{1,2})\.\s*(\d{1,2}\.|[A-Za-zÀ-ž]+)\s*(\d{4})',value)
                day,month,year=match.groups();month=month.casefold()
                if month.endswith('.'):month=int(month[:-1])
                elif month in months:month=months.index(month)+1
                else:continue
                try:date(int(year),month,int(day))
                except ValueError:warnings.append('invalid_calendar_literal_in_source')
    summary=analysis['summary']
    if summary.get('state')=='verified_extract':
        if (summary.get('version_id')!=version_id or summary.get('source_url')!=source_url
            or not summary.get('quotes')or summary.get('text')!=' '.join(summary['quotes'])
            or any(' '.join(q.split())not in ' '.join(text.split())for q in summary['quotes'])):
            raise ValueError('CONTENT_SUMMARY_STOP')
    else:warnings.append('summary:unknown')
    if not analysis['proposed_changes']['statements']:warnings.append('proposed_changes:unknown')
    if analysis['limitations'].get('alternatives_present'):warnings.append('multiple_proposal_alternatives')
    if not all(analysis['limitations'].get(k) is True for k in (
        'proposal_is_not_enacted_law','unknown_fields_are_not_zero_effects','annual_financial_effect_not_calculated')):
        raise ValueError('CONTENT_LEGAL_STATUS_STOP')
    return {'state':'source_spans_validated','legal_opinion_validated':False,
        'current_enacted_law':'not_established_by_this_proposal',
        'analytical_conclusion':'no_independent_impact_inference',
        'unknown_fields':[n for n in ('affected_subjects','financial_impacts','regulatory_impacts','effectiveness')
                          if not analysis[n]['statements']],
        'review_reasons':sorted(set(warnings)),'observations':observations}


def _content_sql_literal(value):
    """Data-only SQL quoting, independent of the local historical runner."""
    import json
    text=(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',', ':'),allow_nan=False)
          if isinstance(value,(dict,list)) else str(value))
    if '\x00' in text:raise ValueError('NUL_IN_ARGUMENT')
    return "'"+text.replace("'", "''")+"'"


def content_import_sql(entry):
    """One metadata-only CAS patch for the existing native owner write path.

    Caller supplies transaction/one-writer/backup/admission checks. No execution,
    schema, privilege or queue changes here. Replays verify preserved metadata.
    """
    literal=_content_sql_literal
    import re
    if set(entry)!= {'amendment_id','case_id','document_id','version_id','content_sha256',
                     'text_sha256','metadata_sha256','amendment_sha256','document_sha256','analysis'}:
        raise ValueError('CONTENT_IMPORT_SHAPE_STOP')
    if any(not re.fullmatch('[0-9a-f]{64}',entry[k]or'')for k in
           ('content_sha256','text_sha256','metadata_sha256','amendment_sha256','document_sha256')):
        raise ValueError('CONTENT_IMPORT_HASH_STOP')
    # Only data literals are interpolated. All SQL identifiers/commands are fixed.
    e={k:literal(v) for k,v in entry.items()}
    template="""DO $content_patch$
DECLARE v public.psp_document_versions; a public.psp_amendments; d public.psp_documents;
 analysis jsonb := ANALYSIS::jsonb; base jsonb;
BEGIN
 IF NOT pg_try_advisory_xact_lock(941732,10) THEN RAISE EXCEPTION 'CONTENT_WRITER_STOP'; END IF;
 PERFORM 1 FROM public.psp_cases WHERE id=CASEID AND processing_scope='active' FOR SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'CONTENT_CASE_SCOPE_STOP'; END IF;
 SELECT * INTO a FROM public.psp_amendments WHERE id=AMENDMENT FOR SHARE;
 IF NOT FOUND OR a.case_id IS DISTINCT FROM CASEID OR a.document_id IS DISTINCT FROM DOCUMENT
 OR encode(sha256(convert_to(to_jsonb(a)::text,'UTF8')),'hex') IS DISTINCT FROM AMENDMENTHASH THEN
 RAISE EXCEPTION 'CONTENT_PN_CAS_STOP'; END IF;
 SELECT * INTO d FROM public.psp_documents WHERE id=DOCUMENT FOR SHARE;
 IF NOT FOUND OR d.case_id IS DISTINCT FROM CASEID OR d.document_kind<>'written_amendment'
 OR encode(sha256(convert_to(to_jsonb(d)::text,'UTF8')),'hex') IS DISTINCT FROM DOCUMENTHASH THEN
 RAISE EXCEPTION 'CONTENT_DOCUMENT_CAS_STOP'; END IF;
 SELECT * INTO v FROM public.psp_document_versions WHERE id=VERSIONID FOR UPDATE;
 IF NOT FOUND OR v.document_id IS DISTINCT FROM DOCUMENT OR v.content_sha256 IS DISTINCT FROM RAWSHA
 OR v.extraction_state IS DISTINCT FROM 'read'
 OR encode(sha256(convert_to(v.extracted_text,'UTF8')),'hex') IS DISTINCT FROM TEXTSHA THEN
 RAISE EXCEPTION 'CONTENT_SOURCE_CAS_STOP'; END IF;
 IF v.metadata ? 'content_analysis' THEN
   IF v.metadata->'content_analysis' IS DISTINCT FROM analysis THEN
     RAISE EXCEPTION 'CONTENT_EXISTING_ANALYSIS_STOP'; END IF;
   base := v.metadata-'content_analysis';
 ELSE base:=v.metadata; END IF;
 IF encode(sha256(convert_to(base::text,'UTF8')),'hex') IS DISTINCT FROM METAHASH THEN
 RAISE EXCEPTION 'CONTENT_METADATA_CAS_STOP'; END IF;
 IF NOT v.metadata ? 'content_analysis' THEN
   UPDATE public.psp_document_versions SET metadata=jsonb_set(metadata,'{content_analysis}',analysis,true)
   WHERE id=v.id;
 END IF;
END $content_patch$;
"""
    pins=dict(ANALYSIS="analysis",AMENDMENTHASH="amendment_sha256",AMENDMENT="amendment_id",
              DOCUMENTHASH="document_sha256",DOCUMENT="document_id",CASEID="case_id",
              VERSIONID="version_id",RAWSHA="content_sha256",TEXTSHA="text_sha256",METAHASH="metadata_sha256")
    sql=re.sub(r"\b("+"|".join(pins)+r")\b",lambda m:e[pins[m[0]]],template)
    if sql.count('$content_patch$')!=2:raise ValueError('CONTENT_SQL_DELIMITER_STOP')
    return sql


def content_import_transport_sql(entry,source_text,expected_metadata_sha256):
    """Lossless bounded transport through existing source lines, not a new parser.

    Original import/source/CAS checks remain intact. Source-span reconstruction
    is linear in lines/quotes, and the complete proposed metadata postimage must
    equal the independently calculated approved postimage before any UPDATE.
    """
    from copy import deepcopy
    from bisect import bisect_right
    import hashlib,re
    literal=_content_sql_literal
    if hashlib.sha256(source_text.encode('utf8')).hexdigest()!=entry['text_sha256']:
        raise ValueError('CONTENT_TRANSPORT_SOURCE_STOP')
    if not re.fullmatch('[0-9a-f]{64}',expected_metadata_sha256 or ''):
        raise ValueError('CONTENT_TRANSPORT_POSTIMAGE_PIN_STOP')
    lines=source_text.split('\n');starts=[0]
    for line in lines[:-1]:starts.append(starts[-1]+len(line)+1)
    compact=deepcopy(entry['analysis'])
    for field in ('proposed_changes','affected_subjects','financial_impacts','regulatory_impacts','effectiveness'):
        for position,shared in enumerate(compact[field]['statements']):
            q=deepcopy(shared)
            quote=q.pop('quote');index=bisect_right(starts,q['start'])-1
            if source_text[q['start']:q['end']]!=quote or q['end']>starts[index]+len(lines[index]):
                raise ValueError('CONTENT_TRANSPORT_QUOTE_STOP')
            q['_transport_line']=index+1;q['_transport_line_start']=starts[index]
            compact[field]['statements'][position]=q
    sql=content_import_sql(entry);full=literal(entry['analysis'])+'::jsonb'
    if sql.count(full)!=1:raise ValueError('CONTENT_TRANSPORT_TEMPLATE_STOP')
    sql=sql.replace(full,literal(compact)+'::jsonb',1)
    reconstruct=""" WITH source_lines AS MATERIALIZED(
 SELECT n::integer AS line_id,line FROM unnest(string_to_array(v.extracted_text,E'\\n'))WITH ORDINALITY s(line,n)),
 items AS MATERIALIZED(
 SELECT f.key,q.n,(q.item-'_transport_line'-'_transport_line_start')||jsonb_build_object('quote',
 substring(s.line FROM (q.item->>'start')::integer-(q.item->>'_transport_line_start')::integer+1
 FOR (q.item->>'end')::integer-(q.item->>'start')::integer))AS item
 FROM jsonb_each(analysis)f CROSS JOIN LATERAL jsonb_array_elements(f.value->'statements')WITH ORDINALITY q(item,n)
 LEFT JOIN source_lines s ON s.line_id=(q.item->>'_transport_line')::integer
 WHERE f.key IN('proposed_changes','affected_subjects','financial_impacts','regulatory_impacts','effectiveness')),
 fields AS(SELECT f.key,f.value||jsonb_build_object('statements',coalesce((
 SELECT jsonb_agg(i.item ORDER BY i.n)FROM items i WHERE i.key=f.key),'[]'::jsonb))AS value
 FROM jsonb_each(analysis)f WHERE f.key IN('proposed_changes','affected_subjects','financial_impacts','regulatory_impacts','effectiveness'))
 SELECT analysis||jsonb_object_agg(key,value)INTO analysis FROM fields;
 IF encode(sha256(convert_to((v.metadata||jsonb_build_object('content_analysis',analysis))::text,'UTF8')),'hex')IS DISTINCT FROM EXPECTED_POSTIMAGE
 THEN RAISE EXCEPTION 'CONTENT_TRANSPORT_POSTIMAGE_STOP'; END IF;
""".replace('EXPECTED_POSTIMAGE',literal(expected_metadata_sha256))
    anchor=" IF v.metadata ? 'content_analysis' THEN"
    if sql.count(anchor)!=1:raise ValueError('CONTENT_TRANSPORT_TEMPLATE_STOP')
    result=sql.replace(anchor,reconstruct+anchor,1)
    if len(result.encode('utf8'))>1_800_000:raise ValueError('CONTENT_TRANSPORT_SIZE_STOP')
    return result


def content_restore_sql(entry,metadata_before):
    """Exact inverse of this metadata-only addition; never a global DB restore.

    Caller must separately authorize restoration. Any changed source, PN,
    document or postimage stops; later confirmed work cannot be overwritten.
    """
    literal=_content_sql_literal
    sql=content_import_sql(entry)
    start=sql.index(" IF v.metadata ? 'content_analysis' THEN")
    finish=sql.rindex('END $content_patch$;')
    original=literal(metadata_before)+'::jsonb'
    body=""" IF encode(sha256(convert_to(ORIGINAL::text,'UTF8')),'hex') IS DISTINCT FROM EXPECTED THEN
 RAISE EXCEPTION 'CONTENT_RESTORE_BACKUP_HASH_STOP'; END IF;
 IF v.metadata IS DISTINCT FROM ORIGINAL THEN
   IF v.metadata IS DISTINCT FROM (ORIGINAL||jsonb_build_object('content_analysis',analysis)) THEN
     RAISE EXCEPTION 'CONTENT_RESTORE_POSTIMAGE_STOP'; END IF;
   UPDATE public.psp_document_versions SET metadata=ORIGINAL WHERE id=v.id;
 END IF;
"""
    import re
    body=re.sub(r'\b(ORIGINAL|EXPECTED)\b',lambda m:original if m[0]=='ORIGINAL'else literal(entry['metadata_sha256']),body)
    result=sql[:start]+body+sql[finish:]
    if result.count('$content_patch$')!=2:raise ValueError('CONTENT_SQL_DELIMITER_STOP')
    return result


class DailyContentScope:
    """Live selector for explicit PN documents, using the standard worker/claims.

    No case-wide discovery, result interpretation, or global queue fallback.
    Newly ready content children are admitted on every selector refresh.
    """
    def __init__(self, store, publisher, identities, now):
        import re
        from foundation_identity import canonical_source_url
        if (not isinstance(identities,list) or not 1<=len(identities)<=4
            or len(set(identities))!=len(identities)
            or any(not isinstance(i,str) or not re.fullmatch(r'psp:10:sd:\d+',i) for i in identities)):
            raise ValueError('DAILY_PN_SCOPE_STOP')
        self.store,self.publisher,self.now=store,publisher,now
        self.pins={};self.ids=[];self.existing_analysis={};self.expected_analysis={};self.initial_read_versions={};self.PN_pins={}
        for identity in identities:
            if identity in CONTENT_HOLD_PN:raise ValueError('CONTENT_ROW_HOLD_STOP')
            a=store.one('psp_amendments',identity)
            doc=store.one('psp_documents',identity+':document')
            if (a.get('document_id')!=doc['id'] or a.get('case_id')!=doc.get('case_id')
                or a.get('period')!=10 or doc.get('document_kind')!='written_amendment'
                or not official_url(doc.get('source_metadata',{}).get('source_url'))
                or canonical_source_url(a.get('source_metadata',{}).get('source_url'))!=canonical_source_url(doc['source_metadata']['source_url'])):
                raise ValueError('CONTENT_PN_IDENTITY_STOP')
            self.pins[doc['id']]=(identity,a['case_id'],doc['metadata_hash'],canonical_source_url(doc['source_metadata']['source_url']))
            self.PN_pins[identity]=self.row_hash(a)

    @staticmethod
    def row_hash(row):
        import hashlib,json,re
        from transcript_read_context import AuditHistory
        audit=row.get('source_metadata',{}).get('result_check_audit')
        if isinstance(audit,AuditHistory):
            # The hosted CachedStore deliberately keeps old audit entries lazy.
            # Pin the already verified immutable server receipt, not a full
            # audit download or an unserializable MutableMapping.
            receipt=audit.base.receipt['row_hash']
            if not re.fullmatch('[0-9a-f]{64}',receipt):raise ValueError('DAILY_AUDIT_RECEIPT_STOP')
            row={**row,'source_metadata':{**row['source_metadata'],'result_check_audit':{
                'stored_row_sha256':receipt,'confirmed_appended':audit.appended}}}
        return hashlib.sha256(json.dumps(row,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()

    def scope_ids(self):
        from amendment_interpretation import CONTENT_VERSION
        from foundation_identity import canonical_source_url
        selected=[]
        for did,(aid,case,revision,url) in self.pins.items():
            doc=self.store.one('psp_documents',did)
            a=self.store.one('psp_amendments',aid)
            if (aid in CONTENT_HOLD_PN or self.row_hash(a)!=self.PN_pins[aid] or a.get('document_id')!=did or a.get('case_id')!=case
                or doc.get('case_id')!=case or doc.get('metadata_hash')!=revision
                or canonical_source_url(doc['source_metadata'].get('source_url'))!=url
                or canonical_source_url(a.get('source_metadata',{}).get('source_url'))!=url):
                raise ValueError('DAILY_SOURCE_CAS_STOP')
            jobs=self.store.rows('psp_processing_jobs','document_id',did)
            versions=self.store.rows('psp_document_versions','document_id',did)
            self.initial_read_versions.setdefault(did,{v['id'] for v in versions if v.get('extraction_state')=='read'})
            from copy import deepcopy
            for v in versions:
                self.existing_analysis.setdefault(v['id'],deepcopy(v.get('metadata',{}).get('content_analysis')))
            tasks=content_plan([doc],versions,jobs,now=self.now())
            if tasks:
                for task in tasks:
                    task['payload']['origin']='regular_sync'
                    if getattr(self,'pn_handoff',False):task['payload']['pn_handoff']=True
                published=self.publisher.apply({'psp_processing_jobs':tasks})
                if not (published is True or (type(published) is int and published==len(tasks))):
                    raise RuntimeError('DAILY_JOB_PUBLICATION_UNCONFIRMED')
                if hasattr(self.store,'invalidate'):self.store.invalidate({'psp_processing_jobs'})
                jobs=self.store.rows('psp_processing_jobs','document_id',did)
            allowed_versions={v['id'] for v in versions if v.get('extraction_state')=='read'}
            for task in jobs:
                if task.get('case_id') not in (None,case):raise ValueError('DAILY_JOB_IDENTITY_STOP')
                kind=task['job_type'];p=task.get('payload') or {}
                if kind in ('discover_document','extract_document'):
                    # Multipart inputs use their pinned document_metadata_hash.
                    if p.get('document_metadata_hash',task['input_version'])!=revision:continue
                elif kind=='interpret_document':
                    if (p.get('reason')!='content_analysis_refresh' or p.get('content_analysis_version')!=CONTENT_VERSION
                        or p.get('version_id') not in allowed_versions):continue
                else:continue
                # Native eligibility and claim RPC decide lease expiry; an
                # interrupted owner must not strand an otherwise scoped job.
                if task['state'] in ('pending','retry','running'):selected.append(task['id'])
        if len(selected)>32:raise ValueError('DAILY_SELECTION_WINDOW_STOP')
        self.ids=selected
        return selected

    def __call__(self, eligible):
        allowed=set(self.ids)
        return [i for i in eligible if i in allowed]


def content_plan(documents,versions,existing,*,excluded_documents=(),now=None):
    """Pure planning for the existing historical interpret_document worker.

    Does not apply jobs, claim work, reopen a completed job or authorize a write.
    Caller retains the historical content-only admission and CAS/HOLD policy.
    """
    from amendment_interpretation import CONTENT_VERSION
    from foundation_worker import HELD_INTERPRETATION_VERSIONS
    docs={d['id']:d for d in documents if d.get('document_kind')=='written_amendment'}
    known={j['id']for j in existing};tasks=[];seen=set()
    now=now or datetime.now(timezone.utc).isoformat()
    for v in sorted(versions,key=lambda v:v['id']):
        if v['id']in seen:continue
        seen.add(v['id']);doc=docs.get(v['document_id']);meta=v.get('metadata',{})
        if not doc or doc['id']in excluded_documents or v['id']in HELD_INTERPRETATION_VERSIONS:continue
        if v.get('extraction_state')!='read'or not official_url(meta.get('source_url')):continue
        # Existing imported analysis is never replaced by a routine refresh,
        # even after an interpreter upgrade. A new source uses a new version.
        if meta.get('content_analysis'):continue
        revision=stable_key(CONTENT_VERSION,v['id'],v['content_sha256'])
        task=job(REGISTRY_SCOPE,'document',v['document_id'],'interpret_document',revision,now,
                 {'version_id':v['id'],'reason':'content_analysis_refresh','content_analysis_version':CONTENT_VERSION})
        if task['id']not in known:tasks.append(task)
    return tasks


def schedule(store,case_id=None,limit=10):
    if not 1<=limit<=30:raise ValueError('Invalid interpretation refresh limit')
    cases=store.read('psp_cases?select=id,processing_scope&processing_scope=in.(active,needs_verification)'+('&id=eq.'+case_id if case_id else ''))
    active={c['id'] for c in cases if c.get('processing_scope','active')=='active'}
    content_cases={c['id'] for c in cases}
    docs=store.read('psp_documents?select=id,case_id,category,document_kind,source_metadata'+('&case_id=eq.'+case_id if case_id else ''))
    docs={d['id']:d for d in docs if d['case_id'] in content_cases}
    # Do not transfer full imported analyses (or text) merely to plan jobs.
    versions=store.read('psp_document_versions?select=id,document_id,content_sha256,extraction_state,source_url:metadata->>source_url,content_analysis:metadata->content_analysis->>version,interpreter_version:metadata->>interpreter_version,procedure_mapping_version:metadata->>procedure_mapping_version&extraction_state=eq.read')
    versions=[{**v,'metadata':v.get('metadata',{
        'source_url':v.get('source_url'),'content_analysis':{'version':v['content_analysis']} if v.get('content_analysis') else None,
        'interpreter_version':v.get('interpreter_version'),'procedure_mapping_version':v.get('procedure_mapping_version')})} for v in versions]
    existing=store.read('psp_processing_jobs?select=id,document_id,job_type,state,payload&job_type=eq.interpret_document')
    busy={j.get('payload',{}).get('version_id') for j in existing if j['state']!='completed'}
    identities={j['id'] for j in existing};tasks=[];now=datetime.now(timezone.utc).isoformat()
    content_docs=[d for d in docs.values() if d['id'] not in {a+':document'for a in CONTENT_HOLD_PN}]
    # A pending result interpretation must not suppress independent content.
    tasks=content_plan(content_docs,versions,existing,now=now)[:limit]
    for task in tasks:
        # Durable daily work must not disappear when its publication becomes
        # older than the seven-day recent-input selector. This is not a HOLD
        # override: identity/source validation still happens before the write.
        task['payload']['origin']='regular_sync'
    for v in sorted(versions,key=lambda x:x['id']):
        if len(tasks)>=limit:break
        if v['document_id'] not in docs or docs[v['document_id']]['case_id'] not in active or v['id'] in busy:continue
        mapping_upgrade=bool(case_id and docs[v['document_id']].get('category')=='positions'
            and v.get('metadata',{}).get('procedure_mapping_version')!=MAPPING_VERSION)
        if not mapping_upgrade and v.get('metadata',{}).get('interpreter_version')==VERSION:continue
        revision=MAPPING_VERSION if mapping_upgrade else VERSION
        task=job(REGISTRY_SCOPE,'document',v['document_id'],'interpret_document',stable_key(revision,v['id']),now,
                 {'version_id':v['id'],'reason':'procedure_mapping_upgrade' if mapping_upgrade else 'interpreter_upgrade','interpreter_version':revision})
        if task['id'] not in identities:tasks.append(task)
        if len(tasks)==limit:break
    if tasks:store.apply({'psp_processing_jobs':tasks})
    return [t['id'] for t in tasks]


def eligible_case_jobs(store,case_id):
    docs={d['id'] for d in store.read('psp_documents?select=id&case_id=eq.'+case_id)}
    return [j['id'] for j in store.read('psp_processing_jobs?select=id,document_id,case_id,job_type,state&state=in.(pending,retry)&order=enqueued_at.asc,id.asc')
            if (j['job_type']=='interpret_document' and j.get('document_id') in docs)
            or (j['job_type']=='discover_debate' and j.get('case_id')==case_id)]
