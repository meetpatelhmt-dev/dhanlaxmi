import sys
import sqlite3
import unittest
import json
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import financial_checks as checks
import sync_review
import debtor_ageing


class FinancialTests(unittest.TestCase):
    def test_vendor_exclusions(self):
        for (number, date, amount), name in checks.CONFIRMED.items():
            vendor_debit, other_amounts = checks.CONFIRMED_DEBITS.get((number, date, amount), (amount, ()))
            party = dict(ledger_name=name, dealer=True, cash_bank=False, ledger_guid='p', amount=-vendor_debit)
            other = [dict(ledger_guid=f'nondealer{i}', dealer=False, cash_bank=False, amount=-value)
                     for i,value in enumerate(other_amounts)]
            bank = dict(dealer=False, cash_bank=True, ledger_guid='b', amount=amount)
            v = dict(number=number, date=date, cash_bank_net=amount, entry_evidence=[party,*other,bank],
                     family='payment', narration='RTGS')
            import app_collections
            v.update(guid=number, dealer_net=-vendor_debit, rows=[dict(amount=-vendor_debit)])
            cfg=dict(verified_guid=checks.COMPANY,dealer_group='Sundry Debtors',
                     from_date='2026-12-01',to_date='2026-12-16')
            evidence=dict(monthly={number:v},histories={},money_entry_count=2,history_party_count=0)
            accepted, summary=app_collections.calculate(evidence,cfg)
            self.assertFalse(accepted)
            self.assertEqual(summary['vendor_count'],1)
            self.assertEqual(summary['pending_payment_reviews'],0)
            self.assertEqual(summary['dealer_receipts'],0)
            reason = 'unclassified_outgoing'
            self.assertEqual(checks.outgoing(checks.COMPANY,v,reason),'vendor_payment')
            self.assertEqual(checks.outgoing('other',v,reason),reason)
            split = dict(v, entry_evidence=[party,*other,dict(bank,amount=amount-100),dict(bank,amount=100)])
            self.assertEqual(checks.outgoing(checks.COMPANY,split,reason),'vendor_payment')
            split['entry_evidence'][-1]['cash_bank']=False
            self.assertEqual(checks.outgoing(checks.COMPANY,split,reason),reason)
            for change in [dict(number='100'),dict(narration='REJECT : 1 : xyz'),dict(inactive=True),
                           dict(entry_evidence=[dict(party,ledger_name='other'),*other,bank])]:
                self.assertEqual(checks.outgoing(checks.COMPANY,dict(v,**change),reason),reason)

            if other_amounts:
                shifted = [dict(other[0], amount=other[0]['amount']-100),
                           dict(other[1], amount=other[1]['amount']+100)]
                self.assertEqual(checks.outgoing(checks.COMPANY,
                    dict(v, entry_evidence=[party,*shifted,bank]),reason),reason)

    def test_cutoff(self):
        row = dict(current_balance_date='2026-12-16',current_balance=50,
                   reconstructed_outstanding=50,issues=['incomplete_coverage'])
        checks.cutoff(row,'2026-12-16')
        self.assertNotIn('directory_cutoff_match', row)
        checks.cutoff(row,'2026-12-16',True)
        self.assertTrue(row['directory_cutoff_match'])
        self.assertIn('incomplete_coverage',row['issues'])

    def test_packets(self):
        amounts = dict(supply='51',returns='2',ipt_in='1',ipt_out='3',net='47')
        row = dict(amounts,product=2,hq=4,dealers=[amounts])
        report = dict(products=[dict(id=2,name='Hybrid')],rows=[row],source_id=1,
                      unallocated_parties=0,unmapped_count=0,issue_count=0)
        self.assertEqual(checks.products(report)['products'][0]['net_difference'],'0')
        row['net']='46'
        self.assertEqual(len(checks.products(report)['dealer_hq_differences']),1)

    def test_receipt_move(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""
        CREATE TABLE collection_sources(company,month,run_id,scope,payload);
        CREATE TABLE collection_publications(source_run,source_sha256,scope_sha256);
        CREATE TABLE collection_sync_checkpoints(company,root,source_run);
        INSERT INTO collection_sync_checkpoints VALUES('co','root',2);
        """)
        cfg=dict(verified_guid='co',dealer_group='root',from_date='2026-04-01',to_date='2026-12-16')
        scope=json.dumps(cfg)
        for run,ledger in [(1,'A'),(2,'B')]:
            line=dict(dealer=True,ledger_guid=ledger,amount=20000000)
            voucher=dict(family='receipt',cash_bank_net=-20000000,number='14',date='2026-10-14',
                         alter_id=run,rows=[line],entry_evidence=[line])
            payload=json.dumps(dict(source_evidence=dict(monthly={'v':voucher})))
            db.execute("INSERT INTO collection_sources VALUES('co','2026-10',?,?,?)",(run,scope,payload))
            db.execute('INSERT INTO collection_publications VALUES(?,?,?)',
                       (run,sync_review.digest(payload),sync_review.digest(scope)))
        db.commit()
        connector=SimpleNamespace(store=SimpleNamespace(db=lambda:db))
        for _ in range(2):
            coverage=sync_review.audit(connector,cfg,lambda:None)['coverage']
            self.assertEqual(coverage['count'],0)
            move,=coverage['dealer_changes']
            self.assertEqual(move['before'][0]['ledger'],'A')
            self.assertEqual(move['after'][0]['ledger'],'B')

        import review_saved
        db.execute('CREATE TABLE tally_ledgers(company,guid,name)')
        db.execute("INSERT INTO tally_ledgers VALUES('co','A','Original'),('co','B','New')")
        db.execute('PRAGMA query_only=ON')
        result=review_saved.receipts(db,cfg)
        self.assertEqual(result['paired_dealer_delta_paise']['2026-10'],0)
        self.assertEqual(result['changed_pairs'][0]['current']['dealer_names'],['New'])

    def test_credit_residual(self):
        end='2026-12-16'
        ev=dict(schema='SC-LEDGER-AGE-1',company='co',party='p',currency='INR',source_version='v',
                coverage_start='2026-04-01',coverage_end=end,complete=True,opening_balance=-550,
                opening_items=[dict(id='opening',kind='credit',amount=550,bill_date=None)],
                events=[],controls={end:-550})
        result=debtor_ageing.calculate(ev,end)
        self.assertEqual(result['credit_sources'],[dict(id='opening',remaining_paise=550)])
        self.assertEqual(result['outstanding'],-550)
