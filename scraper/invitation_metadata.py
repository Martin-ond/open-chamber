"""Metadata from an official invitation bound to its calendar occurrence."""
from datetime import date
import re
from urllib.parse import urlparse

CLOCK = r'(?:[01]?\d|2[0-3])[.:][0-5]\d'
PROGRAMME_HEADING = re.compile(
    r'^(?:[IVX]+\.\s*)?(?:ČAS\s+)?(?:NÁVRH\s+)?(?:PROGRAM(?:U)?|POŘAD)'
    r'(?:\s+(?:KULATÉHO STOLU|VEŘEJNÉHO SLYŠENÍ|SEMINÁŘE|KONFERENCE|JEDNÁNÍ|SCHŮZE)\b.*)?\s*:?\s*$', re.I)
DATED_HEADER = re.compile(r'\b\d{1,2}\.\s*(?:\d{1,2}\.|ledna|února|března|dubna|května|června|července|srpna|září|října|listopadu|prosince)',re.I)
REGISTRATION = re.compile(r'\b(?:registrace|registraci|akreditace|akreditaci|prezence|přestávka|příchod|vstup|otevření)\b',re.I)
ADDRESS = re.compile(r'\b(?:Sněmovní|Valdštejnská|Letenská|Valdštejnské náměstí|Malostranské náměstí)\s+\d+(?:/\d+)?(?:\s*,\s*Praha(?:\s+\d+)?)?',re.I)
ROOM = re.compile(r'\b(?:zasedací\s+)?místnost\s*(?:č\.?\s*)?([A-Z]\s*\d+[a-z]?|\d+[a-z]?)\b',re.I)
ORGANISER = re.compile(r'^(?:Pořád(?:á|ají)|Organiz(?:uje|ují|átor(?:ka|ky|ři)?))\s*[:–-]?\s*(.+)',re.I)
PERSON = re.compile(r'^(?:(Moderuje|Vystoupí|Přednáší)\s*:?\s*)?([A-ZÁ-Ž][^,;:]{3,88})(?:,\s*(.{3,150}))?$')


def _clock(value):
    hours,minutes=re.split('[.:]',value)
    return f'{int(hours):02d}:{minutes}'


def header_and_programme(lines):
    head=[];dated=False
    for index,line in enumerate(lines):
        # A document masthead may say PROGRAM before the event date and place.
        if dated and PROGRAMME_HEADING.fullmatch(line):return head,lines[index+1:]
        if re.match(r'^'+CLOCK+r'[\s–−-]+\S',line):return head,lines[index:]
        dated=dated or bool(DATED_HEADER.search(line))
        head.append(line)
    return head,[]


def invitation_times(lines):
    head,_=header_and_programme(lines)
    # Match the announced start in the invitation header, never registration,
    # a programme time, a deadline or the time at which it was signed.
    for line in head[:18]:
        marker=re.search(r'\b(?:od|začátek(?:\s+(?:jednání|akce))?\s*[:–-]?|zahájení\s*:|v)\s+('+CLOCK+r')\b'
                         r'(?:\s*hod(?:in|iny)?\.?)?(?:\s*(?:do|[–−-])\s*('+CLOCK+r')\b)?',line,re.I)
        if not marker or REGISTRATION.search(line[:marker.start()]) or re.search(r'nejpozději|potvrďte|přihláš',line[:marker.start()],re.I):
            continue
        if marker[0].lower().startswith('v ') and not re.search(r'\b(?:koná|uskuteční|dne)\b|\d{4}',line[:marker.start()],re.I):
            continue
        start=_clock(marker[1])
        ends={_clock(marker[2])} if marker[2] else set()
        for header in head[:18]:
            if explicit:=re.match(r'^(?:konec|ukončení)(?:\s+(?:jednání|akce))?\s*[:–-]?\s*(?:v\s+)?('+CLOCK+r')\b',header,re.I):
                ends.add(_clock(explicit[1]))
        end=next(iter(ends)) if len(ends)==1 else None
        return {'start':start,'end':end if end and end>start else None}
    return {}


def invitation_dates(lines):
    from sync_calendar import pdate
    head,_=header_and_programme(lines)
    dates=set()
    for line in head[:18]:
        if re.search(r'^\s*V Praze dne\b|nejpozději|potvrďte|přihláš',line,re.I):continue
        if not re.search(r'\b20\d{2}\b',line):continue
        for day,month,year in re.findall(r'(?<!\d)(\d{1,2})\.\s*(\d{1,2})\.\s*(20\d{2})\b',line):
            try:dates.add(date(int(year),int(month),int(day)).isoformat())
            except ValueError:pass
        try:
            if found:=pdate(line):dates.add(found.isoformat())
        except ValueError:pass
    return dates


def occurrence_time_evidence(event,document):
    """Explicit occurrence date and independently recognisable subject."""
    lines=document['text'].splitlines()
    if invitation_dates(lines)!={event['event_date']}:return False
    head,_=header_and_programme(lines)
    text=' '.join(head[:18]).casefold()
    title=(event.get('organ_name') or event.get('title') or '') if event.get('meeting_no') else (event.get('title') or '')
    words=set(re.findall(r'\w{4,}',title.casefold()))
    words-={'kulatý','stůl','téma','odborný','seminář','jednání','tématu','schůze','pozvánka','konference'}
    if event.get('meeting_no'):
        explicit=re.search(r'(?:\bč\.\s*'+re.escape(str(event['meeting_no']))+r'\b|\b'+re.escape(str(event['meeting_no']))+r'\.\s*schůz)',text,re.I)
        if not explicit:return False
    if event.get('event_type')=='plénum' and event.get('meeting_no'):
        markers=('senát',) if event.get('institution')=='Senát' else ('poslaneck','sněmovn')
        return all(marker in text for marker in markers)
    return len(words)>=2 and sum(word in text for word in words)>=max(2,(len(words)+1)//2)


def invitation_details(event,lines,url,*,attachment):
    parsed=urlparse(url or '')
    hosts={'senat.cz','www.senat.cz'} if event.get('institution')=='Senát' else {'psp.cz','www.psp.cz','public.psp.cz'}
    if parsed.scheme!='https' or parsed.hostname not in hosts or parsed.username or parsed.password:
        return None
    if not occurrence_time_evidence(event,{'text':'\n'.join(lines)}):return None
    head,body=header_and_programme(lines)
    combined=' '.join(head[:18])
    address=ADDRESS.search(combined)
    explicit_address=next((m[1].strip(' .')[:180] for line in head[:18]
                           if (m:=re.match(r'^Adresa\s*:\s*(.+)$',line,re.I))),None)
    room=ROOM.search(combined)
    venue=next((m[1].strip(' .')[:180] for line in head[:18]
                if (m:=re.match(r'^(?:Místo(?:\s+konání)?|Kde)\s*:\s*(.+)$',line,re.I))),None)
    if not venue:
        # Official Senate programmes sometimes give the venue on its own line.
        venue=next((line for line in head[:18] if re.fullmatch(
            r'[A-ZÁ-Ž][\w-]+(?:\s+[A-ZÁ-Ž][\w-]+){0,3}\s+(?:salonek|sál)\b[^,.;:]{0,80}',line)),None)
        if not venue:
            place=re.search(r'\b(v budově (?:Poslanecké sněmovny|Senátu)|v [^,.;]{4,90}\s+(?:paláce|paláci|salonku|sále))(?=[,.;\s]|$)',combined,re.I)
            if place:venue=place[1][:120]
    organisers=[m[1][:160] for line in head[:18] if (m:=ORGANISER.match(line))]
    speakers=[]
    for line in body[:180]:
        m=PERSON.fullmatch(line)
        if not m or not (m[1] or m[3]) or len(m[2].split()) not in range(2,7):continue
        name=m[2].strip()
        if not re.fullmatch(r'[A-ZÁ-Ž][\w.-]+(?:\s+[A-ZÁ-Ž][\w.-]+){1,5}',name):continue
        role=m[3] or {'moderuje':'Moderuje','vystoupí':'Vystoupí','přednáší':'Přednáší'}[m[1].casefold()]
        speaker={'name':name,'role':role}
        if speaker not in speakers:speakers.append(speaker)
        if len(speakers)==12:break
    prose=' '.join(line for line in head if len(line.split())>=9 and not
                  (ADDRESS.search(line) or ORGANISER.match(line) or REGISTRATION.search(line) or re.search(CLOCK,line)))[:850]
    details={'url':url,'date':event['event_date'],'attachment':attachment,**invitation_times(lines),
             'venue':venue,'address':address[0] if address else explicit_address,'room':room[1] if room else None,
             'organisers':list(dict.fromkeys(organisers)),'speakers':speakers,'context':prose}
    return {k:v for k,v in details.items() if v is not None and v!='' and v!=[]}


def apply_invitation(event,raw,proofs):
    """A disagreement retains the documented calendar time and blocks ICS."""
    proofs=[p for p in proofs if p and p.get('date')==event['event_date']]
    if not proofs:return {}
    ordered=sorted(proofs,key=lambda p:not p['attachment'])
    fields=('venue','address','room','organisers','speakers','context','start','end')
    details={k:next(p[k] for p in ordered if k in p) for k in fields if any(k in p for p in ordered)}
    details.update(date=event['event_date'],source_url=ordered[0]['url'],
                   sources=list(dict.fromkeys(p['url'] for p in ordered)))
    starts={p['start'] for p in proofs if p.get('start')}
    current=(event.get('event_time') or '')[:5]
    prior=raw.get('invitation_details') or {}
    independent=current if current and current!=prior.get('start') else prior.get('calendar_start') if prior.get('date')==event['event_date'] else None
    if independent:
        starts.add(independent)
        details['calendar_start']=independent
    raw['invitation_time_conflict']=len(starts)>1
    if raw['invitation_time_conflict']:details['conflicting_starts']=sorted(starts)
    # A proposed end time is valid only for the same unambiguous start header.
    ends={p['end'] for p in proofs if p.get('end') and p.get('start')==details.get('start')}
    if len(ends)!=1 or raw['invitation_time_conflict']:details.pop('end',None)
    raw['invitation_details']=details
    if details.get('start') and not raw['invitation_time_conflict']:
        raw['invitation_time_date']=event['event_date']
        return {'event_time':details['start']}
    return {}
