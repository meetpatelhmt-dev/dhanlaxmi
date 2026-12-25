import unittest,sqlite3,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import hq_review,financial_checks as f,reconciliation_audit as audit,ageing_columns as columns

class V34(unittest.TestCase):
    def test_cap(self):
        for end,n in [('2026-12-17',261),('2026-12-16',260),('2027-04-01',1),('2028-03-31',366)]:
            self.assertEqual(columns.capped_limits('400',end,'2026-04-01'),[n])
        self.assertEqual(columns.capped_limits('60,150,300,321','2026-12-17','2026-04-01'),[60,150,261])
        self.assertEqual(columns.capped_limits('300','2026-12-17','2026-12-01'),[17])
    def test_payments(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript('''create table collection_sources(company,month,run_id,scope,calculation_status,payload);
        create table dashboard_payment_exclusions(company,root,month,source_run,voucher,amount,reason);''')
        cfg=dict(verified_guid=f.COMPANY,dealer_group='Debtors',to_date='2026-12-17')
        monthly={}
        for key,name in f.CONFIRMED.items():
            num,date,amt=key
            debit,extra=f.CONFIRMED_DEBITS.get(key,(amt,()))
            lines=[dict(dealer=True,cash_bank=False,ledger_guid='p',ledger_name=name,amount=-debit),
                   dict(dealer=False,cash_bank=True,ledger_guid='b',amount=amt)]
            lines.extend(dict(dealer=False,cash_bank=False,ledger_guid='o',amount=-x) for x in extra)
            monthly[num]=dict(family='payment',number=num,date=date,cash_bank_net=amt,entry_evidence=lines)
            if num in ('577','584'):
                db.execute("insert into dashboard_payment_exclusions values(?,'Debtors','2026-12',24667,?,?,'unclassified_outgoing')",(f.COMPANY,num,amt))
        db.execute("insert into collection_sources values(?,'2026-12',24667,?,'review',?)",(f.COMPANY,json.dumps(cfg),json.dumps(dict(source_evidence=dict(monthly=monthly)))))
        result=audit.payments(db,cfg)
        self.assertEqual((result['vendor_count'],result['unresolved_count'],result['new_confirmations']),(6,0,2))
        db.execute("update collection_sources set calculation_status='ready'")
        self.assertEqual(audit.payments(db,cfg)['vendor_count'],6)
    def test_group(self):
        self.assertEqual(hq_review.branch('sub',{'sub':'HQ Bellary'}),'Ballari')
        self.assertIsNone(hq_review.branch('A',{'A':'A'}))
    def test_hq(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""create table tally_groups(company,name,parent,active);
        create table tally_ledgers(company,guid,name,parent,active,balance,dealer);
        insert into tally_ledgers values('C','p','test','Surendranagar',1,0,1);
        create table collection_sources(company,month,run_id,scope,calculation_status,payload);
        create table collection_actual_heads(company,month,version);
        create table collection_actual_versions(id,company,month,root,payload);
        create table collection_identity_latest(company,root,voucher,version);
        create table collection_month_states(company,month,state);
        insert into collection_actual_heads values('C','2026-12',1);""")
        cfg=dict(verified_guid='C',dealer_group='D',to_date='2026-12-17')
        v=dict(number='1',date='2026-12-10',family='receipt',entry_evidence=[dict(ledger_guid='p',amount=30000000)],rows=[dict(ledger_guid='p',category='receipt',amount=30000000)])
        db.execute("insert into collection_sources values('C','2026-12',1,?,'ready',?)",(json.dumps(cfg),json.dumps(dict(source_evidence=dict(monthly=dict(x=v))))))
        db.execute("insert into collection_actual_versions values(1,'C','2026-12','D',?)",(json.dumps(dict(x=v)),))
        result=hq_review.compare(db,cfg)
        self.assertEqual(result['groups']['Surendranagar']['reference_minus_net_paise'],90500000)
        self.assertEqual(len(result['amount_candidates']),1)

