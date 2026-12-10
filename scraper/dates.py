import re
from datetime import datetime
from runtime import PRAGUE


def parliamentary_date(value):
    match=re.search(r'(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})(?:\s+(?:v\s+)?(\d{1,2}):(\d{2})(?::(\d{2}))?)?',value or '')
    if not match:return None
    d,m,y,hh,mm,ss=match.groups()
    try:return datetime(int(y),int(m),int(d),int(hh or 12),int(mm or 0),int(ss or 0),tzinfo=PRAGUE).isoformat()
    except ValueError:return None
