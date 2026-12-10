// Deliberately publish only these assets, never the repository root.
import {mkdirSync,copyFileSync,readdirSync,lstatSync,readFileSync,writeFileSync,existsSync,unlinkSync,rmdirSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {resolve,join,relative} from 'node:path';

const root=fileURLToPath(new URL('../',import.meta.url));
const output=resolve(root,'.vercel-static');
const files=['app/index.html','app/styles.css','app/core.js','app/relevance-ui.js','app/pn-relevance-ui.js','app/app-v2.js','app/senate.js','app/senate.css','app/workspace.js','app/workspace.css'];
const catalog='app/workspace-topics.js';
files.push(...['model.js','project.js','data.js','information-view.js','information.css'].map(name=>'app/foundation/'+name));
const retired=['app/foundation/view.js', ...['index.html','preview.css','preview.js','model.js','project.js','data.js'].map(name=>'app/foundation-preview/'+name)];
mkdirSync(output,{recursive:true});
// Refuse unexpected leftovers or symlinks instead of silently publishing them.
function check(dir){
 if(lstatSync(dir).isSymbolicLink())throw Error('Symlink in static output');
 for(const name of readdirSync(dir)){
  const path=join(dir,name),key=relative(output,path).replaceAll('\\','/'),stat=lstatSync(path);
  if(stat.isSymbolicLink())throw Error('Symlink in static output: '+key);
  if(stat.isDirectory()&&['app','app/foundation','app/foundation-preview'].includes(key))check(path);
  else if(!stat.isFile()||!files.includes(key)&&key!==catalog&&!retired.includes(key))throw Error('Unexpected static output: '+key);
 }
}
const topicRules=JSON.parse(readFileSync(join(root,'config/thematic-topics.json'),'utf8')).topics;
const topicGroups=JSON.parse(readFileSync(join(root,'config/workspace-topic-groups.json'),'utf8'));
const ruleByNumber=new Map(topicRules.map(rule=>[Number(rule.id.split('-').at(-1)),rule]));
const assigned=new Set();
const navigation=Object.fromEntries(Object.entries(topicGroups).map(([name,numbers])=>[name,[...new Set(numbers.map(number=>{
 const rule=ruleByNumber.get(number);
 if(!rule)throw Error('Unknown topic rule: '+number);
 assigned.add(rule.id);
 return rule.topic;
}))]]));
if(assigned.size!==topicRules.length)throw Error('Topic navigation must cover every active rule.');
check(output);
// Remove only the explicit obsolete build assets after validation; never publish
// the standalone development preview or fixture loader alongside production.
for(const file of retired)if(existsSync(join(output,file)))unlinkSync(join(output,file));
if(existsSync(join(output,'app/foundation-preview')))rmdirSync(join(output,'app/foundation-preview'));
mkdirSync(join(output,'app'),{recursive:true});
mkdirSync(join(output,'app/foundation'),{recursive:true});
const platformRule=topicRules.find(rule=>rule.id==='topic-rule-02');
const titlePatterns={[platformRule.topic]:platformRule.regulated_subjects.filter(pattern=>pattern.startsWith('platformov'))};
const calendarTitlePhrases={};
for(const {topic,direct} of topicRules){
 const phrases=[...direct,...topic.split(/,\s*|\s+a\s+/u)].filter(phrase=>phrase.trim().split(/\s+/u).length>1);
 const forms=phrases.filter(phrase=>/^ochrana /iu.test(phrase)).flatMap(phrase=>
  ['ochrany','ochranu','ochraně','ochranou'].map(form=>form+phrase.slice('ochrana'.length)));
 calendarTitlePhrases[topic]=[...new Set([...(calendarTitlePhrases[topic]||[]),...phrases,...forms])];
}
writeFileSync(join(output,catalog),'window.OC_TOPIC_GROUPS='+JSON.stringify(navigation)+';\nwindow.OC_TITLE_TOPIC_PATTERNS='+JSON.stringify(titlePatterns)+';\nwindow.OC_CALENDAR_TITLE_PHRASES='+JSON.stringify(calendarTitlePhrases)+';\n');
for(const file of files){
 const source=join(root,file);
 if(!lstatSync(source).isFile()||lstatSync(source).isSymbolicLink())throw Error('Invalid frontend asset: '+file);
 copyFileSync(source,join(output,file));
}
// An explicit build-time gate; default builds retain the legacy production UI.
// Enabling this on a production build is a separately approved release action.
const releaseGates=JSON.parse(readFileSync(join(root,'config/release-gates.json'),'utf8'));
if(releaseGates.foundation_ui===true&&process.env.PSP_FOUNDATION_UI==='true'){
 const index=join(output,'app/index.html');
 const preview=process.env.PSP_WORKSPACE_PREVIEW==='true'?'PREVIEW_READ_ONLY:true,':'';
 writeFileSync(index,readFileSync(index,'utf8').replace('window.PSP_CONFIG={','window.PSP_CONFIG={FOUNDATION_UI:true,'+preview));
}
console.log('Static output: '+[...files,catalog].join(', '));
