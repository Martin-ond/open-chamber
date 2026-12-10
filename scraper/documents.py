"""Hash-cached document extraction; unsupported formats remain unknown."""
import hashlib
import csv
import os
import re
import shutil
import subprocess
import tempfile
from io import BytesIO, StringIO
from pathlib import Path

from bs4 import BeautifulSoup
from docx import Document
from pypdf import PdfReader
from runtime import memo, source_get

VERSION = 'documents-7'
_ocr_pages=0
_info={}


def document_info(url):
    return _info.get(url,{})


def ocr_page(data,number):
    """Local OCR, with cached pages so a later bounded run can resume a long scan."""
    def read():
        global _ocr_pages
        import time,runtime
        if _ocr_pages>=int(os.getenv('MAX_OCR_PAGES','12')):
            raise ValueError('OCR page budget reached; remaining pages will retry')
        if time.monotonic()-runtime._started>int(os.getenv('MAX_SYNC_SECONDS',str(runtime.DEFAULT_SYNC_SECONDS)))-40:
            raise ValueError('OCR time budget reached')
        rasterizer=shutil.which('pdftoppm');ocr=shutil.which('tesseract')
        if not rasterizer or not ocr:raise ValueError('Scanned PDF requires Poppler and Tesseract')
        _ocr_pages+=1
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'source.pdf';path.write_bytes(data)
            prefix=Path(folder)/'page'
            subprocess.run([rasterizer,'-f',str(number),'-l',str(number),'-singlefile','-r','180','-scale-to','2400','-gray','-png',str(path),str(prefix)],check=True,capture_output=True,timeout=20)
            result=subprocess.run([ocr,str(prefix)+'.png','stdout','-l','ces+eng','--psm','3','tsv'],check=True,capture_output=True,timeout=20)
            words=list(csv.DictReader(StringIO(result.stdout.decode('utf8')),delimiter='\t'))
            words=[w for w in words if w.get('text','').strip() and float(w.get('conf',-1))>=0]
            if not words:return ''
            if sum(float(w['conf']) for w in words)/len(words)<70:
                raise ValueError('OCR confidence too low; preserve unknown document')
            lines={}
            for word in words:
                identity=tuple(word[k] for k in ('block_num','par_num','line_num'))
                lines.setdefault(identity,[]).append(word['text'])
            return '\n'.join(' '.join(line) for line in lines.values())
    return memo('ocr-1:'+hashlib.sha256(data).hexdigest()+':'+str(number),read)


def document_lines(url, *, preserve_layout=False):
    response = source_get(url)
    data = response.content

    def parse():
        method='text'
        if data.startswith(b'%PDF'):
            texts=[]
            for number,page in enumerate(PdfReader(BytesIO(data)).pages,1):
                text=page.extract_text(extraction_mode='layout') if preserve_layout else page.extract_text()
                text=text or ''
                if len(text.strip())<40 and len(page.images):
                    text=ocr_page(data,number);method='ocr'
                texts.append(text)
            text='\n'.join(texts)
        elif data.startswith(b'PK'):
            doc = Document(BytesIO(data))
            from docx_text import lines as word_lines
            text = '\n'.join(word_lines(doc))
        elif data.startswith(bytes.fromhex('d0cf11e0')):
            # Optional local system tool; no paid conversion service or shell interpolation.
            converter = shutil.which('antiword')
            if not converter:
                raise ValueError('Legacy DOC requires antiword; source preserved for retry')
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'document.doc'
                path.write_bytes(data)
                text = subprocess.run([converter, str(path)], check=True, capture_output=True, timeout=20).stdout.decode('utf-8', 'replace')
        elif 'html' in response.headers.get('Content-Type', '').lower():
            from source_html import content_root
            main = content_root(response.text)
            for node in main.find_all(['nav', 'header', 'footer', 'script', 'style']): node.decompose()
            text = main.get_text('\n', strip=True)
        else:
            raise ValueError('Unsupported document format; source preserved for retry')
        lines = [re.sub(r'\s+', ' ', line).strip() for line in text.splitlines() if line.strip()]
        if len(' '.join(lines)) < 40:
            raise ValueError('Document has no usable text; requires another extraction method')
        return {'lines':lines,'method':method}

    result=memo(VERSION + (':layout:' if preserve_layout else ':') + hashlib.sha256(data).hexdigest(), parse)
    _info[url]={'method':result['method']}
    return result['lines']


def document_text(url):
    return ' '.join(document_lines(url))
