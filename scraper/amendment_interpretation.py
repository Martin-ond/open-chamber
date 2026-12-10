"""Evidence contracts shared by the existing canonical event/PN model.

No guessing from vote order, bill approval, author name or relevance. A label
is local to one print and one procedure document version, not a global PN ID.
"""
import re
import hashlib
from foundation_content import clean

VERSION='pn-evidence-v4'
CONTENT_VERSION='pn-content-extract-1'
LEGAL_VERSION='pn-legal-evidence-3'
LABEL=r'[A-Z](?:\s*\.?\s*\d+)?'
PROCEDURE_LABEL=r'[A-Z][a-z]?(?:\s*\.?\s*\d+)?'


def procedure_map(text,known_sd,url,version_id=None,*,legacy_only=False):
    mappings={}
    separator=r'\.?\s*\(SD\s*' if legacy_only else r'(?:\.?\s*\(SD\s*|\s*[.:–—-]\s*SD\s*|\s+SD\s*)'
    for m in re.finditer(r'(?<![\w.])('+PROCEDURE_LABEL+r')'+separator+r'(\d+)\b',text):
        label=re.sub(r'[\s.]','',m[1]);sd=m[2]
        record={'sd_no':sd,'label':label,'source_url':url,'identity_quote':m[0],'version_id':version_id}
        if label in mappings and (mappings[label] is None or mappings[label]['sd_no']!=sd):mappings[label]=None
        elif sd in known_sd:mappings[label]=record
        else:mappings[label]=None  # Unknown conflicting identities are not silently ignored.
    return {k:v for k,v in mappings.items() if v}


def merge_procedures(parts):
    result={};conflicts=set()
    for mapping in parts:
        for label,item in mapping.items():
            if label in result and result[label]['sd_no']!=item['sd_no']:conflicts.add(label)
            else:result[label]=item
    return {k:v for k,v in result.items() if k not in conflicts}


def vote_result(html):
    from source_html import content_root
    text=clean(content_root(html).get_text(' ',strip=True))
    head=re.search(r'(\d+)\.\s*schůze,?\s*(\d+)\.\s*hlasování',text,re.I)
    yes=re.search(r'\bAno:\s*(\d+)',text);no=re.search(r'\bNe:\s*(\d+)',text)
    state='rejected' if re.search(r'NÁVRH (?:NEBYL PŘIJAT|BYL ZAMÍTNUT)',text) else 'adopted' if 'NÁVRH BYL PŘIJAT' in text else None
    if not head or not yes or not no or not state:raise ValueError('Official vote result unavailable')
    if re.search(r'zmatečn|zrušen|opakovan',text[:800],re.I):raise ValueError('Vote requires procedural review')
    return {'meeting_no':int(head[1]),'vote_no':int(head[2]),'yes':int(yes[1]),'no':int(no[1]),'outcome':state,'quote':text[:text.find('ANO2011')][:650]}


def amendment_summary(text,url,version_id):
    """Short extractive explanation. Quotes remain auditable, never generated law."""
    raw=clean(text);match=re.search(r'o\s*d\s*ů\s*v\s*o\s*d\s*n\s*ě\s*n\s*í\s*:?\s*',raw,re.I)
    body=raw[match.end():] if match else raw
    # Split only complete sentences, not section numbers, initials or Sb./odst.
    sentences=re.split(r'(?<=[.!?])\s+(?=[A-ZÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ])',body)
    useful=[s for s in sentences if 45<=len(s)<=800 and re.search(r'navrh|vrac|zachov|cílem|doplň|rozšiř|mění|umož|stanov|upřes|ruš|zavád|nahraz|vypoušt|úprav',s,re.I)]
    # Background law/directive descriptions are not the amendment's purpose.
    # Prefer the author's explicit explanation over earlier contextual sentences.
    purpose=[s for s in useful if re.search(r'(?:cílem|smyslem|účelem).{0,80}(?:návrhu|úpravy)|navrhuje se|navržená úprava|pozměňovací návrh (?:mění|doplňuje|ruš|zavádí)|předkladatel\w*.{0,70}pozměňovacím návrhem.{0,30}(?:vrac|zachov|zavád|mění|doplň)',s,re.I)]
    if purpose:
        # A deictic implementation sentence does not explain the obligation.
        useful=[s for s in purpose if not re.match(r'Za tím účelem',s)] or purpose
        useful += [s for s in sentences if 45<=len(s)<=400 and s not in useful
                   and re.search(r'se zavádí.{0,40}povinnost',s,re.I)]
    from pn_relevance import sections
    normative,_,_=sections(text)
    operative=[clean(line) for line in normative.splitlines()
        if 45<=len(clean(line))<=800 and re.search(r'se (?:zvyšují|snižují|zřizuje|stanoví)|zřizuje a spravuje|zrušuj|se doplňuje.{0,100}(?:povinnost|nárok|právo)',clean(line),re.I)]
    # A concrete proposed amount/action is more informative than background
    # prose selected merely because it contains an incidental change keyword.
    use_operative=bool(operative and not purpose and (not match or not useful or any(re.search(r'zvyš|sniž|zřizuje a spravuje',line,re.I)for line in operative)))
    if use_operative:useful=operative
    selected=[]
    for sentence in useful:
        if len(' '.join(selected+[sentence]))>1500:continue
        selected.append(sentence)
        if len(selected)==(3 if use_operative else 2):break
    if not selected:
        # Literal operative sentences are useful even without an explanatory
        # paragraph. Keep complete sentences, amounts, exceptions and negations.
        from pn_relevance import sections
        normative,_,_=sections(text)
        candidates=re.split(r'(?<=[.!?])\s+(?=[A-ZÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ])',clean(normative))
        selected=[s for s in candidates if 65<=len(s)<=800 and re.search(r'zvyšují|snižují|zřizuje|spravuje|zrušují|se (?:nahrazuje|vypouští|doplňuje|vkládá)|navrhuje se',s,re.I)][:2]
    if not selected:return {'state':'unverified','method':'extractive','parser_version':VERSION}
    return {'state':'verified_extract','method':'extractive','text':' '.join(selected),
            'quotes':selected,'source_url':url,'version_id':version_id,'parser_version':VERSION,
            'summary_version':'purpose-extract-3','limited':True,
            'basis':'proposed_change' if purpose else 'operative_source' if use_operative else 'limited_extract',
            'background_quotes':[s for s in sentences if 45<=len(s)<=800 and re.match(r'Vládní návrh',s)][:1],
            'rationale_quotes':[s for s in sentences if 45<=len(s)<=800 and s not in selected and re.match(r'Tento způsob|Návrh tím|Důvodem|Smyslem',s)][:1]}


def amendment_content_analysis(text,url,version_id,content_sha256,*,complete_quotes=False):
    """Source-backed content draft, independent of votes and certification.

    This extends the existing extractive reader. It does not calculate impacts,
    interpret a proposal as enacted law, or certify exhaustive legal analysis.
    Exact line spans make each structured observation independently auditable.
    """
    from historical_platform_inventory import official_url
    if not text or not text.strip():raise ValueError('content_text_missing')
    if not official_url(url) or not re.fullmatch(r'[0-9a-f]{64}',content_sha256 or ''):
        raise ValueError('content_provenance_unverified')
    lines=[];section='proposal';alternatives=False
    for m in re.finditer(r'(?m)^.*\S.*$',text):
        line=m[0].strip()
        heading=re.sub(r'\s+','',line).casefold().rstrip(':')
        if (re.match(r'^(?:původní|dosavadní)\s+znění',line,re.I)
            or heading.startswith(('platnéznění','textzákonasvyznačením'))):section='original'
        elif re.match(r'^navrhovan[áé]\s+(?:změna|znění)',line,re.I):section='proposal'
        elif re.match(r'^odůvodnění\b',line,re.I)or heading=='odůvodnění':section='rationale'
        if section=='original':continue
        alternatives|=bool(re.search(r'\bvarianta\s*\d',line,re.I))
        start=m.start()+len(m[0])-len(m[0].lstrip())
        if len(line)>=25:
            end=start+len(line)if complete_quotes else min(start+len(line),start+1200)
            lines.append({'quote':text[start:end],'start':start,'end':end,'section':section,
                            'truncated':not complete_quotes and len(line)>1200})
    def field(pattern,*,proposal_only=False):
        candidates=[q for q in lines if (not proposal_only or q['section']=='proposal')
                    and re.search(pattern,q['quote'],re.I)]
        chosen=candidates if complete_quotes else candidates[:8]
        return {'state':'source_statements' if chosen else 'not_stated_in_extract',
                'statements':chosen,'truncated':len(candidates)>len(chosen) or any(q['truncated']for q in chosen)}
    summary=amendment_summary(text,url,version_id)
    # Some official PN have no short explanatory sentence, only numbered
    # operative wording. Reuse a complete source line; never generate a purpose
    # or select background/original wording as a substitute.
    operative=r'\b(?:nahraz\w*|vklád\w*|doplň\w*|vypoušt\w*|zruš\w*|mění|stanov\w*|uprav\w*|přidává|zvyšuje|snižuje|nově\s+zní|nabývá\s+účinnosti)\b'
    if summary.get('state')=='unverified':
        candidate=next((q for q in lines if q['section']=='proposal'
                        and 45<=len(q['quote'])<=800 and not q['truncated']
                        and re.search(operative,q['quote'],re.I)
                        and not re.match(r'^(?:k\s+)?návrh\s+poslanc',q['quote'],re.I)),None)
        if candidate:
            quote=clean(candidate['quote'])
            summary={'state':'verified_extract','method':'extractive','text':quote,
                     'quotes':[quote],'source_url':url,'version_id':version_id,
                     'parser_version':VERSION,'summary_version':'operative-line-extract-1',
                     'limited':True,'basis':'limited_extract'}
    return {'state':'draft_source_extract','method':'extractive_not_legal_opinion',
            'version':CONTENT_VERSION,'document_version_id':version_id,
            'text_sha256':hashlib.sha256(text.encode('utf8')).hexdigest(),
            'summary':summary,
            'proposed_changes':field(operative,proposal_only=True),
            'affected_subjects':field(r'\b(?:poplatník\w*|plátc\w*|plátce|provozovatel\w*|obec|obce|obcí|kraj\w*|stát\w*|fond\w*|podnikatel\w*|zaměstnavatel\w*|zaměstnan\w*|spotřebitel\w*|orgán\w*)\b'),
            'financial_impacts':field(r'\b(?:Kč|sazb\w*|poplat\w*|rozpoč\w*|finan\w*|záloh\w*|příjm\w*|výdaj\w*|náklad\w*)\b'),
            'regulatory_impacts':field(r'\b(?:povin\w*|oprávn\w*|zakaz\w*|povol\w*|správ\w*|kontrol\w*|sankc\w*|evidenc\w*)\b'),
            'effectiveness':field(r'\búčinnost\w*\b',proposal_only=True),
            'sources':[{'url':url,'version_id':version_id,'content_sha256':content_sha256}],
            'limitations':{'exhaustive':False,'alternatives_present':alternatives,
                'annual_financial_effect_not_calculated':True,'proposal_is_not_enacted_law':True,
                'unknown_fields_are_not_zero_effects':True}}


def amendment_legal_interpretation(text,url,version_id,content_sha256,*,outcomes=(),source_extract=None):
    """Source-bounded legal reading, not an assertion of enactment or full advice.

    Keep literal amendment instructions, conditions and uncertainty together.
    A missing original bill cannot be replaced by the proposer's rationale.
    Existing extracts are retained as evidence, never relabelled legal COMPLETE.
    """
    from pn_relevance import sections,normative_units,PROVISION
    from historical_platform_inventory import official_url
    if not text or not official_url(url)or not re.fullmatch('[a-f0-9]{64}',content_sha256 or ''):
        raise ValueError('LEGAL_SOURCE_UNVERIFIED')
    normative,rationale,reference=sections(text)
    spans=normative_units(text);instructions=[]
    for start,end in spans:
        quote=text[start:end].rstrip();end=start+len(quote)
        # These are selectors of an amendment instruction, not every section
        # mentioned inside its new wording or cited as background.
        head=quote.split('\n',1)[0]
        selectors=[{'text':m.group(),'role':'instruction_selector'}for m in PROVISION.finditer(head)]
        instructions.append({'start':start,'end':end,'quote':quote,'selectors':selectors,
            'meaning':'Navrhuje se změna vyjádřená touto novelizační instrukcí; nejde o potvrzení přijetí.'})
    patterns={
        'obligation':r'\bpovinn\w*|\bmusí\b',
        'prohibition':r'\bnesmí\b|\bzakaz\w*',
        'permission':r'\bmůže\b|\boprávn\w*',
        'right':r'\bnárok\w*|\bpřísluší\b',
        'condition_or_exception':r'\bpokud\b|\bjestliže\b|\bnení povinen\b|\bnevztahuje\b|\bnepoužije\b|\bs výjimkou\b',
        'amount_or_budget':r'\bčástk\w*|\bvýdaj\w*|\bKč\b'}
    statements=[]
    for m in re.finditer(r'(?m)^.*\S.*$',normative):
        start=m.start()+len(m[0])-len(m[0].lstrip());quote=m[0].strip()
        if not any(a<=start<b for a,b in spans):continue
        kinds=[kind for kind,pattern in patterns.items()if re.search(pattern,quote,re.I)]
        if kinds:statements.append({'start':start,'end':start+len(quote),'quote':quote,'kinds':kinds,
            'meaning_basis':'literal_proposed_wording; conditions and negations retained'})
    subjects=[]
    actor=re.compile(r'\bobec\b|\břidič(?:e|i|ů|ům|em)?\s+taxislužby\b|\bzaměstnavatel(?:e|é|ů|ům|em|i)?\b|\bzaměstnanec\b|\bprarodič(?:e|ů|ům|em|i)?\b|\brodič(?:e|ů|ům|em|i)?\b|\bpoplatník(?:a|ovi|em|y|ů|ům)?\b|\borgán\s+veřejné\s+moci\b|\bpenzijní\s+společnost\b|\bprovozovatel\s+kolektivního\s+systému',re.I)
    for q in statements:
        for m in actor.finditer(q['quote']):
            if not any(s['text'].casefold()==m[0].casefold()for s in subjects):
                subjects.append({'text':m[0],'start':q['start']+m.start(),'end':q['start']+m.end(),'role':'explicitly_mentioned_in_normative_statement'})
    replacements=[]
    replacement=re.compile(r'(?:slova|slovo|částka|číslo)\s*„([^“]+)“\s+(?:se\s+)?nahraz\w*\s+(?:slovy|slovem|částkou|číslem)\s*„([^“]+)“',re.I)
    for m in replacement.finditer(normative):
        replacements.append({'before':m[1],'after':m[2],'start':m.start(),'end':m.end(),'quote':m[0],'basis':'explicit_replacement_in_proposal_not_independent_bill_diff'})
    issues=[]
    if not instructions:issues.append('novelizační_instrukce_neoddělena')
    if re.search(r'(?im)^\s*varianta\s*\d',normative):issues.append('alternativy_nelze_sloučit_do_jediné_změny')
    if not rationale:issues.append('samostatné_odůvodnění_neodděleno')
    # No generic actor or monetary impact is generated from a sector keyword.
    verified=[o for o in outcomes or []if o.get('link_state')=='verified'and o.get('evidence')]
    labels={'obligation':'Navrhovaná povinnost','prohibition':'Navrhované omezení nebo zákaz','permission':'Navrhované oprávnění nebo zmocnění','right':'Navrhovaný nárok','condition_or_exception':'Podmínka nebo výjimka – nelze ji vypustit','amount_or_budget':'Navrhovaná částka nebo rozpočtový ukazatel'}
    observations=[{'meaning':'; '.join(labels[k]for k in q['kinds'])+': '+q['quote'],'start':q['start'],'end':q['end'],'quote':q['quote'],'condition':'Pouze navrhované znění; účinek závisí na přijetí a dalších podmínkách citace.'}for q in statements]
    specific=next((q for q in instructions if any(s['text'].startswith('§')or s['text'].lower().startswith('kapitole')for s in q['selectors'])),instructions[0]if instructions else None)
    return {'version':LEGAL_VERSION,'state':'evidence_checked'if instructions else 'review_required',
        'document_version_id':version_id,'content_sha256':content_sha256,
        'text_sha256':hashlib.sha256(text.encode('utf8')).hexdigest(),
        'source_url':url,'summary':amendment_summary(text,url,version_id),
        'proposed_instructions':instructions,'normative_statements':statements,
        'proposed_changes':specific['quote']if specific else None,
        'original_bill_comparison':{'state':'explicit_source_replacements_only'if replacements else 'unverified','replacements':replacements,'reason':'Samostatná aktuální verze původního návrhu nebyla k této interpretaci ověřena; výslovné záměny ve zdroji nejsou úplný nezávislý diff.'},
        'affected_subjects':{'state':'explicit_source_subjects'if subjects else 'source_context_required','subjects':subjects,'reason':'Uvedeny pouze doslovně doložené subjekty; skutečný rozsah určuje kontext ustanovení, nikoli tematická shoda.'},
        'practical_regulatory_significance':{'state':'conditional_on_adoption','observations':observations,'reason':'Níže jsou konkrétní navržené povinnosti, oprávnění, částky a podmínky. Úplný širší dopad bez dalšího kontextu není ověřen.'},
        'process_status':{'state':'verified_individual_outcomes'if verified else 'unverified','outcomes':verified,'not_proof_of_current_enacted_law':True,'snapshot_not_authority_for_current_status':True},
        'reused_source_extract':{'version':source_extract.get('version'),'state':source_extract.get('state')}if source_extract else None,
        'review_reasons':issues,'limitations':{'exhaustive_legal_opinion':False,'proposal_is_not_enacted_law':True,'original_bill_comparison_verified':False,'financial_effect_calculated':False}}


def explicit_nonvote(text,mapping,url):
    """Actual present-tense non-vote statements only; conditional rules stay rules."""
    rows=[]
    for sentence in re.split(r'(?<=[.!?])\s+',clean(text)):
        if re.search(r'při\s+(?:přijetí|schválení)|pokud|jestli|bude',sentence,re.I):continue
        absent=re.fullmatch(r'[Oo]\s+(?:návrhu\s+)?('+LABEL+r')\s+(?:nebylo hlasováno|se nehlasovalo)[.!]?',sentence)
        if absent:
            identity=mapping.get(re.sub(r'[\s.]','',absent[1]))
            if identity:rows.append({**identity,'state':'not_voted','source_url':url,'position_quote':sentence})
            continue
        m=re.search(r'\b('+LABEL+r')\s+(?:je|byl)\s+(nehlasovatelný|stažen|vzat zpět)',sentence)
        if not m:continue
        label=re.sub(r'[\s.]','',m[1]);identity=mapping.get(label)
        if identity:rows.append({**identity,'state':'unvotable' if m[2]=='nehlasovatelný' else 'withdrawn',
                               'source_url':url,'position_quote':sentence})
    return rows


def dependency_outcomes(text,mapping,verified_votes,*,procedure_approved=False):
    """Evaluate only explicit conditions in a demonstrably approved procedure.

    A committee's proposed order alone is not an approved plenary procedure.
    Unknown, conflicting or repeated votes never satisfy a dependency.
    """
    if not procedure_approved:return []
    adopted={}
    for vote in verified_votes:
        meta=vote['metadata']
        if meta.get('amendment_link_state')!='verified' or meta.get('outcome')!='adopted':continue
        for item in meta.get('amendment_links',[]):adopted[item['label']]=vote['id']
    rows=[]
    for m in re.finditer(r'při\s+(?:schválení|přijetí)\s+('+LABEL+r')\s+je\s+('+LABEL+r')\s+nehlasovatelný',clean(text)):
        trigger,target=(re.sub(r'[\s.]','',m[i]) for i in (1,2))
        if trigger in adopted and target in mapping:
            rows.append({**mapping[target],'state':'unvotable','dependency_label':trigger,
                         'dependency_event_id':adopted[trigger],'position_quote':m[0]})
    return rows
