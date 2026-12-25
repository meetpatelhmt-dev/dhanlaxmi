import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from seasonal_setup import single_bag,bulk_seed,suggest
from seasonal_sales import mapping_values,ConnectorError

class Units(unittest.TestCase):
    def test_units(self):
        self.assertTrue(single_bag('Soyabean KDS-726(Phule Sangam)T/F 30kgs','Bag'))
        self.assertFalse(single_bag('Wheat ABC 10x20kg','Bag'))
        self.assertFalse(single_bag('Wheat ABC 20kg','kgs'))
        self.assertFalse(bulk_seed('Gram Seeds','pkt'))
        self.assertFalse(bulk_seed('Other packed product','kg'))
        self.assertTrue(bulk_seed('Raw Seeds Wheat','Kgs'))
        self.assertTrue(bulk_seed('Veg.Chilli Yogi Gold','kg'))
        with self.assertRaises(ConnectorError):
            mapping_values('Wheat Res. 46D46 20kgs','Bag',dict(packing=20),'factor','20')
    def test_alias(self):
        p=dict(name='Kalyani-2121',crop='Okra',packing='0.100',id=9)
        row=dict(item='Okra Kalyani -2121 100gm',unit='pkt')
        self.assertTrue(suggest(row,[p])['ready'])
        self.assertEqual(suggest(row,[p])['product'],9)
        self.assertEqual(suggest(row,[dict(p,packing='1')])['product'],0)
