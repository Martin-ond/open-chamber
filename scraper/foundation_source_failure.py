"""Classify public-source failures without hiding parser/DB/integrity errors."""
import requests
from runtime import SourceRejected, SourceUnavailable


def expected_source_failure(exc):
    return isinstance(exc, (requests.Timeout, requests.ConnectionError, requests.HTTPError,
        requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError,
        SourceRejected, SourceUnavailable)) or (
        type(exc) is RuntimeError and str(exc) in {
            'Source request/time budget exhausted; resume next run',
            'Source time budget exhausted; resume next run'})


def source_failure(exc, url):
    # Never serialize exception messages/response bodies (may contain credentials).
    response = getattr(exc, 'response', None)
    status = getattr(response, 'status_code', None)
    return {'source_url': url, 'error_type': type(exc).__name__,
            'http_status': status if isinstance(status, int) else None}
