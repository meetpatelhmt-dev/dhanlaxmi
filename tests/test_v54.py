import unittest,sqlite3,json,sys
from pathlib import Path
from contextlib import nullcontext
from types import SimpleNamespace
from xml.etree import ElementTree as ET
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import inbox as b,company_changes as sync
from unittest.mock import patch
cfg=dict(verified_guid='c',dealer_group='root',company='C',port=9000,from_date='2026-04-01',to_date='2026-12-22')
key=sync.scope_key(cfg)
def row(g='g',rev=1,k='Receipt',name='Dealer'):
 return dict(guid=g,alterid=rev,kind=k,date='20261116',flags={},number='A',ledger_names=[name])
class Alerts(unittest.TestCase):
 def test_rules(self):
  a=b.snapshot(row(),dict(amounts={'Dealer':900}),{'Dealer':'p'})
  x=dict(a,g='x')
  def checks(v,old=None,y=x):
   return {t[0] for t in b.warnings(v,old,[y],{'p':'Gujarat','q':'Gujarat','r':'MP'})}
  for i,k in enumerate(['Sale','Sales return','Collection','Credit note','Debit note']):
   self.assertIn(min(4,i+1),checks(dict(a,kind=k),y=dict(x,kind=k)))
  self.assertIn(10,checks(dict(a,state='Cancelled')))
  self.assertIn(9,checks(dict(a,parties={'p':801}),a))
  z=dict(a,ref='UTR12345678',parties={'q':900})
  self.assertEqual(checks(z,a,dict(x,ref=z['ref'])),{7,8})
  s=dict(x,kind='Sale',lines=[['Cotton 475g','2 pkt','pkt','901']])
  v=dict(a,kind='Sales return',bills=['A'],lines=[['Cotton 475g','1 pkt','pkt','890']])
  self.assertEqual(checks(v,y=s),{5})
  self.assertFalse(checks(dict(v,bills=[]),y=s))
  v.update(kind='Sale',parties={'q':990})
  self.assertFalse(checks(v,y=s))
  periods=[('Gujarat','Cotton 475g','pkt','20261101','20261130')]
  peers=[dict(s,g='x'+p,parties={p:990}) for p in ('p','s','t')]
  states={p:'Gujarat' for p in ('p','q','s','t')}
  self.assertIn(6,{t[0] for t in b.warnings(dict(v,day='20261117'),None,peers,states,periods)})
  self.assertFalse(list(b.warnings(dict(v,day='20261201'),None,peers,states,periods)))
  for opts in [dict(parties={'r':990}),dict(day='20261117'),dict(lines=[['Cotton 10g','1 pkt','pkt','890']]),dict(lines=[['Cotton 475g','1 kg','kg','890']])]:
   self.assertFalse(checks(dict(v,**opts),y=s))
 def test_pdf_evidence_precision(self):
  # Maharashtra p168: separate UPI transfers, same amount/day and invoice.
  a=b.snapshot(row(g='r1'),dict(amounts={'Dealer':1000000},bank='818918496363',bills=['MH/26-27/361']),{'Dealer':'p'})
  a['number']='1469'
  x=dict(a,g='r2',number='1470',ref='563795767333')
  self.assertFalse(list(b.warnings(a,None,[x],{})))
  self.assertFalse(list(b.warnings(dict(a,ref=''),None,[dict(x,ref='')],{})))
  self.assertIn(3,{z[0] for z in b.warnings(a,None,[dict(x,ref=a['ref'])],{})})
  self.assertFalse(list(b.warnings(a,None,[dict(x,ref=a['ref'],evidence_version=1)],{})))
  for kind in ('Maharashtra-Invoice','Gujarat-Invoice','TS & AP Invoice'):
   self.assertEqual(b.category(kind,{}),'Sale')
  self.assertEqual(b.category('TS & AP Sales Return Invoice',{}),'Sales return')
  # Telangana p99, complete linked invoice at 700 and return at 1050.
  sale=dict(a,g='s1',kind='Sale',number='GJ/26-27/0823',day='20260618',
            lines=[['Peddy Res. Karishma (5X10KG)','250 pkt','pkt','700']],ref='')
  ret=dict(a,g='s2',kind='Sales return',number='TS/SRN/26-27/339',day='20260928',
           bills=[sale['number']],lines=[['Peddy Res. Karishma (5X10KG)','70 pkt','pkt','1050']],ref='')
  self.assertEqual({z[0] for z in b.warnings(ret,None,[sale],{})},{5})
  self.assertFalse(list(b.warnings(dict(ret,bills=[]),None,[sale],{})))
  self.assertFalse(list(b.warnings(dict(ret,lines=ret['lines']+[['Other','1 pkt','pkt','2']]),None,[sale],{})))
  self.assertFalse(list(b.warnings(ret,None,[sale,dict(sale,g='s3')],{})))
  memo='UPI/KISAN AGRO/7038143893-3@y/Payment fr/Kotak Mahi/818918496363/YBL58ed7e72983a4eed8f220ec350edba30'
  xml=ET.fromstring('<VOUCHER><NARRATION>'+memo+'</NARRATION></VOUCHER>')
  self.assertEqual(b.extract(xml)['bank'],'818918496363')
  bare=ET.fromstring('<VOUCHER><BANKALLOCATIONS.LIST><INSTRUMENTNUMBER>1234567890</INSTRUMENTNUMBER></BANKALLOCATIONS.LIST></VOUCHER>')
  self.assertEqual(b.extract(bare)['bank'],'')
 def test_xml(self):
  fields=b.extract(ET.fromstring('<VOUCHER><ALLLEDGERENTRIES.LIST><LEDGERNAME>D</LEDGERNAME><AMOUNT>-901.25</AMOUNT></ALLLEDGERENTRIES.LIST><ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>X</STOCKITEMNAME><RATE>901.00/pkt</RATE></ALLINVENTORYENTRIES.LIST><NARRATION>UTR 1234567890</NARRATION></VOUCHER>'))
  self.assertEqual((fields['amounts']['D'],fields['bank'],fields['lines'][0][-1]),(90125,'1234567890','901'))
  self.assertEqual(b.category('Payment',dict(bounce=True)),'Cheque bounce')
  self.assertFalse(b.category('Payment',{}))
 def test_batch_outlier_first(self):
  db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
  db.executescript(b.SCHEMA+"CREATE TABLE tally_ledgers(company,guid,name,dealer,active);")
  people={1:dict(id=1,role='admin',active=1)}
  access=SimpleNamespace(people=people,paths={'g':('root','Gujarat')},visible=lambda u,d:True)
  dealers={}
  for i,rate in enumerate((1050,700,700,700),1):
   p=str(i);name='Dealer '+p
   dealers[p]=dict(name=name,parent='g')
   db.execute('INSERT INTO tally_ledgers VALUES(?,?,?,?,?)',('c',p,name,1,1))
   r=row(g=p,rev=i,k='Gujarat-Invoice',name=name);r['number']='GJ/'+p
   b.stage(db,key,cfg,r,None,dict(amounts={name:rate*100},lines=[['Paddy 10kg','1 pkt','pkt',str(rate)]]))
  with patch.object(b,'context',return_value=(access,dealers)):
   b.publish(db,cfg,1)
   self.assertEqual([(r['g'],r['alert']) for r in db.execute('SELECT g,alert FROM bell_events WHERE alert>0')],[('1',6)])
   b.publish(db,cfg,2)
   self.assertEqual(db.execute('SELECT COUNT(*) FROM bell_events WHERE alert=6').fetchone()[0],1)
   eid=db.execute('SELECT id FROM bell_events WHERE alert=6').fetchone()[0]
   db.execute('INSERT INTO bell_solved VALUES(?)',(eid,))
   for rev,price in [(5,1050),(6,1100)]:
    r=row(g='1',rev=rev,k='Gujarat-Invoice',name='Dealer 1');r['number']='GJ/1'
    b.stage(db,key,cfg,r,None,dict(amounts={'Dealer 1':price*100},lines=[['Paddy 10kg','1 pkt','pkt',str(price)]]))
    b.publish(db,cfg,rev)
    self.assertEqual(db.execute('SELECT COUNT(*) FROM bell_events WHERE alert=6').fetchone()[0],rev-4)
 def test_delivery(self):
  db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
  db.executescript(b.SCHEMA+"""CREATE TABLE tally_ledgers(company,guid,name,dealer,active);
   INSERT INTO tally_ledgers VALUES('c','p','Dealer',1,1);""")
  users={i:dict(id=i,role=r,active=1,must_change=False) for i,r in enumerate(['admin','manager','salesperson','accounts'])}
  access=SimpleNamespace(people=users,paths={},visible=lambda u,d:True)
  store=SimpleNamespace(db=lambda:nullcontext(db),connector=SimpleNamespace(settings=lambda db:cfg))
  def read(i,q={},data=None):
   db.commit()
   return b.feed(store,users[i],q,data)
  with patch.object(b,'context',return_value=(access,{'p':dict(name='Dealer',parent='G')})):
   for i in (1,1,2):
    b.stage(db,key,cfg,row(rev=i),None,dict(amounts={'Dealer':i*100}))
    if i==1 and not db.execute('select count(*) from bell_events').fetchone()[0]:self.assertEqual(read(0)['count'],0)
    b.publish(db,cfg,i)
   self.assertEqual([read(i)['count'] for i in users],[3,3,2,0])
   e=read(1,{'alerts':['1']})['items'][0]
   self.assertEqual(e['alert'],9)
   read(1,data=dict(id=e['id']))
   self.assertEqual((read(1)['count'],read(0)['count']),(2,3))
   read(2,data=dict(id=e['id'],solved=True))
   self.assertEqual(read(0)['count'],3)
   read(1,data=dict(id=e['id'],solved=True))
   self.assertEqual(read(0)['count'],2)
   self.assertFalse(read(0,{'alerts':['1']})['items'])
   self.assertEqual([r[1] for r in db.execute('pragma table_info(bell_solved)')],['event'])
   access.visible=lambda u,d:False
   self.assertEqual(read(1)['count'],0)
   self.assertFalse(read(2)['items'])
 def test_new_checks(self):
  a=b.snapshot(row(),dict(amounts={'Dealer':100},bank='UTR12345678'),{'Dealer':'p'})
  j=dict(a,g='j',raw='Journal',kind='Journal',freight=True,bills=['MH/26-27/1'])
  def codes(v,old=None,peers=()):
   return {t[0] for t in b.warnings(v,old,peers,{})}
  self.assertIn(12,codes(j,None,[a]))
  self.assertIn(11,codes(j,None,[dict(j,g='j2',day='20261118')]))
  self.assertFalse(codes(j,None,[dict(j,g='j2',bills=['other'])]))
  s=dict(a,kind='Sale',lines=[['Paddy','10 pkt','pkt','700']])
  self.assertIn(13,codes(dict(s,parties={'q':100}),s))
  self.assertIn(14,codes(dict(s,lines=[['Paddy','11 pkt','pkt','700']]),s))
  self.assertFalse(codes(dict(s,day='20261117'),s))
  self.assertTrue(b.karishma('Telangana','Peddy Res. Karishma (5X10KG)','pkt','20260908','1050'))
  self.assertFalse(b.karishma('Telangana','Peddy Res. Karishma (5X10KG)','pkt','20261008','1050'))
  self.assertFalse(b.karishma('Gujarat','Peddy Res. Karishma (5X10KG)','pkt','20260908','700'))
  cn=dict(j,kind='Credit note',raw='Credit Note',freight=False)
  self.assertIn(4,codes(cn,None,[dict(cn,g='c',number='222',day='20261119')]))
 def test_http(self):
  import tempfile,app,threading,http.client,time,hashlib
  with tempfile.TemporaryDirectory() as tmp,app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler) as server:
   server.store=app.Store(tmp)
   with server.store.db() as db:
    db.execute('UPDATE users SET must_change=0')
    db.execute('INSERT INTO sessions VALUES(?,?,?,?)',(hashlib.sha256(b'abc').hexdigest(),1,'token',time.time()+120))
    db.execute('INSERT OR REPLACE INTO tally_settings VALUES(1,?)',(json.dumps(cfg),))
    db.execute("INSERT INTO tally_ledgers(company,guid,name,parent,balance,dealer,active,salesperson_id) VALUES('c','p','Dealer','root',0,1,1,4)")
    b.stage(db,key,cfg,row(),None,dict(amounts={'Dealer':90100}))
    b.publish(db,cfg,5)
   worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
   try:
    def request(post=None,token='token',cookie='abc'):
     c=http.client.HTTPConnection(*server.server_address,timeout=5)
     c.request('POST' if post else 'GET','/api/inbox',json.dumps(post) if post else None,{'Cookie':'sc_v5copy_session='+cookie,'X-CSRF-Token':token,'Content-Type':'application/json'})
     r=c.getresponse();data=json.loads(r.read());c.close()
     return r.status,data
    self.assertEqual(request(cookie='wrong')[0],401)
    status,res=request()
    self.assertEqual((status,res['count']),(200,1))
    mark={'id':res['items'][0]['id']}
    self.assertEqual(request(mark,'invalid')[0],403)
    self.assertEqual(request(mark)[0],200)
    self.assertEqual(request()[1]['count'],0)
   finally:server.shutdown();worker.join()
 def test_request(self):
  import office_control_transport as wire
  h,body=wire.delta_request(cfg,100,110)
  wire.assert_export(cfg,h,body)
  self.assertIn(b'AllInventoryEntries.Rate',body)
  self.assertNotIn(b'AllInventoryEntries.Rate',wire.membership_request(cfg,'20261112','20261113',100,110)[1])
  with self.assertRaises(Exception):wire.assert_export(cfg,h,body.replace(b'Export',b'Import'))
