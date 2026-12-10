from __future__ import annotations
import os, json
import requests

import legislative_enrich

# unified-parser-v2

def headers(key, prefer=None):
    h={'apikey':key,'Content-Type':'application/json'}
    if not key.startswith('sb_secret_'): h['Authorization']=f'Bearer {key}'
    if prefer: h['Prefer']=prefer
    return h

def get_prints(api,key):
    r=requests.get(api.rstrip('/')+'/rest/v1/legislative_prints?select=print_no&institution=eq.PSP',
                   headers=headers(key),timeout=30)
    r.raise_for_status()
    return sorted({str(x['print_no']) for x in r.json() if str(x.get('print_no','')).isdigit()}, key=int)

def upsert(api,key,rows):
    if not rows:return
    r=requests.post(api.rstrip('/')+'/rest/v1/amendments?on_conflict=id',
                    headers=headers(key,'resolution=merge-duplicates,return=minimal'),
                    json=rows,timeout=90)
    if not r.ok:raise RuntimeError(f'amendments {r.status_code}: {r.text[:800]}')

def parse_print(no):
    # Use the same parser as the main legislative enrichment pipeline.  The old
    # standalone parser only stored the table description and later overwrote
    # richer amendment summaries with null/short values.
    _print, amendments = legislative_enrich.parse_print(no, f'Sněmovní tisk {no}')
    return amendments

def main():
    api=os.environ['SUPABASE_URL'];key=os.environ['SUPABASE_SERVICE_ROLE_KEY'];rows=[]
    for no in get_prints(api,key):
        try:rows.extend(parse_print(no))
        except Exception as e:print('WARN amendments',no,e)
    upsert(api,key,rows)
    print(json.dumps({'amendments':len(rows)},ensure_ascii=False))

if __name__=='__main__':
    raise SystemExit('Standalone PN overwrite disabled; use run_sync.py.')
