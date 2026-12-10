"""Offline enrichment of exactly the 45 retained, audited B/C dependencies.

No persistence, queue dispatch or result inference. A procedure identity resolves
applicability, not an amendment outcome or an exhaustive phase investigation.
"""
import hashlib
from copy import deepcopy
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scraper'))
from amendment_interpretation import procedure_map
from phase_review import review, apply_review

VERSION = 'bounded-procedure45-v2'


def proof(quote, url, **metadata):
    return dict(quote=quote, source_url=url,
                quote_sha256=hashlib.sha256(quote.encode()).hexdigest(), **metadata)


def propose(snapshot, edges, definitions, now):
    assert len(edges) == 45
    assert len({(e['amendment_id'],e['dependency']) for e in edges}) == 45
    by_id={a['id']:a for a in snapshot['amendments']}
    jobs={j['id']:j['state'] for j in snapshot['jobs']}
    updates=[]; decisions=[]
    for aid in sorted({e['amendment_id'] for e in edges}):
        before=by_id[aid];row=deepcopy(before)
        old=row['source_metadata']['result_checks']['plenary']
        sources=deepcopy(old['sources']);inspections=deepcopy(old.get('inspections',{}))
        for edge in [e for e in edges if e['amendment_id']==aid]:
            key=edge['dependency'];assert key in old['required_sources']
            source=sources[key];prior=source['dependency_assessment']
            assert prior['version']=='bounded-procedure45-v1' and prior['role']==edge['role']
            assessment=deepcopy(prior);assessment.update(version=VERSION,reviewed_at=now)
            definition=definitions[before['case_id']]
            mapping=procedure_map(definition['text'],{str(a['sd_no']) for a in snapshot['amendments']
                if a['case_id']==before['case_id']},definition['url'],definition.get('version_id'))
            matches=[v for v in mapping.values() if v['sd_no']==before['sd_no']]
            vote=prior['evidence']['official_id'].split(':')[-1]
            # A preceding rejection motion requires an explicit adopted agenda
            # containing this PN, and its own official result. Timing alone is
            # insufficient and never implies an individual outcome.
            prior_motion=definition.get('prior_motion',{})
            if vote==prior_motion.get('global_id'):
                assert prior_motion.get('outcome')=='rejected'
                assert 'Návrh na zamítnutí' in definition['text']
                assert all(p.get('quote') and p.get('source_url') for p in prior_motion.get('provenance',[]))
            if len(matches)==1 and vote in definition['procedure_votes']:
                identity=matches[0]
                assessment['role']='PROCEDURAL_REQUIRED'
                assessment['reason']='Explicit PN label in the same-case procedure; this vote establishes or challenges its order. Procedure approval is not the PN outcome.'
                if vote==prior_motion.get('global_id'):
                    assessment['reason']='The adopted procedure explicitly places the rejection motion before this mapped PN. Official rejection of that motion permits the following procedure; it is not a result for this PN.'
                assessment['procedure_mapping']=dict(case_id=before['case_id'],body_id='PSP',
                    phase='plenary_vote',proceeding_id=definition['proceeding_id'],
                    target_amendment_id=aid,target_part=identity['label'],
                    source_entity=prior['evidence']['event_id'],effect='ordering_only',
                    occurred_on=source.get('occurred_on'),
                    condition='procedure_decision',
                    provenance=[proof(identity['identity_quote'],identity['source_url'],
                                document_id=definition['document_id'],version_id=definition.get('version_id'),
                                content_sha256=definition['sha256']),prior['evidence']],
                    order=definition['order'],groups=definition.get('groups',[]),
                    conditional_rules=[r for r in definition.get('rules',[]) if r['target_part']==identity['label']])
                if vote==prior_motion.get('global_id'):
                    assessment['procedure_mapping']['prior_motion']=prior_motion
                # PN scope is evidenced by the exact mapping, not by the shared print.
                source['covered_sd']=sorted(set(source.get('covered_sd',[])+[before['sd_no']]))
                source['scope_evidence']=assessment['procedure_mapping']
                inspections[key]=dict(state='checked',source_url=prior['evidence']['source_url'],
                    sha256=prior['evidence']['quote_sha256'],
                    no_result_reason='Procedural order verified; no substantive PN decision inferred from this source.',
                    checked_at=now,verification_version=VERSION)
            else:
                assessment['role']='UNRESOLVED'
                assessment['reason']=('Whole-bill rejection motion precedes PN voting; no explicit PN-specific conditional rule established. Retain requirement.'
                    if vote=='88010' else 'No unique PN label found in this procedure. Absence is not proof of withdrawal or non-participation.')
                assessment['reviewed_definition']=dict(document_id=definition['document_id'],
                    source_url=definition['url'],content_sha256=definition['sha256'])
            source['dependency_assessment']=assessment
            decisions.append(dict(dependency=key,**assessment))
        assert all(jobs.get(j) in {'pending','retry','running','blocked'} for j in old.get('pending_jobs',[])), 'Stale pending job'
        result=review(row,'plenary',sources,inspections,
            inventory_complete=old.get('source_inventory_complete',False),
            pending_jobs=old.get('pending_jobs',[]),blocked_jobs=old.get('blocked_jobs',[]),
            not_yet_decided_evidence=old.get('process_evidence'))
        assert result['state']==old['state'], 'Applicability audit cannot establish a new parliamentary result'
        row=apply_review(row,'plenary',result,now)
        updates.append(dict(id=aid,before=before,checks=row['source_metadata']['result_checks'],
                            audit=row['source_metadata']['result_check_audit']))
    return updates,decisions
