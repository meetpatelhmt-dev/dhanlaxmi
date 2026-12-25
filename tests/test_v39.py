import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from seasonal_sales import mapping_values,ConnectorError
from seasonal_setup import suggest

class Alias(unittest.TestCase):
 def test_existing_250(self):
    product=dict(name='Kalyani-2121',crop='Okra',packing='0.250',id=9)
    item='Okra Kalyani-2121 250gm'
    self.assertEqual(mapping_values(item,'pkt',product,'packet','1'),'1')
    self.assertEqual(suggest(dict(item=item,unit='pkt'),[product])['product'],9)
    for bad in (dict(product,packing='0.010'),dict(product,crop='Cotton'),dict(product,name='Kalyani-2112')):
        with self.assertRaises(ConnectorError):mapping_values(item,'pkt',bad,'packet','1')
 def test_100_cannot_use_250(self):
    with self.assertRaises(ConnectorError):
        mapping_values('Okra Kalyani -2121 100gm','pkt',dict(name='Kalyani-2121',crop='Okra',packing='0.25'),'packet','1')
