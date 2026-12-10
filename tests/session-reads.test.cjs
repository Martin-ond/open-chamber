const test=require('node:test'),assert=require('node:assert/strict');
const {sessionReads}=require('../app/core.js');
test('Session reads share concurrent and fresh responses, expire and never cache failures',async()=>{
 let now=0,calls=0,finish;const c=sessionReads({now:()=>now,ttl:10,maxAge:20});
 const read=()=>{calls++;return new Promise(r=>finish=r);};
 const a=c.read('same',read),b=c.read('same',read);await Promise.resolve();
 assert.equal(calls,1);finish(['value']);assert.deepEqual(await a,await b);
 await c.read('same',read);assert.equal(calls,1);
 now=11;await assert.rejects(c.read('same',()=>{calls++;throw Error('402');}),/402/);
 assert.deepEqual(await c.read('same',()=>['new']),['new']);
 now=40;assert.equal(c.peek('same'),null);
});
test('Logout clears cached and pending private results, including a queued cache hit',async()=>{
 const c=sessionReads();await c.read('x',()=>['private']);const hit=c.read('x',()=>[]);c.clear();await assert.rejects(hit,/AUTH/);
 let finish;const pending=c.read('pending',()=>new Promise(r=>finish=r));await Promise.resolve();
 c.clear();finish(['old user']);await assert.rejects(pending,/AUTH/);
 assert.equal(c.peek('x'),null);assert.equal(c.peek('pending'),null);
 assert.deepEqual(await c.read('pending',()=>['new user']),['new user']);
});
test('Session cache bounds retained memory and entries without truncating results',async()=>{
 const c=sessionReads({maxEntries:2,maxBytes:100});for(const k of ['a','b','c'])await c.read(k,()=>[k]);
 assert.equal(c.peek('a'),null);const huge='x'.repeat(100);assert.equal(await c.read('large',()=>huge),huge);assert.equal(c.peek('large'),null);
});
