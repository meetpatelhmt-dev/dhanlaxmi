import sys,unittest,threading,json,secrets,base64,time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import office_client as oc,office_link as link,shared_sync,test_v57,app
from tally_errors import ConnectorError

class OfficeTests(unittest.TestCase):
 def setUp(self):
  self.f=test_v57.Local('test_rights');self.f.setUp();self.addCleanup(self.f.doCleanups)
  with self.f.store.db() as db:
   cfg=dict(self.f.c.settings(db),setup_confirmed=True,json7_verified=True,to_date='2026-12-20')
   db.execute('UPDATE tally_settings SET value=?',(json.dumps(cfg),))
  self.key=secrets.token_urlsafe(36)
  self.bridge=link.Link(self.f.store,self.key)
  self.admin=self.f.people[1]
 def call(self,op,**data):
  return self.bridge.call(self.admin,self.key,dict(action=op,**data))
 def test_permissions(self):
  with self.assertRaises(ConnectorError):self.bridge.call(self.f.people[4],self.key,dict(action='check'))
  with self.assertRaises(ConnectorError):self.bridge.call(self.admin,'wrong',dict(action='check'))
  with self.assertRaises(ConnectorError):self.call('start',guid='other')
  with self.assertRaises(ConnectorError):self.bridge.exchange({},2)
 def test_rebuild(self):
  args=('Example','A & B','2026-04-01','2026-04-30')
  for b in [oc.age.request(*args[:2],kind,*args[2:]) for kind in ('ledger','vouchers')]+[oc.ageing_incremental.index_request(*args)]:
   self.assertEqual(oc.rebuild(b,'Example'),b)
   with self.assertRaises(ValueError):oc.rebuild(b,'Wrong')
   with self.assertRaises(ValueError):oc.rebuild(b.replace(b'Export',b'Import'),'Example')
 def test_no_automatic_work(self):
  o=oc.Office()
  self.assertFalse(o.state['ready'])
  with patch.object(o,'post') as send:
   with self.assertRaises(ValueError):o.check()
   send.assert_not_called()
 @patch.object(shared_sync.age,'today',return_value='2026-12-24')
 def test_flow(self,_):
  def start(c,user,data):
   self.assertEqual(data,dict(mode='latest'))
   with c.store.db() as db:
    db.execute("INSERT INTO shared_sync_jobs VALUES(29,'co',1,'today',NULL,'running','test','{}','[]')")
   return dict(job_id=29)
  self.assertFalse(self.call('check')['running'])
  with patch.object(shared_sync,'start',start):
   session=self.call('start',guid='co')['session']
   with self.assertRaises(ConnectorError):self.call('start',guid='co')
  with self.assertRaises(ConnectorError):self.call('next',session='wrong')
  received=[]
  cfg=dict(company='Example',guid='co',dealer_group='Sundry Debtors',port=9000,verified_guid='co')
  headers,body=oc.tally_reports.Reader(cfg).make_request('Company',cfg)
  with patch.object(link,'ACTIVE',self.bridge):
   t=threading.Thread(target=lambda:received.append(link.report(cfg,'Company',headers,body,100,None)),daemon=True);t.start()
   task=self.call('next',session=session)['task']
   with patch.object(oc.tally_reports.Reader,'_fetch_raw',return_value=b'example') as reader:
    raw=oc.export(task,cfg)
    with self.assertRaises(ValueError):oc.export(dict(task,sha='wrong'),cfg)
    reader.assert_called_once()
   data=dict(session=session,key=task['key'],body=base64.b64encode(raw).decode())
   self.call('reply',**data)
   with self.assertRaises(ConnectorError):self.call('reply',**data)
   t.join(2)
  self.assertEqual(received,[b'example'])
  with self.f.store.db() as db:db.execute("UPDATE shared_sync_jobs SET status='review'")
  self.assertEqual(self.call('next',session=session)['status'],'review')
  with self.assertRaises(ConnectorError):self.call('next',session=session)

 def test_cloud_admin_cannot_sync_from_browser(self):
  import http.client
  server=app.OfficeHTTPServer(('127.0.0.1',0),app.Handler)
  server.cloud=server.store_cloud=True
  server.store=self.f.store
  self.addCleanup(server.server_close)
  threading.Thread(target=server.serve_forever,daemon=True).start()
  self.addCleanup(server.shutdown)
  password=secrets.token_urlsafe(32)
  with self.f.store.db() as db:db.execute('UPDATE users SET password=? WHERE id=1',(app.password_hash(password),))
  headers={'Host':oc.DOMAIN,'Content-Type':'application/json'}
  def post(path,data):
   conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=10)
   conn.request('POST',path,json.dumps(data),headers)
   r=conn.getresponse()
   payload=json.loads(r.read());conn.close()
   return r,payload
  with patch.object(link,'ACTIVE',self.bridge),patch.object(shared_sync.age,'today',return_value='2026-12-24'):
   r,body=post('/api/login',dict(username=self.admin['username'],password=password))
   self.assertEqual(r.status,200)
   self.assertIn('Secure',r.getheader('Set-Cookie'))
   headers.update({'Cookie':r.getheader('Set-Cookie').split(';')[0],'X-CSRF-Token':body['csrf']})
   for route in ('shared-sync','sync','verify','dealers','invoice-ageing','preview'):
    self.assertEqual(post('/api/tally/'+route,{})[0].status,403)
   self.assertEqual(post('/api/seasonal',dict(operation='read'))[0].status,403)
   self.assertEqual(post('/api/office-link',dict(action='check'))[0].status,403)
   headers['X-Office-Key']=self.key
   self.assertEqual(post('/api/office-link',dict(action='check'))[0].status,200)
   self.assertEqual(post('/api/logout',{})[0].status,200)
   self.assertEqual(post('/api/office-link',dict(action='check'))[0].status,401)
