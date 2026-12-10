"""Offline supplementary inventory contracts; no production writes or source GET."""
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
from zipfile import ZipFile
from pathlib import Path
import hashlib
import json
import time
from unittest.mock import Mock

import pytest
import requests
import runtime
import pn_inventory as inv
import legislative_enrich as enrich


def packed(text):
    out=BytesIO()
    with ZipFile(out,'w') as archive:archive.writestr('sd_dokument.unl',text.encode('cp1250'))
    return out.getvalue()


def record(sd='2350',no='300',official='31350',org='174',kind='13',title='PN'):
    return '|'.join([official,org,sd,kind,title,'',no,'','2026-11-20 10:08:07'])+'|\n'


def snapshot(rows=None):
    return dict(state='OBSERVED',source_url=inv.URL,sha256='a'*64,checked_at=1,
                last_modified='Sat, 21 Nov 2026 00:54:42 GMT',rows=rows or inv.parse(packed(record())))


def local(sd='2350',no='300'):
    return dict(id=f'psp:amend:{no}:{sd}',institution='PSP',print_no=no,amendment_no=sd,
                source_url=f'https://www.psp.cz/sqw/ppn.sqw?o=10&ct={no}',
                metadata={'content_analysis':{'state':'validated'},'COMPLETE':True,'hold':True},
                raw_text='Existing verified source text',document_url='https://www.psp.cz/sqw/text/orig2.sqw?idd=282791')


def cache(content,age=3600):
    with runtime.cache_db() as db:
        db.execute('insert or replace into sources values (?,?,?,?,?,?,?)',
                   (inv.URL,content,'application/zip','etag','Sat, 21 Nov 2026 00:54:42 GMT',
                    time.time()-age,hashlib.sha256(content).hexdigest()))


def test_official_three_print_rows():
    evidence=json.loads((Path(__file__).parent/'fixtures/pn-sd-three-prints.json').read_text(encoding='utf8'))
    rows=inv.parse(packed(evidence['unl']))
    assert {no:sum(r['print_no']==no for r in rows.values()) for no in ('300','48','324')}=={'300':13,'48':30,'324':6}
    assert rows['2091']['official_sd_id']=='31091'
    assert rows['2350']['official_sd_id']=='31350'
    assert 'proposer' not in rows['2091'] and 'document_url' not in rows['2091']


@pytest.mark.parametrize('text',[record()+record(),record(sd='02'),record(no='0'),record()[:-2],
                                record(kind='12'),record(org='173'),record()+'bad|\n'])
def test_invalid_or_empty_snapshot_is_not_absence(text):
    with pytest.raises(ValueError):inv.parse(packed(text))


def test_new_pn_both_sources_confirmed_only_after_html():
    result=inv.plan(snapshot(),[])
    assert result['priority_prints']==['300'] and result['complete'] is False
    assert inv._state(10)['pending']
    assert inv.confirm_html('300',[local()])==dict(zip_only=[],html_only=[],identity_conflicts=[])
    assert not inv._state(10)['pending']
    assert not inv.plan(snapshot(),[local()])['priority_prints']


def test_html_only_survives_late_or_incomplete_zip():
    original=[local(),local('2360')];before=deepcopy(original)
    result=inv.plan(snapshot(),original)
    assert result['local_only_sd']==['2360']
    assert inv.confirm_html('300',original)['html_only']==['2360']
    assert original==before
    assert '300' in inv.ordered_prints({'300'},[],lambda _:0)


def test_zip_only_persists_on_unavailable_or_mismatched_html_and_restart():
    inv.plan(snapshot(),[])
    assert inv.confirm_html('300',[])['zip_only']==['2350']
    assert inv.plan(snapshot(),[])['pending']['2350']
    unavailable=inv.plan({'state':'UNAVAILABLE'},[])
    assert unavailable['priority_prints']==[]
    assert inv._state(10)['pending']['2350']


def test_row_change_is_pending_until_confirmed_and_not_lost_by_same_zip():
    old=local();inv.plan(snapshot(),[old])
    changed=inv.parse(packed(record(title='Revised description')))
    first=inv.plan(snapshot(changed),[old])
    assert first['pending']['2350']['reason']=='snapshot_row_changed'
    assert inv.plan(snapshot(changed),[old])['pending']==first['pending']
    inv.confirm_html('300',[old])
    assert not inv.plan(snapshot(changed),[old])['pending']


def test_identity_conflict_never_rebinds_or_clears_from_single_registry():
    original=local(no='48');before=deepcopy(original)
    result=inv.plan(snapshot(),[original])
    assert result['pending']['2350']['reason']=='identity_conflict'
    assert result['priority_prints']==['48','300']
    assert inv.confirm_html('300',[local()])['identity_conflicts']==['2350']
    assert original==before


def test_explicit_period_mapping_no_title_or_id_inference():
    unbound=local();unbound.pop('source_url');unbound['title']='ST300 PN2350'
    assert inv.plan(snapshot(),[unbound])['pending']['2350']['reason']=='not_in_verified_local_inventory'
    with pytest.raises(ValueError):inv.parse(packed(record()),9)


def test_every_html_check_remains_and_priorities_are_fair():
    ordered=inv.ordered_prints({'48','300','324','67'},['300','324','173'],lambda no:int(no))
    assert ordered==['173','48','300','67','324']
    assert set(ordered)=={'48','300','324','67','173'} and len(ordered)==5


def test_real_cached_304_preserves_body_hash_and_snapshot_time(monkeypatch):
    content=packed(record());cache(content)
    response=requests.Response();response.status_code=304;response._content=b''
    network=Mock(return_value=response);monkeypatch.setattr(runtime,'source_request',network)
    loaded=inv.load()
    assert network.call_count==1
    assert network.call_args.kwargs['headers']['If-None-Match']=='etag'
    assert loaded['sha256']==hashlib.sha256(content).hexdigest()!=hashlib.sha256(b'').hexdigest()
    assert loaded['last_modified']=='Sat, 21 Nov 2026 00:54:42 GMT'
    assert loaded['freshness']=='snapshot_only_not_live_completeness'
    assert loaded['rows']['2350']
    assert inv.load()['sha256']==loaded['sha256'] and network.call_count==1


def test_stale_zip_after_failure_is_explicit_no_fake_freshness(monkeypatch):
    cache(packed(record()));checked=runtime.source_checked(inv.URL)
    monkeypatch.setattr(runtime,'source_get',Mock(side_effect=runtime.SourceUnavailable('host unavailable')))
    loaded=inv.load()
    assert loaded['state']=='CACHED_AFTER_FAILURE' and loaded['checked_at']==checked
    assert loaded['failure']=='SourceUnavailable'


def test_unavailable_corrupt_or_expired_does_not_block_html(monkeypatch):
    monkeypatch.setattr(runtime,'source_get',Mock(side_effect=requests.ConnectTimeout()))
    assert inv.load()['state']=='UNAVAILABLE'
    cache(b'not zip');assert inv.load()['state']=='UNAVAILABLE'
    cache(packed(record()),age=8*86400);assert inv.load()['state']=='UNAVAILABLE'
    assert inv.ordered_prints({'48','300'},[],lambda _:0)==['48','300']


def setup_enrichment(monkeypatch, observed):
    monkeypatch.setenv('SUPABASE_URL','https://db.invalid')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY','offline-test')
    monkeypatch.setattr(enrich,'get',lambda *a:[])
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:{'48','300','324'})
    monkeypatch.setattr(inv,'load',lambda:snapshot())
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    calls=[]
    def parse(no,*a,**k):
        calls.append(no)
        return {},observed if no=='300' else []
    monkeypatch.setattr(enrich,'parse_print',parse)
    write=Mock();monkeypatch.setattr(enrich,'upsert',write)
    return calls,write


def test_actual_enrichment_preserves_all_html_and_does_not_write_zip_candidates(monkeypatch):
    calls,write=setup_enrichment(monkeypatch,[])
    result=enrich._enrich_main({'discovery_first':True})
    assert calls==['300','48','324']
    assert not write.called
    assert result['pn_inventory']['supplementary_sd']['html_comparisons']['300']['zip_only']==['2350']
    assert not result['pn_register_coverage']['complete']


def test_interrupted_write_never_marks_html_confirmed(monkeypatch):
    calls,write=setup_enrichment(monkeypatch,[local()])
    write.side_effect=runtime.DatabaseUnavailable('uncertain commit STOP')
    progress={'discovery_first':True}
    with pytest.raises(runtime.DatabaseUnavailable):enrich._enrich_main(progress)
    assert not progress['confirmed_registers']
    assert inv._state(10)['pending']['2350']
    assert 'html_comparisons' not in progress['pn_sd_inventory']


def test_successful_resume_never_replays_confirmed_html(monkeypatch):
    calls,write=setup_enrichment(monkeypatch,[local()])
    progress={'discovery_first':True}
    enrich._enrich_main(progress);first=deepcopy(progress)
    enrich._enrich_main(progress)
    assert calls==['300','48','324'] and write.call_count==1
    assert progress['confirmed_registers']==first['confirmed_registers']


def test_unchanged_zip_does_not_hide_attachment_change(monkeypatch):
    old=local();before=deepcopy(old)
    inv.plan(snapshot(),[old])
    html='<main><h1>Sněmovní tisk 300</h1><table><tr><th>Číslo</th><th>Předkladatel</th><th>Dokument</th><th>Popis</th><th>Datum</th></tr><tr><td>2350</td><td>Author</td><td><a href="/sqw/text/orig2.sqw?idd=282792">PDF</a></td><td>PN</td><td>20. 11. 2026</td></tr></table></main>'
    monkeypatch.setattr(enrich,'fetch',lambda _:html)
    monkeypatch.setattr(enrich,'source_checked',lambda _:0)
    _,rows=enrich.parse_print('300','',{old['id']:old},None,amendment_only=True)
    assert rows[0]['raw_text']==old['raw_text'] and rows[0]['metadata']['content_analysis']==old['metadata']['content_analysis']
    assert rows[0]['metadata']['pending_document_url'].endswith('idd=282792')
    from foundation_content import discover_amendments
    from foundation_identity import case_id
    found=discover_amendments(html,{'id':case_id(10,'300'),'period':10},'2026-11-21T12:00:00Z')
    assert found['amendments'][0]['id']=='psp:10:sd:2350'
    assert found['documents'][0]['source_metadata']['source_url'].endswith('idd=282792')
    assert old==before


@pytest.mark.parametrize('error',[runtime.DatabaseUnavailable('STOP'),runtime.SourceStageDeferred('time reserve')])
def test_optional_inventory_cannot_swallow_integrity_or_stage_stop(monkeypatch,error):
    load=Mock(side_effect=error);monkeypatch.setattr(runtime,'source_get',load)
    with pytest.raises(type(error)):inv.load()
    assert load.call_count==1 and not inv._state(10)


def test_omitted_and_wrong_period_rows_never_delete_or_rebind():
    content=packed(record()+record(sd='999',official='888',org='173')+record(sd='998',official='887',kind='12'))
    assert set(inv.parse(content))=={'2350'}
    original=local();original['period']=9
    assert inv.plan(snapshot(),[original])['pending']['2350']['reason']=='not_in_verified_local_inventory'


def test_invalid_zip_member_and_expansion_bound():
    out=BytesIO()
    with ZipFile(out,'w') as z:z.writestr('unexpected.unl',record())
    with pytest.raises(ValueError):inv.parse(out.getvalue())
    with pytest.raises(ValueError):inv.parse(packed(' '*12_000_001))


def test_shrinking_snapshot_retains_unverified_work_and_records_omission():
    full=inv.parse(packed(record()+record(sd='2362',no='324',official='31362')))
    inv.plan(snapshot(full),[])
    reduced=inv.plan(snapshot(),[])
    assert reduced['previous_only_sd']==['2362']
    assert reduced['pending']['2362'] and reduced['priority_prints']==['300','324']
    assert reduced['complete'] is False


def test_internal_sd_id_drift_cannot_be_accepted_by_number_only_html():
    inv.plan(snapshot(),[local()])
    drift=inv.parse(packed(record(official='31351')))
    assert inv.plan(snapshot(drift),[local()])['pending']['2350']['reason']=='identity_conflict'
    assert inv.confirm_html('300',[local()])['identity_conflicts']==['2350']


def test_daily_plan_keeps_full_coverage_false_and_checks_zip_lag(monkeypatch):
    known = {str(n) for n in range(1,11)}
    lagged = '11'
    observed = local('2650',lagged)
    calls,write = setup_enrichment(monkeypatch,[])
    monkeypatch.setattr(runtime,'_regular_active',True)
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:known | {lagged})
    monkeypatch.setattr(enrich,'get',lambda api,key,path:
                        [local(str(2000+int(n)),n) for n in known]
                        if path.startswith('amendments?') else [])
    monkeypatch.setattr(inv,'load',lambda:{'state':'UNAVAILABLE'})
    def parse(no,*args,**kwargs):
        calls.append(no)
        return {},[observed] if no==lagged else []
    monkeypatch.setattr(enrich,'parse_print',parse)
    progress=enrich._enrich_main({'monitoring_only':True,'discovery_first':True,
                                  'registry_process':{'applied':True}})
    assert len(calls)==5 and lagged in calls
    assert write.call_args.args[3][0]['amendment_no']=='2650'
    assert progress['pn_register_coverage']=={'expected':5,'checked':5,'incomplete':0,
        'source_complete':True,'complete':False,'plan_complete':True,'rolling_not_selected':6}


def test_daily_plan_prioritizes_verified_open_phase_and_skips_quiet_closed(monkeypatch):
    known = {str(n) for n in range(1,11)}
    calls,_ = setup_enrichment(monkeypatch,[])
    monkeypatch.setattr(runtime,'_regular_active',True)
    monkeypatch.setattr(enrich,'discover_central_amendment_prints',lambda:known)
    monkeypatch.setattr(enrich,'get',lambda api,key,path:
                        [local(str(2000+int(n)),n) for n in known]
                        if path.startswith('amendments?') else [])
    monkeypatch.setattr(inv,'load',lambda:{'state':'UNAVAILABLE'})
    inv.defer_register('9','host_circuit')
    inv.defer_register('8','foundation_admission_pending')
    now = enrich.datetime.now(enrich.timezone.utc)
    def case(no,lifecycle,phase):
        return {'print_no':no,'period':10,'lifecycle':lifecycle,
                'source_metadata':{'lifecycle':{'label':phase}}}
    snapshot = {'state':'CACHED_SNAPSHOT_ONLY','snapshot_modified':now.isoformat(),
                'registry':{'cases':[case('10','open','2. \u010dten\u00ed - podrobn\u00e1 rozprava'),
                                     case('8','closed','KONEC'),case('9','closed','KONEC')]}}
    result=enrich._enrich_main({'monitoring_only':True,'discovery_first':True,
                                'registry_process':{'applied':True},'_pn_process_snapshot':snapshot})
    assert calls[0]=='10'
    assert '8' in calls and '9' not in calls
    assert result['pn_register_coverage']['closed_without_signal']==1
    assert result['pn_register_coverage']['rolling_not_selected']==3
    assert result['pn_register_coverage']['plan_complete']
    assert not result['pn_register_coverage']['complete']
    assert inv.process_priorities({**snapshot,'refresh_error':'ConnectTimeout'},now)==(set(),set(),set())


def test_rss_uses_print_identity_and_publication_date_not_title_suffix():
    now = datetime(2026, 12, 8, 18, tzinfo=timezone.utc)
    entries = [
        ('www.psp.cz', '10', '153', 'Fri, 04 Dec 2026 09:30:00 GMT'),
        ('www.psp.cz', '10', '153', 'Thu, 03 Dec 2026 09:30:00 GMT'),
        ('www.psp.cz', '9', '153', 'Tue, 08 Dec 2026 09:30:00 GMT'),
        ('www.psp.cz.evil.invalid', '10', '22', 'Fri, 04 Dec 2026 09:30:00 GMT'),
        ('www.psp.cz', '10', '33', 'Wed, 09 Dec 2026 09:30:00 GMT'),
        ('www.psp.cz', '10', '44', 'Mon, 30 Nov 2026 09:30:00 GMT'),
        ('www.psp.cz', '10', '55', 'not a date'),
    ]
    items = ''.join(
        f'<item><title>999/2 Pozměňovací návrhy</title>'
        f'<link>https://{host}/sqw/historie.sqw?o={period}&amp;t={number}&amp;rss-cz=2</link>'
        f'<pubDate>{date}</pubDate></item>'
        for host,period,number,date in entries
    )
    body = ('<?xml version="1.0" encoding="windows-1250"?><rss><channel>'
            + items + '</channel></rss>').encode('cp1250')
    assert inv.rss_publications(body, now) == {
        '153': datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc).timestamp()
    }
    assert inv.rss_publications(body[:-3], now) == {}
    assert inv.rss_publications(b'<html>Service unavailable</html>', now) == {}


def test_rss_prioritizes_one_active_print_without_replacing_checks():
    active = {'1','2','3','4','5','6'}
    planned = active|{'7','8','9','10'}
    checked = {no:int(no) for no in planned}
    opts = dict(central=planned, priorities={'8'}, checked=checked.__getitem__,
                current=active, canonical_pending={'9'})
    baseline = inv.scheduled_prints(**opts)
    updated = inv.scheduled_prints(**opts, publications={'6':100,'5':90,'99':200})
    assert set(updated) == set(baseline)
    assert updated[0] == baseline[0] == '1'
    assert [no for no in updated if no not in active] == [no for no in baseline if no not in active]
    assert baseline.index('6') == 9 and updated.index('6') == 2
    assert inv.scheduled_prints(**opts, publications={'6':6}) == baseline


def test_rss_unavailable_uses_one_attempt_and_returns_no_signal(monkeypatch):
    source_get = Mock(side_effect=requests.ConnectTimeout())
    monkeypatch.setattr(runtime, 'source_ready', lambda _: True)
    monkeypatch.setattr(runtime, 'source_get', source_get)
    assert inv.load_rss_publications(datetime.now(timezone.utc)) == {}
    assert source_get.call_count == 1
    assert source_get.call_args.args == (inv.PRINT_RSS_URL,)
    monkeypatch.setattr(runtime, 'source_ready', lambda _: False)
    assert inv.load_rss_publications(datetime.now(timezone.utc)) == {}
    assert source_get.call_count == 1


def test_rss_orders_real_plan_and_never_confirms_or_admits_pn(monkeypatch):
    calls,write = setup_enrichment(monkeypatch, [])
    monkeypatch.setattr(runtime, '_regular_active', True)
    rss = Mock(return_value={'324':100,'999':200})
    monkeypatch.setattr(inv, 'load_rss_publications', rss)
    monkeypatch.setattr(inv, 'process_priorities', lambda *args: ({'48','300','324'},set(),set()))
    progress = {'monitoring_only':True,'discovery_first':True,'registry_process':{'applied':True}}
    enrich._enrich_main(progress)
    enrich._enrich_main(progress)
    assert rss.call_count == 1 and calls == ['48','324','300']
    assert progress['confirmed_registers'] == calls
    assert progress['pn_register_coverage']['complete'] is False
    assert progress['pn_inventory']['supplementary_sd']['html_comparisons']['300']['zip_only'] == ['2350']
    assert not write.called
