from pathlib import Path
import sys,sqlite3,threading,http.client,json,tracemalloc
sys.path.insert(0,str(Path(__file__).resolve().parent/'app'))
import app,ageing_integration as age,compact_storage as compact
db=sqlite3.connect(':memory:')
db.row_factory=compact.decoded_row
db.executescript(age.SCHEMA)
blob=compact.pack('a'*100000)
ds=[dict(guid=str(i)) for i in range(3062)]
db.executemany("INSERT INTO debtor_ageing_sources(company,root,party,start,end,saved_at,actor,digest,payload) VALUES('co','root',?,'2026-04-01','2026-12-16','now',1,'digest',?)",[(d['guid'],blob) for d in ds])
tracemalloc.start()
sources,covered=age.latest_visible_sources(db,dict(verified_guid='co',dealer_group='root'),ds,'2026-12-16')
peak=tracemalloc.get_traced_memory()[1]
tracemalloc.stop()
assert len(covered)==3062 and peak<16000000 and 'payload' not in sources['0'].keys()
print('Selection peak Python bytes',peak)
data={'sample':['₹ गुजराती '*100]*2000}
class Handler(app.Handler):
    def do_GET(self):
        self.send(200,data,{'X-App-Result':'bypass'})
with app.ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
    worker=threading.Thread(target=server.handle_request)
    worker.start()
    c=http.client.HTTPConnection(*server.server_address,timeout=10)
    c.request('GET','/')
    assert json.loads(c.getresponse().read())==data
    worker.join()
print('HTTP stream passed')
