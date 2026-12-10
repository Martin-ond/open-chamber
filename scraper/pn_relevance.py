"""Conservative PN evidence gate, for thematic analysis.

This is a deterministic screening assessment, not an inference of legal effect
from a title, justification, or a quotation of current law.
"""
from __future__ import annotations
import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse
from relevance import direct_context, keyword_search



def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def normalized(text):
    return ' '.join((text or '').split())


def official(url):
    u = urlparse(url or '')
    return u.scheme == 'https' and u.hostname in ('www.psp.cz', 'psp.cz', 'public.psp.cz') and not u.username


def sections(text):
    # A real heading, not “odůvodnění územního plánu” inside amended law.
    heading = r'(?im:^[ \t]*(?:(?:[A-Z]|[IVXLCDM]+|\d+)\.[ \t]*)?(?:z?o?[ \t]*d[ \t]*ů[ \t]*v[ \t]*o[ \t]*d[ \t]*n[ \t]*ě[ \t]*n[ \t]*í(?:[ \t]+(?:návrhu|pozměňovacího návrhu|pozměňovacích návrhů|jednotlivých novelizačních bodů|jednotlivých bodů|navržených změn|navržené změny|navrhovaných změn(?:[ \t]+v[ \t]+rámci[ \t]+pozměňovacího[ \t]+návrhu[^\n]*)?))?(?:[ \t]*\([ \t]*důvodová zpráva[ \t]*\)|[ \t]*¨?[–-][ \t]*důvodová zpráva)?|důvodová[ \t]+zpráva)[ \t]*:?[ \t]*$)'
    split = re.search(heading+r'|(?i:\bodůvodnění\s*:)', text)
    reference_heading = r'(?im:^[ \t]*(?:[A-Z]\.[ \t]*)?(?:(?:platné|úplné|dosavadní)\s+znění|text\s+zákona\s+s\s+vyznačen|znění\s+dotčeného\s+ustanovení))'
    if split:
        normative, rest = text[:split.start()], text[split.end():]
        ref = re.search(reference_heading,rest)
        return normative, rest[:ref.start()] if ref else rest, rest[ref.start():] if ref else ''
    ref = re.search(reference_heading,text)
    candidate = text[:ref.start()] if ref else text
    # An absent rationale does not make explicit amendment instructions disappear.
    return (candidate if MUTATION.search(candidate) else ''), '', text[ref.start():] if ref else text if not MUTATION.search(candidate) else ''


MUTATION = re.compile(r'(?i)(?:(?:v|za|před)\s+(?:navrhovaném\s+)?§\s*\d+[a-z]{0,3}|§\s*\d+[a-z]{0,3}|(?:v\s+)?(?:čl\.|článku)\s*(?:[IVXLCDM]+|\d+[a-z]?)|bod(?:u|ě)?\s*\d+|(?:v\s+)?(?:příloze|kapitole|kapitoly)\s*(?:č\.\s*)?\d+|\bčást(?:i)?\s+[a-záčďéěíňóřšťúůýž]+(?:\s+[a-záčďéěíňóřšťúůýž]+)?|v\s+názvu\s+návrhu\s+zákona)(?:(?!\n\s*\n)[\s\S])*?(?:doplňuj[íe]|doplnit|vklád(?:á|ají)|vložit|nahrazuj[íe]|nahrazuje|nahradit|zrušuj[íe]|ruší|zrušit|vypoušt[íě]|vypustit|zní|znějí|zvyšuj[íe]|snižuj[íe]|dochází\s+ke\s+(?:zvýšení|snížení)|nemění|mění)')
PROVISION = re.compile(r'§\s*\d+[a-z]{0,3}(?:\s+odst\.?\s*\d+)?|(?:čl\.|článku)\s*(?:[IVXLCDM]+|\d+[a-z]?)|kapitol[ey]\s*\d+|příloze\s*(?:č\.\s*)?\d+',re.I)


def normative_units(text):
    normative, _, _ = sections(text)
    starts=list(MUTATION.finditer(normative))
    return [(m.start(), starts[j+1].start() if j+1<len(starts) else len(normative)) for j,m in enumerate(starts)]


def material_hash(text):
    normative, _, _ = sections(text or '')
    starts=list(MUTATION.finditer(normative))
    if not starts:return None
    return digest([normalized(normative[m.start():starts[i+1].start() if i+1<len(starts) else len(normative)])
                   for i,m in enumerate(starts)])


def topic_evidence(text, proofs, topic):
    """One sector rule over literal operative units, with source evidence."""
    normative,rationale,reference=sections(text)
    units=[normative[a:b] for a,b in normative_units(text)]
    effect=re.compile(r'(?i)povinn|musí|nesmí|může|oprávněn|podmín|zakáz|zákaz|nárok|stanov|se doplňuj|se vklád|výjim|zvyšuj|snižuj')
    direct_terms=topic['direct']; signals=topic.get('normative_changes',[])+topic.get('signals',[])+topic.get('context',[])
    choice=None
    for unit in units:
        # Remove the amendment instruction/old words before matching a sector.
        opening=re.search(r'(?i)(?:kter[ýáé]\s+(?:zní|znějí)|takto)\s*:\s*|(?:doplňuj[íe]|vklád(?:á|ají)|nahrazuj[íe]|zrušuj[íe])\s+(?:slov[ao]|slovy|vět[au])\s*',unit)
        operative=unit[opening.end():]if opening else unit
        direct_candidate=next((keyword_search(operative,t,word_start=True)for t in direct_terms if keyword_search(operative,t,word_start=True)),None)
        direct_hit=next((keyword_search(operative,t,word_start=True)for t in direct_terms if keyword_search(operative,t,word_start=True)and direct_context(operative,t,topic)),None)
        hint=direct_candidate or next((keyword_search(operative,t,word_start=True)for t in signals if keyword_search(operative,t,word_start=True)),None)
        if not hint:continue
        # Keep a whole local sentence/line: exact source evidence, not invented impact.
        left=max(operative.rfind('\n',0,hint.start()),operative.rfind('„',0,hint.start()))+1
        right=operative.find('\n',hint.end());right=len(operative)if right<0 else right
        evidence=operative[left:right].strip();local_effect=bool(effect.search(evidence))
        # A section heading is not evidence of a regulated obligation.
        # Prefer an explicit operative line in this same amendment unit
        # over an earlier sector mention in its heading.
        for line in operative.splitlines() if topic.get('regulated_subjects') else ():
            if (effect.search(line)
                and any(re.search(p,line,re.I)for p in topic.get('regulated_subjects',[]))
                and any(keyword_search(line,t,word_start=True)and direct_context(line,t,topic)for t in direct_terms)):
                evidence=line.strip();local_effect=True
                direct_hit=next(keyword_search(line,t,word_start=True)for t in direct_terms if keyword_search(line,t,word_start=True)and direct_context(line,t,topic))
                break
        regulated=bool(direct_hit
            and any(keyword_search(evidence,t,word_start=True)and direct_context(evidence,t,topic)for t in direct_terms)
            and any(re.search(p,evidence,re.I)for p in topic.get('regulated_subjects',[])))
        negated=bool(re.search(r'(?i)nezakládá|nedotýká|není\s+(?:platební|bankovní)|pouze\s+odkaz|název instituce',evidence))
        provision=PROVISION.search(unit)
        # A changed named activity may be regulated in following clauses of this same unit.
        concrete=True  # This unit starts with an explicit amendment instruction.
        contexts={(m.start(),m.end())for t in topic.get('context',[])for m in [keyword_search(evidence,t,word_start=True)]if m}
        scoped_hint=any(keyword_search(operative,t,word_start=True)for t in topic.get('normative_changes',[]))or direct_candidate and (len(direct_candidate.group().split())>1 or len(contexts)>1)
        state='DIRECT'if regulated and concrete and not negated and topic.get('direct_score',9)>=8 else 'POTENTIAL'if concrete and not negated and scoped_hint else 'LOW'
        item={'topic':topic['topic'],'state':state,'score':9 if state=='DIRECT'else 6 if state=='POTENTIAL'else 2,
            'provision':provision.group()if provision else None,'act_reference':None,'evidence':evidence,
            'source_versions':proofs,'basis':'proposed_wording',
            'reason':('Přímo upravená regulovaná činnost'if state=='DIRECT'else 'Konkrétní navržená změna souvisí s tématem; rozsah dopadu vyžaduje ověření'if state=='POTENTIAL'else 'Tematická souvislost bez doložené změny regulované činnosti')+': '+(provision.group()+': 'if provision else '')+evidence}
        if choice is None or item['score']>choice['score']:choice=item
    # Rationale is an attributed lead for review, never a DIRECT legal conclusion.
    if (choice is None or choice['state']=='LOW') and units and rationale:
        rationale_terms=[t for t in direct_terms if len(t.split())>1]+topic.get('normative_changes',[])
        hit=next((keyword_search(rationale,t,word_start=True)for t in rationale_terms if keyword_search(rationale,t,word_start=True)),None)
        if hit:
            start=rationale.rfind('\n',0,hit.start())+1;end=rationale.find('\n',hit.end());quote=rationale[start:end if end>=0 else len(rationale)].strip()
            if re.search(r'(?i)navrh|cílem|umož|změn|zavád|povinn|oprávn|podmín|podpor|dotac|návrh.{0,80}(?:mění|upravuje|zavádí|reaguje)',quote):
                choice={'topic':topic['topic'],'state':'POTENTIAL','score':6,'provision':None,'evidence':quote,'basis':'proposer_rationale','source_versions':proofs,'reason':'Odůvodnění předkladatele výslovně spojuje návrh s tématem '+topic['topic']+'; nutno ověřit proti normativnímu textu: '+quote}
    if choice is None and units:
        header=normative[:normative_units(text)[0][0]]
        scope_hit=next((keyword_search(header,t,word_start=True)for t in topic.get('normative_changes',[])if keyword_search(header,t,word_start=True)),None)
        if scope_hit:
            start=header.rfind('\n',0,scope_hit.start())+1;end=header.find('\n',scope_hit.end());context=header[start:end if end>=0 else len(header)].strip()
            quote=units[0].strip()
            choice={'topic':topic['topic'],'state':'POTENTIAL','score':6,'evidence':quote,'context_evidence':context,'source_versions':proofs,'basis':'proposal_scope_not_direct_effect','reason':'Návrh výslovně vymezuje oblast '+context+'; mění se toto ustanovení: '+quote+' Rozsah regulatorního dopadu je třeba ověřit.'}
    if (choice is None or choice['state']=='LOW') and units:
        framework=next((f for f in topic.get('regulatory_frameworks',[])if re.search(r'(?<!\d)'+re.escape(f)+r'(?!\d)',normative)),None)
        if framework:
            quote=next((u for u in units if u.lstrip().startswith(('V §','v §','§'))),units[0]).strip()
            choice={'topic':topic['topic'],'state':'POTENTIAL','score':6,'evidence':quote,'source_versions':proofs,'basis':'regulatory_framework_change','reason':'PN mění doložený regulatorní rámec č. '+framework+' pro téma '+topic['topic']+'; ověřit rozsah regulatorního dopadu: '+quote}
    return choice


def alert_rows(pn, assessment, previous=(), *, now=None):
    now = now or datetime.now(timezone.utc).isoformat()
    identity = f"psp:{int(pn.get('period') or 10)}:sd:{pn['amendment_no']}"
    base = {'entity_type':'amendment','entity_id':identity,'print_no':str(pn['print_no']),
            'institution':'PSP','period':int(pn.get('period') or 10),'status':'active',
            'source_url':pn.get('document_url'),'occurred_at':pn.get('submitted_at'),
            'detected_at':now,'first_detected_at':now}
    phase = {k:pn.get(k) for k in ('status','submitted_at','submitted_on')}
    phase['outcomes']=(pn.get('metadata') or {}).get('outcomes')
    phase['case_phase']=pn.get('_case_phase')
    phase['verified_outcomes']=pn.get('_verified_outcomes',[])
    metadata = {'pn_relevance':assessment,'canonical_amendment_id':identity,
                'legacy_amendment_id':pn['id'],'proposer':pn.get('proposer'),
                'case_id':f"psp:{base['period']}:print:{pn['print_no']}",
                'phase':phase,'checked_at':now}
    metadata['urgency']={'state':'UNVERIFIED','reason':'Naléhavost nelze odvodit z věcné relevance ani ze samotného podání PN.'}
    sid = identity + ':relevance-assessment'
    old = {r['id']:r for r in previous}
    history=list(((old.get(sid) or {}).get('metadata') or {}).get('phase_history') or [])
    previous_phase=((old.get(sid) or {}).get('metadata') or {}).get('phase')
    if previous_phase and previous_phase!=phase:
        history.append({'phase':previous_phase,'changed_at':now})
    metadata['phase_history']=history
    state_row = {**base,'id':sid,'change_key':sid,'alert_type':'pn_relevance_assessment',
                 'title':f"PN {pn['amendment_no']} · {assessment['state']}",
                 'summary':assessment['reason'],'relevance_score':None,'relevance_level':None,'metadata':metadata}
    rows = [state_row]
    if assessment['state'] in ('HIGH','REVIEW_REQUIRED'):
        review=assessment['state']=='REVIEW_REQUIRED'
        edition = identity + (':review:' if review else ':relevant:') + (assessment.get('material_hash') or assessment['text_sha256'])
        rows.append({**base,'id':edition,'change_key':edition,'alert_type':'pn_review_required' if review else 'relevant_pn',
          'title':'PN k přezkumu' if review else 'Relevantní PN mimo hlavní téma' if assessment['unexpected'] else 'Relevantní pozměňovací návrh',
          'summary':assessment['reason'],'relevance_score':None if review else 9,
          'relevance_level':None if review else 'high','metadata':metadata})
    # Keep every edition discoverable. Current phase/freshness is updated in the
    # assessment; historical substantive evidence is never rewritten as current.
    for row in rows:
        if row['id'] in old:
            for k in ('detected_at','first_detected_at'):
                row[k] = old[row['id']].get(k) or row[k]
    return rows


def sync(read, write, amendments, *, now=None, limit=12, only_entities=None, freshness=None):
    """Bounded incremental evaluation over already stored canonical texts.

    No source downloads, jobs, descendants, parent relevance gate or watchlist.
    """
    from thematic_relevance import VERSION as version, PROTECTED_VERSIONS, evaluate, build_alerts
    started=time.monotonic()
    now = now or datetime.now(timezone.utc)
    if not 1<=limit<=12:raise ValueError('PN batch must contain 1..12 evaluations')
    amendments=[p for p in amendments if p.get('amendment_no') is not None and p.get('print_no')
                and p.get('institution','PSP')=='PSP'
                and (only_entities is None or ('amendment',p['id']) in only_entities)]
    from interpretation_refresh import CONTENT_HOLD_PN
    held=[p for p in amendments if f"psp:{int(p.get('period') or 10)}:sd:{p['amendment_no']}"in CONTENT_HOLD_PN]
    amendments=[p for p in amendments if p not in held]
    if held and not amendments:return {'pn_assessed':0,'pn_high':0,'pn_review':0,'pn_unverified':0,'pn_deferred':0,'pn_held':len(held)}
    if not amendments:return {'pn_assessed':0,'pn_high':0,'pn_review':0,'pn_unverified':0,'pn_deferred':0}
    import runtime
    scope_filter=''
    if only_entities is not None:
        ids=sorted({f"psp:{int(p.get('period') or 10)}:sd:{p['amendment_no']}" for p in amendments})
        scope_filter='&entity_id=in.('+','.join(quote(i,safe='')for i in ids)+')'
    scope_filter+='&metadata->>relevance_model=eq.thematic-v1'
    if runtime._regular_active:
        old = read('monitor_alerts?select=*&alert_type=eq.pn_relevance_assessment&institution=eq.PSP'+scope_filter)
        old += read('monitor_alerts?select=id,entity_id,alert_type,source_url,occurred_at,detected_at,first_detected_at&alert_type=in.(relevant_pn,pn_review_required)&institution=eq.PSP'+scope_filter)
    else:
        old = read('monitor_alerts?select=*&alert_type=in.(pn_relevance_assessment,relevant_pn,pn_review_required)&institution=eq.PSP'+scope_filter)
    existing = {r['entity_id']:r for r in old if r['alert_type']=='pn_relevance_assessment'}
    def batch(table,field,ids,projection):
        out=[];ids=sorted(set(ids))
        for start in range(0,len(ids),100):
            out.extend(read(table+'?select='+projection+'&'+field+'=in.('+','.join(quote(x,safe='') for x in ids[start:start+100])+')'))
        return out
    scope=[]
    for pn in amendments:
        identity=f"psp:{int(pn.get('period') or 10)}:sd:{pn['amendment_no']}"
        stamp=pn.get('submitted_at') or pn.get('submitted_on') or ''
        # The persisted amendments inventory is discovery evidence, not a
        # disposable sliding-window queue. Old readable inputs remain eligible.
        # Discovery is durable even when the first text fetch failed long ago.
        # Missing text is an UNVERIFIED input, never a reason to omit the PN.
        scope.append(pn)
    # Cheap current metadata is checked even when text has not changed. This
    # catches a canonical outcome/revision change and recovery in the same day.
    canonical=batch('psp_amendments','id',[f"psp:{int(p.get('period') or 10)}:sd:{p['amendment_no']}" for p in scope],
                    'id,case_id,document_id,outcomes:source_metadata->outcomes')
    cases=batch('psp_cases','id',[r['case_id'] for r in canonical],'id,lifecycle:source_metadata->lifecycle')
    docs=batch('psp_documents','id',[r['document_id'] for r in canonical],
               'id,case_id,document_kind,metadata_hash,source_url:source_metadata->>source_url,required_parts:source_metadata->required_parts')
    # A source URL/metadata revision can stay identical when the published file
    # is replaced. Detect new stored versions without downloading their texts.
    version_meta=batch('psp_document_versions','document_id',[d['id'] for d in docs],
        'id,document_id,content_sha256,extraction_state,input_version:metadata->>input_version,input_versions:metadata->input_versions')
    protected_docs={v['document_id'] for v in version_meta if v['id'] in PROTECTED_VERSIONS}
    protected_docs-={v['document_id'] for v in version_meta if v['id'] not in PROTECTED_VERSIONS and v.get('extraction_state')=='read'}
    protected_pn={r['id'] for r in canonical if r['document_id'] in protected_docs}
    held.extend(p for p in scope if f"psp:{int(p.get('period') or 10)}:sd:{p['amendment_no']}" in protected_pn)
    scope=[p for p in scope if f"psp:{int(p.get('period') or 10)}:sd:{p['amendment_no']}" not in protected_pn]
    candidates = [];unverified_unchanged=0
    for pn in scope:
        identity=f"psp:{int(pn.get('period') or 10)}:sd:{pn['amendment_no']}"
        before=existing.get(identity)
        stamp=pn.get('submitted_at') or pn.get('submitted_on') or ''
        current=[r for r in canonical if r['id']==identity]
        current_docs=[d for d in docs if d['id'] in {r['document_id'] for r in current}]
        current_cases=[c for c in cases if c['id'] in {r['case_id'] for r in current}]
        current_versions=sorted(({k:v.get(k) for k in ('id','document_id','content_sha256','extraction_state','input_version','input_versions')}
                                 for v in version_meta if v['document_id'] in {d['id'] for d in current_docs}),key=lambda v:v['id'])
        inputs=pn.get('metadata') or {}
        text_digest=(inputs.get('content_hash')if inputs.get('canonical_amendment_id')else
                     hashlib.sha256(pn['raw_text'].encode()).hexdigest()if pn.get('raw_text')else inputs.get('content_hash'))
        signature=digest([version,text_digest,{k:inputs.get(k) for k in ('content_hash','document_status','pending_document_url','source_versions','outcomes')},pn.get('status'),[],
                          freshness(pn) if freshness else True,current,current_docs,current_cases,current_versions])
        meta=(before or {}).get('metadata') or {}
        queue=meta.get('queue') or {}
        pending=queue.get('state')=='pending' or (meta.get('pn_relevance') or {}).get('state')=='PENDING'
        changed=meta.get('input_hash')!=signature
        recent=stamp[:10]>=(now-timedelta(days=21)).date().isoformat()
        if not pending and not changed:
            # Source freshness, rules, content revisions and outcomes are already
            # in the signature. A new calendar day is not a changed input.
            unverified_unchanged+=(meta.get('pn_relevance') or {}).get('state')=='UNVERIFIED'
            continue
        material=material_hash(pn.get('raw_text'))
        previous_material=(meta.get('pn_relevance') or {}).get('material_hash')
        if not before:
            priority=0 if recent and (pn.get('raw_text') or pn.get('_text_deferred')) else 2
        elif pending:
            # Once deferred, durable FIFO/aging applies instead of repeatedly
            # treating this item as a newly discovered arrival.
            priority=2
        else:
            priority=1 if (material and material!=previous_material) or pn.get('_text_deferred') else 2
        queued_at=queue.get('first_queued_at') if pending else None
        candidates.append({'id':identity,'pn':pn,'signature':signature,'material':material,
            'priority':priority,'meta':meta,'queued_at':queued_at or now.isoformat(),
            'deferred_runs':int(queue.get('deferred_runs') or 0) if pending else 0})
    def order(item):return (item['priority'],item['queued_at'],(item['meta'].get('checked_at') or ''),str(item['pn']['id']))
    candidates.sort(key=order)
    # Two of twelve slots protect aged pending work. The remaining slots use
    # strict new -> material change -> deferred ordering. Aging is
    # persisted across invocations, not a process-local round-robin counter.
    aged=sorted((c for c in candidates if c['priority']==2 and c['deferred_runs']>=2),
                key=lambda c:(c['queued_at'],-c['deferred_runs'],c['id']))
    reserved=aged[:min(2,limit)]
    chosen={c['id'] for c in reserved}
    selected=reserved+[c for c in candidates if c['id'] not in chosen][:limit-len(reserved)]
    selected.sort(key=order);chosen={c['id'] for c in selected}
    deferred=[c for c in candidates if c['id'] not in chosen]
    report={'pn_assessed':0,'pn_high':0,'pn_review':0,'pn_unverified':0,'pn_unverified_unchanged':unverified_unchanged,'pn_deferred':len(deferred),
            'pn_pending_remaining':len(deferred),'pn_fairness_reserved':len(reserved),'pn_held':len(held)}
    ids=[c['id'] for c in selected]
    document_ids={r['document_id'] for r in canonical if r['id'] in ids}
    versions=batch('psp_document_versions','document_id',document_ids,
        'id,document_id,media_type,content_sha256,extracted_text,extraction_state,input_version:metadata->>input_version,input_versions:metadata->input_versions,source_url:metadata->>source_url')
    links=batch('psp_source_links','version_id',[v['id'] for v in versions],'source_id,version_id')
    linked={l['version_id'] for l in links};pending_rows=[]
    # Historical immutable reads may be bound by the original binary hash,
    # rather than the discovery metadata revision. Reuse the existing canonical
    # source/link validator, fetching its small proof only for these candidates.
    recovered_documents={v['document_id']for v in versions if v.get('media_type') and v.get('source_url')
        and v.get('input_version')==v.get('content_sha256')}
    historical_sources={r['id']:r.get('source_url')for r in batch('psp_amendments','id',
        [r['id']for r in canonical if r['document_id']in recovered_documents],
        'id,source_url:source_metadata->>source_url')}
    document_links=batch('psp_source_links','document_id',recovered_documents,'source_id,document_id')
    recovered_sources={l.get('source_id')for l in links if l.get('source_id')} & {l.get('source_id')for l in document_links if l.get('source_id')}
    refs=batch('psp_source_references','id',recovered_sources,'id,canonical_url,content_sha256:source_metadata->>content_sha256')
    refs=[{**r,'source_metadata':{'content_sha256':r.get('content_sha256')}}for r in refs]
    # Roll forward assessments written by the previous candidate, which had no
    # REVIEW edition. Preserve their evidence before a queued revision or new
    # assessment replaces the current row; history must not depend on HIGH.
    old_ids={r['id'] for r in old}
    for candidate in candidates:
        prior=candidate['meta'].get('pn_relevance') or {}
        if prior.get('state') not in ('HIGH','REVIEW_REQUIRED'):continue
        previous=existing[candidate['id']]
        for row in build_alerts(candidate['pn'],prior,old,now=candidate['meta'].get('checked_at') or now.isoformat())[1:]:
            if row['id'] in old_ids:continue
            row['metadata']=candidate['meta']
            row['source_url']=previous.get('source_url')
            for field in ('first_detected_at','detected_at','occurred_at'):
                row[field]=previous.get(field) or row.get(field)
            pending_rows.append(row);old_ids.add(row['id'])
    evaluation_started=time.monotonic()
    for candidate in selected:
        pn=candidate['pn'];signature=candidate['signature']
        period=int(pn.get('period') or 10);identity=f"psp:{period}:sd:{pn['amendment_no']}"
        records=[r for r in canonical if r['id']==identity]
        proofs=[];text=pn.get('raw_text') or '';fresh=False
        if len(records)==1 and records[0]['case_id']==f"psp:{period}:print:{pn['print_no']}":
            pn=dict(pn)
            pn['_case_phase']=next((c.get('lifecycle') for c in cases if c['id']==records[0]['case_id']),None)
            pn['_verified_outcomes']=[o for o in records[0].get('outcomes') or [] if o.get('link_state')=='verified' and o.get('evidence')]
            docid=records[0]['document_id']
            documents=[d for d in docs if d['id']==docid]
            from foundation_identity import stable_key
            if len(documents)==1:
                doc=documents[0];parts=doc.get('required_parts') or []
                revisions={doc['metadata_hash']}|{stable_key('part-input',doc['metadata_hash'],p['url']) for p in parts}
                valid=[v for v in versions if v['id'] not in PROTECTED_VERSIONS and doc.get('metadata_hash') and v['document_id']==docid and v['id'] in linked and v['extraction_state']=='read' and v.get('extracted_text')
                       and (not parts or v.get('source_url') in {p['url'] for p in parts})
                       and revisions.intersection([v.get('input_version'),*(v.get('input_versions') or [])])]
                if not valid and docid in recovered_documents:
                    from interpretation_refresh import content_identity
                    for v in versions:
                        if v['document_id']!=docid or v['id'] in PROTECTED_VERSIONS:continue
                        source_doc={**doc,'source_metadata':{'source_url':doc.get('source_url')}}
                        source_pn={**records[0],'period':period,'sd_no':str(pn['amendment_no']),'source_metadata':{'source_url':historical_sources.get(records[0]['id'])}}
                        source_version={**v,'metadata':{'source_url':v.get('source_url'),'input_version':v.get('input_version'),'input_versions':v.get('input_versions')or[]}}
                        try:content_identity(source_doc,source_version,[source_pn],source_links=links+document_links,source_references=refs)
                        except (ValueError,TypeError):continue
                        valid.append(v)
                # Multi-part / ambiguous revisions need the existing canonical
                # completeness path, never a convenient single fragment.
                selected_versions=[]
                if len(parts)<=1 and len({v['content_sha256'] for v in valid})==1:
                    selected_versions=[sorted(valid,key=lambda x:x['id'])[0]]
                elif len(parts)>1:
                    for part in parts:
                        matches=[v for v in valid if v.get('source_url')==part['url']]
                        if len({v['content_sha256']for v in matches})!=1:
                            selected_versions=[];break
                        selected_versions.append(sorted(matches,key=lambda x:x['id'])[0])
                if selected_versions:
                    combined='\n'.join(v['extracted_text']for v in selected_versions)
                    if normalized(combined)==normalized(text) or (not text and not (pn.get('metadata')or{}).get('pending_document_url')) or (pn.get('_text_deferred') and
                        ((pn.get('metadata') or {}).get('canonical_amendment_id')==identity or
                         (pn.get('metadata') or {}).get('content_hash')==hashlib.sha256(combined.encode()).hexdigest())):
                        proofs=[{'id':v['id'],'sha256':v['content_sha256'],'url':v['source_url']}for v in selected_versions]
                        text=combined
                        if not (pn.get('metadata')or{}).get('pending_document_url'):
                            # In-memory confirmed evidence, not a legacy-table write.
                            # Preserve the freshness gate; supply facts it can verify
                            # instead of a stale missing-text projection flag.
                            pn['_canonical_unverified']=False
                            pn['metadata']={**(pn.get('metadata')or{}),'canonical_amendment_id':identity,
                                'document_status':'read','source_versions':proofs}
                        fresh=not (pn.get('metadata')or{}).get('pending_document_url') and (freshness(pn) if freshness else True)
        assessment=evaluate(text,proofs,fresh=fresh)
        rows=build_alerts(pn,assessment,old,now=now.isoformat())
        rows[0]['metadata']['input_hash']=signature
        rows[0]['metadata']['queue']={'state':'waiting_evidence' if assessment['state']=='UNVERIFIED' else 'complete',
            'first_queued_at':candidate['queued_at'],'deferred_runs':0,
            'target_input_hash':signature,'target_material_hash':candidate['material']}
        pending_rows.extend(rows)
        report['pn_assessed']+=1
        report['pn_high']+=assessment['state']=='HIGH'
        report['pn_review']+=assessment['state']=='REVIEW_REQUIRED'
        report['pn_unverified']+=assessment['state']=='UNVERIFIED'
    report['pn_evaluation_seconds']=round(time.monotonic()-evaluation_started,3)
    for candidate in deferred:
        pn=candidate['pn']
        # No full document read or evaluation outside the 12-item budget. The
        # marker preserves identity and exact target fingerprint, not a score.
        assessment={'version':version,'state':'PENDING','areas':[],'source_versions':[],
            'reason':'Čeká na nezávislé vyhodnocení; odložení limitem dávky neznamená nerelevanci.',
            'text_sha256':hashlib.sha256((pn.get('raw_text') or '').encode()).hexdigest(),
            'material_hash':candidate['material'],'parent':{'state':'UNVERIFIED'},'unexpected':False}
        if not pn.get('raw_text') and not pn.get('_text_deferred'):
            assessment.update(state='UNVERIFIED',reason='Missing text; retained for evidence recovery and independent evaluation.')
        row=build_alerts(pn,assessment,old,now=now.isoformat())[0]
        row['metadata']['checked_at']=None
        row['metadata']['last_evaluated_at']=candidate['meta'].get('checked_at') or candidate['meta'].get('last_evaluated_at')
        row['metadata']['input_hash']=candidate['meta'].get('input_hash')
        row['metadata']['queue']={'state':'pending','first_queued_at':candidate['queued_at'],
            'deferred_runs':min(2,candidate['deferred_runs']+1),'target_input_hash':candidate['signature'],
            'target_material_hash':candidate['material']}
        record=[r for r in canonical if r['id']==candidate['id']]
        row['metadata']['pending_inputs']={'document_ids':[r['document_id'] for r in record],
            'metadata_revisions':[{k:d.get(k) for k in ('id','metadata_hash')} for d in docs if d['id'] in {r['document_id'] for r in record}],
            'version_refs':sorted(({k:v.get(k) for k in ('id','document_id','content_sha256','input_version','input_versions')}
                            for v in version_meta if v['document_id'] in {r['document_id'] for r in record}),key=lambda v:v['id']),
            'source_versions':(pn.get('metadata') or {}).get('source_versions') or [],
            'source_url':pn.get('document_url'),'text_sha256':assessment['text_sha256'],
            'verified':False}
        pending_rows.append(row)
    if pending_rows:write(pending_rows)
    report['pn_pipeline_seconds']=round(time.monotonic()-started,3)
    return report
