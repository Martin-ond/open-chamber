"""One source-grounded sector assessment per entity.

The legal reader owns legal conclusions. This deterministic screening reuses
its operative-unit/attribution gates and retains review rather than inventing
effects. Official source text, including company names, is never redacted.
"""
from __future__ import annotations
import hashlib
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from pn_relevance import digest, topic_evidence, normative_units, sections, alert_rows, sync as sync_pn

TAXONOMY=json.loads((Path(__file__).parents[1]/'config/thematic-topics.json').read_text(encoding='utf8'))
VERSION='thematic-1/'+TAXONOMY['version']+'/pn-normative-6/'+digest(TAXONOMY)[:12]
MODEL='thematic-v1'
PROTECTED_VERSIONS=frozenset(json.loads((Path(__file__).parents[1]/'config/protected-analytical-versions.json').read_text(encoding='utf8'))['versions'])
RANK={'direct':3,'potential':2,'thematic':1,'none':0,'unverified':-1}


def _unique(areas):
    # Same topic may have several retained sector-rule variants. Do not count
    # shared sector coverage as multiple entities or strengthen weak evidence.
    best={}
    for area in areas:
        key=(area['topic'],area.get('evidence'),area.get('provision'))
        if key not in best:best[key]=area
        else:
            proofs={digest(p):p for p in best[key].get('source_versions',[])+area.get('source_versions',[])}
            if RANK[area['kind']]>RANK[best[key]['kind']]:best[key]=area
            best[key]={**best[key],'source_versions':list(proofs.values())}
    return sorted(best.values(),key=lambda a:(-RANK[a['kind']],a['topic'],a.get('evidence') or ''))


def evaluate(text, proofs, *, fresh, parent=None):
    from pn_relevance import official
    valid=bool(fresh and text and text.strip() and proofs and all(
        p.get('id') and re.fullmatch('[a-f0-9]{64}',p.get('sha256') or '') and official(p.get('url')) for p in proofs))
    result={'model':MODEL,'version':VERSION,'state':'UNVERIFIED','regulatory_level':'unverified',
        'areas':[],'source_versions':proofs,'text_sha256':hashlib.sha256((text or '').encode()).hexdigest(),
        'material_hash':digest(sections(text or '')[0]),'parent':parent or {'state':'UNVERIFIED'},'unexpected':False,
        'reason':'Chybějící text, neověřená aktuálnost nebo neúplná provenience.'}
    if not valid:return result
    from foundation_worker import HELD_INTERPRETATION_VERSIONS
    if any(p['id'] in (PROTECTED_VERSIONS|HELD_INTERPRETATION_VERSIONS) for p in proofs):
        result['reason']='Zdrojová verze podléhá HOLD/STOP; automatické hodnocení není přípustné.'
        return result
    for rule in TAXONOMY['topics']:
        item=topic_evidence(text,proofs,rule)
        if item:
            item={**item,'kind':{'DIRECT':'direct','POTENTIAL':'potential','LOW':'thematic'}[item['state']]}
            item.pop('score',None)
            result['areas'].append(item)
    result['areas']=_unique(result['areas'])
    units=normative_units(text)
    level=max((a['kind'] for a in result['areas']),key=lambda k:RANK[k],default='none')
    if not units:level='unverified'
    result['regulatory_level']=level
    result['state']='HIGH' if level=='direct' else 'REVIEW_REQUIRED' if level in ('potential','unverified') else 'NO_MATCH'
    result['reason']=result['areas'][0]['reason'] if result['areas'] else (
        'Normativní změnu nelze bezpečně oddělit; nutný přezkum.' if not units else
        'V doloženém normativním textu nebyla zjištěna shoda s tematickou taxonomií.')
    return result


def context_fingerprint(blocks, complete, *, calendar=False):
    return digest([VERSION, 'calendar-context-1', complete, blocks] if calendar else [VERSION, complete, blocks])


@lru_cache(maxsize=64)
def _calendar_topic_phrases(topic):
    phrases=[phrase for phrase in re.split(r',\s*|\s+a\s+',topic.casefold()) if len(phrase.split())>1]
    return phrases+[form+phrase[len('ochrana'):] for phrase in phrases if phrase.startswith('ochrana ')
                    for form in ('ochrany','ochranu','ochraně','ochranou')]


def evaluate_context(blocks, *, complete, calendar=False):
    """Calendar/title evidence is a lead, never proof of a direct legal effect.

    Never join keywords from unrelated agenda items to manufacture context.
    """
    from relevance import keyword_search, direct_context
    areas=[];sources=[]
    for block in blocks:
        text=block.get('text') or ''
        if not text or not block.get('url'):continue
        proof={'id':block.get('id'),'url':block['url'],'sha256':block.get('content_hash') or hashlib.sha256(text.encode()).hexdigest()}
        sources.append(proof)
        for rule in TAXONOMY['topics']:
            if calendar:
                # Calendar text establishes a topic, never a legal effect.
                hit=next((match for t in _calendar_topic_phrases(rule['topic'])
                          if (match:=keyword_search(text,t,word_start=True))),None)
                if hit is None:
                    for term in rule['direct']:
                        match=keyword_search(text,term,word_start=True)
                        if not match or not direct_context(text,term,rule):continue
                        if len(term.split())>1 or any(
                                (anchor:=keyword_search(text,t,word_start=True)) and
                                (anchor.end()<=match.start() or match.end()<=anchor.start())
                                for t in rule.get('context',[])):
                            hit=match
                            break
                if hit is None:continue
                kind='thematic'
            else:
                terms=[t for t in rule['direct'] if keyword_search(text,t,word_start=True)]
                hints=[t for t in rule.get('signals',[]) if keyword_search(text,t,word_start=True)]
                context=[t for t in rule.get('context',[]) if keyword_search(text,t,word_start=True)]
                if not terms and not hints:continue
                kind='potential' if any(direct_context(text,t,rule) for t in terms) or hints and context else 'thematic'
                hit=keyword_search(text,(terms or hints)[0],word_start=True)
            evidence=text[max(0,hit.start()-80):hit.end()+180].strip()
            areas.append({'topic':rule['topic'],'kind':kind,'evidence':evidence,'basis':block.get('basis','official_context'),
                'reason':rule['topic']+': '+evidence+' — tematický podklad, nikoli potvrzení právního účinku.',
                'source_versions':[proof]})
    areas=_unique(areas)
    level=max((a['kind'] for a in areas),key=lambda k:RANK[k],default='none') if complete and sources else 'unverified'
    return {'model':MODEL,'version':VERSION,'state':'REVIEW_REQUIRED' if level in ('potential','unverified') else 'NO_MATCH',
        'regulatory_level':level,'areas':areas,'source_versions':sources,
        'reason':areas[0]['reason'] if areas else 'Bez doložené tematické shody.' if level=='none' else 'Chybí úplný zdrojový podklad.',
        'input_hash':context_fingerprint(blocks,complete,calendar=calendar)}


def build_alerts(pn, assessment, previous=(), *, now=None):
    prior=[{**r,'id':r['id'].replace(':thematic-assessment',':relevance-assessment').replace(':thematic-relevant:',':relevant:').replace(':thematic-review:',':review:')} for r in previous]
    assessment={**assessment,'model':MODEL,'regulatory_level':assessment.get('regulatory_level','unverified')}
    rows=alert_rows(pn,assessment,prior,now=now)
    for row in rows:
        # Keep the existing thematic identities and phase history.
        row['id']=row['id'].replace(':relevance-assessment',':thematic-assessment').replace(':relevant:',':thematic-relevant:').replace(':review:',':thematic-review:')
        row['change_key']=row['id']
        row['metadata']['relevance_model']=MODEL
        level=assessment['regulatory_level']
        row['relevance_score']={'direct':9,'potential':6,'thematic':2,'none':0}.get(level)
        row['relevance_level']={'direct':'high','potential':'medium','thematic':'low','none':'none'}.get(level)
    return rows


def assessment_record(kind,identity,assessment,source,previous=None):
    previous=previous or {};now=datetime.now(timezone.utc).isoformat()
    level=assessment['regulatory_level'];value={'direct':9,'potential':6,'thematic':2,'none':0}.get(level)
    return {'id':kind+':'+identity+':thematic-assessment','change_key':kind+':'+identity+':thematic-assessment',
        'alert_type':'thematic_assessment','entity_type':kind,'entity_id':identity,'event_id':source.get('event_id'),
        'print_no':source.get('print_no'),'institution':source.get('institution','PSP'),'period':source.get('period',10),
        'title':source.get('title') or 'Tematické hodnocení','summary':assessment['reason'],
        'source_url':source.get('source_url') or source.get('document_url'),
        'occurred_at':source.get('occurred_at') or source.get('submitted_at'),
        'detected_at':previous.get('detected_at') or now,'first_detected_at':previous.get('first_detected_at') or now,
        'status':'active','relevance_score':value,
        'relevance_level':{'direct':'high','potential':'medium','thematic':'low','none':'none'}.get(level),
        'metadata':{'relevance_model':MODEL,'thematic_relevance':assessment,
            'input_hash':assessment.get('input_hash') or digest([VERSION,assessment]),'checked_at':now}}
