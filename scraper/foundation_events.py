"""Conservative official evidence adapters; unknown associations stay unverified."""
import re
from urllib.parse import urljoin,urlsplit,parse_qs
from source_html import content_root
from foundation_content import event,clean,publication_date
from foundation_identity import document_id,canonical_source_url
from dependency_assessment import procedure_vote


def committee_recommendations(raw,known_sd,source_url,body_id,procedures=None):
    """Explicit label -> SD and opinion pairs; conditional unvotability is not a result."""
    if not body_id:raise ValueError('Committee identity required')
    from amendment_interpretation import procedure_map,merge_procedures,PROCEDURE_LABEL
    # A conflicting explicit SD outside our registry must also veto an external
    # mapping, rather than disappearing before the ambiguity check.
    local_sd=set(known_sd)|set(re.findall(r'\bSD\s*(\d+)\b',raw))
    identities=merge_procedures([procedure_map(raw,local_sd,source_url),procedures or {}])
    mapping={k:(v['sd_no'],v['identity_quote']) for k,v in identities.items()}
    normalize=lambda label:re.sub(r'[\s.]','',label)
    result=[]
    from sync_calendar import pdate
    date_match=re.search(r'ze dne\s+(\d{1,2}\.\s*(?:\d{1,2}\.|[a-záčďéěíňóřšťúůýž]+)\s*\d{4})',raw,re.I)
    occurred=pdate(date_match[1]).isoformat() if date_match and pdate(date_match[1]) else None
    resolution=re.search(r'(\d+)\.\s*USNESENÍ',raw,re.I)
    positions=list(re.finditer(r'(?<![\w.])('+PROCEDURE_LABEL+r')\.?\s*(?:[-–—]\s*)?(nedoporučující|doporučující)\b',raw))
    # Official recommendation tables also use verbs. Require the complete row,
    # so narrative/conditional recommendations cannot become PN outcomes.
    positions+=list(re.finditer(r'^\s*pozměňovací návrhy?\s+('+PROCEDURE_LABEL+r')\.?[ \t]+(nedoporučuje|doporučuje)[ \t]*[;.]?\s*$',raw,re.M))
    for match in positions:
        sd,identity_evidence=mapping.get(normalize(match[1]),(None,None))
        if sd not in known_sd:continue
        result.append({'sd_no':sd,'label':normalize(match[1]),'venue':'committee','body_id':body_id,
            'occurred_on':occurred,'resolution_no':resolution[1] if resolution else None,
            'state':'committee_recommends_reject' if match[2].startswith('nedoporuč') else 'committee_recommends_adopt',
            'link_state':'verified','evidence':{'source_url':source_url,'identity_quote':identity_evidence,'position_quote':match[0],
                'procedure':identities[normalize(match[1])]}})
    # Conflicting opinions for the same procedural label are not two verified
    # decisions. Preserve the document, but leave that association unverified.
    states={r['label']:{x['state'] for x in result if x['label']==r['label']} for r in result}
    return list({r['label']:r for r in result if len(states[r['label']])==1}.values())


def date_in(text):
    match=re.search(r'\b\d{1,2}\.\s*\d{1,2}\.\s*\d{4}\b',text)
    return publication_date(match[0])[1] if match else None


def history_vote_date(text):
    # A history paragraph can contain dispatch, Senate delivery and vote dates.
    # Only the explicit voting clause establishes the vote day.
    matches=re.findall(r'hlasováno\s+(\d{1,2}\.\s*\d{1,2}\.\s*\d{4})',text,re.I)
    dates={date_in(value) for value in matches}
    if len(dates)==1:return next(iter(dates))
    if dates:return None
    # Even a single date may be publication, dispatch or debate. Without an
    # explicit voting clause retain unknown instead of inventing a vote date.
    return None


def history_events(html,case,now):
    base=case['source_metadata']['history_url'];rows={};relations=[]
    for paragraph in content_root(html).select('li.document-log-item p, li.document-log-item li'):
        text=clean(paragraph.get_text(' ',strip=True));links=[]
        for a in paragraph.find_all('a',href=True):
            url=urljoin(base,a['href']);q={k.lower():v for k,v in parse_qs(urlsplit(url).query).items()}
            links.append((a,url,q))
        body=next(((a,url,q) for a,url,q in links if 'výbor' in a.get_text().casefold() and q.get('k')),None)
        if body and re.search(r'vydal.{0,100}usnesení|vydal.{0,100}stanovisko',text,re.I):
            docs=[(a,u,q) for a,u,q in links if q.get('ct')==[case['print_no']] and q.get('ct1') and 'v' not in q]
            if len(docs)==1:
                _,url,q=docs[0];doc=document_id(case['period'],case['print_no'],q['ct1'][0])
                kind='guarantor_position' if 'usnesení garančního' in text.casefold() else 'resolution'
                # "doručeno" date proves delivery, not the date of committee adoption.
                occurred=date_in(text) if re.search(r'vydal\s+\d',text,re.I) else None
                row=event(case['period'],doc,kind,now,body_id='psp:body-page:'+body[2]['k'][0],
                    body_name=clean(body[0].get_text(' ',strip=True)),on=occurred,evidence={'source_url':base,'quote':text})
                row['metadata']['summary']=text
                rows[row['id']]=row
                relations.append({'event_id':row['id'],'document_id':doc,'relationship':'output'})
        for a,url,q in links:
            if 'hlasy.sqw' in url and q.get('g'):
                row=event(case['period'],'vote:'+q['g'][0],'vote',now,body_id='PSP',body_name='Plénum PSP',
                    on=history_vote_date(text),evidence={'source_url':base,'vote_url':url,'quote':text})
                row['metadata'].update(vote_url=url,summary=text,amendment_link_state='unverified')
                if re.search(r'návrh zákona schválen',text,re.I):
                    row['lifecycle_stage']='approved_by_psp'
                    row['metadata']['summary']='Sněmovna návrh zákona schválila'
                rows[row['id']]=row
            elif 'stenprot/' in url and urlsplit(url).fragment:
                # Debate anchor is a durable official reference, unlike mutable heading text.
                row=event(case['period'],canonical_source_url(url),'plenary_proceeding',now,
                    body_id='PSP',body_name='Plénum PSP',on=date_in(clean(a.get_text(' ',strip=True))),
                    evidence={'source_url':base,'debate_url':url,'quote':text})
                row['metadata']['summary']='Projednání tisku v plénu PSP'
                rows[row['id']]=row
    return list(rows.values()),relations


def transcript_votes(html,case,source_url,now,occurred_on=None,known_sd=(),procedures=None):
    root=content_root(html);alltext=clean(root.get_text(' ',strip=True))
    if not re.search(r'(?:sněmovní tisk|hlasujeme o tisku)\s*'+re.escape(case['print_no'])+r'\b',alltext[:2500],re.I):
        raise ValueError('Transcript print identity mismatch')
    result={};context=[];scope=None
    for p in root.find_all(['p','h1','h2','h3']):
        text=clean(p.get_text(' ',strip=True))
        # A formal agenda heading establishes a bounded proceeding; a speech
        # merely mentioning the same print does not. Any new heading resets it.
        if p.name in {'h1','h2','h3'} or p.get('align')=='center':
            ids=set(re.findall(r'sněmovní\s+tisk\s*(\d+)\b',text,re.I))
            scope={'prints':ids,'quote':text,'basis':'formal_agenda_heading'} if ids else None
            context=[]
        announcement=re.search(r'(?:hlasujeme|budeme hlasovat)\s+o\s+(?:sněmovním\s+)?tisku\s+(\d+)\b',text,re.I)
        if announcement:
            # Multiple targets in one announcement are not a unique association.
            ids=set(re.findall(r'\btisku\s+(\d+)\b',text,re.I))
            if re.search(r'\btisku\s+\d+\s*(?:a|,)\s*\d+',text,re.I):ids.add('ambiguous')
            scope={'prints':ids,'quote':text,'basis':'explicit_vote_announcement'}
        if re.search(r'končím projednávání (?:tohoto )?bodu|končím tento bod',text,re.I):break
        a=p.find('a',href=re.compile('hlasy.sqw',re.I))
        if not a:context.append(text);continue
        if not re.search(r'hlasování\s+(?:(?:číslo|č\.)\s*)?\d+',text,re.I):
            # A member's retrospective recording correction is not another result.
            context.append(text);continue
        url=canonical_source_url(urljoin(source_url,a['href']))
        q={k.lower():v for k,v in parse_qs(urlsplit(url).query).items()}
        if not q.get('g'):continue
        from voting_scope import direct_sd_sequence,suitability,announcement_context,procedure_sd_sequence
        direct=direct_sd_sequence(context,known_sd,source_url)
        procedure_direct=procedure_sd_sequence(context,procedures or {})
        mapping_text=announcement_context(context)
        before=' '.join(context)[-3000:]
        bounded=len([p for p in context if p.strip()])<=8 and len(' '.join(context))<=3000
        context=[]
        row=event(case['period'],'vote:'+q['g'][0],'vote',now,body_id='PSP',body_name='Plénum PSP',on=occurred_on,
            evidence={'source_url':source_url,'vote_url':url,'quote':before+' '+text})
        yes=re.search(r'\bpro\s+(?:hlasovalo\s*)?(\d+)',text,re.I)
        no=re.search(r'proti\s+(\d+|žádn\w*|nikdo|nebyl\s+nikdo)',text,re.I)
        outcome='rejected' if re.search(r'návrh (?:nebyl přijat|byl zamítnut)',text,re.I) else 'adopted' if re.search(r'návrh (?:na proceduru )?byl přijat',text,re.I) else 'unverified'
        if re.search(r'zmatečn|námitk|opakovan',before+' '+text,re.I):outcome='review_required'
        # Vote remains visible even when no PN label or SD can be linked safely.
        number=re.search(r'hlasování\s+(?:číslo|č\.)\s*(\d+)',text,re.I)
        row['metadata'].update(vote_url=url,yes=int(yes[1]) if yes else None,no=int(no[1]) if no and no[1].isdigit() else 0 if no else None,
            vote_no=int(number[1]) if number else None,
            procedure_approval=procedure_vote(before,text),
            outcome=outcome,amendment_link_state='unverified',summary=text)
        meeting=re.search(r'/(\d+)schuz/',source_url)
        present=re.search(r'přihlášeno\s*(\d+)',text,re.I)
        row['metadata'].update(meeting_no=int(meeting[1]) if meeting else None,
                               present=int(present[1]) if present else None)
        row['metadata']['voting_suitability']={'state':suitability(row),'version':'pn-vote-scope-1'}
        retrospective=bool(re.search(r'\btehdy\b|v minulém|v roce\s+\d{4}|včera|záznam.{0,30}hlasov',text,re.I))
        # Establish live voting context independently from outcome extraction:
        # "pro všech 134", "proti nebyl nikdo", referral and objection votes
        # are still votes on the active proceeding, not necessarily PN outcomes.
        live_result=bool(re.search(r'přihlášeno|přítomno',text,re.I)
                         and re.search(r'\bpro\b',text,re.I) and re.search(r'\bproti\b',text,re.I))
        live_result=live_result or bool(yes and no and re.search(r'návrh (?:byl přijat|nebyl přijat|byl zamítnut)',text,re.I))
        verified_scope=bool(scope and scope['prints']=={case['print_no']} and live_result and not retrospective
                            and len(p.find_all('a',href=re.compile('hlasy.sqw',re.I)))==1)
        row['metadata']['case_link']={'state':'verified' if verified_scope else 'unverified',
            'case_id':case['id'],'source_url':source_url,
            'basis':scope['basis'] if scope else 'no_explicit_proceeding',
            'scope_quote':scope['quote'] if scope else None,'result_quote':text}
        if not verified_scope:
            # Preserve observed vote evidence, but create neither case nor PN
            # result associations from uncertain/retrospective context.
            if row['id'] not in result:
                result[row['id']]=row
            continue
        # Only an explicit unique SD reference establishes a PN association. A
        # label on its own, vote order or a committee recommendation does not.
        subjects=list(re.finditer(r'pozměňovac\w*\s+návrh\w*\s+(?:(?:pod\s+)?písmenem\s+)?([A-Z](?:\s*\.?\s*\d+)?)\.?\s*,?\s*(?:to je\s+)?(?:sněmovní\s+(?:tisk|dokument)|SD)\s*(\d+)',mapping_text,re.I))
        ambiguous=bool(re.search(r'společně|skupin|jako celek|námitk|zmatečn|opakovan',mapping_text+' '+text,re.I))
        if bounded and len(subjects)==1 and subjects[0][2] in known_sd and not ambiguous and outcome in {'adopted','rejected'}:
            row['metadata'].update(amendment_link_state='verified',sd_no=subjects[0][2],
                amendment_label=re.sub(r'[\s.]','',subjects[0][1].upper()),identity_quote=subjects[0][0])
        if bounded and procedures and outcome in {'adopted','rejected'}:
            # Only the last explicit proposal announcement determines the subject.
            # Explanatory mentions of a dependent PN do not replace it.
            announcements=list(re.finditer(r'(?:[Hh]lasujeme|budeme hlasovat)\b[^!?]{0,900}?pod\s+písmen(?:em|y)\s+([A-Z](?:\s*\.?\s*\d+)?(?:\s*(?:,|a)\s*[A-Z](?:\s*\.?\s*\d+)?)*)\s*(?:\(správně:\s*([A-Z]\d*)\))?',mapping_text))
            if announcements and not re.search(r'námitk|zmatečn|opakovan|o celém návrhu|zákona jako celek',before,re.I):
                announcement=announcements[-1]
                labels=[re.sub(r'[\s.]','',x) for x in re.findall(r'[A-Z](?:\s*\.?\s*\d+)?',announcement[2] or announcement[1])]
                collective=len(labels)>1
                if labels and all(label in procedures for label in labels) and (not collective or re.search(r'společně|společné hlasování|jako celek',before,re.I)):
                    row['metadata']['amendment_links']=[{**procedures[label],'procedure_step':label,
                        'subject_quote':announcement[0],'group_vote':collective} for label in labels]
                    row['metadata']['amendment_link_state']='candidate'
                    # Worker must cross-check the official vote page before VERIFIED.
        if row['metadata'].get('amendment_link_state')=='verified':
            row['metadata']['amendment_links']=[{'sd_no':row['metadata']['sd_no'],'label':row['metadata']['amendment_label'],
                'procedure_step':row['metadata']['amendment_label'],'identity_quote':row['metadata']['identity_quote'],
                'source_url':source_url,'subject_quote':row['metadata']['identity_quote'],'group_vote':False}]
        if direct and outcome in {'adopted','rejected'}:
            existing=row['metadata'].get('amendment_links',[])
            if existing and {l['sd_no'] for l in existing}!={l['sd_no'] for l in direct}:
                row['metadata'].update(amendment_link_state='unverified',amendment_links=[],outcome='review_required')
            else:row['metadata'].update(amendment_link_state='candidate',amendment_links=existing or direct)
        if procedure_direct and not row['metadata'].get('amendment_links') and row['metadata']['outcome'] in {'adopted','rejected'}:
            row['metadata'].update(amendment_link_state='candidate',amendment_links=procedure_direct)
        row['metadata']['voting_suitability']={'state':suitability(row),'version':'pn-vote-scope-1'}
        if row['id'] in result and result[row['id']]['metadata']!=row['metadata']:
            row['metadata']['outcome']='review_required'
        result[row['id']]=row
    return list(result.values())
