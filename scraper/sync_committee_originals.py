from __future__ import annotations
import os, re, json
from datetime import date, timedelta, datetime, timezone
from io import BytesIO
from urllib.parse import urlparse, parse_qs

import requests
from docx import Document
from pypdf import PdfReader

import scrape
import policy
from runtime import get_all, upsert_changed, today as prague_today, record_failure
from documents import document_lines
from reconcile import save_agenda, complete_numbered
from agenda_structure import metadata_kind, HEADING
from content_completeness import observe

UA='PSP-Monitoring/1.0 (+internal monitoring; source PSP.cz)'
LOOKAHEAD=int(os.getenv('LOOKAHEAD_DAYS','21'))
LOOKBACK=int(os.getenv('LOOKBACK_DAYS','3'))
TYPES={'výbor','podvýbor','komise'}


def headers(key, prefer=None):
    h={'apikey':key,'Content-Type':'application/json'}
    if not key.startswith('sb_secret_'): h['Authorization']=f'Bearer {key}'
    if prefer: h['Prefer']=prefer
    return h


def get_json(api,key,path):
    return get_all(api,key,path)


def original_url(source_url):
    q=parse_qs(urlparse(source_url).query)
    idd=(q.get('idd') or [None])[0]
    if not idd: return None
    host='https://public.psp.cz' if 'public.psp.cz' in source_url else 'https://www.psp.cz'
    return f'{host}/sqw/text/orig2.sqw?idd={idd}'


def fetch_lines(url):
    return document_lines(url)


def programme(lines):
    start=None
    for i,x in enumerate(lines):
        if HEADING.fullmatch(x.strip()):
            start=i+1; break
    if start is None:
        start=next((i for i,x in enumerate(lines) if re.match(r'^1\.\s+\S',x) and not metadata_kind(x)),None)
    if start is None:return []
    rows=[]; current=None; in_metadata=False
    stop=re.compile(r'^(?:V\s+Praze\s+dne|Praha$|Předseda|Předsedkyně|Místopředseda|Místopředsedkyně|Další\s+pozvaní\s+hosté|elektronicky\s+podepsáno|_{3,})|\bv\.\s*r\.$',re.I)
    skip=re.compile(r'^(?:[•·-]\s*)?(?:Za\s+předkladatele|Uvede|Rekapitulace|Zpravodaj(?:ka)?|Přizván[ia]?|Hosté?)\s*:',re.I)
    time=re.compile(r'^\d{1,2}[.:]\d{2}\s*(?:hodin|hod\.)?$',re.I)
    for x in lines[start:]:
        x=re.sub(r'\s+',' ',x).strip()
        if not x or metadata_kind(x): continue
        if stop.search(x): break
        if re.fullmatch(r'\d{1,2}\.\s*\d{1,2}\.\s*\d{4}',x):continue
        if re.match(r'(?:(?:ve|v|od)\s+)?\d{1,2}[.:]\d{2}\b',x,re.I):continue
        if time.fullmatch(x): continue
        if skip.search(x): in_metadata=True;continue
        m=re.match(r'^(\d{1,2})\.\s*(.+)$',x)
        if m:
            in_metadata=False
            if current: rows.append(current)
            current={'position':int(m.group(1)),'title':m.group(2).strip()}
            continue
        if current and not in_metadata and not x.startswith(('•','·')):
            # Wrapped title line. Do not absorb footnotes or attendee metadata.
            if not re.match(r'^\d+\s+',x) and len(x)<700:
                current['title']+=' '+x
    if current: rows.append(current)
    # The invitation footnotes start after the numbered programme. Keep only a sane monotonic sequence.
    out=[]; last=0
    for row in rows:
        if row['position']<=last: raise ValueError('Ambiguous programme numbering; preserve existing agenda')
        row['title']=re.sub(r'\s+',' ',row['title']).strip()
        if row['title']:
            out.append(row); last=row['position']
    return out


def replace_items(api,key,event,rules,rows,url):
    if not rows:
        return []
    existing=get_json(api,key,'agenda_items?select=*&event_id=eq.'+event['id'])
    payload=[]
    for row in rows:
        title=row['title']; cats=policy.cat_for(title,rules)
        payload.append({'position':row['position'],'title':title,'print_no':scrape.extract_print(title),
            'categories':cats,'suggested_relevance':policy.relevance(cats),'source_url':url,'status':'active'})
    # Contiguous numbering alone cannot prove that PDF extraction reached the end.
    return save_agenda(api,key,event['id'],payload,existing,complete=event.get('_programme_complete',False))


def main():
    from public_agenda import enrich_public_events,retained_public_events,invitation_batch,programme_due,programme_now
    from invitation_metadata import apply_invitation, invitation_details
    def save(event):
        upsert_changed(api,key,'events',[{k:v for k,v in event.items() if not k.startswith('_')}])
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1',''); key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    today=prague_today(); start=today-timedelta(days=LOOKBACK); end=today+timedelta(days=LOOKAHEAD)
    rules=get_json(api,key,'category_rules?select=name,keywords,enabled&enabled=eq.true')
    evs=get_json(api,key,f'events?select=*&event_date=gte.{start.isoformat()}&event_date=lte.{end.isoformat()}&institution=eq.PSP&status=eq.active')
    evs=retained_public_events(api,key,evs,get_json)
    candidates=[e for e in evs if e.get('event_type') in TYPES and original_url(e.get('source_url') or '')]
    stamp=programme_now().isoformat()
    for e in candidates:
        e['raw']={**(e.get('raw') or {})}
        e['raw'].setdefault('invitation_queued_at',e['raw'].get('invitation_checked_at') or stamp)
    limit=int(os.getenv('PUBLIC_INVITATION_LIMIT','10'))
    selected=[e for e in invitation_batch(candidates,limit) if programme_due(e)][:limit]
    for e in candidates:
        if e not in selected and not e['raw'].get('invitation_programme_checked_at'):
            save({**e,'raw':{**e['raw'],'invitation_status':'retry'}})
    done=0; skipped=0;complete_done=0
    for e in selected:
        if e.get('event_type') not in TYPES or not e.get('source_url'): continue
        url=original_url(e['source_url'])
        if not url: continue
        try:
            original=True
            try:
                lines=fetch_lines(url)
            except ValueError:
                # PSP provides an official HTML transcription for legacy documents.
                # It can add/update items, but cannot prove a complete programme.
                url=url.replace('/orig2.sqw','/text2.sqw')
                lines=fetch_lines(url);original=False
            details=invitation_details(e,lines,url,attachment=True)
            e.update(apply_invitation(e,e['raw'],[details]))
            rows=programme(lines)
            numbered=[i for i,x in enumerate(lines) if re.match(r'^\d{1,2}\.\s+\S',x)]
            complete=original and complete_numbered(rows) and bool(numbered) and any(re.match(r'^(?:V\s+Praze\s+dne|Předseda|Místopředseda|elektronicky\s+podepsáno)',x,re.I) for x in lines[max(numbered)+1:])
            e['_programme_complete']=complete
            if not rows:
                from sync_agenda import programme_rows
                rows=[{'position':i+1,'title':title} for i,title in enumerate(programme_rows(lines))]
                e['_programme_complete']=False
            if not rows:
                observe(e['id'],'programme',url,verified=True,published=True,partial=True,
                        reason='readable_document_without_verified_programme',repair='manual_programme_review')
                save({**e,'raw':{**e['raw'],'invitation_checked_at':programme_now().isoformat(),'invitation_status':'retry','invitation_sources':[url]}})
                skipped+=1; continue
            replace_items(api,key,e,rules,rows,url); done+=1
            observe(e['id'],'programme',url,verified=True,published=True,stored=True,extracted=True,
                    partial=not e['_programme_complete'],reason=None if e['_programme_complete'] else 'programme_end_not_proven')
            checked=programme_now().isoformat()
            from content_completeness import observations
            complete_done+=bool(e['_programme_complete'])
            save({**e,'raw':{**e['raw'],
                'invitation_status':'read' if e['_programme_complete'] else 'retry',
                'invitation_checked_at':checked,'invitation_programme_checked_at':checked,
                'invitation_sources':[url],'content_completeness':observations(e['id'])}})
            print('ORIGINAL AGENDA',e.get('event_date'),e.get('organ_name'),len(rows),url)
        except Exception as ex:
            from runtime import DatabaseUnavailable
            if isinstance(ex,DatabaseUnavailable):raise
            from runtime import STATS
            record_failure(ex)
            observe(e['id'],'programme',url,published=True,verified=True,
                    extraction_failed=isinstance(ex,ValueError),reason=type(ex).__name__,repair='existing_original_agenda_retry')
            from runtime import source_retry_at
            save({**e,'raw':{**e['raw'],'invitation_sources':[url],
                'invitation_status':'retry','invitation_checked_at':programme_now().isoformat(),
                'invitation_retry_sources':[{'url':url,'retry_after':source_retry_at(url)}]}})
            skipped+=1; print('WARN original agenda',e.get('organ_name'),url,ex)
        # Outside source-error handling: an uncertain continuation write is STOP.
        from runtime import handoff
        handoff()
    print(json.dumps({'original_agendas':done,'skipped':skipped},ensure_ascii=False))
    from runtime import STATS
    STATS['committee_programmes']={'selected':len(selected),'processed':done,'failed':skipped,
        'waiting':len(candidates)-complete_done,'batch_limit':limit}
    enrich_public_events(api,key,evs,rules)

if __name__=='__main__': main()
