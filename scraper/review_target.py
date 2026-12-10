"""Installation boundary used only in the standalone external-review snapshot."""
import os
from urllib.parse import urlsplit


def check_database_environment():
    url = os.environ.get('SUPABASE_URL')
    if not url:
        return
    address = urlsplit(url)
    if address.scheme not in ('http', 'https') or address.username or address.password:
        raise RuntimeError('Review database URL must be local and contain no credentials.')
    host = address.hostname or ''
    if host in ('localhost','127.0.0.1','::1'):
        return
    if host == 'fixture' or host.endswith(('.invalid','.test')):
        return  # Reserved non-production hostnames used by the offline suite.
    raise RuntimeError('Hosted database access is disabled in this review snapshot.')
