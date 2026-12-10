"""The existing committee parser path, shared with receipt validation."""
from amendment_interpretation import procedure_map, merge_procedures
from foundation_events import committee_recommendations
from procedural_mapping import cross_document_map


def parse(store, doc, version, events):
    bodies={e['body_id'] for e in events if e.get('body_id') and e['body_id']!='PSP'}
    if len(bodies)!=1:raise ValueError('Ambiguous committee evidence body')
    amendments=store.rows('psp_amendments','case_id',doc['case_id'])
    mappings=[procedure_map(version['extracted_text'],{a['sd_no'] for a in amendments},
                            version['metadata']['source_url'],version['id'])]
    if len(events)==1:
        for definition in store.rows('psp_documents','case_id',doc['case_id']):
            if definition.get('document_kind')!='print_document' or definition.get('category')!='proposals':continue
            versions=[v for v in store.rows('psp_document_versions','document_id',definition['id']) if v['extraction_state']=='read']
            if len(versions)!=1:continue
            outputs=[store.one('psp_parliamentary_events',r['event_id'])
                     for r in store.rows('psp_event_documents','document_id',definition['id']) if r['relationship']=='output']
            mappings.append(cross_document_map(doc,version,events[0],definition,versions[0],amendments,
                            [e['body_id'] for e in outputs if e.get('body_id')]))
    mapping=merge_procedures(mappings)
    outcomes=committee_recommendations(version['extracted_text'],{a['sd_no'] for a in amendments},
                version['metadata']['source_url'],next(iter(bodies)),procedures=mapping)
    return amendments,mapping,outcomes
