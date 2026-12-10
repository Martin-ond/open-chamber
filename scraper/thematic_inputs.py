"""Evidence inputs and freshness gates for thematic assessment."""
from __future__ import annotations
import hashlib
import json
import re

from relevance import procedural, print_key



def canonical_inputs(read, prints, amendments, case_ids, *, include_text=True, amendment_ids=None):
    """Fill missing relevance inputs, in memory, from scoped canonical evidence.

    Never copy canonical audit/outcome metadata into legacy tables. Existing
    legacy rows and partial-sync freshness gates remain authoritative.
    """
    from urllib.parse import quote
    from foundation_identity import stable_key
    scope=sorted(set(case_ids))
    if not scope or any(not re.fullmatch(r'psp:10:print:\d+(?:-E)?',x) for x in scope):
        raise ValueError('Explicit canonical relevance case scope required')
    def rows(table,field,ids,projection):
        out=[]
        for offset in range(0,len(ids),100):
            values=','.join(quote(x,safe='') for x in ids[offset:offset+100])
            out.extend(read(f'{table}?select={projection}&{field}=in.({values})'))
        return out
    cases=rows('psp_cases','id',scope,'id,period,print_no,title,processing_scope,history_url:source_metadata->>history_url')
    if {c['id'] for c in cases}!=set(scope):raise ValueError('Canonical relevance case missing')
    by_case={c['id']:c for c in cases}
    known_prints={print_key(p) for p in prints}
    known_pn={(print_key(a),str(a.get('amendment_no'))):a for a in amendments}
    pn=rows('psp_amendments','case_id' if amendment_ids is None else 'id',
            scope if amendment_ids is None else sorted(set(amendment_ids)),
            'id,case_id,document_id,sd_no,proposer,submitted_at')
    if any(a['case_id'] not in by_case for a in pn):raise ValueError('Canonical PN case outside relevance scope')
    missing=[a for a in pn if (('PSP',10,by_case[a['case_id']]['print_no']),str(a['sd_no'])) not in known_pn
             or known_pn[(('PSP',10,by_case[a['case_id']]['print_no']),str(a['sd_no']))].get('_text_deferred')]
    ids=sorted({a['document_id'] for a in missing})
    documents=rows('psp_documents','id',ids,'id,metadata_hash,required_parts:source_metadata->required_parts')
    versions=rows('psp_document_versions','document_id',ids,
        'id,document_id,content_sha256,extraction_state,'+('extracted_text,' if include_text else '')+'input_version:metadata->>input_version,'
        'input_versions:metadata->input_versions,source_url:metadata->>source_url,source_urls:metadata->source_urls')
    links=rows('psp_source_links','version_id',[v['id'] for v in versions],'version_id')
    linked={r['version_id'] for r in links};docs={d['id']:d for d in documents}
    replaced={(('PSP',10,by_case[a['case_id']]['print_no']),str(a['sd_no'])) for a in missing}
    result_prints=list(prints);result_pn=[a for a in amendments if (print_key(a),str(a.get('amendment_no'))) not in replaced]
    for c in cases:
        if ('PSP',10,c['print_no']) not in known_prints:
            result_prints.append({'id':'PSP:'+c['print_no'],'institution':'PSP','period':10,
                'print_no':c['print_no'],'title':c['title'],'source_url':c['history_url'],
                'metadata':{'canonical_case_id':c['id'],'projection':'registry_title_only','processing_scope':c.get('processing_scope')}})
    for a in missing:
        d=docs.get(a['document_id'],{});parts=d.get('required_parts') or []
        inputs=({d['metadata_hash']}|{stable_key('part-input',d['metadata_hash'],p['url']) for p in parts}) if d.get('metadata_hash') else set()
        valid=[v for v in versions if v['document_id']==a['document_id']
            and v['extraction_state']=='read' and (not include_text or v.get('extracted_text')) and v['id'] in linked
            and re.fullmatch(r'[a-f0-9]{64}',v.get('content_sha256') or '')
            and inputs.intersection([v.get('input_version'),*(v.get('input_versions') or [])])]
        # A multi-part PN is one identity. Do not score a fragment or choose an
        # ambiguous revision merely because it was fetched later.
        urls=[p['url'] for p in parts] if parts else sorted({v['source_url'] for v in valid if v.get('source_url')})
        selected=[]
        for url in urls:
            candidates=[v for v in valid if url in (v.get('source_urls') or [v.get('source_url')])]
            if len({v['content_sha256'] for v in candidates})!=1:break
            selected.append(sorted(candidates,key=lambda v:v['id'])[0])
        complete=bool(urls) and len(selected)==len(urls) and (bool(parts) or len(urls)==1)
        row={'id':f"psp:amend:{by_case[a['case_id']]['print_no']}:{a['sd_no']}",
            'institution':'PSP','period':10,'print_no':by_case[a['case_id']]['print_no'],
            'amendment_no':a['sd_no'],'proposer':a['proposer'],
            'submitted_at':a.get('submitted_at'),
            'raw_text':'\n'.join(v['extracted_text'] for v in selected) if complete and include_text else '',
            'document_url':urls[0] if complete else None,
            '_canonical_unverified':not complete,
            'metadata':{'canonical_amendment_id':a['id'],'document_status':'read' if complete else 'retry'}}
        if complete:
            if not include_text:row['_text_deferred']=True
            row['_canonical_blocks']=[{'id':v['id'],'document_url':v['source_url'],
                'raw_text':v.get('extracted_text',''),'metadata':{'content_hash':v['content_sha256']}} for v in selected]
            row['metadata']['content_hash']=hashlib.sha256(json.dumps(
                [(v['id'],v['content_sha256']) for v in selected],separators=(',',':')).encode()).hexdigest()
            row['metadata']['source_versions']=[{'id':v['id'],'sha256':v['content_sha256'],'url':v['source_url']} for v in selected]
        result_pn.append(row)
    return result_prints,result_pn


def materialize_context(read, amendments, needed):
    """Exact immutable texts only for parent/calendar contexts being refreshed."""
    from urllib.parse import quote
    targets=[a for a in amendments if print_key(a)in needed and a.get('_text_deferred')
             and not a.get('_canonical_unverified',True)]
    ids=sorted({v['id']for a in targets for v in (a.get('metadata')or{}).get('source_versions',[])})
    versions={}
    for start in range(0,len(ids),50):
        values=','.join(quote(i,safe='')for i in ids[start:start+50])
        versions.update({v['id']:v for v in read('psp_document_versions?select=id,content_sha256,extracted_text&id=in.('+values+')')})
    result=[]
    for a in amendments:
        if a not in targets:result.append(a);continue
        blocks=[]
        for p in a['metadata']['source_versions']:
            v=versions.get(p['id'])
            if not v or v['content_sha256']!=p['sha256']or not v.get('extracted_text'):
                raise ValueError('Canonical relevance version changed during read')
            blocks.append({'id':p['id'],'document_url':p['url'],'raw_text':v['extracted_text'],
                           'metadata':{'content_hash':p['sha256']}})
        result.append({**a,'raw_text':'\n'.join(v['raw_text']for v in blocks),'_canonical_blocks':blocks})
    return result


def calendar_sources(events, agenda, prints, amendments):
    """Keep evidence boundaries: a topic cannot combine two unrelated sources."""
    out = {}
    by_event = {e['id']: e for e in events}
    by_print = {print_key(p): p for p in prints}
    by_pn = {}
    for pn in amendments:
        by_pn.setdefault(print_key(pn), []).append(pn)

    def evidence(label, row, fields):
        return {'label': label, 'id': row.get('id'), 'url': row.get('document_url') or row.get('source_url') or row.get('detail_url'),
                'content_hash': (row.get('metadata') or {}).get('content_hash'),
                'text': ' '.join(row.get(f) or '' for f in fields).strip()}

    for e in events:
        raw = e.get('raw') or {}
        blocks = [evidence('Událost', e, ('title',))]
        for field in ('public_context', 'daily_context', 'calendar_text'):
            if raw.get(field):
                blocks.append({'label': field, 'id': e['id'],
                               'url': raw.get('daily_calendar_url') or raw.get('calendar_url') or e.get('source_url'),
                               'text': raw[field]})
        for doc in raw.get('invitation_documents', []):
            blocks.append({'label': 'Pozvánka', 'id': e['id'],
                           'url': doc.get('url') or doc.get('source_url'), 'text': doc.get('text') or ''})
        out['event', e['id']] = blocks
    for item in agenda:
        e = by_event.get(item['event_id'])
        if not e or item['id'].endswith(':public-event'):
            continue
        blocks = []
        if not procedural(item.get('title')):
            label = f"Bod {item.get('position')}: {item.get('title') or ''}"
            blocks.append(evidence(label, item, ('title', 'summary')))
            institution = item.get('print_institution') or ('PSP' if 'PSP' in (e.get('institution') or 'PSP') else e['institution'])
            key = print_key({**item, 'period': e.get('period')}, institution)
            if p := by_print.get(key):
                blocks.append(evidence(label + f" → tisk {p['print_no']}", p, ('title', 'summary')))
            for pn in by_pn.get(key, []):
                for source in pn.get('_canonical_blocks') or [pn]:
                    blocks.append(evidence(label + f" → ST {pn['print_no']} / PN {pn.get('amendment_no')}", source, ('summary', 'raw_text')))
        out['agenda_item', item['id']] = blocks
    return out


def entities(events, agenda, prints, amendments, documents=()):
    event_by_id={e['id']:e for e in events}
    pctx={print_key(p): ' '.join([p.get('title') or '',p.get('summary') or '']) for p in prints}
    linked=dict(pctx)
    for amendment in amendments:
        key=print_key(amendment)
        evidence=' '.join([amendment.get('summary') or '',amendment.get('raw_text') or '']).strip()
        if evidence:
            linked[key]=linked.get(key,'')+' PN '+str(amendment.get('amendment_no') or '')+': '+evidence
    for e in events:
        raw=e.get('raw') or {}
        text=' '.join([e.get('title') or '',e.get('organ_name') or '',raw.get('public_context') or raw.get('daily_context') or raw.get('calendar_text') or '',*[doc.get('text') or '' for doc in raw.get('invitation_documents',[])]])
        yield 'event',e['id'],text
    for item in agenda:
        if item['id'].endswith(':public-event'):continue
        event=event_by_id.get(item['event_id'])
        if not event:continue
        text=''
        if not procedural(item.get('title')):
            institution=item.get('print_institution') or ('PSP' if 'PSP' in (event.get('institution') or 'PSP') else event['institution'])
            text=' '.join([item.get('title') or '',item.get('summary') or '',linked.get(print_key({**item,'period':event.get('period')},institution),'')])
        yield 'agenda_item',item['id'],text
    for p in prints:yield 'print',p['id'],linked[print_key(p)]
    for a in amendments:
        text=' '.join([a.get('title') or '',a.get('summary') or '',a.get('raw_text') or '',pctx.get(print_key(a),'')])
        yield 'amendment',a['id'],text
    for doc in documents:
        from source_html import NOISE
        text='' if NOISE.fullmatch((doc.get('title') or '').strip()) else ' '.join([doc.get('title') or '',doc.get('summary') or '',doc.get('raw_text') or ''])
        yield 'committee_document',doc['id'],text


def verified_for_relevance(kind, row, event, stage_status, verified_entities=None):
    """Only completed source areas may publish fresh scores after partial sync.

    Linked print/PN text participates in both print and agenda fingerprints:
    preserve the old score if that dependency area was not fully verified.
    A later successful stage re-evaluates the same unchanged input hash.
    """
    if stage_status is None:return True  # Existing explicit standalone recalculation.
    verified_entities=verified_entities or {}
    def passed(name):return stage_status.get(name)=='success'
    def confirmed(kind,identity):return identity in verified_entities.get(kind,())
    if kind in ('print','amendment'):
        meta=row.get('metadata') or {}
        if kind=='print' and row.get('institution') not in (None,'PSP'):
            return confirmed(kind,row.get('id'))
        # The canonical overlay reads already-stored evidence independently of
        # legacy enrichment. Its per-version completeness/provenance gate must
        # still pass; an unrelated failed source is not a reason to hide it.
        if kind=='amendment' and meta.get('canonical_amendment_id'):
            return (not row.get('_canonical_unverified',True)
                    and meta.get('document_status')=='read'
                    and bool(meta.get('source_versions')))
        if kind=='print' and meta.get('canonical_case_id') and meta.get('projection')=='registry_title_only':
            return meta.get('processing_scope')=='active'  # Title only, within monitored scope.
        return (passed('legislative_enrich') or confirmed(kind,row.get('id'))) and not (
            kind=='amendment' and (row.get('metadata') or {}).get('document_status')=='retry')
    if kind=='committee_document':return passed('sync_committee_watch')
    event=event or row
    if event.get('institution') not in (None,'PSP'):
        ready=passed('sync_senate') or confirmed(kind,row.get('id'))
    elif event.get('event_type')=='pl\u00e9num' or event.get('id','').startswith('psp:plenary:'):
        ready=passed('sync_plenary')
    else:
        ready=passed('sync_calendar')
        if kind=='agenda_item' or (event.get('raw') or {}).get('invitation_documents'):
            ready=ready and passed('sync_committee_originals')
    if kind=='agenda_item' and row.get('print_no'):
        institution=row.get('print_institution') or event.get('institution') or 'PSP'
        proof_id=institution+':'+str(row['print_no'])
        if institution not in (None,'PSP'):
            # Senate canonical identity includes the period; title/number alone
            # must not bind to another legislative term.
            period=row.get('print_period') or event.get('period')
            proof_id='senat:'+str(period)+':print:'+str(row['print_no'])
        ready=ready and ((institution=='PSP' and passed('legislative_enrich')) or confirmed('print',proof_id))
    return ready
