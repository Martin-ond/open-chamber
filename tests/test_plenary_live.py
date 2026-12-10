from copy import deepcopy
from datetime import date
from types import SimpleNamespace
import re

import pytest
import requests

import plenary_live as live


DAY = date(2026, 12, 9)
NOW = '2026-12-09T14:00:00+01:00'
TITLES = {"199":"Změna chemického zákona","285":"Změna zákona o doplňkovém penzijním spoření","300":"Změna zákoníku práce v souvislosti se zákonem o platformové práci a stejnou odměnou","301":"Vládní návrh zákona o platformové práci"}

# Meeting, print, date and reading come from the PSP meeting indices. Minimal
# HTML, anchors and result wording exercise the parser in an offline replay.
def meeting_index(number, points):
    body=[]
    for position,(print_no,reading,part) in enumerate(points,1):
        body.append(f'<b>{position}. <a href="/sqw/historie.sqw?o=10&t={print_no}">'
                    f'{TITLES[print_no]} /sněmovní tisk {print_no}/</a> – {reading} čtení</b>'
                    f'<a href="{number}-{part}.html#q{position}">Projednávání (9. prosince 2026)</a>')
    return f'<main><h1>{number}. schůze</h1>{"".join(body)}</main>'


INDEX39=meeting_index(39,[('300','třetí',1),('301','třetí',1),('285','třetí',1)])
INDEX38=meeting_index(38,[('199','prvé',2)])
PART=live.BASE+live.meeting_path('39')+'bqbs/b00900101.htm'
VOTE=live.BASE+'/sqw/hlasy.sqw?g=903000001'
TITLE='<a href="/sqw/historie.sqw?o=10&t=300">sněmovní tisk 300</a>'
DAY39=f'<h1>Stenografický zápis 39. schůze, 9. prosince 2026</h1><a id="q1"></a><b>1. {TITLE}</b><a class="bqbs" href="{PART}">Úplná část</a><a id="q2"></a>'
RESULT='<h1>39. schůze, 3. hlasování</h1><p>Ano: 150 Ne: 10 NÁVRH BYL PŘIJAT</p>'
ATTACHMENT=(f'<h1>39. schůze, 9. prosince 2026</h1><b>1. {TITLE}</b>'
            '<p>Hlasujeme o pozměňovacím návrhu A, SD 2350.</p>'
            f'<p><a href="{VOTE}">Hlasování číslo 3</a>, přihlášeno 170, pro 150, proti 10. Návrh byl přijat.</p>'
            '<p><b>Předseda PSP:</b> Přerušuji projednávání tohoto bodu.</p>')


def response(url,html):
    return SimpleNamespace(text=html,content=html.encode(),url=url)


def test_december_ninth_projection_and_exact_vote(tmp_path):
    points={}
    for number,html in [('39',INDEX39),('38',INDEX38)]:
        points.update(live.transcript_index(html,number,DAY,DAY))
    assert {p['print_no']:p['reading'] for p in points.values()}=={'300':'3','301':'3','285':'3','199':'1'}
    first=next(p for p in points.values() if p['print_no']=='300')
    assert live.point_material(DAY39,first)==[PART]
    with pytest.raises(ValueError):
        live.point_material(DAY39.replace('q1','q9'),first)
    rows,votes=live.decisions(ATTACHMENT,first,PART,NOW,{'2350'})
    assert len(rows)==len(votes)==1 and rows[0]['metadata']['summary']=='Projednávání přerušeno'
    catalog=live.vote_index('<h1>Hlasování / 39. schůze</h1><table><tr>'
        '<td>39</td><td><a href="hlasy.sqw?g=903000001&amp;l=cz">3</a></td><td>1</td>'
        '<td>Návrh</td><td>9. 12. 2026 12:54</td><td>Přijato</td></tr></table>','39')
    bound=catalog['vote:903000001']
    assert live.corroborate_vote(votes[0],bound,'abc') is None  # Explicit SD requires the individual result.
    general=deepcopy(votes[0]);general['metadata'].pop('amendment_links')
    assert live.corroborate_vote(general,bound,'abc')['metadata']['evidence']['confirmed_list_outcome']=='adopted'
    assert live.corroborate_vote(general,{**bound,'outcome':'rejected'},'abc') is None
    verified=live.verified_vote(votes[0],response(VOTE,RESULT))
    assert verified['metadata']['official_id']=='vote:903000001'
    assert verified['metadata']['amendment_links'][0]['sd_no']=='2350'
    assert verified['metadata']['amendment_link_state']=='verified'
    procedural=deepcopy(votes[0]);procedural['metadata']['evidence']['quote']='Kdo je pro stažení tohoto pozměňovacího návrhu?'
    checked=live.verified_vote(procedural,response(VOTE,RESULT))
    assert checked['metadata']['summary']=='Hlasování o stažení pozměňovacího návrhu'
    assert checked['metadata']['amendment_link_state']=='unverified'
    with pytest.raises(ValueError):
        live.verified_vote(votes[0],response(VOTE,RESULT.replace('150','140')))
    assert live.proceeding(first,NOW)['id']==live.proceeding(first,'2026-12-09T19:00:00+01:00')['id']


def test_receipt_replays_unavailable_source_and_keeps_distinct_meetings():
    state={'meetings':{'39':{'calendar_day':DAY.isoformat()},'38':{'calendar_day':DAY.isoformat()}}}
    attempts=[];stored={};outage=True
    def fetch(url):
        attempts.append(url)
        if url.endswith('039schuz/index.htm'):return response(url,INDEX39)
        if url.endswith('038schuz/index.htm'):return response(url,INDEX38)
        if 'phlasa' in url:
            no=re.search(r's=(\d+)$',url)[1]
            return response(url,f'<h1>{no}. schůze</h1>')
        if url.endswith('39-1.html') and not outage:return response(url,DAY39)
        if url==PART:return response(url,ATTACHMENT)
        if url==VOTE:return response(url,RESULT)
        raise requests.ConnectTimeout()
    def save(point,rows):
        for row in rows:
            assert row['id'] not in stored
            stored[row['id']]=(point['print_no'],row)
        return True
    reports=[]
    for turn in range(30):
        before=len(attempts)
        report={'published':0,'requests':0,'pending':{}}
        live.poll(state,today=DAY,now=f'2026-12-09T14:{turn:02d}:00+01:00',
                  fetch=fetch,save=save,report=report,known_amendments=lambda _: {'2350'})
        assert len(attempts)-before<=2
        reports.append(report)
        state=deepcopy(state)
        if turn==7:outage=False
    assert {no for no,row in stored.values()}=={'199','285','300','301'}
    assert any(v=='ConnectTimeout' for r in reports for v in r['pending'].values())
    assert sum(row['change_type']=='vote' for _,row in stored.values())==1
    assert any(not p.get('read') for p in state['points'].values())


def test_annulment_between_numbered_votes_requires_both_chair_openings():
    from source_html import content_root
    chair='<p><b>Místopředsedkyně PSP:</b><a href="/sqw/detail.sqw?id=6788">Ověřený řečník</a> Zahajuji hlasování.</p>'
    transcript=('<p><a href="/sqw/hlasy.sqw?G=89527">6</a></p>'+chair
        +'<p>Pardon, vyhlašuji zmatečné hlasování.</p><p>Zahajuji hlasování.</p>'
        +'<p><a href="/sqw/hlasy.sqw?G=89529">8</a></p>')
    votes=[{'metadata':{'official_id':f'vote:{i}','vote_no':n}} for i,n in [(89527,6),(89529,8)]]
    catalog={'vote:89528':{'vote_no':7,'outcome':'rejected'}}
    result=live.transcript_annulments(content_root(transcript),votes,PART,catalog)
    assert result['vote:89528']['outcome']=='invalid_vote'
    assert not live.transcript_annulments(content_root(transcript.replace('Místopředsedkyně PSP','Poslankyně')),
                                          votes,PART,catalog)
    assert not live.transcript_annulments(content_root(transcript.replace('<p>Zahajuji hlasování.</p>','')),
                                          votes,PART,catalog)


def test_known_vote_correction_and_invalidation_keep_the_same_identity():
    import json
    from pathlib import Path
    fixture=json.loads(Path('tests/fixtures/plenary-december9.json').read_text(encoding='utf8'))
    old=next(r for r in fixture['psp_parliamentary_events'] if r['metadata']['official_id']=='vote:89526')
    class Archive:
        row=old
        def read(self,query):
            if query.startswith('psp_parliamentary_events'):return [self.row]
            return [{'event_id':old['id'],'case_id':'psp:10:print:300'}]
    source=Archive()
    entry={'meeting_no':39,'vote_no':5,'occurred_on':DAY.isoformat(),'outcome':'rejected',
           'list_url':live.BASE+'/sqw/phlasa.sqw?o=10&s=39','vote_url':old['metadata']['vote_url'],
           'source_label':'Nepřijato'}
    (_,corrected),=live.vote_revisions(source,{'vote:89526':entry},'b'*64,NOW)
    assert corrected['id']==old['id']
    assert corrected['metadata']['outcome']=='rejected'
    assert corrected['metadata']['vote_result'] is None
    assert corrected['metadata']['evidence']['prior_vote_evidence'][0]['vote_result']['yes']==81
    source.row=corrected
    assert not live.vote_revisions(source,{'vote:89526':entry},'c'*64,NOW)
    (_,invalid),=live.vote_revisions(source,{'vote:89526':{**entry,'outcome':'invalid_vote','source_label':'Zmatečné'}},'d'*64,NOW)
    assert invalid['id']==old['id']
    assert invalid['metadata']['outcome']=='invalid_vote'
    assert len(invalid['metadata']['evidence']['prior_vote_evidence'])==2


def test_a_busy_meeting_with_unseen_points_cannot_starve_the_other_meeting():
    first={'meeting':'39','url':'q1','discovered':NOW,'votes_due':[1]}
    owed={'meeting':'38','url':'q2','discovered':NOW,'visited':NOW}
    turns={'39':{'last_work':'2026-12-09T14:10:00+01:00'},'38':{'last_work':NOW}}
    assert live.next_point([first,owed],turns) is owed
    assert live.next_point([first,{**owed,'meeting':'39'}],{'39':{'work_count':1}}) is first
    assert live.next_point([{**first,'visited':'2026-12-09T14:10:00+01:00'},{**owed,'meeting':'39'}],
                           {'39':{'work_count':2}})['url']=='q2'


def test_corrected_counts_require_fresh_result_and_retain_the_prior_values():
    import json
    from pathlib import Path
    fixture=json.loads(Path('tests/fixtures/plenary-december9.json').read_text(encoding='utf8'))
    old=next(r for r in fixture['psp_parliamentary_events'] if r['metadata']['official_id']=='vote:89526')
    point={'print_no':'300'}
    changed=deepcopy(old)
    changed['metadata']['yes']=80
    changed['metadata']['vote_result']['yes']=80
    assert live.vote_signature(old)!=live.vote_signature(changed)
    class Db:
        def read(self,query):
            if query.startswith('psp_cases'):return [{'id':'psp:10:print:300'}]
            if query.startswith('psp_event_cases'):return [{'event_id':old['id'],'case_id':'psp:10:print:300'}]
            return [old]
        def rpc(self,name,payload):
            if name=='psp_apply_discovery':return 1
            if name=='psp_claim_scoped_job':return [{'id':payload['p_ids'][0]}]
        def commit(self,claim,payload):self.payload=payload
    db=Db()
    assert live.publish(db,point,[changed])
    item=db.payload['psp_parliamentary_events'][0]
    assert item['id']==old['id']
    assert item['metadata']['live_vote_revision']['yes']==80
    assert item['metadata']['evidence']['prior_vote_evidence'][0]['yes']==81


def test_collect_places_evidence_before_existing_feed():
    from run_sync import COLLECTION, fair_stage_order
    visited=fair_stage_order(COLLECTION,[])
    assert visited.index('legislative_enrich')<visited.index('legislative_evidence')<visited.index('sync_changes')
    assert set(visited)==set(COLLECTION)


def test_unconfirmed_write_and_other_case_vote_are_not_acknowledged():
    class Store:
        def __init__(self):self.calls=[];self.other=False
        def read(self,query):
            if query.startswith('psp_cases'):return [{'id':'psp:10:print:300'}]
            if query.startswith('psp_event_cases'):return [{'event_id':'v','case_id':'other'}] if self.other else []
            raise AssertionError(query)
        def rpc(self,name,payload):
            self.calls.append(name)
            if name=='psp_apply_discovery':return 1
            if name=='psp_claim_scoped_job':return [{'id':payload['p_ids'][0]}]
        def commit(self,*args):raise RuntimeError('unconfirmed write')
    point=next(iter(live.transcript_index(INDEX39,'39',DAY,DAY).values()))
    store=Store()
    with pytest.raises(RuntimeError,match='unconfirmed write'):
        live.publish(store,point,[live.proceeding(point,NOW)])
    store.other=True
    assert live.publish(store,point,[{'id':'v','change_type':'vote'}]) is False
    assert len(store.calls)==2
