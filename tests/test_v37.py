import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from seasonal_setup import suggest,CONFIRMED_PACKS
from seasonal_sales import mapping_values,ConnectorError
from reconciliation_audit import gap_evidence

class Rules(unittest.TestCase):
 def test_confirmations(self):
    for label,(name,crop,size) in CONFIRMED_PACKS.items():
        r=suggest(dict(item=label,unit='pkt'),[])
        self.assertTrue(r['ready'])
        self.assertEqual((r['name'],r['crop'],r['packing']),(name,crop,size))
        self.assertEqual(mapping_values(label,'pkt',r,'packet','1'),'1')
        with self.assertRaises(ConnectorError):
            mapping_values(label,'pkt',dict(r,name='Another variety'),'packet','1')
 def test_sizes(self):
    for size,kg in [(10,'0.01'),(250,'0.25')]:
        r=suggest(dict(item=f'Okra Kalyani -2121 {size}gm',unit='pkt'),[])
        self.assertEqual(r['packing'],kg)
    self.assertTrue(suggest(dict(item='Hy.Okra 64D39 DV',unit='pkt'),[])['held'])
 def test_missing(self):
    ev=dict(opening_balance=0,events=[dict(date='2026-05-07')],controls={'2026-06-30':500})
    def reason(date):return gap_evidence(ev,[date],'2026-06-30')['reason']
    self.assertEqual(reason('2026-04-30'),'zero_opening_before_first_saved_activity')
    self.assertEqual(reason('2026-05-31'),'gap_after_activity_started')
    ev['opening_balance']=1000
    self.assertEqual(reason('2026-04-30'),'opening_balance_present')
    self.assertNotIn('2026-04-30',ev['controls'])
