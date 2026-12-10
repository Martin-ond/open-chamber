"""Read-only official UNL registry adapter. No DB or legacy ID mutations."""
from datetime import datetime
from io import BytesIO
from zipfile import ZipFile, BadZipFile
import hashlib
import zlib
import json

from foundation_identity import case_id, document_id
from foundation_models import classify_scope, Activity, PRAGUE

REGISTRY_URL='https://www.psp.cz/eknih/cdrom/opendata/tisky.zip'
PARSER_VERSION='registry-1'
# Verified against current-term print histories and tisky.id_org_obd.
PERIOD_ORG={10:'174'}


def unl_rows(text, minimum_columns):
    rows=[];row=[];field=[];escaped=False
    for char in text:
        if escaped:
            field.append({'n':'\n','r':'\r','t':'\t'}.get(char,char));escaped=False
        elif char=='\\':escaped=True
        elif char=='|':row.append(''.join(field));field=[]
        elif char=='\n':
            if field and ''.join(field)!='\r':raise ValueError('UNL missing terminal delimiter')
            if row:
                if len(row)<minimum_columns:raise ValueError('Incomplete UNL row')
                rows.append(row)
            row=[];field=[]
        else:field.append(char)
    if escaped or row or field:raise ValueError('Truncated UNL snapshot')
    return rows


def registry_files(content):
    if len(content)>20_000_000:raise ValueError('Registry exceeds compressed budget')
    with ZipFile(BytesIO(content)) as archive:
        required=['tisky.unl','tisky_za.unl','druh_tisku.unl','stavy.unl','hist.unl']
        names=archive.namelist()
        required += [name for name in ['typ_stavu.unl','typ_akce.unl','prechody.unl','hist_vybory.unl','predkladatel.unl'] if name in names]
        if any(names.count(name)!=1 for name in required):raise ValueError('Missing or duplicate registry member')
        if sum(archive.getinfo(name).file_size for name in required)>40_000_000:
            raise ValueError('Registry exceeds expanded budget')
        return {name:archive.read(name).decode('cp1250') for name in required}


def psp_date(value):
    if not value:return None,'unknown'
    if len(value)==10 and '.' in value:
        return datetime.strptime(value,'%d.%m.%Y').date().isoformat(),'date'
    stamp=datetime.strptime(value,'%Y-%m-%d %H:%M').replace(tzinfo=PRAGUE)
    return stamp.isoformat(),'timestamp'


def suffix(number, post=''):
    n=int(number)
    if n<0:
        if n not in {-1,-2,-3}:raise ValueError('Unknown negative document suffix')
        result={-1:'Z',-2:'Z1',-3:'Z2'}[n]
    else:result=str(n)
    if post and int(post):
        if not 1<=int(post)<=26:raise ValueError('Unknown document postfix')
        result+=chr(ord('a')+int(post)-1)
    return result


def publication_category(psp_type, main=False):
    if main:return 'new_print'
    text=psp_type.casefold()
    if 'pozměňovací' in text or 'jiné návrhy' in text:return 'proposals'
    if 'usnesení' in text or 'stanovisko' in text:return 'positions'
    return 'other'


def metadata_hash(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf8')).hexdigest()


def parse_registry(files, period=10):
    if period not in PERIOD_ORG:raise ValueError('Unverified parliamentary period')
    kinds={r[0]:r for r in unl_rows(files['druh_tisku.unl'],3)}
    states={r[0]:r for r in unl_rows(files['stavy.unl'],6)}
    state_types={r[0]:r[1] for r in unl_rows(files.get('typ_stavu.unl',''),2)}
    actions={r[0]:r[1] for r in unl_rows(files.get('typ_akce.unl',''),2)}
    transitions={r[0]:r for r in unl_rows(files.get('prechody.unl',''),5)}
    cases={};by_official={};documents={};activity={}
    def add_document(row, case, sub=False):
        full=suffix(row[1],row[12]) if sub else suffix(row[4])
        kind=row[3] if sub else row[1]
        title=(row[5] or row[4]) if sub else (row[15] or row[10])
        typ=kinds.get(kind,[kind,'?',f'Unknown PSP type {kind}'])[2]
        value,precision=psp_date((row[14] or row[6]) if sub else (row[21] or row[12]))
        doc={'id':document_id(period,case['print_no'],full),'case_id':case['id'],
             'document_kind':'print_document','full_reference':case['print_no']+'/'+full,
             'title':title,'psp_type':typ,'category':publication_category(typ,not sub and full=='0'),
             'published_on':value if precision=='date' else None,
             'published_at':value if precision=='timestamp' else None,'published_precision':precision,
             'source_metadata':{'registry_row':row,'source_url':REGISTRY_URL,
                'document_url':(row[10] if sub else row[19]) or f'https://www.psp.cz/sqw/text/tiskt.sqw?o={period}&ct={case["print_no"]}&ct1={full}'}}
        doc['metadata_hash']=metadata_hash(doc)
        if doc['id'] in documents and documents[doc['id']]!=doc:raise ValueError('Conflicting document identity')
        documents[doc['id']]=doc
        activity[case['id']].append(Activity('document',value,REGISTRY_URL))
    for row in unl_rows(files['tisky.unl'],24):
        if row[7]!=PERIOD_ORG[period]:continue
        no=row[3]+('-E' if row[1] in {'41','45','46','47'} else '')
        identity=case_id(period,no)
        if identity in cases or row[0] in by_official:raise ValueError('Conflicting case identity')
        state=states.get(row[2]);lifecycle='unknown' if not state or state[1]=='0' else 'closed' if state[1]=='6' else 'open'
        kind=kinds.get(row[1],[row[1],'?',f'Unknown PSP type {row[1]}'])
        created,_=psp_date(row[11])
        case={'id':identity,'period':period,'print_no':no,'official_registry_id':row[0],
              'title':row[15] or row[10],'psp_type':kind[2],'lifecycle':lifecycle,
              'source_metadata':{'registry_row':row,'created_on':created,'source_url':REGISTRY_URL,
                 'history_url':f'https://www.psp.cz/sqw/historie.sqw?o={period}&t={no}'}}
        cases[identity]=case;by_official[row[0]]=case;activity[identity]=[]
        if state_types:
            case['source_metadata']['lifecycle']={'state_id':row[2],
                'label':state_types.get(state[1]) if state else None,
                'source_url':REGISTRY_URL,'status_flag':row[23] or None}
        add_document(row,case)
    if not cases:raise ValueError('Empty current-term registry is not proof of deletion')
    for row in unl_rows(files['tisky_za.unl'],16):
        if row[0] in by_official:add_document(row,by_official[row[0]],True)
    for row in unl_rows(files['hist.unl'],15):
        if row[1] not in by_official:continue
        case=by_official[row[1]]
        value,_=psp_date(row[2])
        activity[case['id']].append(Activity('parliamentary_event',value,REGISTRY_URL))
        transition=transitions.get(row[4])
        if transitions:
            origin=states.get(transition[1]) if transition else None
            destination=states.get(transition[2]) if transition else None
            case['source_metadata'].setdefault('registry_history',[]).append({
                'id':row[0],'date':row[2] or None,'vote_id':row[3] or None,'transition_id':row[4],
                'agenda_id':row[5] or None,'meeting_no':row[6] or None,'resolution_no':row[7] or None,
                'action':actions.get(transition[3]) if transition else None,'from_state':state_types.get(origin[1]) if origin else None,
                'to_state':state_types.get(destination[1]) if destination else None,
                'note':row[14] or None})
        previous=case['source_metadata'].get('latest_history_id')
        if previous is None or int(row[0])>int(previous):
            case['source_metadata']['latest_history_id']=row[0]
            case['source_metadata']['latest_history_row']=row
    for identity,case in cases.items():
        decision=classify_scope(period=period,status=case['lifecycle'],created_on=case['source_metadata']['created_on'],activity=activity[identity])
        case['processing_scope']=decision.state;case['scope_reasons']=list(decision.reasons)
        case['metadata_hash']=metadata_hash(case)
    return {'cases':list(cases.values()),'documents':list(documents.values()),'parser_version':PARSER_VERSION}


def discover_registry(fetch):
    response=fetch(REGISTRY_URL)
    result=shared_registry(response.content)
    result['snapshot_hash']=hashlib.sha256(response.content).hexdigest()
    return result


PROCESS_VERSION='registry-process-1'


def process_projection(files, registry):
    """Source-scoped facts only; never current HTML status or PN outcomes."""
    cases={c['official_registry_id']:c for c in registry['cases']}
    result={}
    for identity,case in cases.items():
        row=case['source_metadata']['registry_row']
        result[identity]={'official_print_id':identity,'print_no':case['print_no'],
            'period':case['period'],'state_id':row[2],
            'history':case['source_metadata'].get('registry_history',[]),
            'committee_assignments':[] if 'hist_vybory.unl' in files else None,
            'proposer_references':[] if 'predkladatel.unl' in files else None,
            'primary_person_id':row[8] or None,'proposer_role':row[9] or None,
            'issues':[],'current_state_verified':False,'complete':False}
    for name,minimum in [('hist_vybory.unl',7),('predkladatel.unl',4)]:
        if name not in files:continue
        try:rows=unl_rows(files[name],minimum)
        except ValueError:
            for target in result.values():target['issues'].append('malformed_'+name)
            continue
        for row in rows:
            if row[0] not in cases:continue  # Other periods are not this projection.
            target=result[row[0]]
            if name=='hist_vybory.unl':
                history={h['id'] for h in target['history']}
                if (row[3] not in history or row[2] not in {'1','2','3'}
                        or not row[1].isascii() or not row[1].isdigit() or int(row[1])<=0):
                    target['issues'].append('invalid_committee_history_link');continue
                target['committee_assignments'].append(dict(history_id=row[3],organ_id=row[1],
                    relationship=row[2],rapporteur_mp_id=row[4] or None,
                    order=row[5] or None,guarantor=row[6] or None,
                    organ_name_verified=False))
            else:
                if (not row[1].isascii() or not row[1].isdigit() or int(row[1])<=0
                        or row[3] not in {'0','1'}):
                    target['issues'].append('invalid_proposer_reference');continue
                target['proposer_references'].append(dict(person_id=row[1],order=row[2] or None,
                    relationship=row[3],person_name_verified=False))
    for target in result.values():
        history={}
        for row in target['history']:
            if row['id'] in history and history[row['id']]!=row:
                target['issues'].append('ambiguous_history_identity')
            history[row['id']]=row
        target['history']=[history[k] for k in sorted(history,key=int)]
        for field in ('committee_assignments','proposer_references'):
            if target[field] is not None:
                keys={}
                for value in target[field]:
                    identity=((value['history_id'],value['organ_id'],value['relationship'])
                              if field=='committee_assignments' else
                              (value['person_id'],value['relationship']))
                    if identity in keys and keys[identity]!=value:
                        target['issues'].append('ambiguous_'+field)
                    keys[identity]=value
                canonical={metadata_hash(v):v for v in target[field]}
                target[field]=[canonical[k] for k in sorted(canonical)]
        target['issues']=sorted(set(target['issues']))
        target['row_hash']=metadata_hash(target)
    return {target['print_no']:target for target in result.values()}


def shared_registry(content, period=10):
    """Existing parsed SQLite cache, bound to validated bytes/version/period.

    Each consumer receives its own decoded value; mutations cannot leak between
    Foundation and daily sync. The cache is disposable and never write authority.
    """
    from contextlib import closing
    import runtime
    digest=hashlib.sha256(content).hexdigest()
    key=PROCESS_VERSION+':'+PARSER_VERSION+':'+str(period)+':'+digest
    with closing(runtime.cache_db()) as db:
        cached=db.execute('select value from parsed where key=?',(key,)).fetchone()
    if cached:
        try:
            envelope=json.loads(cached[0]);value=envelope['value']
            if (envelope['source_hash']==digest and envelope['value_hash']==metadata_hash(value)
                    and value['snapshot_hash']==digest):return value
        except (ValueError,TypeError,KeyError):pass
    files=registry_files(content)
    value=parse_registry(files,period)
    value['process_metadata']=process_projection(files,value)
    value['snapshot_hash']=digest
    envelope={'source_hash':digest,'value_hash':metadata_hash(value),'value':value}
    with closing(runtime.cache_db()) as db,db:
        db.execute('insert or replace into parsed values (?,?)',(key,json.dumps(envelope,ensure_ascii=False)))
    return value


def cached_process_snapshot(*, refresh=False):
    """Daily owns refresh through the existing source cache; facts remain historical."""
    from contextlib import closing
    from email.utils import parsedate_to_datetime
    from datetime import timezone
    import sqlite3,time,runtime
    failure=None
    if refresh:
        from foundation_source_failure import expected_source_failure
        try:runtime.source_get(REGISTRY_URL)
        except Exception as exc:
            if not expected_source_failure(exc):raise
            failure=type(exc).__name__
    try:
        runtime.check_stage_source(5)
        with closing(runtime.cache_db()) as db:
            row=db.execute('select body,modified,checked,hash from sources where url=?',(REGISTRY_URL,)).fetchone()
        if not row:return {'state':'UNAVAILABLE','reason':'not_cached'}
        body,modified,checked,digest=row
        if (not isinstance(body,bytes) or hashlib.sha256(body).hexdigest()!=digest
                or not isinstance(checked,(int,float)) or not 0<=time.time()-checked<=7*86400):
            return {'state':'UNAVAILABLE','reason':'invalid_or_old_cache'}
        stamp=parsedate_to_datetime(modified) if modified else None
        if stamp is None or stamp.tzinfo is None or not 0<=time.time()-stamp.timestamp()<=7*86400:
            return {'state':'UNAVAILABLE','reason':'snapshot_age_unknown_or_old'}
        parsed=shared_registry(body)
        runtime.check_stage_source(0)
        return {'state':'CACHED_SNAPSHOT_ONLY','source_url':REGISTRY_URL,'snapshot_hash':digest,
                'snapshot_modified':stamp.astimezone(timezone.utc).isoformat(),
                'checked_at':checked,'refresh_error':failure,'process_metadata':parsed['process_metadata'],
                'registry':{'cases':parsed['cases'],'documents':parsed['documents']}}
    except (ValueError,TypeError,OverflowError,sqlite3.Error,OSError,KeyError,RuntimeError,BadZipFile,EOFError,zlib.error) as exc:
        # No network/DB transport is called here. Optional local evidence only.
        return {'state':'UNAVAILABLE','reason':type(exc).__name__}


def merge_process_metadata(metadata, snapshot, print_no):
    """Only an advisory nested key; never replace HTML or newer source evidence."""
    from copy import deepcopy
    if snapshot.get('state')!='CACHED_SNAPSHOT_ONLY':return metadata
    facts=snapshot.get('process_metadata',{}).get(str(print_no))
    if not facts or facts['issues']:return metadata
    old=(metadata or {}).get('registry_process')
    if old:
        if not isinstance(old,dict) or not isinstance(old.get('facts'),dict):return metadata
        if old.get('facts',{}).get('official_print_id')!=facts['official_print_id']:return metadata
        if old.get('facts',{}).get('row_hash')==facts['row_hash']:return metadata
        previous={h['id']:h for h in old['facts'].get('history',[])}
        incoming={h['id']:h for h in facts.get('history',[])}
        if any(incoming.get(identity)!=row for identity,row in previous.items()):
            return metadata  # Source rollback/correction needs review, not replacement.
        try:
            before=datetime.fromisoformat(old['snapshot_modified'])
            after=datetime.fromisoformat(snapshot['snapshot_modified'])
            if before.tzinfo is None or after.tzinfo is None or before>=after:return metadata
        except (ValueError,TypeError,KeyError):return metadata
    result=deepcopy(metadata or {})
    result['registry_process']={'source_url':REGISTRY_URL,'snapshot_hash':snapshot['snapshot_hash'],
        'snapshot_modified':snapshot['snapshot_modified'],'parser_version':PROCESS_VERSION,
        'authority':'historical_snapshot_only','facts':deepcopy(facts)}
    return result
