from copy import deepcopy
from pathlib import Path
import pytest
from provenance_enrichment import validate
from foundation_store import source_row
from foundation_identity import stable_key
from psp_publications import parse_page


def fixture():
    url='https://www.psp.cz/sqw/tisky.sqw?str=2&O=10&tx=1'
    html=(Path(__file__).parent/'fixtures/foundation/publications-page2.html').read_text(encoding='utf-8')
    d=deepcopy(parse_page(html,url)['documents'][0])
    old_url='https://www.psp.cz/sqw/tisky.sqw?tx=1'
    d['source_metadata']['publication_source_url']=old_url
    a=deepcopy(d);a['source_metadata']['publication_source_url']=url
    refs=[source_row(u,'publications','publications-1','2026-10-03T00:00:00Z') for u in (old_url,url)]
    links=[dict(id=stable_key('psp:source-link',s['id'],'document',d['id']),source_id=s['id'],document_id=d['id'],relationship='lists',evidence={}) for s in refs]
    kw=dict(before_links=links[:1],after_links=links,before_sources=refs[:1],after_sources=refs,
        before_versions=[dict(id='v',content_sha256='hash',metadata={'interpreter_version':'v1'})],
        after_versions=[dict(id='v',content_sha256='hash',metadata={'interpreter_version':'v1'})],
        source_bodies={url:html.encode('cp1250')},approved_cases={d['case_id']})
    return d,a,kw


def test_provenance_superset_and_preserved_url_history():
    b,a,k=fixture();v=validate(b,a,**k)
    assert v['state']=='SAFE' and len(v['proofs'])==1
    a['source_metadata']['publication_source_url']=b['source_metadata']['publication_source_url']
    assert validate(b,a,**k)['state']=='SAFE'


@pytest.mark.parametrize('attack', ['removal','source_conflict','version','content','interpretation','case','result','out_of_scope','wrong_source_membership','no_source_bytes','old_evidence_changed'])
def test_unsafe_rejected(attack):
    b,a,k=fixture()
    if attack=='removal':k['after_links']=k['after_links'][1:]
    elif attack=='source_conflict':k['after_sources'][1]['canonical_url']='https://www.psp.cz/wrong'
    elif attack=='version':k['after_versions'][0]['id']='v2'
    elif attack=='content':k['after_versions'][0]['content_sha256']='other'
    elif attack=='interpretation':k['after_versions'][0]['metadata']['interpreter_version']='v2'
    elif attack=='case':a['case_id']='wrong'
    elif attack=='result':a['source_metadata']['result']='accepted'
    elif attack=='out_of_scope':k['after_links'][1]['document_id']='other'
    elif attack=='wrong_source_membership':a['source_metadata']['document_url']='https://www.psp.cz/sqw/text/tiskt.sqw?o=10&ct=1&ct1=0';b['source_metadata']['document_url']=a['source_metadata']['document_url']
    elif attack=='no_source_bytes':k['source_bodies']={}
    elif attack=='old_evidence_changed':k['after_links']=deepcopy(k['after_links']);k['after_links'][0]['evidence']={'replacement':True}
    assert validate(b,a,**k)['state']=='REVIEW_REQUIRED'
