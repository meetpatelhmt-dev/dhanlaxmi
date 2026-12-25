import unittest, sys, gzip, threading, http.client
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import app

class MobileAssets(unittest.TestCase):
 def test_downloads(self):
  server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
  self.addCleanup(server.server_close)
  threading.Thread(target=server.serve_forever,daemon=True).start()
  self.addCleanup(server.shutdown)
  def get(path,encoding='gzip',tag=''):
   conn=http.client.HTTPConnection(*server.server_address,timeout=5)
   try:
    conn.request('GET',path,headers={'Accept-Encoding':encoding,'If-None-Match':tag})
    res=conn.getresponse()
    return res.status,res.headers,res.read()
   finally: conn.close()
  total=packed=0
  for f in (app.ROOT/'static').iterdir():
   if f.suffix not in ['.js','.html','.css']: continue
   path='/' if f.name=='index.html' else '/'+f.name
   status,h,data=get(path)
   self.assertEqual(status,200)
   self.assertEqual(gzip.decompress(data),f.read_bytes())
   self.assertEqual(h['Vary'],'Accept-Encoding')
   self.assertEqual(get(path,tag=h['ETag'])[::2],(304,b''))
   self.assertEqual(get(path,'gzip;q=0',h['ETag'])[2],f.read_bytes())
   total+=f.stat().st_size
   packed+=len(data)
  self.assertGreater(total,200000)
  self.assertLess(packed,total/2)
  print('Public assets:',total,packed)
  self.assertEqual(get('/api/health')[1]['Cache-Control'],'no-store')
  self.assertEqual(get('/unknown')[1]['Cache-Control'],'no-store')
 def test_user_recovery(self):
  import tempfile
  with tempfile.TemporaryDirectory() as root:
   store=app.Store(root)
   with store.db() as db:
    people=[dict(r,must_change=0,csrf='test') for r in db.execute('SELECT * FROM users')]
   a,b=people[:2]
   first=store.workspace_state(a)['draftKey']
   self.assertEqual(store.workspace_state(a)['draftKey'],first)
   self.assertNotEqual(store.workspace_state(b)['draftKey'],first)
   self.assertNotIn('draftKey',store.workspace_state(dict(a,must_change=1)))
