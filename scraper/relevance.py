"""Deterministic substantive relevance; urgency is not part of the score."""
import json
import re
from functools import lru_cache
from pathlib import Path

VERSION=json.loads((Path(__file__).parents[1]/'config/thematic-topics.json').read_text(encoding='utf-8'))['version'] + '/cs-phrases-3'


# Bounded inflections of whole words in multiword topics, not fuzzy stems or
# synonyms. Unlisted words retain the existing configured matching semantics.
_NOUN_FORMS = (
    ('práce', 'práci', 'prací', 'pracím', 'pracích', 'pracemi'),
    ('inteligence', 'inteligenci', 'inteligencí'),
    ('zákoník', 'zákoníku', 'zákoníkem', 'zákoníky', 'zákoníků'),
    ('euro', 'eura', 'euru', 'eurem', 'eur', 'eurům', 'eurech', 'eury'),
    ('místo', 'místa', 'místu', 'místě', 'místem', 'míst', 'místům', 'místech', 'místy'),
    ('právo', 'práva', 'právu', 'právem', 'práv', 'právům', 'právech', 'právy'),
    ('trh', 'trhu', 'trhem', 'trhy', 'trhů', 'trhům', 'trzích'),
    ('systém', 'systému', 'systémem', 'systémy', 'systémů', 'systémům', 'systémech'),
    ('tržiště', 'tržišti', 'tržištěm', 'tržišť', 'tržištím', 'tržištích'),
    ('nápoj', 'nápoje', 'nápoji', 'nápojem', 'nápojů', 'nápojům', 'nápojích', 'nápoji'),
)


@lru_cache(maxsize=512)
def _keyword_pattern(keyword, word_start, inflect):
    words = keyword.casefold().split()
    if not words:
        return re.compile(r'(?!)')
    if len(words) == 1 or not inflect:
        k = ' '.join(words)
        return re.compile((r'(?<!\w)' if word_start or len(k) <= 3 else '') +
                          re.escape(k) + (r'(?!\w)' if len(k) <= 3 else ''), re.I)
    parts = []
    for i, word in enumerate(words):
        forms = next((forms for forms in _NOUN_FORMS if word in forms), None)
        if forms:
            part = '(?:' + '|'.join(map(re.escape, forms)) + r')(?!\w)'
        elif len(word) > 3 and word.endswith(('ý', 'á', 'é')):
            part = re.escape(word[:-1]) + r'(?:ý|á|é|ého|ému|ém|ým|ou|ých|ými|í)(?!\w)'
        elif len(word) > 3 and word.endswith('ní'):
            part = re.escape(word[:-1]) + r'(?:í|ího|ímu|ím|ích|ími)(?!\w)'
        else:
            part = re.escape(word) + (r'(?!\w)' if i < len(words)-1 or len(word) <= 3 else '')
        parts.append(part)
    # All tokens must belong to the same adjacent phrase. Never combine terms
    # from different agenda items, sources, or separated sentences.
    return re.compile(r'(?<!\w)' + r'\s+'.join(parts), re.I)


def keyword_search(text, keyword, *, word_start=False, inflect=True):
    return _keyword_pattern(keyword or '', word_start, inflect).search(text or '')


def keyword_match(text,keyword, *, inflect=True):
    return bool(keyword_search(text, keyword, inflect=inflect))


def direct_context(text, term, topic, *, match=keyword_match):
    """A guarded hit needs a separate sector anchor, never its own substring."""
    if term not in topic.get('context_required_direct', []):
        return True
    hits=list(_keyword_pattern(term, True, True).finditer(text or ''))
    for context in topic.get('context', []):
        if not match(text, context):
            continue
        for anchor in _keyword_pattern(context, True, False).finditer(text or ''):
            if all(anchor.end() <= hit.start() or anchor.start() >= hit.end() for hit in hits):
                return True
    return False


def procedural(title):
    t=' '.join((title or '').casefold().split())
    return t in {'různé','závěr','ukončení'} or any(t.startswith(x) for x in ('místo:','schválení programu','schválení pořadu','zahájení','přestávka','volba ověřovatel','organizační záležitosti'))


def score(text,rule,*,match=keyword_match):
    strong=list(dict.fromkeys(x.casefold() for x in rule.get('strong_keywords') or [] if match(text,x)))
    hits=list(dict.fromkeys(x.casefold() for x in rule.get('keywords') or [] if match(text,x)))
    value=9 if strong else 6 if len(hits)>=2 else 3 if hits else 0
    return value,('high' if value==9 else 'medium' if value==6 else 'low' if value else 'none'), (f"Tematické pravidlo: {', '.join((strong or hits)[:4])} [{VERSION}]" if value else None)


def print_key(row,institution=None):
    return (institution or row.get('institution') or 'PSP',int(row.get('period') or 10),str(row.get('print_no') or ''))
