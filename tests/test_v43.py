import unittest,sys,copy
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import financial_checks as f,app_collections as ac,seasonal_setup as ss
from seasonal_sales import mapping_values
def voucher(record):
    num,stamp,total,name,debit,others,purpose=record
    ledger=lambda guid,n,amount,d,b:dict(ledger_name=n,ledger_guid=guid,amount=amount,dealer=d,cash_bank=b)
    lines=[ledger('d',name,-debit,True,False),ledger('bank','Bank',total,False,True)]
    lines.extend(ledger(str(i),'Other',-x,False,False) for i,x in enumerate(others))
    return dict(number=num,guid=num,date=stamp,family='payment',cash_bank_net=total,dealer_net=-debit,
        entry_evidence=lines,rows=[dict(ledger_guid='d',amount=-debit)],inactive=False,source_flags={},
        narration='REJECT : 123 : INSUFFICIENT' if purpose=='cheque_return' else '')
def calc(rows):
    return ac.calculate(dict(monthly={v['guid']:v for v in rows},histories={},money_entry_count=0,history_party_count=0),
        dict(verified_guid=f.COMPANY,from_date='2026-04-01',to_date='2026-12-19',dealer_group='Sundry Debtors'))
class Confirmations(unittest.TestCase):
    def test_totals(self):
        vs=[voucher(r) for r in f.DECISIONS]
        before=copy.deepcopy(vs)
        result,s=calc(vs)
        self.assertEqual(vs,before)
        self.assertEqual(set(result),{'41','218','219'})
        self.assertEqual((s['reversal_amount'],s['dealer_receipts'],s['vendor_count'],s['bank_adjustments'],s['pending_payment_reviews']),(40860000,-40860000,9,1,0))
        self.assertEqual(calc(vs),(result,s))
    def test_changed(self):
        for rec in f.DECISIONS:
            v=voucher(rec)
            self.assertIsNone(f.confirmed_decision('other',v))
            self.assertIsNone(f.confirmed_decision(f.COMPANY,dict(v,inactive=True)))
            v['entry_evidence'][0]['amount']+=1
            self.assertIsNone(f.confirmed_decision(f.COMPANY,v))
    def test_duplicate(self):
        v=voucher(next(r for r in f.DECISIONS if r[0]=='41'))
        self.assertEqual(calc([v,dict(v,guid='duplicate')])[1]['pending_payment_reviews'],2)
    def test_pack(self):
        for grams in [10,100,250]:
            item='Okra Kalyani -2121 '+str(grams)+'gm'
            s=ss.suggest(dict(item=item,unit='pkt'),[])
            self.assertTrue(s['ready'])
            self.assertEqual(float(s['packing'])*1000,grams)
            self.assertEqual(mapping_values(item,'pkt',s,'packet','1'),'1')
        self.assertIn(ss.normalized('Hy.Okra 64D39 DV'),ss.HELD)
