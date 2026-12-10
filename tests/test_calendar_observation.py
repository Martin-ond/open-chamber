import hashlib
from datetime import date

import pytest
import sync_calendar as calendar


def test_complete_daily_observation_preserves_sources_and_cache(monkeypatch):
    html='<h1>12. října 2026</h1><h3>Schůze výborů</h3><p>Rozpočtový výbor <a href="text/text2.sqw?idd=291524">č. 24</a></p><a href="text/text2.sqw?idd=900">Jiný dokument</a>'
    monkeypatch.setattr(calendar,'fetch',lambda _:html)
    cached=calendar.parse_daily_page(html,date(2026,10,12),'source')
    monkeypatch.setattr(calendar,'memo',lambda key,fn:cached)
    rows=calendar.parse_day(date(2026,10,12))
    p=next(r for r in rows if r['id']=='psp:invite:291524')['raw']['calendar_observation']
    assert p['sha256']==hashlib.sha256(html.encode()).hexdigest()
    assert p['invitation_ids']==['psp:invite:291524','psp:invite:900']
    assert p['date']=='2026-10-12'
    assert p['url']=='https://public.psp.cz/sqw/hp.sqw?k=699&dx=20261012'
    assert p['observed_at']
    assert all('calendar_observation' not in r['raw'] for r in cached)
    assert [r['id'] for r in rows]==[r['id'] for r in cached]


def test_wrong_day_cannot_create_replacement_evidence(monkeypatch):
    monkeypatch.setattr(calendar,'fetch',lambda _:'<h1>13. října 2026</h1>')
    with pytest.raises(ValueError,match='requested day'):
        calendar.parse_day(date(2026,10,12))
