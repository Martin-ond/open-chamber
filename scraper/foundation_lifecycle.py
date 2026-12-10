"""Official registry transitions, not predictions of the next parliamentary step.

Contract: https://www.psp.cz/sqw/hp.sqw?k=1303 (hist, stavy, prechody).
The midnight hour in hist denotes date-only precision, unlike document release
timestamps. A vote reference reuses the canonical vote identity across sources.
"""
from datetime import datetime
from foundation_content import event
from foundation_models import PRAGUE
from psp_registry import REGISTRY_URL


def registry_events(case,now):
    result=[]
    for step in case.get('source_metadata',{}).get('registry_history',[]):
        vote=step.get('vote_id')
        official='vote:'+vote if vote else 'history:'+step['id']
        body='PSP' if vote or step.get('agenda_id') or step.get('meeting_no') else None
        parsed=datetime.strptime(step['date'],'%Y-%m-%d %H:%M').replace(tzinfo=PRAGUE) if step.get('date') else None
        row=event(case['period'],official,'vote' if vote else 'lifecycle',now,
            body_id=body,body_name='Plénum PSP' if body else None,
            on=parsed.date().isoformat() if parsed and parsed.hour==0 else None,
            evidence={'source_url':REGISTRY_URL,'history_id':step['id'],'transition_id':step['transition_id']})
        if parsed and parsed.hour!=0:
            row.update(occurred_at=parsed.isoformat(),occurred_precision='timestamp')
        row['lifecycle_stage']=step.get('to_state')
        row['metadata'].update(registry_history=step,
            summary=' · '.join(x for x in [step.get('from_state'),step.get('action'),step.get('to_state')] if x) or 'Krok legislativního postupu',
            amendment_link_state='unverified')
        if vote:row['metadata']['vote_url']='https://www.psp.cz/sqw/hlasy.sqw?g='+vote
        result.append(row)
    return result
