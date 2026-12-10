// Parse the unchanged export once, spooling rows for FK-ordered bounded restore.
import {createReadStream,openSync,writeFileSync,closeSync,mkdtempSync,rmSync} from 'node:fs';
import {join} from 'node:path';
import {pipeline} from 'node:stream/promises';
import {createInterface} from 'node:readline';
import parser from 'stream-json';
import Assembler from 'stream-json/assembler.js';

export async function spoolBackup(file,parent){
 const directory=mkdtempSync(join(parent,'restore-rows-'));
 const metadata=Object.create(null),tables=Object.create(null);
 let state='root',key,table,fd,assembler,kind;
 const fail=()=>{throw Error('Invalid backup structure')};
 const start=(token,type)=>{assembler=new Assembler();kind=type;consume(token)};
 const consume=token=>{
  assembler.consume(token);
 };
 try{
  await pipeline(createReadStream(file),parser({streamValues:false}),async tokens=>{
   for await(const token of tokens){
    if(assembler){consume(token)}
    else if(state==='root'){if(token.name!=='startObject')fail();state='key';continue}
    else if(state==='key'){
     if(token.name==='endObject'){state='done';continue}
     if(token.name!=='keyValue'||Object.hasOwn(metadata,token.value))fail();
     key=token.value;metadata[key]=undefined;state='value';continue;
    }else if(state==='value'){
     if(key==='tables'){if(token.name!=='startObject')fail();state='table-key';continue}
     start(token,'metadata');
    }else if(state==='table-key'){
     if(token.name==='endObject'){state='key';continue}
     if(token.name!=='keyValue'||!/^[a-z_][a-z0-9_]*$/.test(token.value)||Object.hasOwn(tables,token.value))fail();
     table=token.value;const path=join(directory,table+'.jsonl');
     tables[table]={count:0,read:async function*(){
      const input=createReadStream(path,{encoding:'utf8'}),lines=createInterface({input,crlfDelay:Infinity});
      try{for await(const line of lines)yield JSON.parse(line)}finally{lines.close();input.destroy()}
     }};
     fd=openSync(path,'wx');state='table-array';continue;
    }else if(state==='table-array'){
     if(token.name!=='startArray')fail();state='row';continue;
    }else if(state==='row'){
     if(token.name==='endArray'){closeSync(fd);fd=undefined;state='table-key';continue}
     if(token.name!=='startObject')fail();start(token,'row');
    }else fail();
    if(assembler?.done){
     if(kind==='row'){writeFileSync(fd,JSON.stringify(assembler.current)+'\n');tables[table].count++}
     else{metadata[key]=assembler.current;state='key'}
     assembler=undefined;
    }
   }
  });
  if(state!=='done'||assembler||!Object.hasOwn(metadata,'tables'))fail();
  metadata.tables=tables;
  return {backup:metadata,close:()=>rmSync(directory,{recursive:true,force:true})};
 }catch(error){if(fd!==undefined)closeSync(fd);rmSync(directory,{recursive:true,force:true});throw error}
}
