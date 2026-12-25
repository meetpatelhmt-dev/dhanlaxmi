import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from bank_hold import *
import ageing_policy as age
from app_collections import daily_totals
from performance_cache import project
class V45(unittest.TestCase):
 def test_transfer(self):
    v={'id':dict(date='2026-12-05',number='5',rows=[dict(ledger_guid=HOLD,category='receipt',amount=500)])}
    dealers=[dict(guid='real',active=True,balance=0)]
    for ledger,bank,net in [(HOLD,500,0),('real',0,500)]:
        v['id']['rows'][0]['ledger_guid']=ledger
        self.assertEqual(report(v,'2026-12')['total'],bank)
        self.assertEqual(daily_totals(dealers,v)['real']['net_collections'],net)
    self.assertFalse(held('other',HOLD))
    self.assertTrue(held(COMPANY,HOLD))
    v['id']['inactive']=True
    self.assertEqual(report(v,'2026-12')['total'],0)
 def test_projection(self):
    r=dict(dealers=[],month='2026-12',planning={},party_collections={})
    self.assertNotIn('bank_hold',project(r,'collections','dashboard'))
    r['bank_hold']=dict(rows=[1],total=500)
    self.assertEqual(project(r,'collections','dashboard')['bank_hold'],{'total':500})
 def test_sarvesh(self):
    a=53864200
    c=COMPANY+'-00025638'
    raw=[dict(guid=c,number='2624',date='2026-12-05',voucher_type='Receipt',master_id=1,allocations=[dict(amount=-a)]),dict(guid='p',number='sample',date='2026-12-06',voucher_type='Payment',master_id=2,allocations=[dict(amount=a)],invoice=False)]
    ev=dict(events=[dict(id=c+':0:1',kind='credit',amount=a,date='2026-12-05'),dict(id='p:0:1',kind='debit',amount=a,date='2026-12-06')])
    def pair():return age.confirmed_pair(None,dict(verified_guid=COMPANY),dict(guid=COMPANY+'-00003913'),ev,[dict(events=raw)])
    p=pair()
    self.assertTrue(p['owner_confirmed'])
    r=dict(bills=[dict(id='opening',remaining=a,bill_date=None),dict(id='p:0:1',remaining=a,bill_date=None)],credit_sources=[dict(id=c+':0:1',remaining_paise=a)],unapplied_credit=a,outstanding=a,issues=[])
    age.allocate(r,ev,{},[p])
    self.assertEqual((r['outstanding'],r['unapplied_credit'],[b['id'] for b in r['bills']]),(a,0,['opening']))
    raw.append(dict(raw[1],guid='duplicate'))
    self.assertIsNone(pair())
    raw.pop()
    raw[0]['number']='2625'
    self.assertIsNone(pair())
