"""Load prior main maintenance receipts; no DB connection or mutation."""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scraper'))
from bootstrap_execution import digest
from processing_input import RESULT_CODE, code_bytes
from retry_receipts import collect

WORKFLOW_PATH='.github/workflows/historical-content.yml'


def validate_origin(run,state,workflow):
    # run.name/display_title are presentation fields (run-name can be dynamic).
    # Resolve the stable workflow ID by its exact repository path instead.
    if (str(state.get('id'))!=run or state.get('head_branch')!='main'
        or state.get('path')!=WORKFLOW_PATH or workflow.get('path')!=WORKFLOW_PATH
        or type(workflow.get('id')) is not int or type(state.get('workflow_id')) is not int
        or state['workflow_id']!=workflow['id']
        or state.get('status')!='completed' or state.get('conclusion')!='success'
        or state.get('event')!='workflow_dispatch' or type(state.get('run_attempt')) is not int
        or state['run_attempt']!=1
        or state.get('repository',{}).get('full_name')!='example-org/open-chamber'
        or not re.fullmatch('[0-9a-f]{40}',state.get('head_sha',''))):
        raise ValueError('Receipt artifact is not completed approved main maintenance')


def load(run,campaign,call):
    if not re.fullmatch(r'\d+',run):raise ValueError('Invalid receipt run')
    repo='example-org/open-chamber'
    state=json.loads(call(['api',f'repos/{repo}/actions/runs/{run}']))
    workflow=json.loads(call(['api',f'repos/{repo}/actions/workflows/historical-content.yml']))
    validate_origin(run,state,workflow)
    sha=state['head_sha']
    def source(path):
        response=json.loads(call(['api',f'repos/{repo}/contents/{path}?ref={sha}']))
        return base64.b64decode(response['content'])
    # Old artifacts predate the campaign stamp; verify the exact committed
    # campaign rather than trusting an arbitrary supplied artifact or scope.
    if digest(json.loads(source('config/bootstrap-approved-20260928.json')))!=digest(campaign):
        raise ValueError('Receipt campaign scope differs')
    legacy_code_verified=all(code_bytes(source('scraper/'+f))==code_bytes((Path('scraper')/f).read_bytes()) for f in RESULT_CODE)
    directory=Path('.sync-state/retry-download')
    if directory.exists():raise ValueError('Refusing stale receipt download directory')
    call(['run','download',run,'--repo',repo,'--name','bulk-pass-'+run,'--dir',str(directory)])
    reports=list(directory.rglob('bulk-report.json'))
    if len(reports)!=1:raise ValueError('Missing or ambiguous receipt report')
    raw=reports[0].read_bytes();report=json.loads(raw)
    if report.get('phase')!='C' or report.get('campaign_sha256',digest(campaign))!=digest(campaign):
        raise ValueError('Receipt report phase/campaign differs')
    receipts=collect(report)
    if any(type(proof) is not dict or proof.get('rpc_confirmed') is not True
           or proof.get('event_id')!=identity for identity,proof in receipts.items()):
        raise ValueError('Invalid confirmed receipt identity')
    if any(not p.get('processing_input') for p in receipts.values()) and not legacy_code_verified:
        raise ValueError('Legacy receipt parser/result code changed')
    return dict(campaign_sha256=digest(campaign),receipts=receipts,
        legacy_code_verified=legacy_code_verified,origin=dict(run_id=run,head_sha=sha,
            artifact_report_sha256=hashlib.sha256(raw).hexdigest()))


if __name__=='__main__':
    run=sys.argv[1]
    if run:
        campaign=json.loads(Path('config/bootstrap-approved-20260928.json').read_text())
        result=load(run,campaign,lambda args:subprocess.check_output(['gh',*args],text=True))
        Path('.sync-state/retry-evidence.json').write_text(json.dumps(result),encoding='utf-8')
