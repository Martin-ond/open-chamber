"""Three bounded official-source checks. No database credentials or writes."""
import argparse
import json
import os
from datetime import date

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--day',type=date.fromisoformat,required=True)
    parser.add_argument('--invitation',type=int,required=True)
    args=parser.parse_args()
    os.environ['MAX_SOURCE_REQUESTS']='6'  # Allow official redirects.
    os.environ['MAX_SYNC_SECONDS']='60'
    from runtime import source_get,STATS
    from sync_calendar import parse_daily_page
    from sync_committee_originals import programme
    from documents import document_lines
    calendar=f'https://www.psp.cz/sqw/hp.sqw?k=699&dx={args.day:%Y%m%d}'
    rows=parse_daily_page(source_get(calendar).text,args.day,calendar)
    original=f'https://www.psp.cz/sqw/text/orig2.sqw?idd={args.invitation}'
    try:lines=document_lines(original)
    except ValueError:lines=document_lines(original.replace('orig2.sqw','text2.sqw'))
    items=programme(lines)
    if not items:
        from sync_agenda import programme_rows
        items=programme_rows(lines)
    print(json.dumps({'day':str(args.day),'events':len(rows),'invitation':args.invitation,
        'programme_items':len(items),'requests':STATS['requests'],'database_access':False}))
    if not rows or not items:raise SystemExit('Source parse needs review; no data was modified')

if __name__=='__main__':main()
