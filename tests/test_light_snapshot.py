from copy import deepcopy
import json
import hashlib
import pytest
from bootstrap_execution import digest
from foundation_pilot import LEGACY,FOUNDATION
from light_snapshot import capture,verify,processing_view,HEAVY


class API:
    def __init__(self):
        self.calls=0;self.bytes=0;self.seconds=0;self.full=[];self.text_reads=0
        self.tables={t:[] for t in {**LEGACY,**FOUNDATION}}
        self.tables['psp_cases']=[{'id':'c'}]
        self.tables['psp_documents']=[{'id':'d','case_id':'c'}]
        self.tables['psp_document_versions']=[dict(id='v',document_id='d',extracted_text='unchanged text',
            extraction_state='read',content_sha256='stored hash',metadata={})]
        self.tables['psp_source_links']=[{'id':'s','version_id':'v'}]
        self.tables['psp_amendments']=[dict(id=str(n),case_id='c',document_id='d',source_metadata={
            'outcomes':[], 'result_checks':{'plenary':{'state':'pending'}},
            'result_check_audit':{'old':{'evidence':'x'*800_000}}}) for n in (67,189,77)]

    def account(self,v):
        self.calls+=1;self.bytes+=len(json.dumps(v).encode());return deepcopy(v)

    def read(self,q):
        from urllib.parse import parse_qs
        table,_,query=q.partition('?');params=parse_qs(query);rows=self.tables[table]
        if 'id' in params:
            ids=set(params['id'][0][4:-1].split(','));rows=[r for r in rows if r['id'] in ids]
        if params.get('select')==['id,extracted_text']:
            self.text_reads+=1;rows=[{k:r[k] for k in ('id','extracted_text')} for r in rows]
        return self.account(rows)

    def rpc(self,name,args):
        table=args['p_table']
        if table in LEGACY:
            return self.account(dict(contract=1,table=table,kind='table_digest',total=len(self.tables[table]),sha256=digest(self.tables[table])))
        rows=sorted(self.tables[table],key=lambda x:x['id'])
        if args.get('p_ids') is not None:rows=[r for r in rows if r['id'] in args['p_ids']]
        total=len(rows);cursor=args.get('p_after');rows=[r for r in rows if cursor is None or r['id']>cursor]
        limit=args.get('p_limit',16);more=len(rows)>limit;rows=rows[:limit];proofs=[]
        for r in rows:
            p={'id':r['id'],'row_hash':digest(r)}
            if args.get('p_full'):
                self.full.append((table,r['id']));p['full_row']=r
            elif args.get('p_known',{}).get(r['id'])!=p['row_hash']:
                projected=deepcopy(r)
                if table=='psp_amendments':
                    meta=projected['source_metadata'];history=meta.pop('result_check_audit',{})
                    p.update(audit_present='result_check_audit' in r['source_metadata'],
                        audit_hash=digest(history),metadata_hash=digest(r['source_metadata']),
                        audit_entries={k:digest(v) for k,v in history.items()})
                else:p['text_hash']=hashlib.sha256(json.dumps(projected.pop('extracted_text'),ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
                p['projection']=projected
            proofs.append(p)
        return self.account(dict(contract=1,table=table,total=total,rows=proofs,
            complete=not more,next=rows[-1]['id'] if more else None))


CAMPAIGN={'documents':[{'id':'d','case_id':'c'}]}


def test_unchanged_heavy_cases_never_read_full_audit():
    api=API();before=capture(api);after=capture(api,before)
    assert api.full==[]
    assert verify(before,after,CAMPAIGN)['result_audit_preserved']
    assert 'result_check_audit' not in before['psp_amendments'][0]['source_metadata']


def test_changed_result_reads_only_changed_pn_and_preserves_history():
    api=API();before=capture(api)
    api.tables['psp_amendments'][0]['source_metadata']['result_checks']['plenary']['state']='review'
    api.tables['psp_amendments'][0]['source_metadata']['result_check_audit']['new']={'reason':'append'}
    after=capture(api,before)
    assert api.full==[('psp_amendments','67')]
    assert verify(before,after,CAMPAIGN)['result_audit_preserved']


@pytest.mark.parametrize('mutation', ['audit','text','outcome','provenance','null'])
def test_no_false_pass_for_hidden_corruption(mutation):
    api=API()
    if mutation=='outcome':api.tables['psp_amendments'][0]['source_metadata']['outcomes']=[{'result':'accepted'}]
    before=capture(api);a=api.tables['psp_amendments'][0]['source_metadata']
    if mutation=='audit':a['result_check_audit']['old']={'evidence':'corrupt'}
    elif mutation=='text':api.tables['psp_document_versions'][0]['extracted_text']='corrupt, same declared content hash'
    elif mutation=='outcome':a['outcomes']=[]
    elif mutation=='provenance':a['source_url']='changed'
    else:a['missing_before']=None
    after=capture(api,before)
    # Outside scope every provenance/representation mutation must be rejected.
    campaign={'documents':[]} if mutation in ('provenance','null') else CAMPAIGN
    with pytest.raises(ValueError):verify(before,after,campaign)


def test_text_loaded_only_when_processing_needs_it_and_reused_within_lease():
    api=API();s=capture(api);view=processing_view(s,api)
    assert not api.full
    assert view['psp_document_versions'][0].get('extracted_text')=='unchanged text'
    after=capture(api,s)
    assert processing_view(after,api)['psp_document_versions'][0]['extracted_text']=='unchanged text'
    assert api.full==[] and api.text_reads==1


def test_receipt_race_fails_targeted_read():
    api=API();before=capture(api)
    api.tables['psp_amendments'][0]['source_metadata']['new']=1
    original=api.rpc
    def race(name,args):
        if args.get('p_full'):api.tables['psp_amendments'][0]['source_metadata']['new']=2
        return original(name,args)
    api.rpc=race
    with pytest.raises(ValueError,match='changed after receipt'):capture(api,before)


def test_legacy_hidden_content_change_fails_digest_guard():
    api=API();api.tables['events']=[{'id':'event','hidden':'before'}]
    before=capture(api);api.tables['events'][0]['hidden']='after'
    after=capture(api,before)
    with pytest.raises(ValueError,match='Legacy content changed'):verify(before,after,CAMPAIGN)


def test_request_timeout_must_fit_shutdown_reserve(monkeypatch):
    from bootstrap_io import MeasuredAPI
    import bootstrap_io
    monkeypatch.setattr(bootstrap_io.time,'monotonic',lambda:100)
    api=MeasuredAPI('https://invalid','not-a-secret');api.read_deadline=129
    with pytest.raises(RuntimeError,match='lease reserve'):api.read('psp_amendments?select=id')
    assert api.calls==0


def test_zero_raw_counter_on_nonempty_response_is_unknown_not_zero_egress():
    from bootstrap_io import MeasuredAPI
    from types import SimpleNamespace
    response=SimpleNamespace(content=b'not-empty',raw=SimpleNamespace(tell=lambda:0),raise_for_status=lambda:None)
    api=MeasuredAPI('https://invalid','not-a-secret',session=SimpleNamespace(request=lambda *a,**k:response))
    api.request('GET','table')
    assert api.bytes==9 and api.wire_measured_calls==0
