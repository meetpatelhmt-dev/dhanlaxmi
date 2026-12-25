import unittest,sys,json,sqlite3
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import test_company_sync as fixture
import voucher_master_dependencies as m
import ageing_policy as ap
import compact_storage as cs
import tally_reports as api
from bank_hold import COMPANY
class Test49(unittest.TestCase):
 def test_new_exports(self):
    for scope,typ in [('groups','Group'),('stock','StockItem')]:
        headers,body=m.request(dict(fixture.CFG,_v49_census=scope),api)
        self.assertEqual(headers['tallyrequest'],'Export')
        self.assertIn(typ,body.decode('utf-8-sig'))
 def test_scope(self):
    p=dict(fixture.PROOF,groups_v49='G',stock_v49='S')
    self.assertEqual(m.reusable_modules(p,p),(True,True))
    self.assertEqual(m.reusable_modules(p,dict(p,stock_v49='T')),(True,False))
    self.assertEqual(m.reusable_modules(p,dict(p,groups_v49='X')),(False,False))
    self.assertEqual(m.reusable_modules(p,fixture.PROOF),(False,False))
 def test_capture(self):
    case=fixture.CompanyTests()
    case.setUp()
    self.addCleanup(case.doCleanups)
    case.connector.v49_selective=True
    p=dict(fixture.PROOF,groups_v49='G',stock_v49='S')
    with case.store.db() as db:m.save(db,fixture.KEY,20,p)
    with patch.object(m,'enrich',return_value=p):
        out=case.capture()
    self.assertTrue(out['selective_stock'])
    self.assertEqual(case.state()[1],{('directory','all')})
 def test_legacy_and_packed(self):
    db=sqlite3.connect(':memory:');self.addCleanup(db.close)
    db.row_factory=cs.decoded_row
    v=json.dumps({'old':'evidence'*5000})
    self.assertLess(len(cs.pack(v)),len(v))
    self.assertEqual(tuple(db.execute('select ?,?',(v,cs.pack(v))).fetchone()),(v,v))
 def test_pooja_split(self):
    a=294350000;r=COMPANY+'-000250d8'
    parts=[dict(name='1289',amount=a),dict(name='248',amount=-a,date='2026-07-31',kind='Agst Ref'),dict(name='RJ/25-26/215',amount=-9850000)]
    raw=[dict(guid=r,number='2129',date='2026-10-29',voucher_type='Receipt',master_id=2,invoice=False,allocations=parts),dict(guid='p',number='248',date='2026-07-31',voucher_type='Payment',master_id=1,invoice=False,allocations=[dict(amount=a)])]
    ev=dict(events=[dict(id=r+':0:2',kind='credit',amount=a,date='2026-10-29'),dict(id='p:0:1',kind='debit',amount=a,date='2026-07-31'),dict(id=r+':0:3',kind='credit',amount=9850000,date='2026-10-29')])
    def pair():return ap.confirmed_pair(None,dict(verified_guid=COMPANY),dict(guid=COMPANY+'-00006665'),ev,[dict(events=raw)])
    item=pair()
    self.assertTrue(item)
    d=dict(outstanding=151445000,unapplied_credit=a+9850000,issues=[],bills=[dict(id='opening',remaining=161295000,bill_date=None),dict(id='p:0:1',remaining=a,bill_date=None)],credit_sources=[dict(id=r+':0:2',remaining_paise=a),dict(id=r+':0:3',remaining_paise=9850000)])
    ap.allocate(d,ev,{},[item])
    self.assertEqual(d['unapplied_credit'],9850000)
    self.assertEqual(d['outstanding'],151445000)
    self.assertEqual(d['bills'][0]['remaining'],161295000)
    self.assertEqual(d['credit_sources'],[dict(id=r+':0:3',remaining_paise=9850000)])
    ev['events'][0]['id']=r+':1:7'
    self.assertEqual(pair()['credit'],r+':1:7')
    ev['events'].append(dict(ev['events'][0],id=r+':1:8'))
    self.assertIsNone(pair())
    ev['events'].pop()
    parts[1]['date']='2026-08-01'
    self.assertIsNone(pair())

