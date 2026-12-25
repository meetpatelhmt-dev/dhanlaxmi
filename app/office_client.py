"""Local-only Windows launcher. HTTPS calls originate here after Admin sign-in."""
import base64,hashlib,http.client,json,os,secrets,threading,time,webbrowser
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.cookies import SimpleCookie
from xml.etree import ElementTree as ET
import tally_reports,ageing_export_transport as age,ageing_incremental,office_control_transport as native

DOMAIN='dhanlaxmi.sellerstrustnetwork.com'
HOME=Path(__file__).resolve().parent
def require(value,msg='Office verification failed.'):
    if not value:raise ValueError(msg)

def rebuild(payload,company):
    require(len(payload)<65536 and b'<!' not in payload)
    doc=ET.fromstring(payload)
    start,end=[doc.findtext('.//'+k) for k in ('SVFROMDATE','SVTODATE')]
    if doc.findtext('./HEADER/TYPE')=='Object':
        result=age.request(company,doc.findtext('./HEADER/ID'),'ledger',start,end)
    else:
        literal=doc.findtext('.//CHILDOF')
        party=json.loads(literal,strict=False)
        if doc.findtext('./HEADER/ID')=='SC_Age_Index_v1':
            result=ageing_incremental.index_request(company,party,start,end)
        else:result=age.request(company,party,'vouchers',start,end)
    require(result==payload,'Unrecognised ageing request refused.')
    return result

def export(task,cfg):
    kind=task['type']
    if kind=='report':
        scope=dict(task['scope'],company=cfg['company'],verified_guid=cfg['guid'],port=cfg['port'],dealer_group=cfg['dealer_group'])
        reader=tally_reports.Reader(scope)
        name=task['kind']
        headers,body=reader.make_request(name,scope)
        require(hashlib.sha256(body).hexdigest()==task['sha'],'Report settings differ. No export sent.')
        return reader._fetch_raw(name,headers,body,reader.response_limit(name))
    body=base64.b64decode(task['body'],validate=True)
    if kind=='control':
        native.assert_export(cfg,task['headers'],body)
        return native.fetch(cfg,task['headers'],body)[0]
    require(kind=='ageing')
    return age.local_fetch(cfg['port'],rebuild(body,cfg['company']))

class Office:
    def __init__(self):
        self.lock=threading.Lock()
        self.state=dict(status='Sign in with your Admin account.',cloud='Not checked',tally='Not checked',ready=False,busy=False)
        self.cookie=self.csrf=self.pair=''
    def post(self,path,data):
        conn=http.client.HTTPSConnection(DOMAIN,timeout=80)
        headers={'Content-Type':'application/json','Cookie':self.cookie,'X-CSRF-Token':self.csrf,'X-Office-Key':self.pair}
        try:
            conn.request('POST',path,json.dumps(data).encode(),headers)
            r=conn.getresponse()
            if r.status==403 and path=='/api/office-link':
                detail=json.loads(r.read(4096)).get('error','')
                raise ValueError(detail[:120] or 'Office authorisation required.')
            require(r.status==200,'Check Admin sign-in and office pairing.' if r.status in (401,403) else 'Cloud request failed. Check sync history before retrying.')
            if path=='/api/login':
                c=SimpleCookie(r.getheader('Set-Cookie'))
                self.cookie='sc_v5copy_session='+c['sc_v5copy_session'].value
            return json.loads(r.read(4000000))
        finally:conn.close()
    def call(self,action,**data):
        return self.post('/api/office-link',dict(action=action,**data))
    def check(self):
        require(self.cookie and self.csrf,'Please sign in first.')
        self.state.update(cloud='Checking',tally='Not checked',ready=False)
        info=self.call('check')
        self.state.update(company=info['company'],cloud='Connected',last=info['last'])
        require(not info['running'],'A sync is already running. Check again later.')
        require(info['guid']==self.guid,'Wrong company. Sync blocked.')
        self.cfg=dict(company=info['company'],guid=self.guid,verified_guid=self.guid,dealer_group=info['group'],port=self.port)
        self.state.update(tally='Checking')
        try: actual=tally_reports.Reader(self.cfg).company()
        except Exception:raise ValueError('Open the configured company in Tally and check its connection.')
        require(actual==self.guid,'Tally company does not match. Sync blocked.')
        self.state.update(tally='Connected',status='Ready to sync.')
    def run(self,action,data):
        try:
            if action=='logout':
                try:
                    if self.cookie:self.post('/api/logout',{})
                finally:
                    self.cookie=self.csrf=''
                    self.state=dict(status='Signed out locally.',cloud='Not checked',tally='Not checked',ready=False)
                return
            if action=='refresh':
                self.check()
                self.state.update(ready=True)
                return
            if action=='check':
                if self.cookie:
                    self.post('/api/logout',{})
                    self.cookie=self.csrf=''
                self.state.update(cloud='Not checked',tally='Not checked',company='',last='')
                self.pair=os.environ.get('DHANLAXMI_PAIR','').strip()
                self.guid=os.environ.get('DHANLAXMI_COMPANY','').strip()
                self.port=int(os.environ.get('DHANLAXMI_PORT','9000'))
                require(len(self.pair)>=40 and self.guid and 1024<=self.port<=65535,'Office pairing required before the first connection.')
                self.cookie=self.csrf=''
                self.csrf=self.post('/api/login',dict(username=data['username'],password=data['password']))['csrf']
                self.check()
                self.state.update(ready=True)
                return
            self.check()
            self.state.update(status='Starting sync…')
            session=self.call('start',guid=self.guid)['session']
            count=0
            while True:
                result=self.call('next',session=session)
                if result['status']!='running':
                    ok=result['status']=='success'
                    self.state.update(status='Sync completed.' if ok else 'Review required · '+result['detail'],result=result['status'])
                    if ok:
                        try:self.state.update(last=self.call('check')['last'])
                        except Exception:pass
                    break
                self.state.update(status=f"Syncing · {count} exports · {result['stages']} stages completed")
                task=result.get('task')
                if task:
                    try:body=base64.b64encode(export(task,self.cfg)).decode()
                    except Exception:
                        self.call('reply',session=session,key=task['key'],body='')
                        raise ValueError('Tally export stopped. Review the last run before retrying.')
                    self.call('reply',session=session,key=task['key'],body=body)
                    count+=1
        except Exception as e:
            if self.state['tally']=='Checking':self.state.update(tally='Unavailable')
            if self.state['cloud']=='Checking' or isinstance(e,OSError):self.state.update(cloud='Unavailable')
            self.state.update(ready=False,status=str(e) if type(e)==ValueError and len(str(e))<130 else 'Connection interrupted. Review sync history before retrying.',result='stopped')
        finally:
            self.state.update(busy=False)
            self.lock.release()

def serve(pair=None):
    office=Office()
    nonce=secrets.token_urlsafe(32)
    host='127.0.0.1:8846'
    class Window(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def send(self,body,typ='application/json'):
            self.send_response(200)
            self.send_header('Content-Type',typ+'; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('Content-Security-Policy',f"default-src 'none'; connect-src 'self'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; frame-ancestors 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body.encode())
        def do_GET(self):
            if self.headers.get('Host')!=host or self.path!='/':return self.send_error(403)
            self.send((HOME/'office.html').read_text(encoding='utf8').replace('NONCE',nonce),'text/html')
        def do_POST(self):
            if self.headers.get('Host')!=host or self.headers.get('Origin')!='http://'+host or self.headers.get('X-Window')!=nonce:return self.send_error(403)
            if self.path=='/status':return self.send(json.dumps(office.state))
            length=int(self.headers.get('Content-Length',0))
            if not 0<length<4096 or self.path not in ('/check','/sync','/logout','/refresh'):return self.send_error(400)
            data=json.loads(self.rfile.read(length))
            if not office.lock.acquire(False):return self.send_error(409)
            if self.path=='/sync' and not office.state['ready']:
                office.lock.release()
                return self.send_error(409)
            office.state.update(ready=False,busy=True,status='Checking…',result='')
            threading.Thread(target=office.run,args=(self.path[1:],data),daemon=True).start()
            self.send('{}')
    with ThreadingHTTPServer(('127.0.0.1',8846),Window) as http:
        webbrowser.open('http://'+host+'/')
        if pair:os.environ['DHANLAXMI_PAIR']=pair
        http.serve_forever()
if __name__=='__main__':serve()
