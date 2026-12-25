import unittest, datetime, json
from unittest.mock import patch
import test_v57
import collection_schedule as cs
from tally_errors import ConnectorError
class V58(unittest.TestCase):
 def setUp(self):
  self.fixture=test_v57.Local('test_rights')
  self.fixture.setUp()
  self.addCleanup(self.fixture.doCleanups)
  self.store=self.fixture.store
  self.c=self.fixture.c
  self.people=self.fixture.people
 def test_window(self):
  self.assertEqual(cs.next_month('2026-12'),'2027-01')
  self.assertEqual(cs.next_month('2028-02'),'2028-03')
  for day in ['2027-02-01','2026-11-30','2027-02-30']:
   with self.assertRaises(ConnectorError):cs.lines([{'date':day,'amount':100}],'2026-12')
 @patch.object(cs,'today',return_value=datetime.date(2026,12,24))
 def test_active_after_third(self,_):
  from tally_access import save_grant
  save_grant(self.c,self.people[1],dict(user_id=2,group_id='group:4'))
  save_grant(self.c,self.people[2],dict(user_id=4,group_id='group:4'))
  def save(who,n,amt):
   return cs.mutate(self.c,self.people[who],dict(operation='schedule-save',month='2026-12',ledger_guid='d4',revision=n,target_revision=n,lines=[dict(date='2027-01-02',amount=amt)]))
  save(4,0,12000)
  save(4,1,15500)
  with self.assertRaises(ConnectorError):save(4,1,15600)
  with self.assertRaises(ConnectorError):save(5,2,16500)
  save(2,2,17500)
  with self.store.db() as db:
   record=cs.row(db,'co','2026-12','d4')
   self.assertEqual(record['status'],'active')
   self.assertEqual(json.loads(record['approved'])[0]['amount'],17500)
   self.assertEqual(record['revision'],3)
   plans=test_v57.sc.followups(db,'co','d4',[('2026-12-26',2500)],'2027-01-03',test_v57.sc.DEFAULT)
   self.assertEqual(plans[0]['left'],15000)
   self.assertTrue(plans[0]['missed'])
   self.assertEqual(plans[0]['target_month'],'2026-12')



