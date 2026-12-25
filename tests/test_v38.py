import sys,unittest,json,sqlite3
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import ageing_policy as policy,ageing_integration as age,ageing_incremental as inc
from debtor_ageing import calculate
from ageing_columns import project,from_limits

def event(i,date,amount,kind='On Account',typ='Receipt',bill=None):
    part=dict(amount=amount,kind=kind,date=date if kind=='New Ref' else None,name=bill or 'On Account',id=bill or 'on-account:'+str(i))
    return dict(guid='v'+str(i),date=date,master_id=str(i),number=str(i),line_index=0,revision='1',
                voucher_type=typ,amount=amount,invoice=typ=='Sales',allocations=[part])

class Policy(unittest.TestCase):
 def run_case(self,opening,events):
    cut='2026-12-17'
    close=opening+sum(x['amount'] for x in events)
    periods=[dict(party_id='p',start='2026-04-01',end=cut,opening=opening,closing=close,events=events)]
    data=age.normalize('c','p',periods)
    ev=data['evidence']
    db=sqlite3.connect(':memory:')
    self.addCleanup(db.close)
    db.row_factory=sqlite3.Row
    db.executescript(inc.SCHEMA)
    proof=dict(periods=periods)
    db.execute("INSERT INTO ageing_incremental_checks VALUES(1,'c','root','p',1,'sha','now','now',1,?,?)",(json.dumps(proof),age.digest(proof)))
    db.execute('PRAGMA query_only=ON')
    receipts=policy.eligible(db,dict(verified_guid='c',dealer_group='root'),dict(guid='p'),dict(id=1,digest='sha'),ev,[])
    r=calculate(ev,cut)
    result=policy.allocate(r,ev,receipts)
    cols=project(ev,r,from_limits([60,120]),'2026-04-01')
    self.assertEqual(cols['reconstructed_outstanding'],close)
    return r,result,cols
 def test_opening(self):
    r,p,c=self.run_case(10000000,[event(1,'2026-06-01',5000000,'New Ref','Sales','A'),event(2,'2026-08-01',-8000000)])
    self.assertEqual(c['opening_debit_remaining'],2000000)
    self.assertEqual(r['bills'][0]['remaining'],5000000)
    self.assertEqual(r['unapplied_credit'],0)
 def test_oldest(self):
    r,p,c=self.run_case(100,[event(1,'2026-05-01',50,'New Ref','Sales','A'),event(2,'2026-06-01',70,'New Ref','Sales','B'),event(3,'2026-07-01',-160)])
    self.assertEqual([(x['reference'],x['remaining']) for x in r['bills']],[('B',60)])
 def test_explicit(self):
    a=event(1,'2026-05-01',50,'New Ref','Sales','A')
    b=event(2,'2026-06-01',-50,'Agst Ref','Receipt','A')
    b['allocations'][0]['date']=a['date']
    r,p,c=self.run_case(100,[a,b,event(3,'2026-07-01',-20)])
    self.assertEqual(c['opening_debit_remaining'],80)
    self.assertEqual(p['applied'],20)
 def test_protection(self):
    for e in (event(1,'2026-05-01',-10,'Advance'),event(1,'2026-05-01',-10,typ='Purchase'),event(1,'2026-05-01',-10,'Agst Ref',bill='missing')):
        self.assertEqual(self.run_case(100,[e])[1]['applied'],0)
 def test_excess(self):
    r,p,c=self.run_case(100,[event(1,'2026-05-01',-150),event(2,'2026-06-01',70,'New Ref','Sales','B')])
    self.assertEqual((p['applied'],r['unapplied_credit']),(100,50))
 def test_ties(self):
    r,p,c=self.run_case(0,[event(1,'2026-05-01',50,'New Ref','Sales','A'),event(2,'2026-05-01',100,'New Ref','Sales','B'),event(3,'2026-06-01',-60)])
    self.assertEqual([x['remaining'] for x in r['bills']],[30,60])
 def test_gap(self):
    ev=dict(opening_balance=0,coverage_start='2026-04-01',events=[dict(date='2026-06-03')],controls={'2026-06-30':500})
    check=lambda:policy.early_gap(ev,['2026-04-30','2026-05-31','2026-06-30'],'2026-06-30')
    self.assertTrue(check())
    ev['events'][0]['date']='2026-05-01'
    self.assertFalse(check())
    ev['opening_balance']=1
    self.assertFalse(check())
