import http.client,sys,threading,unittest,tempfile,json,secrets,time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import app,tally_report_preview
from tally_errors import ConnectorError

class Access(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.tmp=tempfile.TemporaryDirectory()
  cls.store=app.Store(cls.tmp.name)
  cls.password=secrets.token_urlsafe(20)
  with cls.store.db() as db:
   db.execute('UPDATE users SET password=?, must_change=0',(app.password_hash(cls.password),))
   cls.users={r['id']:dict(r) for r in db.execute('SELECT * FROM users')}
  cls.server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
  cls.server.store=cls.store
  threading.Thread(target=cls.server.serve_forever,daemon=True).start()
 @classmethod
 def tearDownClass(cls):
  cls.server.shutdown(); cls.server.server_close();cls.tmp.cleanup()
 def call(self,path,data=None,cookie='',csrf='',phone=True):
  conn=http.client.HTTPConnection(*self.server.server_address,timeout=10)
  try:
   conn.request('POST' if data is not None else 'GET',path,json.dumps(data) if data is not None else None,
    {'Content-Type':'application/json','Cookie':cookie,'X-CSRF-Token':csrf,'Sec-CH-UA-Mobile':'?1' if phone else '?0'})
   r=conn.getresponse()
   return r.status,json.loads(r.read()),'; '.join(v.split(';')[0] for v in r.headers.get_all('Set-Cookie',[]))
  finally:conn.close()
 def signin(self,i,**opts):
  return self.call('/api/login',dict(username=self.users[i]['username'],password=self.password),**opts)
 def test_device(self):
  self.assertEqual(self.signin(4,phone=False)[0],403)
  code,info,cookie=self.signin(4)
  self.assertEqual(code,200)
  self.assertEqual(self.signin(4)[0],403)
  self.assertEqual(self.call('/api/workspace-state',cookie=cookie,phone=False)[0],401)
  self.assertEqual(self.call('/api/workspace-state',cookie=cookie.split(';')[0])[0],401)
  self.assertEqual(self.call('/api/workspace-state',cookie=cookie)[0],200)
  self.assertEqual(self.call('/api/logout',{},cookie)[0],403)
  self.assertEqual(self.call('/api/logout',{},cookie,info['csrf'])[0],200)
  self.assertEqual(self.call('/api/workspace-state',cookie=cookie)[0],401)
  self.assertEqual(self.signin(4)[0],403)
  code,info,new=self.signin(4,cookie=cookie)
  self.assertEqual(code,200)
  with self.assertRaises(app.Problem):self.store.mutate(self.users[2],'/api/reset-device',{'id':4})
  self.store.mutate(self.users[1],'/api/reset-device',{'id':4})
  self.assertEqual(self.call('/api/workspace-state',cookie=new)[0],401)
  self.assertEqual(self.signin(4)[0],200)
 def test_sync_gate(self):
  with patch.object(self.store.connector,'dispatch',return_value={}) as dispatch:
   for who in (2,3,4):
    for path in ('/api/tally/shared-sync','/api/tally/ageing-queue','/api/tally/process-saved-exports'):
     with self.assertRaises(app.Problem) as ctx:self.store.mutate(self.users[who],path,{})
     self.assertEqual(ctx.exception.status,403)
   dispatch.assert_not_called()
   self.store.mutate(self.users[1],'/api/tally/shared-sync',{})
   dispatch.assert_called_once()
 def test_export_gate(self):
  with patch('http.client.HTTPConnection') as conn:
   for headers in ({},{'tallyrequest':'Import'},{'tallyrequest':'Export','TallyRequest':'Import'}):
    with self.assertRaises(ConnectorError):tally_report_preview.Reader({})._fetch_raw('Company',headers,b'',100)
   conn.assert_not_called()
 def test_renew(self):
  status,info,c=self.signin(2,phone=False)
  self.assertEqual(status,200)
  with self.store.db() as db:db.execute('UPDATE sessions SET expires=? WHERE user_id=2',(time.time()+3600,))
  self.assertEqual(self.call('/api/session-check',{},c,info['csrf'])[0],200)
  with self.store.db() as db:self.assertGreater(db.execute('SELECT expires FROM sessions WHERE user_id=2').fetchone()[0],time.time()+86400)
 def test_role_scope(self):
  self.assertEqual({x['id'] for x in self.store.workspace_state(dict(self.users[4],csrf='x'))['users']},{2,4})
  self.assertNotIn(5,{x['id'] for x in self.store.workspace_state(dict(self.users[2],csrf='x'))['users']})
