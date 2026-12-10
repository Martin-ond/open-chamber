"""Offline, single-PN correction proposal. Does not contact or write a database."""
import json,sys,hashlib
from copy import deepcopy
from pathlib import Path
from datetime import datetime,timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from foundation_events import transcript_votes
from amendment_interpretation import vote_result
from voting_scope import verify_vote_proof,suitability,pn_event_scope
from phase_review import review,apply_review
from foundation_store import source_row
from foundation_worker import link

URL='https://www.psp.cz/eknih/2025ps/stenprot/029schuz/bqbs/b12300201.htm'
VOTE='https://www.psp.cz/sqw/hlasy.sqw?g=88521'
AUDIT='pn1435-explicit-vote-20260927'

def propose(before,transcript,vote,now):
    from bs4 import BeautifulSoup
    decode=lambda raw:str(BeautifulSoup(raw,'html.parser'))
    case={'id':'psp:10:print:144','print_no':'144','period':10}
    events=transcript_votes(decode(transcript),case,URL,now,'2026-09-11',{'1435'})
    e=next(e for e in events if e['metadata']['official_id']=='vote:88521')
    m=e['metadata'];proof=vote_result(decode(vote));verify_vote_proof(m,proof,VOTE)
    assert (m['meeting_no'],m['vote_no'],m['yes'],m['no'],m['present'])==(29,106,43,69,134)
    assert before['amendment']['id']=='psp:10:sd:1435' and before['amendment']['case_id']==case['id']
    assert e['id']==before['event']['id'] and before['event']['occurred_on']=='2026-09-11'
    assert len(m['amendment_links'])==1 and m['amendment_links'][0]['sd_no']=='1435'
    m.update(amendment_link_state='verified',vote_result=proof)
    m['voting_suitability']={'state':suitability(e),'version':'pn-vote-scope-1'}
    hashes={'transcript_sha256':hashlib.sha256(transcript).hexdigest(),'vote_sha256':hashlib.sha256(vote).hexdigest()}
    m['evidence']={**m['evidence'],**hashes}
    identity=m['amendment_links'][0]
    outcome={'venue':'plenary','body_id':'PSP','body_name':'Poslanecká sněmovna','phase':'plenary_vote',
      'state':'rejected','vote_id':e['id'],'canonical_event_id':e['id'],'label':identity['label'],
      'procedure_step':identity['procedure_step'],'group_vote':False,'occurred_on':'2026-09-11',
      'vote_no':106,'meeting_no':29,'global_vote_id':'88521','link_state':'verified',
      'identity_quote':identity['identity_quote'],'evidence':{**m['evidence'],'procedure':identity,'vote_result':proof}}
    a=deepcopy(before['amendment']);meta=a['source_metadata']
    assert not any(o.get('canonical_event_id')==e['id'] for o in meta.get('outcomes',[]))
    meta['outcomes']=meta.get('outcomes',[])+[outcome];meta['outcome_state']='verified_individual_votes_only'
    prior=meta['result_checks']['plenary'];sources=deepcopy(prior['sources']);removed={}
    # Only this PN's already-created vote-event sources are removed. Preserve
    # document/transcript work and committee phase unchanged.
    for key in list(sources):
        if key.startswith('event:') and not sources[key].get('covered_sd'):
            removed[key]=sources.pop(key)
    key='event:'+e['id']
    sources[key]={'venue':'plenary','body_id':'PSP','phase':'plenary_vote','occurred_on':'2026-09-11',
                  'covered_sd':['1435'],'scope_evidence':pn_event_scope(e,'1435'),'source_url':URL,'event_ids':[e['id']]}
    inspections=deepcopy(prior.get('inspections',{}))
    inspections[key]={'state':'checked','source_url':URL,'sha256':hashes['transcript_sha256'],'vote_source':VOTE,
                      'vote_sha256':hashes['vote_sha256'],'checked_at':now,'covered_sd':['1435'],'scope_evidence':identity}
    checked=review(a,'plenary',sources,inspections,inventory_complete=prior.get('source_inventory_complete',False),
                   pending_jobs=prior.get('pending_jobs',[]),blocked_jobs=prior.get('blocked_jobs',[]))
    a=apply_review(a,'plenary',checked,now)
    audit={'changed_at':now,'reason':'Explicit PN announcement / meeting29 vote106 / global88521 / official result cross-check',
           'previous_event':before['event'],'previous_pn_metadata':before['amendment']['source_metadata'],
           'removed_unscoped_sources':removed,'evidence':m['evidence'],'vote_result':proof}
    em={**before['event']['metadata'],**m}
    em['data_corrections']={**em.get('data_corrections',{}),AUDIT:audit}
    ref=source_row(VOTE,'plenary_vote','pn-vote-scope-1',now);ref['source_metadata']={'content_sha256':hashes['vote_sha256']}
    links=[{**link(ref,kind,identity),'evidence':{'vote_result':proof,**hashes}} for kind,identity in [('event',e['id']),('amendment',a['id'])]]
    return {'event_before':before['event'],'event_metadata':em,'pn_before':before['amendment'],
            'pn_metadata':a['source_metadata'],'reference':ref,'links':links}

def sql(payload):
    value=json.dumps(payload,ensure_ascii=False)
    if '$pn_payload$' in value:raise ValueError('Unsafe delimiter')
    return (Path(__file__).parent/'corrections/pn1435-result.sql').read_text(encoding='utf8').replace('__PAYLOAD__',value)

if __name__=='__main__':
    p=Path(sys.argv[1]);before=json.loads((p/'before.json').read_text(encoding='utf8'))
    payload=propose(before,(p/'transcript.html').read_bytes(),(p/'vote.html').read_bytes(),datetime.now(timezone.utc).isoformat())
    (p/'payload.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf8')
    (p/'correction.sql').write_text(sql(payload),encoding='utf8')
    print(json.dumps({'state':payload['pn_metadata']['result_checks']['plenary']['state'],'vote':'88521','new_outcomes':1}))
