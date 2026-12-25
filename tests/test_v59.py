import unittest, sqlite3, json, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from unplanned import split

class Collections59(unittest.TestCase):
 def setUp(self):
  self.db=sqlite3.connect(':memory:')
  self.addCleanup(self.db.close)
  self.db.executescript('''
  CREATE TABLE collection_plan_history(company,month,ledger_guid,action,before_value,after_value,id);
  CREATE TABLE collection_targets(company,month,ledger_guid,target,at,revision);
  CREATE TABLE collection_carry_allocations(company,to_month,ledger_guid,decision_id,status,amount);
  CREATE TABLE collection_carry_decisions(id,at);
  ''')
  for k in 'AB':
   self.db.execute("INSERT INTO collection_targets VALUES('co','2026-12',?,100,'2026-12-04T20:00:00+00:00',1)",(k,))
 def run_split(self,entries):
  parties={k:dict(net_collections=sum(a for g,d,a in entries if g==k)) for k in 'ABC'}
  split(self.db,'co',parties,[dict(ledger_guid=g,amount=a,date=d,category='receipt' if a>0 else 'reversal',receipt_reference=dict(date=d)) for g,d,a in entries])
  return parties
 def test_example(self):
  p=self.run_split([(k,'2026-12-06',a) for k,a in zip('ABC',[80000,150000,100000])])
  self.assertEqual(sum(v['planned'] for v in p.values()),230000)
  self.assertEqual(p['C']['unplanned'],100000)
 def test_partial_return(self):
  v=self.run_split([('A','2026-12-04',50),('A','2026-12-06',60),('A','2026-12-04',-20),('A','2026-12-05',10),('A','2026-11-30',-5)])['A']
  self.assertEqual((v['planned'],v['unplanned'],v['timing_review']),(60,25,10))
 def test_revision(self):
  for i,a in enumerate([100,200,0,200],1):
   self.db.execute("INSERT INTO collection_plan_history VALUES('co','2026-12','A','approved',null,?,?)",(json.dumps(dict(at=f'2026-12-{i*2:02}T01:00:00+00:00',target=a,revision=i)),i))
  v=self.run_split([('A',f'2026-12-{i:02}',i) for i in (1,3,5,7,9)])['A']
  self.assertEqual((v['planned'],v['unplanned']),(17,8))

 def test_saved_target_and_dashboard(self):
  import test_v57, tally_access, collection_schedule as cs, performance_cache, datetime
  from unittest.mock import patch
  f=test_v57.Local('test_rights')
  f.setUp()
  self.addCleanup(f.doCleanups)
  tally_access.save_grant(f.c,f.people[1],dict(user_id=2,group_id='group:4'))
  tally_access.save_grant(f.c,f.people[2],dict(user_id=4,group_id='group:4'))
  with patch.object(cs,'today',return_value=datetime.date(2026,12,24)), patch('tally_connector.now',return_value='2026-12-24T02:00:00+00:00'):
   cs.mutate(f.c,f.people[4],dict(operation='schedule-save',month='2026-12',ledger_guid='d4',revision=0,target_revision=0,lines=[dict(date='2026-12-29',amount=12000)]))
  parties={'d4':dict(net_collections=15000)}
  with f.store.db() as db:
   split(db,'co',parties,[dict(ledger_guid='d4',category='receipt',amount=a,date=d) for a,d in [(11000,'2026-12-23'),(4000,'2026-12-26')]])
  view=performance_cache.project(dict(month='2026-12',dealers=[dict(guid='d4',active=True)],party_collections=parties,collection_targets={'d4':12000}),'collections','dashboard')['dashboard']
  self.assertEqual((view['actual'],view['planned_actual'],view['unplanned']),(15000,4000,11000))
