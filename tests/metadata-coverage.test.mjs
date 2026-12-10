import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {existsSync} from 'node:fs';
import {PGlite} from '@electric-sql/pglite';
const db=new PGlite();
try {
 await db.exec(`create schema monitoring_private;
 create table monitoring_private.sync_lease(expires_at timestamptz);
 create table psp_processing_jobs(id text,state text);
 create table psp_amendments(id text,case_id text);
 create table psp_documents(id text,case_id text,document_kind text);
 create table protected_evidence(id text,body text);
 insert into protected_evidence values ('original','preserve');
 create table psp_coverage_scopes(id text primary key);
 create table psp_coverage_checks(id text primary key,scope_id text,dimension text,checked_at timestamptz,actual_count int,details jsonb);
 insert into psp_documents values ('d','c','print_document'),('pn-doc','c','written_amendment');`);
 const payload={scopes:[{id:'c:documents'}],checks:[{id:'new',scope_id:'c:documents',dimension:'evidence',checked_at:'2026-09-28',actual_count:1,details:{expected_ids:['d'],previous_check_id:null}}]};
 const python=existsSync('.tools/python/python.exe')?'.tools/python/python.exe':'python3';
 const sql=execFileSync(python,['-X','utf8','-B','-c',"import sys,json;sys.path.insert(0,'.');from scripts.prepare_metadata_coverage import sql;print(sql(json.load(sys.stdin)))"],{input:JSON.stringify(payload),encoding:'utf8'});
 await db.exec(sql);
 assert.equal((await db.query('select count(*)::int as n from psp_coverage_checks')).rows[0].n,1);
 assert.equal((await db.query('select body from protected_evidence')).rows[0].body,'preserve');
 await assert.rejects(db.exec(sql),/Coverage drift/);
 await db.exec('rollback');
 assert.equal((await db.query('select count(*)::int as n from psp_documents')).rows[0].n,2);
 console.log('PASS append-only metadata coverage, print-only denominator, replay guard, source preservation');
} finally {await db.close();}
