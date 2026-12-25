import sys,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import whole_review, seasonal_sales as sales,performance_cache as cache

class Checks(unittest.TestCase):
    def test_credit(self):
        v=dict(family='journal',items=[],party='A',narration='CN GIVEN TO DEALER FOR WHEAT ISSUE',
            cancelled=False,optional=False,postdated=False,deleted=False,
            ledgers=[dict(name='Sales Promotion Exp',amount='1500000'),dict(name='A',amount='-1500000')])
        dealers={'a':dict(name='A')}
        self.assertEqual(sales.classify(v,dealers)[:2],([],None))
        self.assertIn('IPT',sales.classify(dict(v,narration='STOCK SENT TO B'),dealers)[1])
        v['ledgers'][0]['amount']='2'
        self.assertIn('IPT',sales.classify(v,dealers)[1])
    def test_groups(self):
        rows=[dict(guid=g,parent=g) for g in ('root','state','hq')]
        db=SimpleNamespace(execute=lambda q,*args:rows if 'tally_ledgers' in q else [])
        access=SimpleNamespace(groups={g:dict(name=g,parent=p) for g,p in [('hq','state'),('state','root')]},
            paths={g:[g] for g in ('root','state','hq')},ids={g:g for g in ('root','state','hq')},
            root='root',visible=lambda u,d:u['role']=='admin' or d['parent']=='hq',manageable=lambda u:set())
        with patch.object(sales,'Access',return_value=access):
            *_,groups,parties=sales.context(db,{},dict(role='admin'))
            self.assertEqual(set(groups),{'direct:root','direct:state','hq'})
            self.assertFalse(groups['direct:state']['can_target'])
            self.assertEqual(len(set(parties.values())),3)
            self.assertEqual(set(sales.context(db,{},dict(role='salesperson'))[3]),{'hq'})
    def test_money(self):
        r=dict(month='2026-12',dealers=[dict(guid='a',active=True),dict(guid='b',active=False)],
           party_collections={k:dict(gross_receipts=10,returned_amount=3,net_collections=7) for k in 'ab'})
        d=cache.project(r,'collections','dashboard')['dashboard']
        self.assertEqual((d['gross'],d['returns'],d['actual']),(10,3,7))
    @patch.object(whole_review,'events',return_value=[])
    def test_audit(self,_):
        r=dict(start='2026-12-01',end='2027-01-01',payment_audit={},hq_december={},full_months={},products={},ageing={'bounded_count':144})
        e=dict(jobs=[dict(id=2,status='failed')],live={},checkpoints={'2026-12':5})
        flags={v['check']:v['value'] for v in whole_review.summarize(r,e,2)['review']}
        self.assertEqual(flags,{'ageing.bounded_count':144,'latest_job':'failed','checkpoint_missing_or_unaccepted':'2027-01'})

