"""Select official document content and reject navigation links before ingestion."""
import re
from urllib.parse import urljoin, urlparse, urldefrag
from bs4 import BeautifulSoup

NOISE = re.compile(r'^(?:česky|english|nahoru|přejít na .+|hlavní menu|navigace sekce)$', re.I)


def content_root(html):
    soup = BeautifulSoup(html, 'html.parser')
    root = soup.select_one('#main-content') or soup.find('main') or soup.body or soup
    for node in root.select('nav, header, footer, script, style, .breadcrumb, .breadcrumbs, .media-links .no-screen'):
        node.decompose()
    return root


def document_links(html, base):
    out = {}
    for a in content_root(html).find_all('a', href=True):
        title = a.get_text(' ', strip=True)
        if NOISE.fullmatch(title) or a['href'].startswith('#'):
            continue
        url = urldefrag(urljoin(base, a['href']))[0]
        parsed = urlparse(url)
        if parsed.hostname not in {'www.psp.cz', 'public.psp.cz', 'psp.cz'}:
            continue
        if url == urldefrag(base)[0]:
            continue
        if not (parsed.path.lower().endswith(('.pdf', '.docx', '.doc', '/orig2.sqw', '/text2.sqw', '/tiskt.sqw'))):
            continue
        parent = a.find_parent(['li', 'tr', 'p']) or a
        context = parent.get_text(' ', strip=True)
        out[url] = (title or context[:220], url, context)
    return list(out.values())
