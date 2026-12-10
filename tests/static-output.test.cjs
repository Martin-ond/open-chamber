const test=require('node:test'),assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');
const {readFileSync,readdirSync,existsSync}=require('node:fs');
const {resolve}=require('node:path');
test('Deployment contains only frontend assets and all HTML references resolve',()=>{
 const root=resolve(__dirname,'..');
 execFileSync(process.execPath,['scripts/build-frontend.mjs'],{cwd:root});
 const config=JSON.parse(readFileSync(resolve(root,'vercel.json'),'utf8'));
 const output=resolve(root,config.outputDirectory);
 assert.deepEqual(readdirSync(output),['app']);
 assert.deepEqual(readdirSync(resolve(output,'app')).sort(),['app-v2.js','core.js','foundation','index.html','pn-relevance-ui.js','relevance-ui.js','senate.css','senate.js','styles.css','workspace-topics.js','workspace.css','workspace.js']);
 assert.deepEqual(readdirSync(resolve(output,'app/foundation')).sort(),['data.js','information-view.js','information.css','model.js','project.js']);
 assert(!existsSync(resolve(output,'app/foundation-preview')));
 const entry=config.rewrites.find(x=>x.source==='/').destination;
 const html=readFileSync(resolve(output,'.'+entry+'.html'),'utf8');
 const topics={};require('node:vm').runInNewContext(readFileSync(resolve(output,'app/workspace-topics.js'),'utf8'),{window:topics});
 assert(topics.OC_CALENDAR_TITLE_PHRASES['Hazard a ochrana hráčů'].includes('ochrana hráčů'));
 assert(!topics.OC_CALENDAR_TITLE_PHRASES['Hazard a ochrana hráčů'].includes('hazard'));
 assert(!html.includes('FOUNDATION_UI:true'),'Candidate UI must remain disabled by default');
 const assets=[...html.matchAll(/(?:src|href)="([^"?#]+)(?:[^" ]*)"/g)].map(m=>m[1]);
 assert.equal(assets.length,15);
 for(const asset of assets)assert(existsSync(resolve(output,'.'+asset)),asset);
 for(const name of ['scraper','supabase','docs','config','.backups','package.json'])assert(!existsSync(resolve(output,name)),name);
});
test('Approved cutover enables UI only with both release and build gates',()=>{
 const root=resolve(__dirname,'..');
 assert.equal(JSON.parse(readFileSync(resolve(root,'config/release-gates.json'),'utf8')).foundation_ui,true);
 execFileSync(process.execPath,['scripts/build-frontend.mjs'],{cwd:root,env:{...process.env,PSP_FOUNDATION_UI:'true'}});
 const output=JSON.parse(readFileSync(resolve(root,'vercel.json'),'utf8')).outputDirectory;
 assert(readFileSync(resolve(root,output,'app/index.html'),'utf8').includes('FOUNDATION_UI:true'));
 execFileSync(process.execPath,['scripts/build-frontend.mjs'],{cwd:root,env:{...process.env,PSP_FOUNDATION_UI:'false'}});
 assert(!readFileSync(resolve(root,output,'app/index.html'),'utf8').includes('FOUNDATION_UI:true'));
});
test('One information renderer in production and preview without temporary selector',()=>{
 const root=resolve(__dirname,'..'),output=JSON.parse(readFileSync(resolve(root,'vercel.json'),'utf8')).outputDirectory;
 for(const mode of ['production','preview']){
  execFileSync(process.execPath,['scripts/build-frontend.mjs'],{cwd:root,env:{...process.env,VERCEL_ENV:mode}});
  assert(!readFileSync(resolve(root,output,'app/index.html'),'utf8').includes('INFORMATION_UI'));
  assert(!existsSync(resolve(root,output,'app/foundation/view.js')));
  const app=readFileSync(resolve(root,output,'app/app-v2.js'),'utf8');
  assert(!app.includes('PSPFoundationUI'));assert(!app.includes('INFORMATION_UI'));
  assert(app.includes('window.PSPInformationUI.create'));
 }
});
