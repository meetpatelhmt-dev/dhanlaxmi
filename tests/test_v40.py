import unittest
import test_v38 as old
from seasonal_sales import classify

class Credits(unittest.TestCase):
    run_case=old.Policy.run_case
    def test_credit_and_return(self):
        events=[old.event(1,'2026-05-01',5000,'New Ref','Sales','I1'),
                old.event(2,'2026-05-15',5000,'New Ref','Sales','I2'),
                old.event(3,'2026-06-01',-7000,'New Ref','Maharashtra-Sales Return','R1'),
                old.event(4,'2026-07-01',-5000,'On Account','Credit Note')]
        r,p,c=self.run_case(10000,events)
        self.assertEqual(c['opening_debit_remaining'],0)
        self.assertEqual([b['remaining'] for b in r['bills']],[3000,5000])
        self.assertEqual([x['category'] for x in p['links']],['Sales Return','Credit Note','Credit Note'])
    def test_keep_references(self):
        a=old.event(1,'2026-05-01',100,'New Ref','Sales','I1')
        b=old.event(2,'2026-05-15',-80,'Agst Ref','Credit Note','I1')
        b['allocations'][0]['date']=a['date']
        r,p,c=self.run_case(100,[a,b])
        self.assertEqual(c['opening_debit_remaining'],100)
        self.assertEqual(r['bills'][0]['remaining'],20)
    def test_regional(self):
        for typ in ('TS & AP Sales Return Invoice','Gujarat-Sales Return','Co Marketing -Sales Return','Rajasthan-Sales Return'):
            self.assertEqual(self.run_case(100,[old.event(1,'2026-06-01',-50,'New Ref',typ)])[1]['applied'],50)
    def test_protection(self):
        for kind,typ in [('Advance','Credit Note'),('Agst Ref','Gujarat-Sales Return'),('New Ref','Purchase'),('New Ref','Journal')]:
            self.assertEqual(self.run_case(100,[old.event(1,'2026-06-01',-50,kind,typ)])[1]['applied'],0)

class Transfers(unittest.TestCase):
    def posted(self,family,party,amount,text,qty=True,review=None):
        v=dict(family=family,party=party,narration=text,items=[dict(qty='10')] if qty else [],
               ledgers=[dict(name=party,amount=str(amount)),dict(name='Wheat-Sales',amount=str(-amount))],
               deleted=False,cancelled=False,optional=False,postdated=False)
        return classify(v,{'1':dict(name='A'),'2':dict(name='B')},review)[:2]
    def test_transfer_once(self):
        self.assertEqual(self.posted('credit','A',-100,'Stock sent to B'),([('1','return')],None))
        self.assertEqual(self.posted('sale','B',100,'Material received from A'),([('2','sale')],None))
    def test_wrong_direction_and_journal(self):
        self.assertTrue(self.posted('credit','A',100,'Sent to B')[1])
        self.assertTrue(self.posted('journal','B',100,'Received from A')[1])
    def test_no_stock(self):
        self.assertEqual(self.posted('credit','A',-100,'CN given to A',False),([],None))
    def test_excluded(self):
        self.assertEqual(self.posted('sale','B',100,'Received from A',review={'decision':'exclude'}),([],None))
