"""Shared scoped conditional evidence builder. No network or database writes."""
import hashlib,re
from bs4 import BeautifulSoup
from amendment_interpretation import procedure_map,vote_result
from foundation_events import transcript_votes
from foundation_content import clean,event
from foundation_identity import stable_key,document_version_id
from dependency_assessment import confirmed_conditional_nonvote
from voting_scope import verify_vote_proof


def candidate_rules(text, mapping):
    """Explicit accepted-source conditions only; no proximity across list items."""
    label=r'[A-Z](?:\s*\.?\s*\d+)?'
    normalize=lambda s:re.sub(r'[\s.]','',s)
    previous=None
    for raw in text.splitlines():
        line=clean(raw)
        heading=re.match(r'(?:\d+\.\s*)?(?:pozměňovací návrh\s+)?('+label+r')\.?\s*\(SD\s*\d+\)',line)
        if heading:previous=normalize(heading[1])
        elif re.match(r'\d+\.\s',line):previous=None
        m=re.search(r'(?:bude-li přijat, stane se|pokud bude schválen, je)\s+nehlasovateln[ýým]+\s+(?:PN\s+)?('+label+r')(?![A-Z0-9])',line)
        if m and previous in mapping and normalize(m[1]) in mapping:
            yield previous,normalize(m[1]),line
        elif line and not heading:
            previous=None


def reconstruct_available(case, amendments, definitions, transcript, proofs, events, url, on, now):
    """Normal worker adapter using exactly the targeted evidence builder.

    Missing evidence is retained as a review gap; no result is synthesized.
    This does not fetch sources or create work outside the worker budget.
    """
    from phase_review import resolution_date
    from procedural_mapping import definition_date
    approvals=[e for e in events if e['metadata'].get('procedure_approval')
               and e['metadata'].get('vote_result',{}).get('outcome')=='adopted']
    results=[]; gaps=[]
    for version in definitions:
        mapping=procedure_map(version['extracted_text'],{a['sd_no'] for a in amendments},version['metadata']['source_url'],version['id'])
        for source,target,quote in candidate_rules(version['extracted_text'],mapping):
            targets=[a for a in amendments if a['sd_no']==mapping[target]['sd_no']]
            decisions=[e for e in events if e['metadata'].get('vote_result',{}).get('outcome')=='adopted'
                       and re.search(r'pozměňovací návrh\s+(?:pod písmenem\s+)?'+re.escape(source)+r'(?![A-Z0-9])',
                                     e['metadata']['evidence']['quote'],re.I)]
            if len(targets)!=1 or len(decisions)!=1 or len(approvals)!=1:
                gaps.append(dict(source_part=source,target_part=target,reason='conditional_decision_or_approval_unresolved',version_id=version['id']))
                continue
            definition=dict(document_id=version['document_id'],version_id=version['id'],url=version['metadata']['source_url'],
                text=version['extracted_text'],sha256=version['content_sha256'],
                occurred_on=definition_date(version['extracted_text']) or resolution_date(version['extracted_text']),source_sd=mapping[source]['sd_no'])
            try:
                results.append(reconstruct(case,targets[0],definition,transcript,proofs,quote,source,target,
                    decisions[0]['metadata']['official_id'].split(':')[-1],approvals[0]['metadata']['official_id'].split(':')[-1],url,on,now))
            except (AssertionError,KeyError) as exc:
                gaps.append(dict(source_part=source,target_part=target,reason='conditional_chain_not_proven',version_id=version['id'],check=type(exc).__name__))
    return results,gaps


def proof(quote,url,**extra):
    return dict(quote=quote,source_url=url,quote_sha256=hashlib.sha256(quote.encode()).hexdigest(),**extra)


def reconstruct(case,amendment,definition,transcript,proofs,rule_text,source_label,target_label,
                source_global_id,approval_global_id,url,on,now):
    html=str(BeautifulSoup(transcript,'html.parser'))
    paragraphs=BeautifulSoup(html,'html.parser').find_all('p')
    texts=[clean(p.get_text(' ',strip=True)) for p in paragraphs]
    body=' '.join(texts)
    reference=definition['document_id'].split(':')[-3]+'/'+definition['document_id'].split(':')[-1]
    if not (re.search('\\btisk\\w*\\s*' + reference.replace('/', '\\s*/\\s*') + '(?!\\d)', body, re.I)): raise AssertionError('No procedure reference')
    if not (rule_text in definition['text']): raise AssertionError('Conditional evidence incomplete')
    identities=procedure_map(definition['text'],{amendment['sd_no'],str(definition['source_sd'])},
                             definition['url'],definition['version_id'])
    if not (identities[target_label]['sd_no'] == amendment['sd_no']): raise AssertionError('Conditional evidence incomplete')
    if not (identities[source_label]['sd_no'] == str(definition['source_sd'])): raise AssertionError('Conditional evidence incomplete')
    if not (amendment['case_id'] == case['id']): raise AssertionError('Conditional evidence incomplete')
    submitted=amendment.get('submitted_on') or amendment.get('submitted_at','')[:10]
    if not (submitted and submitted <= on and (definition['occurred_on'] <= on)): raise AssertionError('Conditional evidence incomplete')
    rows=transcript_votes(html,case,url,now,on,{amendment['sd_no'],str(definition['source_sd'])},identities)
    selected={e['metadata']['official_id'].split(':')[-1]:e for e in rows}
    approval=selected[approval_global_id];source=selected[source_global_id]
    for g,e in [(approval_global_id,approval),(source_global_id,source)]:
        if not (e['metadata']['case_link']['state'] == 'verified'): raise AssertionError('Conditional evidence incomplete')
        verify_vote_proof(e['metadata'],proofs[g]['result'],proofs[g]['source_url'])
        if not (proofs[g]['result']['outcome'] == 'adopted'): raise AssertionError('Conditional evidence incomplete')
        from sync_calendar import pdate
        date=re.search(r'hlasování\s*,\s*(\d+\.\s*\w+\s*\d{4})',proofs[g]['result']['quote'])
        if not (date and pdate(date[1]).isoformat() == on): raise AssertionError('Official vote date mismatch')
    if not (approval['metadata']['procedure_approval']): raise AssertionError('Procedure not approved')
    source_quote=source['metadata']['evidence']['quote']
    if not (re.search('pozměňovací návrh\\s+(?:pod písmenem\\s+)?' + source_label + '(?![A-Z0-9])', source_quote, re.I)): raise AssertionError('Missing trigger label')
    indexes=[i for i,p in enumerate(paragraphs) if p.find('a',href=re.compile(r'hlasy.sqw\?g='+source_global_id+r'(?:&|$)',re.I))]
    if not (len(indexes) == 1): raise AssertionError('Conditional evidence incomplete')
    start=indexes[0]
    scope=dict(case_id=case['id'],body_id='PSP',phase='plenary_vote',
               proceeding_id=f"{case['id']}:{on}:{approval['id']}")
    decision=dict(**scope,id=source['id'],global_vote_id=source_global_id,
        source_part=source_label,verification='verified',outcome='adopted',suitability='VALID_FOR_PN_RESULT',
        paragraph_index=start,transcript_url=url,transcript_sha256=hashlib.sha256(transcript).hexdigest(),
        official_vote=proofs[source_global_id],evidence=source['metadata']['evidence'])
    rule=dict(**scope,source_decision_id=source['id'],source_part=source_label,
        target_part=target_label,target_amendment_id=amendment['id'],condition='source_adopted',
        effect='target_unvotable',procedure_approved=True,
        provenance=[proof(rule_text,definition['url'],document_id=definition['document_id'],
            version_id=definition['version_id'],content_sha256=definition['sha256']),
            proof(approval['metadata']['evidence']['quote'],url,official_vote=proofs[approval_global_id]),
            proof(identities[target_label]['identity_quote'],definition['url'])])
    found=[]
    for i in range(start+1,min(start+7,len(texts))):
        # A new vote closes the bounded declaration window.
        if paragraphs[i].find('a',href=re.compile('hlasy.sqw',re.I)):break
        declaration=dict(**scope,**proof(texts[i],url),paragraph_index=i,
                         transcript_sha256=decision['transcript_sha256'])
        result=confirmed_conditional_nonvote(rule,decision,scope,declaration)
        if result:found.append(result)
    if not (len(found) == 1): raise AssertionError('Missing or ambiguous actual non-vote declaration')
    result={**identities[target_label],**found[0]}
    e=event(case['period'],stable_key('procedure-result',case['id'],definition['version_id'],target_label,url),
        'plenary_proceeding',now,body_id='PSP',body_name='Plénum PSP',on=on,
        evidence=dict(source_url=url,procedure=result,quote=result['position_quote']))
    e['metadata'].update(summary=result['position_quote'],outcome='unvotable',
        amendment_link_state='verified',amendment_links=[{**result,'procedure_step':target_label,'group_vote':False}],
        dependency_label=source_label)
    outcome=dict(venue='plenary',body_id='PSP',body_name='Poslanecká sněmovna',phase='plenary_vote',
        state='unvotable',vote_id=e['id'],canonical_event_id=e['id'],label=target_label,
        procedure_step=target_label,group_vote=False,occurred_on=on,vote_no=None,
        link_state='verified',dependency_label=source_label,identity_quote=result['identity_quote'],
        evidence={**e['metadata']['evidence'],'procedure':result,'vote_result':None})
    return dict(event=e,outcome=outcome,rule=rule,decision=decision,
                declaration=result['evidence_chain']['declaration'])
