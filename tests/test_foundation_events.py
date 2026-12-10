from pathlib import Path
from foundation_events import history_events,transcript_votes,committee_recommendations

BASE=Path(__file__).parent/'fixtures'
NOW='2026-09-24T00:00:00Z'


def case(no):return {'id':'psp:10:print:'+no,'period':10,'print_no':no,'source_metadata':{'history_url':'https://www.psp.cz/sqw/historie.sqw?o=10&t='+no}}


def test_committee_publication_date_is_not_fabricated_adoption_date():
    rows,links=history_events((BASE/'foundation/pilot-history145.html').read_text(encoding='utf8'),case('145'),NOW)
    committees=[r for r in rows if r['body_id']!='PSP']
    assert len(committees)==3
    assert all(r['body_name']=='Rozpočtový výbor' for r in committees)
    guarantor=next(r for r in committees if r['change_type']=='guarantor_position')
    assert guarantor['occurred_on'] is None
    assert len(links)==3
    assert any(r['lifecycle_stage']=='approved_by_psp' for r in rows)


def test_votes_keep_unverified_pn_links_and_share_identity_with_history():
    rows=transcript_votes((BASE/'steno145.html').read_text(encoding='utf8'),case('145'),
        'https://www.psp.cz/eknih/2025ps/stenprot/029schuz/s029123.htm',NOW)
    assert rows and all(r['body_name']=='Plénum PSP' for r in rows)
    assert all(r['metadata']['amendment_link_state']=='unverified' for r in rows)
    history,_=history_events((BASE/'foundation/pilot-history145.html').read_text(encoding='utf8'),case('145'),NOW)
    assert {r['id'] for r in rows}&{r['id'] for r in history if r['change_type']=='vote'}


def test_official_committee_advice_never_becomes_plenary_adoption_or_conditional_rejection():
    from foundation_content import discover_amendments
    html=(BASE/'foundation/pilot-history145.html').read_text(encoding='utf8')
    catalog=discover_amendments(html,case('145'),NOW)
    rows=committee_recommendations((BASE/'statement145.txt').read_text(encoding='utf8'),{a['sd_no'] for a in catalog['amendments']},
        'https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct=145&ct1=4','psp:body-page:3400')
    assert rows
    assert next(r for r in rows if r['sd_no']=='1081')['state']=='committee_recommends_adopt'
    assert all(r['state'].startswith('committee_recommends_') for r in rows)
    assert all(r['evidence']['identity_quote'] and r['evidence']['position_quote'] for r in rows)


def test_only_explicit_unique_sd_vote_link_is_verified():
    base='<div id="main-content"><p align="center">sněmovní tisk 311</p><p>{subject}</p><p><a href="/sqw/hlasy.sqw?g=900">Hlasování číslo 16</a> pro 92 proti 8 návrh byl přijat</p></div>'
    source='https://www.psp.cz/eknih/2025ps/stenprot/029schuz/s029001.htm'
    subject='Hlasujeme o pozměňovacím návrhu B, SD 1234.'
    rows=transcript_votes(base.format(subject=subject),case('311'),source,NOW,known_sd={'1234'})
    assert rows[0]['metadata']['amendment_link_state']=='candidate'  # Official vote cross-check still required.
    assert rows[0]['metadata']['sd_no']=='1234'
    for unsafe in [subject+' Hlasujeme společně.',subject+' Opakované hlasování.',
                   subject+' Pozměňovací návrh C, SD 1235.', 'Hlasujeme pod písmenem B.']:
        row=transcript_votes(base.format(subject=unsafe),case('311'),source,NOW,known_sd={'1234','1235'})[0]
        assert row['metadata']['amendment_link_state']=='unverified'


def test_vote87488_uses_vote_day_not_earlier_dispatch_day():
    from foundation_events import history_vote_date
    text=('Návrh zákona ve znění, ve kterém byl postoupen Senátu rozeslán 7. 5. 2026 '
          'poslancům jako tisk 11/7. Dokument Senátu doručen sněmovně a rozeslán 7. 5. 2026. '
          'O návrhu zákona vráceném Senátem hlasováno 26. 5. 2026 na 20. schůzi.')
    assert history_vote_date(text)=='2026-05-26'
    assert history_vote_date('Doručeno 7. 5. 2026; projednáno 26. 5. 2026') is None
    assert history_vote_date('Hlasováno 7. 5. 2026 a hlasováno 26. 5. 2026') is None


def test_vote88450_official_history_and_header_agree(monkeypatch):
    import json
    from foundation_events import history_vote_date,date_in
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'scripts'))
    from audit_vote_dates import official_date
    evidence=json.loads((BASE/'interpretation/vote88450-date-evidence.json').read_text(encoding='utf8'))
    text=evidence['history77']['quote']
    assert date_in(text)=='2026-08-24'  # Reproduce the historical first-date defect.
    assert history_vote_date(text)=='2026-09-08'
    assert official_date('<h1>'+evidence['vote88450']['quote']+'</h1>')[0]=='2026-09-08'
    rows,_=history_events('<li class="document-log-item"><p>'+text+'<a href="/sqw/hlasy.sqw?G=88450">hlasování</a></p></li>',case('77'),NOW)
    assert rows[0]['occurred_on']=='2026-09-08'


def test_dispatch_publication_or_debate_alone_never_dates_a_vote():
    from foundation_events import history_vote_date
    for action in ('Rozesláno','Doručeno','Zveřejněno','Projednáno'):
        assert history_vote_date(action+' 24. 8. 2026') is None
    assert history_vote_date('Rozesláno 24. 8. 2026. Hlasováno 8. 9. 2026')=='2026-09-08'


def test_official_archive_audit_is_exact_and_preserves_page_failure(monkeypatch):
    import io,json,zipfile
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'scripts'))
    from audit_vote_dates import reconcile_archive
    lines=json.loads((BASE/'interpretation/vote-date-unl-rows.json').read_text(encoding='utf8'))
    raw=io.BytesIO()
    with zipfile.ZipFile(raw,'w') as z:z.writestr('hl2025s.unl','\n'.join(lines).encode('cp1250'))
    report={'rows':[{'official_id':'vote:88450','stored_date':'2026-08-24','status':'unverifiable','reason':'Timeout'},
                    {'official_id':'vote:87488','stored_date':'2026-05-26','status':'unverifiable'}]}
    result=reconcile_archive(report,raw.getvalue())
    assert result['counts']=={'conflict':1,'match':1}
    assert result['rows'][0]['official_date']=='2026-09-08'
    assert result['rows'][0]['page_check']['reason']=='Timeout'


def test_retrospective_vote_mention_cannot_inherit_current_debate_date():
    html='<div id="main-content"><p>sněmovní tisk 77</p><p>Bylo to 3. prosince 2019, tehdy to bylo <a href="/sqw/hlasy.sqw?g=87221">117. hlasování</a>.</p></div>'
    assert transcript_votes(html,case('77'),'https://www.psp.cz/eknih/source.htm',NOW,occurred_on='2026-04-22')==[]
