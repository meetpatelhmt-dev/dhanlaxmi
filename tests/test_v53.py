import sys,sqlite3,unittest,json,copy
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from ageing_credit_policy import old_receipts,previous_fy
from ageing_policy import allocate

class OldReceipt(unittest.TestCase):
 def setUp(self):
  self.db=sqlite3.connect(':memory:');self.addCleanup(self.db.close)
  self.db.execute('CREATE TABLE tally_vouchers(company,guid,payload,active)')
  self.v=dict(guid='r',alter_id='8',date='2026-11-16',number='2317',kind='Receipt',family='receipt',inactive=False,entry_evidence=[dict(dealer=True,cash_bank=False,ledger_guid='party',amount=10100000),dict(dealer=False,cash_bank=True,ledger_guid='bank',amount=-10100000)])
  self.db.execute('INSERT INTO tally_vouchers VALUES(?,?,?,1)',('company','r',json.dumps(self.v)))
  self.e=dict(guid='r',revision='8',date='2026-11-16',number='2317',voucher_type='Receipt',invoice=False,amount=-10100000,allocations=[dict(kind='New Ref',name='GJ/24-25/1736',id='x',date='2026-11-16',amount=-10100000)])
  self.ev=dict(coverage_start='2026-04-01',complete=True,events=[dict(id='r:0',voucher_id='r',kind='credit',amount=10100000,allocations=[],date='2026-11-16'),dict(id='bill',voucher_id='i',kind='debit',amount=24298400,bill_date='2026-06-01',date='2026-06-01')])
 def eligible(self,raw):
  rec={};old_receipts(self.db,dict(verified_guid='company'),'party',self.ev,raw,{},rec);return rec
 def test_old_reference_fifo(self):
  rec=self.eligible([self.e]);self.assertIn('r:0',rec)
  r=dict(bills=[dict(id='bill',bill_date='2026-06-01',remaining=24298400,selected=True)],credit_sources=[dict(id='r:0',remaining_paise=10100000)],outstanding=14198400,unapplied_credit=10100000,issues=[])
  allocate(r,self.ev,rec);self.assertEqual(r['bills'][0]['remaining'],14198400);self.assertEqual(r['unapplied_credit'],0)
 def test_reversal_and_revision_and_current_ref_excluded(self):
  self.assertFalse(self.eligible([self.e,dict(guid='p',voucher_type='Payment',amount=10100000,allocations=[])]))
  changed=copy.deepcopy(self.e);changed['revision']='9';self.assertFalse(self.eligible([changed]))
  changed=copy.deepcopy(self.e);changed['allocations'][0]['name']='GJ/26-27/1736';self.assertFalse(self.eligible([changed]))
  self.assertFalse(self.eligible([self.e,dict(guid='i',voucher_type='Invoice',amount=10100000,allocations=[dict(kind='New Ref',name='GJ/24-25/1736',amount=10100000)])]))
 def test_prior_fy_pattern(self):
  for x in ('GJ/25-26/1','RJ/24-25/009'):self.assertTrue(previous_fy(x,'2026-04-01'))
  for x in ('GJ/26-27/1','GJ/25-27/1','123','GJ/25-26/1-extra'):self.assertFalse(previous_fy(x,'2026-04-01'))

