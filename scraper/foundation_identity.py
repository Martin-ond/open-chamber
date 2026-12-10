"""New PSP identities only; never rewrite legacy IDs or infer equivalence by title.

URL normalization is deliberately narrow. Original URLs live on source references.
Distinct official IDs may only be joined by an explicit, source-backed relation.
"""
import hashlib
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def _number(value):
    value = str(value)
    if not re.fullmatch(r'[0-9]+', value) or int(value) <= 0:
        raise ValueError('Expected positive official number')
    return str(int(value))


def case_id(period, print_no):
    text=str(print_no)
    eu=text.endswith('-E')
    number=_number(text[:-2] if eu else text)
    return f'psp:{_number(period)}:print:{number}{"-E" if eu else ""}'


def document_id(period, print_no, suffix):
    # Keep source spelling of alphabetic suffixes: do not collapse Z/Z1 or 1/1a.
    suffix = str(suffix).strip()
    if not re.fullmatch(r'(?:[0-9]+[A-Za-z]*|[A-Za-z]+[0-9]*)', suffix):
        raise ValueError('Invalid full print suffix')
    return f'{case_id(period, print_no)}:document:{suffix}'


def amendment_id(period, sd_no):
    return f'psp:{_number(period)}:sd:{_number(sd_no)}'


def history_event_id(period, official_history_id):
    return f'psp:{_number(period)}:history:{_number(official_history_id)}'


def vote_id(period, official_vote_id):
    return f'psp:{_number(period)}:vote:{_number(official_vote_id)}'


def stable_key(namespace, *parts):
    if not namespace or not parts or any(p is None or str(p) == '' for p in parts):
        raise ValueError('Identity requires nonempty components')
    encoded = json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode('utf8')
    return namespace + ':' + hashlib.sha256(encoded).hexdigest()


def canonical_source_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {'http', 'https'} or parsed.hostname not in {'www.psp.cz', 'public.psp.cz', 'psp.cz'}:
        raise ValueError('Expected official PSP source URL')
    if parsed.username or parsed.password or parsed.port:
        raise ValueError('Credentials and custom ports are not source identities')
    # Hostnames are NOT merged: equivalence between hosts needs source evidence.
    # Preserve fragments: they can identify a specific debate on the same page.
    query = parse_qsl(parsed.query, keep_blank_values=True)
    if parsed.path.lower().endswith('.sqw'):
        query = [(key.lower(), value) for key, value in query]
        keys = [key for key, _ in query]
        if len(keys) != len(set(keys)):
            raise ValueError('Ambiguous repeated PSP query parameter')
        query.sort()
    return urlunsplit((parsed.scheme, parsed.hostname, parsed.path, urlencode(query), parsed.fragment))


def source_reference_id(source_type, url):
    return stable_key('psp:source', source_type, canonical_source_url(url))


def document_version_id(document, media_type, content_sha256):
    if not re.fullmatch(r'[0-9a-f]{64}', content_sha256):
        raise ValueError('Expected lowercase SHA-256')
    return stable_key('psp:document-version', document, media_type, content_sha256)
