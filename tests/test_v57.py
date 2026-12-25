import unittest,sys,json,tempfile,copy,base64
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import scorecard as sc,app,field_activities as field
from tally_errors import ConnectorError

class Scoring(unittest.TestCase):
 def test_annual(self):
  rows=[('A','2026-04-01',100,[('2026-06-30',100),('2026-07-01',100),('2026-07-31',100),('2026-10-01',100)]),('O',None,0,[('2026-05-01',100)])]
  self.assertEqual(sc.recovery(rows,'2026-04-01','2026-12-01',sc.DEFAULT,True)[:2],(600,275))
 def test_month(self):
  rows=[('A','2026-04-01',30,[('2026-04-02',40),('2026-06-30',20)]),('B','2026-06-01',100,[]),('O',None,40,[('2026-06-07',40)])]
  self.assertEqual(sc.recovery(rows,'2026-06-01','2026-06-30',sc.DEFAULT,False)[:2],(170,100))
  self.assertEqual(sc.recovery(rows,'2026-07-01','2026-07-31',sc.DEFAULT,False)[:2],(70,0))
 def test_slabs(self):
  for back,expected in [(0,10),(20,10),(20.1,7),(30,7),(31,5),(40,5),(41,0)]:
   r=dict(target=100,supply=100,returns=back,rate=50,net=100-back,crop='Hybrid Paddy',ready=True)
   self.assertEqual(sc.sales([r],sc.DEFAULT)[1],expected);self.assertEqual(r['red'],bool(back))
 def test_values(self):
  a=dict(target=100,supply=100,returns=0,rate=10,net=100,crop='Gram',ready=True)
  b=dict(a,rate=90,returns=50,net=50)
  self.assertEqual(sc.sales([a,b],sc.DEFAULT),(11,1,45))
  self.assertEqual(sc.sales([dict(a,rate=None)],sc.DEFAULT),(None,None,None))
 def test_settings(self):
  sc.validate(sc.DEFAULT)
  for p in [dict(marks=[45,25,10,25]),dict(days=[90,90,200]),dict(slabs=[[20,9],[10,5]]),dict(credit=[101]*5)]:
   with self.assertRaises(ConnectorError):sc.validate(dict(sc.DEFAULT,**p))

class Local(unittest.TestCase):
 def setUp(self):
  tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
  self.store=app.Store(tmp.name);self.c=self.store.connector
  with self.store.db() as db:
   db.execute('UPDATE users SET must_change=0')
   self.people={r['id']:dict(r) for r in db.execute('SELECT * FROM users')}
   cfg=dict(self.c.settings(db),verified_guid='co',company='Example',dealer_group='Sundry Debtors',from_date='2026-04-01',to_date='2026-12-31')
   db.execute('INSERT OR REPLACE INTO tally_settings(id,value) VALUES(1,?)',(json.dumps(cfg),))
   db.execute("INSERT INTO tally_hierarchies VALUES('co','Sundry Debtors','2026-12-23')")
   for i in (4,5):
    db.execute("INSERT INTO tally_groups VALUES('co',?,?, 'Sundry Debtors','1','1',1)",(str(i),'HQ'+str(i)))
    db.execute("INSERT INTO tally_ledgers VALUES('co',?,?,?,0,1,1,?)",('d'+str(i),'Dealer '+str(i),'HQ'+str(i),i))
  self.m=field.today().isoformat()[:7]
 def runview(self,i,q=None,data=None):
  return sc.request(self.c,self.people[i],q or dict(month='2026-12'),data)
 def test_rights(self):
  for i,visible in [(1,[4,5]),(2,[4]),(4,[4]),(5,[5])]:
   v=self.runview(i);self.assertEqual(sorted(x['id'] for x in v['scores']),visible)
   self.assertIsNone(v['scores'][0]['marks'][0])
 def test_revision(self):
  data=dict(op='settings',rev=0,policy=dict(sc.DEFAULT,days=[80,100,150]))
  with self.assertRaises(ConnectorError):self.runview(4,data=data)
  self.runview(1,data=data)
  with self.assertRaises(ConnectorError):self.runview(1,data=data)
  for i in (4,5):self.assertEqual(self.runview(i,dict(month='2026-05'))['policy']['days'][0],80)
 def test_annual(self):
  self.assertIsNone(self.runview(4,dict(mode='annual',month='2026-12'))['scores'][0]['total'])
 def test_photo(self):
  user=self.people[4];args=dict(person=4,hq='group:4',kind='farmer_meeting')
  field.mutate(self.c,user,dict(args,operation='target',target=2,month=self.m,revision=0))
  data=dict(args,operation='save',status='submitted',date=field.today().isoformat(),event_time='09:00',location='A',outcome='Cotton',token='abcdefghijklmnop')
  with self.assertRaises(ConnectorError):field.mutate(self.c,user,data)
  data.update(photo='data:image/jpeg;base64,'+base64.b64encode(b'\xff\xd8\xff'+bytes(600)+b'\xff\xd9').decode(),latitude=22,longitude=72)
  saved=field.mutate(self.c,user,data)
  def mark():return self.runview(4,dict(month=self.m))['scores'][0]['marks'][3]
  self.assertEqual(mark(),12.5)
  self.runview(1,data=dict(op='settings',rev=0,policy=dict(sc.DEFAULT,marks=[50,20,10,20])))
  self.assertEqual(mark(),10)
  with self.assertRaises(ConnectorError):field.view(self.c,self.people[5],dict(activity_id=str(saved['id'])))
  field.mutate(self.c,self.people[2],dict(operation='reject',id=saved['id'],revision=1,reason='Wrong photo'))
  self.assertEqual(mark(),0)
 def test_plans(self):
  with self.store.db() as db:
   db.execute("INSERT INTO collection_schedule_plans VALUES('co','2026-05','d4',1,?,'[]','active',4,2,1,'',0)",(json.dumps([dict(date='2026-05-02',amount=100),dict(date='2026-05-05',amount=200)]),))
   plans=sc.followups(db,'co','d4',[('2026-05-03',150)],'2026-06-01',sc.DEFAULT)
   self.assertEqual([x['left'] for x in plans],[150])
  d=dict(plans[0],op='date',due=field.today().isoformat())
  with self.assertRaises(ConnectorError):self.runview(5,data=d)
  with self.assertRaises(ConnectorError):self.runview(4,data=d)
  with patch.object(sc,'collections',return_value=(0,[],[],plans,'2026-06-01')):
   self.runview(4,data=d)
   with self.assertRaises(ConnectorError):self.runview(4,data=d)


 def test_verified_projection(self):
  def event(i,t,day,amt,kind):
   return dict(guid='v'+str(i),revision='1',line_index=1,number=str(i),master_id=str(i),date=day,voucher_type=t,invoice=i==1,amount=amt,allocations=[dict(kind=kind,name='INV',date='2026-04-01',id='b',amount=amt)])
  periods=[dict(start='2026-04-01',end='2026-10-31',opening=0,closing=2000,party_id='d4',events=[event(1,'Sales','2026-04-01',10000,'New Ref'),event(2,'Credit Note','2026-04-02',-3000,'Agst Ref'),event(3,'Receipt','2026-07-01',-5000,'Agst Ref')])]
  payload=sc.age.normalize('co','d4',periods);proof=dict(periods=periods);sha=sc.age.digest(payload)
  with self.store.db() as db:
   db.executescript(__import__('ageing_incremental').SCHEMA)
   db.execute("INSERT INTO debtor_ageing_sources(company,root,party,start,end,saved_at,actor,digest,payload) VALUES('co','Sundry Debtors','d4','2026-04-01','2026-10-31','',1,?,?)",(sha,json.dumps(payload)))
   db.execute("INSERT INTO ageing_incremental_checks VALUES(1,'co','Sundry Debtors','d4',1,?,'','',1,?,?)",(sha,json.dumps(proof),sc.age.digest(proof)))
   rows,cash=sc.settlement(db,self.c.settings(db),dict(guid='d4'),dict(id=1,digest=sha,end='2026-10-31'),'2026-10-31')
   self.assertEqual(cash,[('2026-07-01',5000)])
   self.assertEqual(sc.recovery(rows,'2026-04-01','2026-10-31',sc.DEFAULT,True)[:2],(7000,3750))
   self.assertEqual(sc.recovery(rows,'2026-10-01','2026-10-31',sc.DEFAULT,False)[:2],(2000,0))
 def test_season(self):
  with self.store.db() as db:
   db.execute("INSERT INTO season_products VALUES(1,'co','A','Paddy','1')")
   db.execute("INSERT INTO season_targets VALUES('co','2026-04-01','2026-08-31','group:4',1,'100',1)")
  data=dict(op='rates',rev=0,rates=[dict(start='2026-04-01',end='2026-08-31',product=1,hq='group:4',rate=901)])
  self.runview(1,data=data)
  self.assertEqual(self.runview(5,dict(mode='season'))['periods'],[])
  self.assertEqual(self.runview(4,dict(mode='season'))['scores'][0]['products'][0]['rate'],901)


