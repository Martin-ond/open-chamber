"""Local, bounded converters. No network and no paid extraction service."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import os
import time


def legacy_word(data):
    converter=shutil.which('antiword')
    if not converter:
        raise RuntimeError('antiword_not_available')
    with tempfile.TemporaryDirectory() as directory:
        path=Path(directory)/'document.doc'
        path.write_bytes(data)
        result=subprocess.run([converter,str(path)],capture_output=True,check=True,timeout=20)
        return result.stdout.decode('utf8','replace')


def page_ocr(data,page):
    # The worker persists the page reservation and result. The legacy helper
    # adds a hash cache as a second safeguard and checks local time/page budgets.
    from documents import ocr_page
    return ocr_page(data,page)


def ocr_available():
    return bool(shutil.which('pdftoppm') and shutil.which('tesseract'))


def check_ocr_budget():
    import documents,runtime
    if documents._ocr_pages>=int(os.getenv('MAX_OCR_PAGES','12')):
        raise TimeoutError('OCR page budget exhausted before reservation')
    if time.monotonic()-runtime._started>int(os.getenv('MAX_SYNC_SECONDS',str(runtime.DEFAULT_SYNC_SECONDS)))-45:
        raise TimeoutError('OCR time budget exhausted before reservation')


page_ocr.check_budget=check_ocr_budget
