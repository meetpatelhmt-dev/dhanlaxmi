from test_v53 import OldReceipt
from ageing_adjustments import adjust
from ageing_policy import allocate
import unittest

class Changes(unittest.TestCase):
 def test_advance(self):
  f=OldReceipt(); f.setUp(); self.addCleanup(f.db.close)
  f.e['allocations'][0].update(kind='Advance',name='2317')
  r=dict(difference=0,as_of='2026-12-22',outstanding=-100000,unapplied_credit=10100000,issues=[],credit_sources=[dict(id='r:0',remaining_paise=10100000)],bills=[dict(id='opening',bill_date=None,remaining=6000000,selected=False),dict(id='bill',bill_date='2026-06-01',remaining=4000000,selected=True)])
  def check():
   rec={}
   adjust(f.db,dict(verified_guid='company'),'party',f.ev,[f.e],r,rec,r['as_of'])
   return rec
  rec=check()
  f.e['revision']='9'
  self.assertFalse(check())
  allocation=allocate(r,f.ev,rec)
  self.assertEqual([l['bill'] for l in allocation['links']],['opening','bill'])
  self.assertEqual(r['unapplied_credit'],100000)
