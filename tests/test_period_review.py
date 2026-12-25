from pathlib import Path
import json
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'app'))
import period_review
import reconciliation_audit


class EvidenceTests(unittest.TestCase):
    def test_complete_month(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        cfg = dict(verified_guid='co',dealer_group='root',from_date='2026-10-01',to_date='2026-10-31')
        db.executescript("""
        CREATE TABLE tally_ledgers(company,guid,name);
        CREATE TABLE collection_sync_checkpoints(company,root,month,source_run);
        CREATE TABLE sc16_imports(run);
        CREATE TABLE collection_sources(company,month,run_id,scope);
        CREATE TABLE sc16_receipts(run,guid,number,day,paise,dealer);
        CREATE TABLE sc16_lines(run,guid,position,ledger,paise,dealer);
        INSERT INTO collection_sync_checkpoints VALUES('co','root','2026-10',3);
        INSERT INTO sc16_imports VALUES(1),(2),(3);
        INSERT INTO sc16_receipts VALUES(2,'old','1','2026-10-10',1000700,1),
        (3,'new','2','2026-10-12',1000700,0);
        INSERT INTO sc16_lines VALUES(2,'old',1,'d',1000700,1),(3,'new',1,'x',1000700,0);
        """)
        for run in (1,2,3):
            scope = dict(cfg,to_date='2026-10-10') if run==1 else cfg
            db.execute("INSERT INTO collection_sources VALUES('co','2026-10',?,?)",(run,json.dumps(scope)))
        db.execute('PRAGMA query_only=ON')
        data = period_review.compare(db,cfg)['2026-10']
        self.assertEqual(data['first_run'],2)
        self.assertEqual(len(data['changes']),2)
        self.assertEqual(data['current']['outside_paise'],1000700)

    def test_offsetting_items_are_open(self):
        day='2026-10-31'
        row=dict(guid='p',coverage_start=day,current_balance_date=day,current_balance=0,
                 reconstructed_outstanding=0,unknown=0,open_bill_count=0,unapplied_credit=0,
                 directory_cutoff_match=True,issues=['incomplete_coverage','missing_cutoff_control'])
        other=dict(row,guid='q',open_bill_count=1,unapplied_credit=500)
        result=reconciliation_audit.ageing([row,other],day,day)
        self.assertEqual(result['no_open_items_matched'],1)
