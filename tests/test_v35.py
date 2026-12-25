import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from ageing_columns import collection_limits,from_limits
from seasonal_setup import suggest
from seasonal_sales import classify

class V35(unittest.TestCase):
 def row(self,credit=0):
    return dict(coverage_start='2026-04-01',difference=0,control=150-credit,
        issues=['unknown_bill_dates'],unknown=100,opening_min_days=261,opening_debit_remaining=100,
        opening_range_index=1,other_undated=0,unapplied_credit=credit,bills=[dict(days=20,remaining=50)])
 def check(self,r,days=120):
    return collection_limits(r,from_limits([days]),'2026-04-01')
 def test_opening(self):
    self.assertEqual(self.check(self.row())['collection_basis'],'fy_opening_in_range')
    self.assertEqual(self.check(self.row(),261)['old_debt_bounds'][0]['minimum'],0)
 def test_credit(self):
    self.assertEqual(self.check(self.row(30))['old_debt_bounds'],[dict(over=120,minimum=70,maximum=100)])
    self.assertEqual(self.check(self.row(170))['collection_basis'],'no_net_debit')
 def test_incomplete(self):
    self.assertEqual(self.check(dict(self.row(),difference=None))['collection_basis'],'review')
 def test_code(self):
    p=dict(name='Cotton Advance I BGII(ZCH-545 BGII)RIB 475gms',crop='Cotton',packing='0.475',id=3)
    self.assertEqual(suggest(dict(item='Cotton ZCH-545 BGII RIB 475gm',unit='pkt'),[p])['product'],3)
    self.assertFalse(suggest(dict(item='Wheat 20kg',unit='Bag'),[])['ready'])
    self.assertFalse(suggest(dict(item='Maize raw 4kg',unit='pkt'),[])['ready'])
 def test_transfer(self):
    dealers={'1':dict(name='A'),'2':dict(name='B')}
    v=dict(cancelled=False,optional=False,postdated=False,deleted=False,party='A',family='journal',narration='IPT',
       ledgers=[dict(name='A',amount='200'),dict(name='B',amount='-200')],
       items=[dict(name='Cotton',unit='pkt',qty=q) for q in ('2','-2')])
    self.assertEqual(classify(v,dealers)[0],[('1','ipt_in'),('2','ipt_out')])
    v['items'].pop()
    self.assertFalse(classify(v,dealers)[0])
