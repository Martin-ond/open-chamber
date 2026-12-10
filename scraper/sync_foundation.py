"""Shadow discovery. Default invocation prints a plan, without network or DB IO."""
import argparse
from copy import deepcopy
from datetime import datetime,timezone
import json
import hashlib
import os
import re
from urllib.parse import quote

from foundation_store import FoundationStore,make_bundle,REGISTRY_SCOPE,PUBLICATIONS_SCOPE
from foundation_identity import stable_key
from psp_registry import discover_registry,metadata_hash,REGISTRY_URL
from psp_publications import discover_publications,PUBLICATIONS_URL
from coverage import compare_coverage
from foundation_source_failure import expected_source_failure, source_failure
from foundation_lifecycle import registry_events
from foundation_identity import stable_key as evidence_key


def synchronize(store,fetch,*,max_batches=2,batch_size=30,publication_pages=3,case_ids=None,regular=False):
    if not 1<=batch_size<=100 or not 1<=max_batches<=10:raise ValueError('Invalid discovery budget')
    try:
        registry=discover_registry(fetch)
    except Exception as exc:
        if not expected_source_failure(exc):raise
        return {'registry_cases_processed':0,'registry_cases_expected':None,
                'registry_error':type(exc).__name__,'publication_error':None,
                'publications_complete':False,
                'source_failures':[source_failure(exc,REGISTRY_URL)]}
    cases=sorted(registry['cases'],key=lambda c:c['id'])
    known=store.read('psp_cases?select=id,metadata_hash,processing_scope')
    previous={c['id']:c for c in known};known_ids=set(previous)
    known_docs=store.read('psp_documents?select=id,case_id,document_kind,metadata_hash')
    previous_documents={d['id']:d for d in known_docs}
    document_checks={r['scope_id'] for r in store.read(
        'psp_coverage_checks?select=scope_id&dimension=eq.evidence&scope_id=like.*:documents')}
    dirty_document_cases={d['case_id'] for d in registry['documents']
                          if previous_documents.get(d['id'],{}).get('metadata_hash')!=d['metadata_hash']}
    signals={};pn_activity=[]
    for row in store.read('agenda_items?select=id,print_no,print_institution,events!inner(event_date,institution)&events.institution=eq.PSP&events.event_date=gte.2026-09-01&status=eq.active'):
        if row.get('print_no') and row.get('print_institution') in {None,'PSP'}:
            signals.setdefault(str(row['print_no']),[]).append('agenda:'+row['id']+':'+str(row['events']['event_date']))
    for row in store.read('amendments?select=id,print_no,period,submitted_at&institution=eq.PSP&or=(submitted_at.gte.2026-09-01,submitted_at.is.null)'):
        if row.get('period') in {None,10} and row.get('print_no'):
            signals.setdefault(str(row['print_no']),[]).append('amendment:'+row['id']+':'+str(row.get('submitted_at')))
            # A legacy observation is a discovery hint, never canonical evidence.
            if row.get('period')==10 and re.fullmatch(r'psp:amend:'+re.escape(str(row['print_no']))+r':\d+',row['id']):
                pn_activity.append(row)
    canonical_pn={(r['case_id'],r['sd_no']) for r in store.read('psp_amendments?select=case_id,sd_no')}
    pn_checked={}
    for check in store.read('psp_coverage_checks?select=scope_id,checked_at&dimension=eq.evidence&status=eq.verified&source_complete=eq.true&scope_id=like.*:amendments'):
        if not check['scope_id'].endswith(':amendments'):continue
        identity=check['scope_id'].removesuffix(':amendments')
        stamp=datetime.fromisoformat(check['checked_at'].replace('Z','+00:00'))
        pn_checked[identity]=max(stamp,pn_checked.get(identity,stamp))
    pn_discovery_cases=sorted({'psp:10:print:'+str(r['print_no']) for r in pn_activity
        if ('psp:10:print:'+str(r['print_no']),r['id'].rsplit(':',1)[1]) not in canonical_pn
        # An older legacy row may have been withdrawn from the official table.
        # Do not continually promote it over a newer complete source check.
        and ('psp:10:print:'+str(r['print_no']) not in pn_checked or
             (r.get('submitted_at') and datetime.fromisoformat(r['submitted_at'].replace('Z','+00:00'))>
              pn_checked['psp:10:print:'+str(r['print_no'])]))}
        & {c['id'] for c in cases})
    # New activity on a formerly closed case promotes processing, never legal status.
    for case in cases:
        old=previous.get(case['id'])
        if old and (old['processing_scope']=='active' or old['metadata_hash']!=case['metadata_hash']
                    or case['id'] in dirty_document_cases):
            case['processing_scope']='active'
            case['scope_reasons']=sorted(set(case['scope_reasons']+['previously_active_or_changed']))
        linked=sorted(set(signals.get(case['print_no'],[])))
        if linked:
            case['processing_scope']='active'
            case['scope_reasons']=sorted(set(case['scope_reasons']+['agenda_or_amendment_activity']))
            case['source_metadata']['linked_activity']=linked
            case['metadata_hash']=metadata_hash([case['metadata_hash'],linked])
    cursor=store.checkpoint(REGISTRY_SCOPE).get('last_case_id','')
    # Metadata inventory is complete independently of processing budgets. Persist
    # only changed cases/documents, rotating the durable cursor for fairness when
    # a continuously changing head competes with the initial inventory tail.
    metadata_dirty={c['id'] for c in cases if c['id'] not in previous
           or previous[c['id']]['metadata_hash']!=c['metadata_hash']
           or previous[c['id']]['processing_scope']!=c['processing_scope']
           or c['id'] in dirty_document_cases}
    known_event_links={(r['case_id'],r['event_id']) for r in store.read('psp_event_cases?select=case_id,event_id')}
    missing_events={c['id']:[e for e in registry_events(c,datetime.now(timezone.utc).isoformat())
                            if (c['id'],e['id']) not in known_event_links]
                    for c in cases if c['processing_scope']=='active'}
    event_dirty={identity for identity,events in missing_events.items() if events}
    known_case_jobs={(r.get('case_id'),r.get('input_version')) for r in store.read(
        'psp_processing_jobs?select=case_id,input_version&job_type=eq.discover_case')}
    missing_case_jobs={c['id'] for c in cases if c['processing_scope']=='active'
                       and (c['id'],c['metadata_hash']) not in known_case_jobs}
    dirty=[c for c in cases if c['id'] in metadata_dirty or c['id'] in event_dirty
           or c['id'] in missing_case_jobs or c['id']+':documents' not in document_checks]
    if case_ids is not None:
        approved=set(case_ids)
        if not approved or not approved<={c['id'] for c in cases}:
            raise ValueError('Scoped registry cases missing from official inventory')
        dirty=[c for c in dirty if c['id'] in approved]
    remaining=[c for c in dirty if c['id']>cursor]+[c for c in dirty if c['id']<=cursor]
    processed=0
    for offset in range(0,min(len(remaining),batch_size*max_batches),batch_size):
        batch=remaining[offset:offset+batch_size];ids={c['id'] for c in batch}
        documents=[d for d in registry['documents'] if d['case_id'] in ids]
        done=offset+len(batch)>=len(remaining)
        checkpoint={'last_case_id':'' if done else batch[-1]['id'],'remaining_cases':0 if done else len(remaining)-offset-len(batch),
                    'snapshot_hash':registry['snapshot_hash']}
        payload=make_bundle(batch,documents,scope_id=REGISTRY_SCOPE,category='registry',checkpoint=checkpoint,
                    source_url=REGISTRY_URL,parser_version=registry['parser_version'],known_case_ids=known_ids,
                    expected_case_ids=[c['id'] for c in cases],known_document_ids=known_docs)
        # Publications can populate identical registry metadata before its batch.
        # A missing coverage check must still be repaired, without re-enqueuing
        # content or rewriting those already-known source records.
        payload['psp_cases']=[c for c in payload['psp_cases'] if c['id'] in metadata_dirty or c['id'] in event_dirty]
        payload['psp_documents']=[d for d in payload['psp_documents'] if d['case_id'] in metadata_dirty]
        dirty_doc_ids={d['id'] for d in payload['psp_documents']}
        payload['psp_processing_jobs']=[j for j in payload['psp_processing_jobs']
            if j.get('case_id') in metadata_dirty|missing_case_jobs or j.get('document_id') in dirty_doc_ids]
        registry_rows=[(c,e) for c in batch for e in missing_events.get(c['id'],[])]
        if registry_rows:
            # Registry evidence is independent of PN-page availability. Never
            # claim/finish a discovery job, infer a PN outcome or rewrite a vote.
            ref=next(r for r in payload['psp_source_references'] if r['canonical_url']==REGISTRY_URL)
            ref['source_metadata']['content_sha256']=registry['snapshot_hash']
            payload['psp_registry_case_guards']=[{'id':c['id'],'metadata_hash':previous.get(c['id'],{}).get('metadata_hash')}
                                               for c in batch if c['id'] in event_dirty]
            payload['psp_parliamentary_events']=[e for c,e in registry_rows]
            payload['psp_event_cases']=[{'event_id':e['id'],'case_id':c['id']} for c,e in registry_rows]
            payload['psp_source_links'] += [dict(id=evidence_key('psp:source-link',ref['id'],'event',e['id']),
                source_id=ref['id'],event_id=e['id'],relationship='lists',
                evidence={**e['metadata']['evidence'],'snapshot_sha256':registry['snapshot_hash']}) for c,e in registry_rows]
        if case_ids is not None:
            # A scoped observation cannot advance the global registry cursor or
            # attest global coverage. Per-case document evidence is retained.
            payload['psp_coverage_scopes']=[r for r in payload['psp_coverage_scopes'] if r['id']!=REGISTRY_SCOPE]
            payload['psp_coverage_checks']=[r for r in payload['psp_coverage_checks'] if r['scope_id']!=REGISTRY_SCOPE]
        if regular:
            for task in payload['psp_processing_jobs']:
                task['payload']={**task.get('payload',{}),'origin':'regular_sync'}
        store.apply(payload)
        known_ids.update(ids);processed+=len(batch)
    if case_ids is not None:
        return {'registry_cases_processed':processed,'registry_cases_expected':len(approved),
                'registry_error':None,'publication_error':None,'publications_complete':False,
                'publications_skipped':'explicit_case_scope','pn_discovery_cases':[]}
    if not remaining:
        store.apply(make_bundle([],[],scope_id=REGISTRY_SCOPE,category='registry',
                    checkpoint={'last_case_id':'','remaining_cases':0,'snapshot_hash':registry['snapshot_hash']},
                    source_url=REGISTRY_URL,parser_version=registry['parser_version'],known_case_ids=known_ids,
                    expected_case_ids=[c['id'] for c in cases]))
    saved_publication_checkpoint=store.checkpoint(PUBLICATIONS_SCOPE)
    publications=discover_publications(fetch,saved_publication_checkpoint,max_pages=publication_pages)
    if publications.get('head_unavailable'):
        # Do not refresh provenance/verified timestamps or replace the saved cursor
        # with an empty observation. The regular next run retries this source.
        return {'registry_cases_processed':processed,'registry_cases_expected':len(cases),
                'publication_error':publications['error'],'publication_technical_error':False,
                'publications_complete':False,'source_failures':[publications['failure']],
                'pn_discovery_cases':pn_discovery_cases}
    # Cursor progress is safe only when every excluded identity remains durable.
    # Replay conflict records even if their index page has moved out of this batch.
    queued=saved_publication_checkpoint.get('pending_documents',[])
    documents={q['document']['id']:deepcopy(q['document']) for q in queued}
    hints={q['document']['case_id']:deepcopy(q['case_hint']) for q in queued if q.get('case_hint')}
    documents.update({d['id']:d for d in publications['documents']})
    hints.update(publications.get('case_hints',{}))
    publications['documents']=list(documents.values());publications['case_hints']=hints
    by_id={c['id']:c for c in cases};pub_cases={};case_deferrals={}
    missing=sorted({d['case_id'] for d in publications['documents'] if d['case_id'] not in by_id and d['case_id'] in previous})
    saved={}
    for offset in range(0,len(missing),50):
        values=quote('('+','.join('"'+v+'"' for v in missing[offset:offset+50])+')',safe='')
        saved.update({c['id']:c for c in store.read('psp_cases?select=id,period,print_no,official_registry_id,legacy_id,title,psp_type,lifecycle,processing_scope,scope_reasons,metadata_hash,source_metadata&id=in.'+values) if c['id'] in missing})
    registry_documents={d['id']:d for d in registry['documents']}
    for document in publications['documents']:
        identity=document['case_id']
        case=deepcopy(by_id.get(identity) or pub_cases.get(identity) or saved.get(identity))
        if case is None:
            no=document['full_reference'].split('/')[0]
            case={'id':identity,'period':10,'print_no':no,'title':'ST '+no,'psp_type':'unknown',
                  'lifecycle':'unknown','processing_scope':'active','scope_reasons':[],
                  'source_metadata':{'source_url':PUBLICATIONS_URL},'metadata_hash':metadata_hash({'id':identity})}
        if document['published_on']>='2026-09-01':
            case['processing_scope']='active';case['scope_reasons']=sorted(set(case['scope_reasons']+['new_publication']))
        hint=publications.get('case_hints',{}).get(identity) if identity not in by_id else None
        if hint:
            old_url=case['source_metadata'].get('history_url')
            if ((case['psp_type']!='unknown' and case['psp_type']!=hint['psp_type'])
                    or (old_url and old_url!=hint['history_url'])):
                case_deferrals[identity]={'case_id':identity,'reason':'publication_case_metadata_conflict'}
            elif case['psp_type']=='unknown' or not old_url:
                case.update(psp_type=hint['psp_type'],title=hint['title'])
                case['source_metadata']={**case['source_metadata'],'history_url':hint['history_url'],
                                         'publication_case_evidence':hint}
                fields=('id','period','print_no','official_registry_id','legacy_id','title','psp_type',
                        'lifecycle','processing_scope','scope_reasons','source_metadata')
                case['metadata_hash']=metadata_hash({k:case.get(k) for k in fields})
        pub_cases[identity]=case
        richer=registry_documents.get(document['id'])
        if richer:
            publication_url=document['source_metadata']['source_url']
            publication_day=document['published_on']
            document.update(deepcopy(richer))
            document['source_metadata']['publication_source_url']=publication_url
            document['source_metadata']['publication_index_date']=publication_day
    for identity,case in pub_cases.items():
        if case['psp_type']=='unknown' or not case['source_metadata'].get('history_url'):
            case_deferrals.setdefault(identity,{'case_id':identity,'reason':'publication_case_metadata_missing'})
    conflicts={identity for identity,d in case_deferrals.items() if d['reason']=='publication_case_metadata_conflict'}
    published_documents=[d for d in publications['documents'] if d['case_id'] not in conflicts]
    checkpoint=deepcopy(publications['checkpoint'])
    if conflicts:
        checkpoint['pending_documents']=[{'document':deepcopy(d),'case_hint':hints.get(d['case_id']),
            'reason':case_deferrals[d['case_id']]['reason']} for d in publications['documents'] if d['case_id'] in conflicts]
    payload=make_bundle([c for c in pub_cases.values() if c['id'] not in conflicts],published_documents,scope_id=PUBLICATIONS_SCOPE,
        category='publications',checkpoint=checkpoint,source_url=PUBLICATIONS_URL,
        parser_version=publications['parser_version'])
    result=compare_coverage(publications['observed_ids'] if publications['source_complete'] else None,
         set(publications['observed_ids']) & ({d['id'] for d in known_docs}|{d['id'] for d in published_documents}),
         source_complete=publications['source_complete'],failed=bool(publications['error']))
    payload['psp_coverage_checks'].append({'id':stable_key('psp:coverage',PUBLICATIONS_SCOPE,publications['checkpoint'],result),
        'scope_id':PUBLICATIONS_SCOPE,'checked_at':datetime.now(timezone.utc).isoformat(),
        'parser_version':publications['parser_version'],**result})
    if regular:
        for task in payload['psp_processing_jobs']:
            task['payload']={**task.get('payload',{}),'origin':'regular_sync'}
    store.apply(payload)
    return {'registry_cases_processed':processed,'registry_cases_expected':len(cases),
            'publications_observed':len(publications['observed_ids']),'publications_complete':publications['source_complete'] and not case_deferrals,
            'publication_error':publications['error'] or ('case_metadata_incomplete' if case_deferrals else None),
            'publication_case_deferrals':list(case_deferrals.values()),
            'publication_technical_error':publications.get('technical_error',False),
            'source_failures':[publications['failure']] if publications.get('failure') else [],'writes':'shadow_only',
            'pn_discovery_cases':pn_discovery_cases}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args(argv)
    if not args.apply:
        print(json.dumps({'writes':False,'network':False,'mode':'foundation_plan','coverage_start':'2026-09-01'}))
        return 0
    # A standalone writer must not bypass the existing shared run lease.
    raise RuntimeError('Use the approved shared runner; standalone apply is disabled')


def run_shared():
    if os.getenv('PSP_FOUNDATION_ENABLED')!='true':raise RuntimeError('Foundation is disabled')
    import runtime
    from run_sync import rpc
    from foundation_report import report
    api=os.environ['SUPABASE_URL'].rstrip('/').replace('/rest/v1','')
    key=os.environ['SUPABASE_SERVICE_ROLE_KEY']
    store=FoundationStore(lambda name,payload:rpc(api,key,name,payload),lambda query:runtime.get_all(api,key,query))
    result=synchronize(store,runtime.source_get)
    if result.get('registry_error') or result['publication_error']:runtime.STATS['failed']+=1
    result['coverage_report']=report(store.read)
    print(json.dumps({'foundation':result},ensure_ascii=False))
    return result


def advance_pn(store,publisher,fetch,registers,state,deadline,*,on_ready=None,admission_only=False,targets=None):
    """One bounded document turn using existing discovery/claims/content workers.

    Only positively checked PN registers and this path's durable child jobs are
    eligible. No global watchdog, historical selection or processing-scope change.
    """
    import time
    from foundation_worker import Worker,STOPPED_DISCOVERY_CASES,BLOCKED_DAILY_PN,job
    from foundation_content import content_complete,discover_amendments
    from foundation_identity import stable_key
    from interpretation_refresh import DailyContentScope,CONTENT_HOLD_PN
    now=lambda:datetime.now(timezone.utc).isoformat()
    result=state.setdefault('foundation',{'admitted':0,'content_processed':0,'ready_documents':[],
        'blocked':[],'source_pending':[]})
    attempted=state.setdefault('_foundation_attempted',set())
    settled=state.setdefault('_foundation_settled',set())
    inspected=state.setdefault('_foundation_registers',set())
    for no in registers:
        if no in inspected:continue
        case_id='psp:10:print:'+str(no)
        if time.monotonic()>=deadline:
            result['source_pending'].append(case_id)
            continue
        cases=store.rows('psp_cases','id',case_id)
        if len(cases)!=1 or case_id in STOPPED_DISCOVERY_CASES or cases[0].get('processing_scope')!='active':
            result['blocked'].append(case_id);inspected.add(no);continue
        case=cases[0];url=f'https://www.psp.cz/sqw/ppn.sqw?o=10&ct={no}'
        try:response=fetch(url)
        except Exception as exc:
            from foundation_source_failure import expected_source_failure
            if not expected_source_failure(exc):raise
            result['source_pending'].append(case_id);inspected.add(no);continue
        try:found=discover_amendments(response.text,case,now())
        except ValueError:
            result['source_pending'].append(case_id);inspected.add(no);continue
        if not found['complete']:
            result['source_pending'].append(case_id);inspected.add(no);continue
        pairs=[(a,d) for a,d in zip(found['amendments'],found['documents']) if targets is None or a['id'] in targets]
        known={a['id']:a for a in store.by_ids('psp_amendments',[a['id'] for a,_ in pairs])}
        docs={d['id']:d for d in store.by_ids('psp_documents',[d['id'] for _,d in pairs])}
        wanted=[];pn_pins={};doc_pins={}
        for a,d in pairs:
            if a['id']in CONTENT_HOLD_PN|BLOCKED_DAILY_PN:
                result['blocked'].append(a['id']);continue
            old=known.get(a['id']);prior=docs.get(d['id'])
            if old and (old['case_id']!=case_id or old['document_id']!=d['id']):
                raise ValueError('DAILY_PN_IDENTITY_STOP')
            if prior and prior['case_id']!=case_id:raise ValueError('DAILY_DOCUMENT_IDENTITY_STOP')
            if old and prior and prior['metadata_hash']==d['metadata_hash']:
                if targets is not None:result.setdefault('confirmed_amendments',[]).append(a['id'])
                continue
            # Check the global SD identity too, not only rows of this print.
            wanted.append(a['id']);pn_pins[a['id']]=DailyContentScope.row_hash(old)if old else None
            doc_pins[a['id']]=prior['metadata_hash']if prior else None
        if targets is not None and not wanted:
            inspected.add(no)
            continue
        digest=hashlib.sha256(response.content).hexdigest()
        task=job(REGISTRY_SCOPE,'case',case_id,'discover_case',
            stable_key('daily-PN',case['metadata_hash'],digest) if targets is None else
            stable_key('daily-PN-targets',case['metadata_hash'],digest,sorted(wanted)),now(),
            {'pn_handoff':True,'origin':'regular_sync','case_metadata_hash':case['metadata_hash'],
             'registry_sha256':digest,'registry_checked_at':getattr(response,'observed_at',now()),
             'amendment_ids':wanted,'pn_preimages':pn_pins,'document_preimages':doc_pins})
        prior=store.rows('psp_processing_jobs','id',task['id'])
        inspected.add(no)
        if prior:
            if prior[0]['state']=='completed':continue
            if prior[0]['state']=='blocked':result['blocked'].append(case_id);continue
        elif wanted:
            published=publisher.apply({'psp_processing_jobs':[task]})
            if published is not True and published!=1:_daily_outcome({'uncertain_write':True})
        else:continue
        worker=Worker(store,fetch,seconds=max(.01,deadline-time.monotonic()),max_jobs=1,now=now)
        outcome=worker.run(job_ids=[task['id']],stop_on_technical=True)
        _daily_outcome(outcome)
        if not outcome['processed'] or outcome.get('blocked') or outcome.get('failed_sources'):
            result['source_pending'].append(case_id)
        new_ids=set(wanted)-set(known)
        saved=store.by_ids('psp_amendments',new_ids)
        result['admitted']+=sum(a['id'] in new_ids and a['case_id']==case_id for a in saved)
        if targets is not None and outcome['processed'] and not (outcome.get('blocked') or outcome.get('failed_sources')):
            saved_pn={a['id']:a for a in store.by_ids('psp_amendments',wanted)}
            saved_docs={d['id']:d for d in store.by_ids('psp_documents',[p+':document' for p in wanted])}
            for a,d in pairs:
                actual=saved_pn.get(a['id'],{})
                doc=saved_docs.get(d['id'],{})
                if a['id'] in wanted and actual.get('case_id')==case_id and actual.get('document_id')==d['id'] and doc.get('case_id')==case_id and doc.get('metadata_hash')==d['metadata_hash']:
                    result.setdefault('confirmed_amendments',[]).append(a['id'])
    if admission_only:
        return result
    # Native pending jobs are the durable continuation, not a new local queue.
    tasks=store.read('psp_processing_jobs?select=document_id,state&'
                     'payload->>pn_handoff=eq.true&state=in.(pending,retry,running,completed)&order=available_at.asc,enqueued_at.asc,id.asc')
    result['pending_documents']=sorted({j['document_id']for j in tasks if j.get('document_id')}-settled)
    ordered_documents=list(dict.fromkeys(j['document_id'] for j in sorted(tasks,key=lambda j:j['state']=='completed')
                                         if j.get('document_id')))
    assessments={}
    for index,did in enumerate(ordered_documents):
        if time.monotonic()>=deadline:break
        if did in attempted:continue
        attempted.add(did)
        parents=store.rows('psp_amendments','document_id',did)
        if len(parents)!=1:raise ValueError('DAILY_PN_DOCUMENT_STOP')
        identity=parents[0]['id']
        if identity in CONTENT_HOLD_PN|BLOCKED_DAILY_PN:
            result['blocked'].append(identity);continue
        case=store.one('psp_cases',parents[0]['case_id'])
        if case.get('processing_scope')!='active' or case['id']in STOPPED_DISCOVERY_CASES:
            result['blocked'].append(identity);continue
        versions=store.rows('psp_document_versions','document_id',did)
        from thematic_relevance import VERSION
        doc=store.one('psp_documents',did)
        inputs={doc['metadata_hash']}|{stable_key('part-input',doc['metadata_hash'],p['url'])for p in doc['source_metadata'].get('required_parts',[])}
        def current_analysis(rows):
            return [v for v in rows if v.get('extraction_state')=='read' and v.get('metadata',{}).get('content_analysis')
                    and inputs.intersection([v['metadata'].get('input_version'),*v['metadata'].get('input_versions',[])])]
        read=current_analysis(versions)
        if read and content_complete(doc,read):
            # The analytic commit may precede an interruption before publication.
            # An existing assessment of these exact versions/rules is the receipt.
            from urllib.parse import quote
            if identity not in assessments:
                # The canonical document IDs only seed a bounded lookup. The
                # confirmed PN row and exact version proof still decide reuse.
                cohort={identity}
                cohort.update(d.removesuffix(':document') for d in ordered_documents[index+1:index+32]
                              if d.endswith(':document'))
                cohort.difference_update(assessments)
                selected=quote('('+','.join('"'+i+'"' for i in sorted(cohort))+')',safe='')
                rows=store.read('monitor_alerts?select=entity_id,metadata&alert_type=eq.pn_relevance_assessment&'
                    'metadata->>relevance_model=eq.thematic-v1&entity_id=in.'+selected)
                assessments.update({i:[] for i in cohort})
                for row in rows:
                    assessments[row['entity_id']].append(row)
            old=assessments[identity]
            expected={(v['id'],v['content_sha256'])for v in read}
            lifecycle=case.get('source_metadata',{}).get('lifecycle')
            outcomes=[o for o in parents[0].get('source_metadata',{}).get('outcomes') or []
                      if o.get('link_state')=='verified' and o.get('evidence')]
            if any((r.get('metadata',{}).get('pn_relevance') or {}).get('version')==VERSION and
                   (r['metadata']['pn_relevance'].get('state') not in (None,'PENDING')) and
                   (r['metadata'].get('queue') or {}).get('state')!='pending' and
                   (r['metadata'].get('phase') or {}).get('case_phase')==lifecycle and
                   (r['metadata'].get('phase') or {}).get('verified_outcomes',[])==outcomes and
                   {(v['id'],v['sha256'])for v in r['metadata']['pn_relevance'].get('source_versions',[])}==expected for r in old):
                settled.add(did)
                continue
            if did not in result['ready_documents']:result['ready_documents'].append(did)
            if on_ready:on_ready(did)
            continue
        scope=DailyContentScope(store,publisher,[identity],now)
        scope.pn_handoff=True
        store.daily_content_scope=scope;store.regular_input_priority=True
        try:
            worker=Worker(store,fetch,seconds=max(.01,deadline-time.monotonic()),max_jobs=32,
                          follow_events=True,result_reconstruction=False,now=now)
            worker.ocr_forbidden=True
            outcome=worker.run(selector=scope,stop_on_technical=True)
            _daily_outcome(outcome)
            if outcome.get('blocked'):result['blocked'].append(identity)
            result['content_processed']+=outcome['processed']
            versions=store.rows('psp_document_versions','document_id',did)
            if content_complete(doc,current_analysis(versions)):
                if did not in result['ready_documents']:result['ready_documents'].append(did)
        finally:store.daily_content_scope=None
        if did in result['ready_documents'] and on_ready:on_ready(did)
    result['pending_documents']=sorted(set(result['pending_documents'])-settled-set(result['ready_documents']))
    return result


def _daily_outcome(outcome):
    if outcome.get('uncertain_write'):
        from runtime import DatabaseUnavailable
        error=DatabaseUnavailable('Daily Foundation acknowledgement unconfirmed')
        error.uncertain_write=True;error.foundation_rpc_unconfirmed=True
        raise error
    if outcome.get('technical_errors'):raise RuntimeError('Daily Foundation technical STOP')


def continue_pn(api,key,state,deadline,*,on_ready=None,admission_only=False,targets=None):
    import runtime
    from bootstrap_io import CachedStore
    from types import SimpleNamespace
    from run_sync import rpc
    store=state.get('_foundation_store')
    if store is None:
        store=CachedStore(SimpleNamespace(read=lambda q:runtime.get_all(api,key,q,count_scoped=True),
            rpc=lambda name,args:rpc(api,key,name,args)))
        # Existing receipt-backed audit projection, scoped to this run lease.
        # Full audit values are fetched only if actually inspected, with CAS.
        store.heavy_reuse=True;store.lazy_amendments=True
        store.daily_version_reads=True
        state['_foundation_store']=store
    def fetch(url):
        if '/sqw/ppn.sqw?'in url:
            response,proof=runtime.cached_source_response(url)
            response.observed_at=datetime.fromtimestamp(proof['checked_at'],timezone.utc).isoformat()
            return response
        # A byte-proven origin already checked in this invocation needs no GET.
        clock=__import__('time')
        if runtime.source_checked(url)>=clock.time()-(clock.monotonic()-runtime._started):
            return runtime.cached_source_response(url)[0]
        return runtime.source_get(url)
    return advance_pn(store,FoundationStore(store.rpc,store.read),fetch,
                      state.get('confirmed_registers',[]),state,deadline,on_ready=on_ready,admission_only=admission_only,targets=targets)


if __name__=='__main__':raise SystemExit(main())
