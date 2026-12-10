"""Classify invitation structure before interpreting ordinal numbers as agenda IDs."""
import re

HEADING = re.compile(r'^(?:(?:návrh|navržený)\s+)?(?:program(?:u)?|pořad(?:u)?)(?:\s+(?:jednání|schůze))?\s*:?\s*\d{0,2}$', re.I)


def metadata_kind(text):
    value = re.sub(r'\s+', ' ', text or '').strip()
    if re.fullmatch(r'(?:\d{1,2}\.\s*)?volební\s+období', value, re.I):return 'term'
    if re.fullmatch(r'(?:na\s+)?\d{1,3}\.\s*schůz[ei](?:\s+.+)?', value, re.I):return 'meeting'
    if re.fullmatch(r'(?:19|20)\d{2}|\d{1,2}\.\s*\d{1,2}\.\s*\d{4}', value):return 'date'
    if re.match(r'^(?:kter[áéý]\s+se\s+kon|místo\s+konání\s*:|datum\s*:|v\s+místnosti\b)', value, re.I):return 'place_date'
    if re.fullmatch(r'pozvánka|poslanecká sněmovna(?: parlamentu (?:čr|české republiky))?|(?:organizačního|rozpočtového|hospodářského) výboru,?', value, re.I) or HEADING.fullmatch(value):return 'heading'
    return None
