// Official schema/evaluator -> real Python main process environment. No sync I/O.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createRequire, register} from 'node:module';
import {spawnSync} from 'node:child_process';
import {fileURLToPath, pathToFileURL} from 'node:url';

const root=fileURLToPath(new URL('../',import.meta.url));
assert.ok(process.env.ACTIONS_VALIDATOR_DIR,'ACTIONS_VALIDATOR_DIR must name the isolated CI dependency directory');
const directory=path.resolve(process.env.ACTIONS_VALIDATOR_DIR);
const dependency=name=>path.join(directory,'node_modules',...name.split('/'));
for(const name of ['@actions/expressions','@actions/workflow-parser'])
  assert.equal(JSON.parse(fs.readFileSync(path.join(dependency(name),'package.json'),'utf8')).version,'0.3.61');

// The official 0.3.61 parser imports its bundled JSON schema without an import
// attribute. Node24 requires one. This hook affects JSON loading only; it does
// not replace/modify the official parser, evaluator, schema or workflow source.
register('data:text/javascript,'+encodeURIComponent(`
  export async function load(url,context,nextLoad) {
    return nextLoad(url,url.endsWith('.json')
      ? {...context,importAttributes:{...context.importAttributes,type:'json'}} : context);
  }
`),import.meta.url);
const {Parser,Lexer,Evaluator,data}=await import(pathToFileURL(path.join(dependency('@actions/expressions'),'dist/index.js')));
const {parseWorkflow,NoOperationTraceWriter}=await import(pathToFileURL(path.join(dependency('@actions/workflow-parser'),'dist/index.js')));
const yaml=createRequire(path.join(directory,'validator.cjs'))('yaml');
for(const name of ['sync.yml','test.yml']) {
  const parsed=parseWorkflow({name,content:fs.readFileSync(path.join(root,'.github/workflows',name),'utf8')},new NoOperationTraceWriter());
  assert.deepEqual(parsed.context.errors.getErrors(),[],name+' official schema errors');
}
const workflow=yaml.parse(fs.readFileSync(path.join(root,'.github/workflows/sync.yml'),'utf8'));
assert.equal(workflow.on.workflow_dispatch.inputs.pn_recovery.type,'boolean');
assert.equal(workflow.on.workflow_dispatch.inputs.pn_recovery.default,false);
assert.equal(workflow.on.workflow_dispatch.inputs.with_pn_content.type,'boolean');
assert.equal(workflow.on.workflow_dispatch.inputs.with_pn_content.default,false);
const step=workflow.jobs.sync.steps.find(s=>s.name==='Bounded pipeline');
assert.equal(step.env.PN_REGISTER_RECOVERY_ATTEMPTS,'0');
assert.equal(step.env.PN_RECOVERY_INPUTS,'${{ toJSON(inputs) }}');
assert.equal(step.run.trimEnd().split('\n').at(-1),'python -u scraper/run_sync.py --mode "$SYNC_MODE" --apply');
const source=step.env.PN_RECOVERY_INPUTS.slice(3,-2).trim();
const syntax=new Parser(new Lexer(source).lex().tokens,['github','inputs'],[]).parse();
const base={mode:'normal',scheduler_slot:'',pn_recovery:true};
const cases=[];
function add(name,inputs,expected=0,event='workflow_dispatch',attempt='1',pnContent=false) {
  const context=JSON.parse(JSON.stringify({github:{event_name:event},inputs}),data.reviver);
  // An absent context has no JSON value to export. Exercise an empty env value
  // at the Python boundary too; it must remain disabled, never inherit six.
  const serialized=new Evaluator(syntax,context).evaluate().coerceString()??'';
  cases.push({name,serialized,expected,event,attempt,pnContent});
}
// Preserved dispatch request44913465846, not a claim about its lost server context.
add('run44913465846-explicit-typed-request',base,6);
add('false',{...base,pn_recovery:false});
add('missing-recovery',{mode:'normal',scheduler_slot:''});
add('run44924195633-omitted-optional-slot',{mode:'normal',pn_recovery:true},6);
add('missing-mode',{scheduler_slot:'',pn_recovery:true});
add('missing-inputs',undefined);add('null-inputs',null);add('list-inputs',[]);
for(const value of [null,'','true','false','TRUE','1',0,1,6,[],{},['true']])
  add('invalid-recovery-'+JSON.stringify(value),{...base,pn_recovery:value});
for(const mode of ['watchdog','documents','evidence','invitations','agendas'])add(mode,{...base,mode});
for(const slot of ['2026-11-21-am',' ',null,false,0,[],{}])add('slot-'+JSON.stringify(slot),{...base,scheduler_slot:slot});
for(const event of ['schedule','push','pull_request',''])add('event-'+event,base,0,event);
for(const attempt of ['2','3','',null,'unexpected'])add('attempt-'+attempt,base,0,'workflow_dispatch',attempt);
add('morning-collect-typed',{mode:'collect',with_pn_content:true},0,'workflow_dispatch','1',true);
add('morning-collect-string',{mode:'collect',with_pn_content:'true'});
add('short-collect-content-flag',{mode:'collect-lite',with_pn_content:true});
add('scheduled-content-flag',{mode:'collect',with_pn_content:true},0,'schedule');

// This subprocess calls the production main(), but replaces ONLY its processing
// entry with an environment observer. Both HTTP and sockets are prohibited.
// Thus the real typed gate/env handoff runs, never a lease, DB or source request.
const python=String.raw`
import contextlib,io,json,os,sys
from unittest.mock import patch
sys.path.insert(0,os.path.join(os.getcwd(),'scraper'))
import run_sync
cases=json.load(sys.stdin)
for case in cases:
    assert run_sync.dispatch_pn_content(case['serialized'],case['event'])==case['pnContent'],case['name']
    observed=[]
    def processing(arguments):
        observed.append(os.environ['PN_REGISTER_RECOVERY_ATTEMPTS'])
        return 0
    env={'PN_RECOVERY_INPUTS':case['serialized'],'GITHUB_EVENT_NAME':case['event'],
         'GITHUB_RUN_ATTEMPT':case['attempt'] or '',
         'PN_REGISTER_RECOVERY_ATTEMPTS':'0' if case['expected']==6 else '6',
         'PSP_REGULAR_RESILIENCE':'false'}
    output=io.StringIO()
    with patch.dict(os.environ,env),patch.object(run_sync,'_main',processing), \
         patch('requests.sessions.Session.request',side_effect=AssertionError('HTTP forbidden')), \
         patch('socket.create_connection',side_effect=AssertionError('Network forbidden')), \
         contextlib.redirect_stdout(output):
        result=run_sync.main(['--mode','normal','--apply'])
    assert result==0 and observed==[str(case['expected'])],(case['name'],observed)
    proof=json.loads(output.getvalue())
    assert proof['transport_limit']==case['expected'],case['name']
    if case['expected']==6:
        assert all(proof['pn_recovery_gate'][k] for k in
                   ('inputs_object','manual','normal','empty_slot','explicit_boolean_true','first_attempt'))
print(json.dumps({'runtime_environment_cases':len(cases),'passed':len(cases)}))
`;
const run=spawnSync(process.env.ACTIONS_VALIDATOR_PYTHON||'python',['-c',python],{
  cwd:root,input:JSON.stringify(cases),encoding:'utf8',timeout:30000,
  env:{...process.env,PYTHONDONTWRITEBYTECODE:'1',SUPABASE_URL:'https://db.invalid',SUPABASE_SERVICE_ROLE_KEY:'offline-ci-only'}
});
if(run.error)throw run.error;
assert.equal(run.status,0,run.stderr+'\n'+run.stdout);
const result=JSON.parse(run.stdout);
assert.equal(result.passed,cases.length);
console.log(JSON.stringify({official_packages:'0.3.61',workflow_schema_errors:0,
  workflow:'.github/workflows/sync.yml',serialized_cases:cases.length,...result,
  recovery_default:0,rerun_limit:0,production_processing:false}));
