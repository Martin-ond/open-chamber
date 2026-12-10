"""PN-specific voting evidence inside existing canonical metadata; no new model."""
import re
from urllib.parse import urlsplit,parse_qs

# An explicit transition to the next PN is also a live subject announcement.
# Keep it narrow: a conditional/discussion mention is not a voting subject.
ANNOUNCEMENT = r'\b(?:hlasujeme|budeme hlasovat)\b|(?:^|(?<=[.!?:]))\s*(?:proto\s+)?nyní přejdeme k pozměňovacímu návrhu\b'

def verify_vote_proof(meta,proof,response_url):
    query={k.lower():v for k,v in parse_qs(urlsplit(response_url).query).items()}
    if meta.get('official_id')!='vote:'+query.get('g',[''])[0]:
        raise ValueError('Global vote identity conflict')
    if any(meta.get(k)!=proof[k] for k in ('vote_no','yes','no','outcome')):
        raise ValueError('Transcript and official vote result conflict')
    if meta.get('meeting_no') is not None and meta['meeting_no']!=proof['meeting_no']:
        raise ValueError('Transcript and official vote meeting conflict')

def announcement_context(paragraphs):
    parts=[p for p in paragraphs if p.strip()]
    starts=[i for i,p in enumerate(parts) if re.search(ANNOUNCEMENT,p,re.I)]
    if not starts:return ''
    tail=parts[starts[-1]:]
    if len(tail)>6 or len(' '.join(tail))>1800:return ''
    marker=list(re.finditer(ANNOUNCEMENT,tail[0],re.I))[-1]
    return ' '.join([tail[0][marker.start():]]+tail[1:])

def direct_sd_sequence(paragraphs,known_sd,url):
    """Last explicit announcement, <=6 nonempty paragraphs / 1800 characters.

    Votes reset the caller's context. A later different subject supersedes the
    prior announcement. Opinions and short chair instructions may intervene.
    """
    parts=[p for p in paragraphs if p.strip()]
    starts=[i for i,p in enumerate(parts) if re.search(ANNOUNCEMENT,p,re.I)]
    if not starts:return []
    i=starts[-1];tail=parts[i:];subject=tail[0]
    if len(tail)>6 or len(' '.join(tail))>1800:return []
    marker=list(re.finditer(ANNOUNCEMENT,subject,re.I))[-1]
    subject=subject[marker.start():]
    if not re.search(r'pozměňovac\w*\s+návrh|\bPN\b',subject,re.I):return []
    ids=re.findall(r'(?:sněmovní\w*\s+dokument\w*|\bSD|\bPN)\s*(\d+)\b',subject,re.I)
    if not ids or any(x not in known_sd for x in ids):return []
    ids=list(dict.fromkeys(ids));group=len(ids)>1
    if group and not re.search(r'společně|společné hlasování|jako celek',subject,re.I):return []
    if re.search(r'pokud|při přijetí|jestli|zmatečn|námitk|opakovan',subject,re.I):return []
    return [{'sd_no':sd,'label':'SD '+sd,'procedure_step':'SD '+sd,
             'identity_quote':subject,'subject_quote':subject,'source_url':url,
             'group_vote':group,'scope_kind':'explicit_sd_announcement',
             'sequence_paragraphs':len(tail),'sequence_characters':len(' '.join(tail))} for sd in ids]

def procedure_sd_sequence(paragraphs,procedures):
    """Explicit '(dokument) SD' must agree with a dated same-case procedure.

    Only an undivided single PN immediately followed by opening the vote is
    supported. Exceptions, dependent/non-votable proposals and variants stay
    unresolved; neither vote order nor a familiar label establishes identity.
    """
    from amendment_interpretation import PROCEDURE_LABEL
    parts=[p for p in paragraphs if p.strip()]
    if len(parts)<2 or len(parts)>6 or len(' '.join(parts))>1800:return []
    pattern=r'pozměňovací návrh\s+('+PROCEDURE_LABEL+r'),\s*\(dokument\)\s*(\d+)\b'
    candidates=[(i,m) for i,p in enumerate(parts) for m in re.finditer(pattern,p)]
    if len(candidates)!=1:return []
    index,match=candidates[0]
    subject=parts[index];chair=' '.join(parts[index+1:])
    if not re.search(r'\bzahaju(?:ji|ju) hlasování\b',chair,re.I):return []
    if re.search(r'návrh|tisku|hlasujeme|budeme hlasovat|\bSD\b|dokument|námitk|zmatečn|opakovan',chair,re.I):return []
    if re.search(r'pokud|jestli|vyjma|výjim|nehlasovateln|varianta|varianty|\bčást|\bpouze\b|\bjen\b',subject,re.I):return []
    label=re.sub(r'[\s.]','',match[1])
    identity=procedures.get(label)
    if not identity or identity['sd_no']!=match[2]:return []
    # A second proposal in the same announcement is not an implicit group vote.
    if len(re.findall(r'pozměňovací návrh',subject))!=1:return []
    return [{**identity,'procedure_step':label,'subject_quote':subject,
             'group_vote':False,'scope_kind':'procedure_and_explicit_sd_announcement'}]


def suitability(event,sd=None):
    meta=event.get('metadata',{});stored=meta.get('voting_suitability',{})
    if stored.get('state')=='SOURCE_UNAVAILABLE':return 'SOURCE_UNAVAILABLE'
    text=meta.get('summary','')+' '+meta.get('evidence',{}).get('quote','')
    if re.search(r'zmatečn|hlasování.{0,30}zrušen',text,re.I):return 'CONFUSED / INVALIDATED'
    if meta.get('outcome')=='review_required':return 'REVIEW_REQUIRED'
    links=[l for l in meta.get('amendment_links',[]) if sd is None or str(l.get('sd_no'))==str(sd)]
    if links and meta.get('amendment_link_state')=='verified' and meta.get('vote_result') and meta.get('outcome') in {'adopted','rejected'}:
        return 'VALID_FOR_PN_RESULT'
    if links:return 'REVIEW_REQUIRED'
    if re.search(r'slouč\w*\s+(?:obecnou\s+)?rozprav|sloučení rozpravy|změn\w* zpravodaje|zkrácení.{0,30}lhůt|přikázání|garanční výbor.{0,40}nezabýval|návrh zákona schvál',text,re.I):
        return 'PROCEDURAL_ONLY'
    return 'INSUFFICIENT_SCOPE'

def pn_event_scope(event,sd):
    """An event on the same print is not a PN dependency. No text proximity."""
    meta=event.get('metadata',{});state=suitability(event,sd)
    links=[l for l in meta.get('amendment_links',[]) if str(l.get('sd_no'))==str(sd)
           and l.get('source_url') and (l.get('identity_quote') or l.get('subject_quote'))]
    return links if links and state not in {'PROCEDURAL_ONLY','CONFUSED / INVALIDATED'} else []
