"""Small sequential official-source probe. Never reads credentials or writes to a database."""
import json
import time
from pathlib import Path
import argparse
import socket
import subprocess
import os
import sys
import tempfile
import hashlib
import re
from urllib.parse import urlsplit

PSP_ONCE=(
 ('curl','https://www.psp.cz/sqw/ppn.sqw'),
 ('requests','https://www.psp.cz/sqw/ppn.sqw?o=10&ct=47'),
 ('curl','https://www.psp.cz/sqw/ppn.sqw?o=10&ct=47'),
 ('curl','https://public.psp.cz/sqw/ppn.sqw?o=10&ct=47'),
 ('curl','https://psp.cz/sqw/ppn.sqw?o=10&ct=47'))
# Leave headroom for client read buffers; no response is allowed to use 1 MB.
PSP_BODY_CAP=900_000


def psp_requests_child(url,path):
 import requests
 start=time.monotonic();count=0;received=0;report={}
 try:
  with requests.Session() as session:
   session.trust_env=False  # No ambient proxy credentials, netrc or cookies.
   session.mount('https://',requests.adapters.HTTPAdapter(max_retries=0))
   with session.get(url,timeout=(5,10),allow_redirects=False,stream=True,
        headers={'User-Agent':'Parlament-Monitoring/3.0','Accept-Encoding':'identity'}) as response:
    report.update(http_status=response.status_code,headers_seconds=response.elapsed.total_seconds())
    with Path(path).open('wb') as body:
     for chunk in response.raw.stream(8192,decode_content=False):
      received+=len(chunk)
      if count+len(chunk)>PSP_BODY_CAP:raise ValueError('size')
      body.write(chunk);count+=len(chunk)
 except Exception as exc:
  # Messages, response bodies, environment and exception payloads are never logged.
  report['error_type']='RESPONSE_SIZE_STOP' if type(exc)is ValueError else type(exc).__name__
 report.update(seconds=time.monotonic()-start,bytes=received,dns_seconds=None,tcp_seconds=None,tls_seconds=None)
 print(json.dumps(report),flush=True)


def psp_once_worker():
 start=time.monotonic();reports=[];total=0
 try:
  version=subprocess.run(['curl','-q','--version'],capture_output=True,text=True,timeout=2)
  match=re.match(r'curl (\d+)\.(\d+)\.(\d+)',version.stdout)
  if version.returncode or not match or tuple(map(int,match.groups()))<(8,4,0):raise ValueError('Unsupported curl')
 except (OSError,ValueError,subprocess.TimeoutExpired):
  print(json.dumps({'profile':'psp-register-once','status':'FAIL','error_type':'CURL_SIZE_GUARD_UNAVAILABLE','requests':0}),flush=True)
  return 1
 with tempfile.TemporaryDirectory(prefix='psp-register-once-') as folder:
  for index,(client,url) in enumerate(PSP_ONCE,1):
   remaining=88-(time.monotonic()-start)
   if remaining<16:break
   parsed=urlsplit(url)
   assert parsed.scheme=='https' and parsed.hostname in ('www.psp.cz','public.psp.cz','psp.cz')
   assert parsed.path=='/sqw/ppn.sqw' and not parsed.username and not parsed.password
   body=Path(folder)/str(index);wall=time.monotonic()
   item={'request':index,'transport':client,'hostname':parsed.hostname,'path':parsed.path,'query':parsed.query}
   if client=='curl':
    command=['curl','-q','--silent','--http1.1','--globoff','--proto','=https','--connect-timeout','5',
      '--max-time','15','--max-filesize',str(PSP_BODY_CAP),'--retry','0','--header','Accept-Encoding: identity',
      '--user-agent','Parlament-Monitoring/3.0','--output',str(body),'--write-out','%{json}','--url',url]
   else:command=[sys.executable,str(Path(__file__).resolve()),'--psp-request-child',url,str(body)]
   try:
    process=subprocess.run(command,capture_output=True,text=True,timeout=min(16,remaining))
    try:
     raw=json.loads(process.stdout)
     if not isinstance(raw,dict):raise ValueError('Invalid result')
    except (ValueError,TypeError):raw={};item['error_type']='INVALID_CLIENT_RESULT'
    if client=='curl':
     for key in ('http_code','time_namelookup','time_connect','time_appconnect','time_starttransfer','time_total','size_download','ssl_verify_result'):
      item[key]=raw.get(key)
     if process.returncode and 'error_type'not in item:item['error_type']={6:'DNSResolutionError',7:'TCPConnectionError',28:'Timeout',35:'TLSHandshakeError',60:'TLSVerificationError',63:'RESPONSE_SIZE_STOP'}.get(process.returncode,'CurlTransportError')
     item['phase']=('http_response'if raw.get('http_code')else'tls_or_after_tcp'if raw.get('time_connect')else'tcp_or_dns'if raw.get('time_namelookup')else'unresolved')
     if process.returncode in (6,7,35,60):item['phase']={6:'dns',7:'tcp',35:'tls',60:'tls_verification'}[process.returncode]
    else:
     for key in ('http_status','headers_seconds','seconds','bytes','dns_seconds','tcp_seconds','tls_seconds','error_type'):
      if key in raw:item[key]=raw[key]
     item['phase']='connection_establishment'if raw.get('error_type')=='ConnectTimeout'else'unresolved'if raw.get('error_type')else'http_response'
    if process.returncode and 'error_type'not in item:item['error_type']='CLIENT_EXIT_STOP'
   except subprocess.TimeoutExpired:item.update(error_type='PROCESS_DEADLINE_STOP',phase='unresolved')
   data=body.read_bytes()if body.exists()else b''
   if len(data)>PSP_BODY_CAP:raise RuntimeError('RESPONSE_SIZE_STOP')
   item.update(retained_bytes=len(data),sha256=hashlib.sha256(data).hexdigest(),wall_seconds=time.monotonic()-wall)
   total+=max(len(data),int(item.get('size_download')or item.get('bytes')or 0))
   reports.append(item);print(json.dumps(item),flush=True)
   if total>5_000_000:raise RuntimeError('TOTAL_SIZE_STOP')
   if item.get('error_type')in ('RESPONSE_SIZE_STOP','PROCESS_DEADLINE_STOP','INVALID_CLIENT_RESULT','CLIENT_EXIT_STOP'):break
 result={'profile':'psp-register-once','requests':len(reports),'body_bytes':total,'seconds':time.monotonic()-start,
         'status':'PASS'if len(reports)==5 and all(not x.get('error_type')and x.get('http_status',x.get('http_code'))==200 for x in reports)else'FAIL'}
 print(json.dumps(result),flush=True)
 return 0 if result['status']=='PASS'else 1


def psp_once():
 # Supervise the whole operation, including DNS, stalled reads and child startup.
 # A dedicated process group lets a deadline terminate curl/grandchildren too.
 import signal
 options={'start_new_session':True}if os.name!='nt'else{'creationflags':subprocess.CREATE_NEW_PROCESS_GROUP}
 child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--psp-once-worker'],**options)
 try:return child.wait(timeout=89)
 except subprocess.TimeoutExpired:
  if os.name=='nt':subprocess.run(['taskkill','/PID',str(child.pid),'/T','/F'],capture_output=True,timeout=1)
  else:os.killpg(child.pid,signal.SIGKILL)
  child.wait(timeout=1)
  print(json.dumps({'profile':'psp-register-once','status':'FAIL','error_type':'TOTAL_DEADLINE_STOP'}),flush=True)
  return 1

TARGETS=[
 ('print-290','https://www.psp.cz/sqw/historie.sqw?o=10&t=290'),
 ('print-262','https://www.psp.cz/sqw/historie.sqw?o=10&t=262'),
 ('print-222','https://www.psp.cz/sqw/historie.sqw?o=10&t=222'),
 ('invitation-277164','https://www.psp.cz/sqw/text/text2.sqw?idd=277164'),
 ('original-277164','https://www.psp.cz/sqw/text/orig2.sqw?idd=277164'),
 ('plenary-www','https://www.psp.cz/sqw/text/hp.sqw?k=1002'),
 ('plenary-public','https://public.psp.cz/sqw/text/hp.sqw?k=1002'),
 ('senate-33','https://www.senat.cz/xqw/webdav/pssenat/original/121244/101872'),
 ('senate-24','https://www.senat.cz/xqw/webdav/pssenat/original/121193/101817'),
]

def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument('--profile',choices=['senate-documents','psp-register-once'],default='senate-documents')
 parser.add_argument('--only',choices=[x[0] for x in TARGETS],nargs='+')
 parser.add_argument('--interval',type=int,choices=[1,5,10],default=5)
 parser.add_argument('--transport',choices=['requests','compare','runtime'],default='requests')
 args=parser.parse_args()
 if args.profile=='psp-register-once':
  if args.only or args.transport!='requests' or args.interval!=5:parser.error('PSP profile has fixed targets and transport')
  return psp_once()
 import requests
 from bs4 import BeautifulSoup
 for host in ('www.psp.cz','public.psp.cz'):
  try:print(json.dumps({'host':host,'addresses':sorted({x[4][0] for x in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)})}),flush=True)
  except OSError as exc:print(json.dumps({'host':host,'error_type':type(exc).__name__}),flush=True)
 folder=Path('.sync-state/diagnostics');folder.mkdir(parents=True,exist_ok=True)
 with requests.Session() as session:
  session.headers['User-Agent']='PSP-Monitoring/1.0 (+bounded official-source check)'
  for name,url in TARGETS:
   if args.only and name not in args.only:continue
   start=time.monotonic();report={'name':name,'url':url}
   try:
    if args.transport=='runtime':
     from runtime import source_get
     r=source_get(url,timeout=(8,15))
    else:r=session.get(url,timeout=(8,15),allow_redirects=False)
    report.update(status=r.status_code,bytes=len(r.content),content_type=r.headers.get('Content-Type'),redirect=r.headers.get('Location'),http_encoding=r.encoding,guessed_encoding=r.apparent_encoding)
    if r.status_code==200 and 'html' in r.headers.get('Content-Type',''):
     from runtime import source_encoding
     r.encoding=source_encoding(r.content,r.headers.get('Content-Type',''))
     (folder/(name+'.html')).write_text(r.text,encoding='utf-8')
     soup=BeautifulSoup(r.text,'html.parser');main=soup.find('main') or soup.body or soup
     heading=main.find('h1');report['heading']=heading.get_text(' ',strip=True) if heading else None
     report['sample']=main.get_text(' ',strip=True)[:350]
    elif r.status_code==200:
     (folder/(name+'.bin')).write_bytes(r.content)
    if args.transport=='runtime':
     from documents import document_lines
     report['magic']=r.content[:8].hex()
     try:report['first_lines']=document_lines(url)[:12]
     except Exception as exc:report['document_error']=type(exc).__name__
   except requests.RequestException as exc:report['error_type']=type(exc).__name__
   report['seconds']=round(time.monotonic()-start,2)
   print(json.dumps(report,ensure_ascii=True),flush=True)
   time.sleep(args.interval)
   if args.transport=='compare':
    # Independent HTTP client exposes DNS/TCP/TLS timings, never environment values.
    fmt='{"status":%{http_code},"dns":%{time_namelookup},"tcp":%{time_connect},"tls":%{time_appconnect},"total":%{time_total},"remote_ip":"%{remote_ip}"}'
    result=subprocess.run(['curl','--silent','--http1.1','--connect-timeout','8','--max-time','20',
        '--max-filesize','20000000','--output',os.devnull,'--write-out',fmt,url],capture_output=True,text=True,timeout=25)
    try:timings=json.loads(result.stdout)
    except ValueError:timings={'invalid_timing_output':True}
    print(json.dumps({'name':name,'transport':'curl','exit_code':result.returncode,**timings}),flush=True)
    time.sleep(args.interval)

if __name__=='__main__':
 if sys.argv[1:]==['--psp-once-worker']:raise SystemExit(psp_once_worker())
 if len(sys.argv)==4 and sys.argv[1]=='--psp-request-child' and sys.argv[2]==PSP_ONCE[1][1]:
  psp_requests_child(sys.argv[2],sys.argv[3]);raise SystemExit(0)
 raise SystemExit(main())
