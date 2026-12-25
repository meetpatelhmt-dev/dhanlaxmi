import sys,sqlite3,unittest,copy,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from ageing_bank_pairs import bank_proof,pair_from_proof,pairs,payment_only_debit,self_referenced_invoices
from ageing_policy import allocate
from ageing_columns import collection_limits,from_limits

P='company-party'
def voucher(kind,guid,number,amount,narration):
 return dict(guid=guid,alter_id='5',date='2026-07-10',number=number,kind=kind,family=kind.lower(),inactive=False,narration=narration,
 entry_evidence=[dict(dealer=True,cash_bank=False,ledger_guid=P,amount=amount),dict(dealer=False,cash_bank=True,ledger_guid='bank',amount=-amount)])
def raw(v,amount):
 return dict(guid=v['guid'],revision='5',date=v['date'],number=v['number'],voucher_type=v['kind'],invoice=False,amount=amount,allocations=[dict(amount=amount)])
def bills(id,amount,original=None):
 return dict(id=id,remaining=amount,original=original or amount,bill_date=None,days=None,selected=False)
class BankAgeing(unittest.TestCase):
 def setUp(self):
  self.rec=voucher('Receipt','r','1',100,'CLG/DEALER/00123/SBI/09.07.2026')
  self.pay=voucher('Payment','p','2',-100,'REJECT:123:FUNDS INSUFFICIENT')
  self.raw=[raw(self.rec,-100),raw(self.pay,100)]
  self.ev=dict(opening_balance=200,events=[dict(id='r:0:0',voucher_id='r',kind='credit',amount=100,allocations=[]),dict(id='p:0:0',voucher_id='p',kind='debit',amount=100,bill_date=None)])
  for e in self.ev['events']:e['date']='2026-07-10'
 def test_future_published_pair_and_revision(self):
  db=sqlite3.connect(':memory:');self.addCleanup(db.close)
  db.execute('CREATE TABLE tally_vouchers(company,guid,payload,active)')
  published=dict(self.pay,reversal_evidence='unique_chronological_party_bank_amount_cheque_history_v1',reversal_of='r',original_receipt=self.rec)
  db.execute('INSERT INTO tally_vouchers VALUES(?,?,?,1)',('company','p',json.dumps(published)))
  matched=pairs(db,dict(verified_guid='company'),dict(guid=P),self.ev,[dict(events=self.raw)])
  self.assertEqual(len(matched),1)
  r=dict(outstanding=200,unapplied_credit=100,bills=[bills('opening',200),bills('p:0:0',100)],credit_sources=[dict(id='r:0:0',remaining_paise=100)],issues=[])
  allocate(r,self.ev,{},matched)
  self.assertEqual(r['bills'],[bills('opening',200)])
  self.assertEqual(r['unapplied_credit'],0)
  self.raw[1]['revision']='6'
  self.assertEqual(pairs(db,dict(verified_guid='company'),dict(guid=P),self.ev,[dict(events=self.raw)]),[])
 def test_reject_wrong_bank_amount_or_cheque(self):
  for field,val in [('amount',-101),('ledger_guid','other')]:
   v=copy.deepcopy(self.pay)
   v['entry_evidence'][1 if field=='ledger_guid' else 0][field]=val
   self.assertIsNone(bank_proof(self.rec,v))
  self.assertIsNone(bank_proof(self.rec,dict(self.pay,narration='REJECT:999:RETURNED')))
  self.assertIsNone(bank_proof(self.rec,dict(self.pay,date='2026-07-09')))
 def test_opening_restore(self):
  self.ev['events'][0]['allocations']=[dict(bill_id='opening',amount=100)]
  pair=pair_from_proof(P,self.ev,self.raw,bank_proof(self.rec,self.pay))
  self.assertTrue(pair['restore_opening'])
  r=dict(outstanding=110,unapplied_credit=0,bills=[bills('opening',10,200),bills('p:0:0',100)],credit_sources=[],issues=[])
  allocate(r,self.ev,{},[pair]);self.assertEqual(r['bills'],[bills('opening',110,200)])
 def test_payment_only_and_no_false_age(self):
  ev=dict(complete=True,coverage_start='2026-04-01',opening_balance=-50)
  rr=dict(as_of='2026-07-10',difference=0,control=30,unapplied_credit=0,outstanding=30,bills=[bills('p',30)])
  periods=[dict(events=[dict(date='2026-07-10',voucher_type='Payment',invoice=False,amount=80)])]
  self.assertEqual(payment_only_debit(ev,periods,rr),30)
  data=dict(rr,coverage_start='2026-04-01',issues=['unknown_bill_dates'],unknown=30,other_undated=30,payment_only_debit=30)
  report=collection_limits(data,from_limits([120]),'2026-04-01')
  self.assertEqual(report['old_debt_bounds'][0]['maximum'],0);self.assertEqual(data['outstanding'],30)
  periods[0]['events'].append(dict(date='2026-07-01',voucher_type='Invoice',invoice=True,amount=1))
  self.assertEqual(payment_only_debit(ev,periods,rr),0)
 def test_self_reference_only(self):
  ev=dict(events=[dict(voucher_id='i',id='i:0',kind='debit',amount=100,bill_date=None)])
  e=dict(invoice=True,amount=100,date='2026-07-10',voucher_type='Rajasthan-Invoice',guid='i',number='RJ/1',allocations=[dict(kind='Agst Ref',name='RJ/1',date='2026-07-10',amount=100)])
  r=dict(as_of='2026-07-31',bills=[bills('i:0',100)],min_days=0,max_days=None,unknown=100,issues=['unknown_bill_dates'])
  e['allocations'][0]['name']='older'
  self.assertEqual(self_referenced_invoices(ev,[dict(events=[e])],r,'2026-08-01'),[])
  e['allocations'][0]['name']='RJ/1'
  self.assertEqual(len(self_referenced_invoices(ev,[dict(events=[e])],r,'2026-08-01')),1)
  self.assertEqual(r['bills'][0]['days'],22)
  self.assertEqual(r['unknown'],0)
