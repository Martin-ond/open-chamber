"""Offline manifest report from an already captured snapshot. No credentials/HTTP."""
import argparse
import json
from collections import Counter
from datetime import datetime,timezone
from pathlib import Path
from result_work import manifest, RESULT_DOCUMENT
from result_maintenance import summary


def audit(snapshot,campaign,now):
    plan=manifest(snapshot,campaign,now)
    deferred={v['document_id'] for v in snapshot['psp_document_versions']
              if v.get('metadata',{}).get('result_reconstruction_deferred')}
    positions=[p for p in plan['positions'] if p['document_id'] in deferred]
    return dict(as_of=now,writes=False,**summary(plan),
        pn_count=len({p['amendment_id'] for p in plan['phases']}),
        deferred_positions=positions,positions_breakdown=dict(Counter(p['role'] for p in positions)),
        new_job_types=dict(Counter(j['job_type'] for j in plan['new_jobs'])),
        document_work_roles=dict(Counter(j['payload']['role'] for j in plan['runnable'] if j['job_type']==RESULT_DOCUMENT)),
        phase_manifest=plan['phases'],work_manifest=plan['jobs'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--snapshot',type=Path,required=True)
    p.add_argument('--campaign',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--as-of',default=datetime.now(timezone.utc).isoformat())
    args=p.parse_args()
    result=audit(json.loads(args.snapshot.read_text(encoding='utf8')),
                 json.loads(args.campaign.read_text(encoding='utf8')),args.as_of)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:result[k] for k in ('as_of','writes','cases','pn_count','phases','runnable_types','positions_breakdown','document_work_roles')}))
