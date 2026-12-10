"""Maintenance batch for already discovered PN, without rediscovering history."""
import os
from runtime import get_all
from legislative_enrich import hydrate_pending


def main():
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    rows=get_all(api,key,'amendments?select=*&institution=eq.PSP')
    # Maintenance is only the missing-text queue, not reprocessing completed PN.
    missing=[row for row in rows if not row.get('raw_text') or (row.get('metadata') or {}).get('pending_document_url')]
    pending,attempted=hydrate_pending(api,key,missing,int(os.getenv('PN_HYDRATION_LIMIT','36')))
    print({'missing_documents':pending,'attempted':attempted})
