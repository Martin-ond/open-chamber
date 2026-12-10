"""Local-only UI fixture. No credentials and no production API calls.

Run python tests/serve_ui.py, then open http://127.0.0.1:8765.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlparse, parse_qs
import argparse
import json
import mimetypes
import re

ROOT=Path(__file__).resolve().parents[1]

class Handler(BaseHTTPRequestHandler):
    workspace = False

    def do_GET(self):
        url=urlparse(self.path);query=parse_qs(url.query)
        if self.workspace:
            return self.serve_workspace(url.path)
        day=datetime.now(ZoneInfo('Europe/Prague')).date().isoformat()
        if url.path=='/':
            html=(ROOT/'app/index.html').read_text(encoding='utf-8-sig')
            setup="""<script>
window.PSP_CONFIG={SUPABASE_URL:location.origin,SUPABASE_ANON_KEY:'fixture'};
localStorage.setItem('pm_tok','fixture');localStorage.setItem('pm_exp',Date.now()+3600000);
window.__consoleErrors=[];window.addEventListener('error',e=>window.__consoleErrors.push(e.message));
window.addEventListener('unhandledrejection',e=>window.__consoleErrors.push(String(e.reason)));
</script>"""
            self.send(re.sub(r'<script>.*?</script>',lambda _:setup,html,flags=re.S),'text/html');return
        if url.path.startswith('/rest/v1/'):
            event=lambda id,chamber,title:{'id':id,'institution':chamber,'title':title,'event_type':'seminář','event_date':day,'status':'active','source_url':'https://www.psp.cz/','agenda_items':[]}
            rows={
                'events':[event('psp','PSP','Platební transakce'),event('senate','Senát','Senátní seminář'),event('joint','PSP + Senát','Společné jednání')],
                'client_relevance':[{'entity_type':'event','entity_id':'psp','score':9,'level':'high','reason':'Platební transakce'},{'entity_type':'print','entity_id':'PSP:83','score':9,'level':'high'}],
                'legislative_prints':[{'id':'PSP:83','institution':'PSP','print_no':'83','title':'Platební transakce'}],
                'amendments':[],
                'monitor_alerts':[{'id':'observed' if query.get('occurred_at')==['is.null'] else 'dated','title':'Změna programu','summary':'Upravený oficiální program','institution':'PSP','print_no':'83','alert_type':'Změna programu','relevance_score':9,'relevance_level':'high','first_detected_at':day+'T09:00:00Z','occurred_at':None if query.get('occurred_at')==['is.null'] else day+'T10:00:00Z','status':'active','source_url':'https://www.psp.cz/'}],
                'sync_runs':[{'finished_at':day+'T08:00:00Z','status':'success'}],
            }.get(url.path.rsplit('/',1)[1],[])
            if int(query.get('offset',['0'])[0])>0:rows=[]
            self.send(json.dumps(rows,ensure_ascii=False),'application/json');return
        if url.path in ['/app/app-v2.js','/app/core.js','/app/styles.css']:
            self.send((ROOT/url.path.lstrip('/')).read_text(encoding='utf-8-sig'),'text/css' if url.path.endswith('.css') else 'text/javascript');return
        self.send('Not found','text/plain',404)

    def serve_workspace(self,path):
        output=(ROOT/'.vercel-static').resolve()
        if path=='/':
            html=(output/'app/index.html').read_text(encoding='utf-8')
            # Install the fixture before the application boots and remove the
            # real configuration from the response served by this local mode.
            html=re.sub(r'<script>window\.PSP_CONFIG=.*?</script>',
                        '<script src="/fixture.js"></script>',html,count=1,flags=re.S)
            return self.send(html,'text/html')
        if path=='/fixture.js':
            fixture=(ROOT/'tests/fixtures/ui-review.js').read_text(encoding='utf-8')
            return self.send(fixture,'text/javascript')
        asset=(output/path.lstrip('/')).resolve()
        if not asset.is_relative_to(output/'app') or asset.suffix not in {'.js','.css'} or not asset.is_file():
            return self.send('Not found','text/plain',404)
        return self.send(asset.read_text(encoding='utf-8'),mimetypes.guess_type(asset)[0] or 'text/plain')

    def send(self,body,mime,status=200):
        data=body.encode('utf-8');self.send_response(status)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Content-Security-Policy',"connect-src 'self'; img-src 'self' data:")
        self.end_headers();self.wfile.write(data)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace',action='store_true',help='Serve the built workspace with local fixtures')
    args=parser.parse_args()
    if args.workspace and not (ROOT/'.vercel-static/app/index.html').is_file():
        parser.error('Build the workspace first with node scripts/build-frontend.mjs.')
    Handler.workspace=args.workspace
    ThreadingHTTPServer(('127.0.0.1',8765),Handler).serve_forever()
