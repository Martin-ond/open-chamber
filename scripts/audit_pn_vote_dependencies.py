"""Offline, read-only audit of existing PN phase-source edges (not queue jobs)."""
import json,sys
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from voting_scope import pn_event_scope,direct_sd_sequence,suitability

def audit(rows):
    out=[]
    for row in rows:
        e={'metadata':row['metadata']};sd=row['sd_no']
        links=pn_event_scope(e,sd)
        direct=direct_sd_sequence([row['metadata'].get('evidence',{}).get('quote','')],{sd},row['metadata'].get('evidence',{}).get('source_url'))
        needed=bool(links or (direct and suitability(e,sd) not in {'CONFUSED / INVALIDATED','PROCEDURAL_ONLY'}))
        out.append({k:row[k] for k in ['amendment_id','sd_no','case_id','venue','state','dependency','event_id','required','gap']}|
                   {'official_id':row['metadata'].get('official_id'),'generated_from':'explicit_scope' if row['source'].get('covered_sd') and row['source'].get('scope_evidence') else 'print_association_only',
                    'assessment':'explicit_candidate_or_verified' if needed else 'redundant_as_PN_dependency_no_scope',
                    'suitability':suitability(e,sd)})
    return {'source_edges':len(out),'required_edges':sum(r['required'] for r in out),
            'generation':dict(Counter(r['generated_from'] for r in out)),
            'assessment':dict(Counter(r['assessment'] for r in out)),
            'required_without_scope':sum(r['required'] and r['assessment'].startswith('redundant') for r in out),
            'pending_or_blocked_amendments_with_required_no_scope':len({r['amendment_id'] for r in out if r['required'] and r['assessment'].startswith('redundant') and r['state'] in {'PENDING PROCESSING','BLOCKED'}}),
            'rows':out}

if __name__=='__main__':
    report=audit(json.loads(Path(sys.argv[1]).read_text(encoding='utf8')))
    Path(sys.argv[2]).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps({k:v for k,v in report.items() if k!='rows'}))
