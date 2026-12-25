import sys,unittest,sqlite3,json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import seasonal_sales as sales
import ageing_policy as policy
from financial_checks import confirmed_review_months,COMPANY,DECISIONS

class V44(unittest.TestCase):
 def test_packet_only(self):
    db=sqlite3.connect(':memory:')
    self.addCleanup(db.close)
    db.row_factory=sqlite3.Row
    db.executescript(sales.SCHEMA+"""
    CREATE TABLE users(id,active,role,must_change);
    INSERT INTO users VALUES(1,1,'admin',0);
    PRAGMA query_only=ON;
    """)
    dealers={'p':dict(name='Dealer')}
    ctx=(None,dealers,dealers,{'h':dict(name='HQ',complete=True,can_target=True)},{'p':'h'})
    item=lambda unit,n:dict(name='Hy.Okra 64D39 DV',unit=unit,printed=str(n)+' '+unit,qty=str(n),actual=str(n))
    v=dict(guid='a',number='1',date='2026-12-12',fingerprint='abc',party='Dealer',family='sale',
           deleted=False,cancelled=False,optional=False,postdated=False,narration='',
           ledgers=[dict(name='Dealer',amount='500')],items=[item('pkt',10),item('kg',15)])
    ret=dict(v,guid='b',family='credit',ledgers=[dict(name='Dealer',amount='-500')],items=[item('pkt',3)])
    source=dict(id=1,saved='now',payload=json.dumps(dict(vouchers={'a':v,'b':ret})))
    with patch.object(sales,'context',return_value=ctx),patch.object(sales,'latest',return_value=source):
        r=sales.calculate(db,dict(verified_guid='company'),dict(role='admin',id=1),'2026-04-01','2026-12-17')
    self.assertEqual(len(r['rows']),1)
    self.assertEqual((r['rows'][0]['supply'],r['rows'][0]['returns'],r['rows'][0]['net']),('10','3','7'))
    self.assertTrue(r['products'][0]['packet_only'])
    self.assertEqual(r['products'][0]['packing'],'')
    self.assertEqual(r['skipped_weight'],{'Hy.Okra 64D39 DV':1})
    self.assertEqual(r['packet_only_lines'],2)
    self.assertEqual(r['unmapped_count'],0)
    self.assertEqual(db.execute('SELECT count(*) FROM season_products').fetchone()[0],0)
 def test_pair_conserves_opening_and_unrelated_credits(self):
    ev={'events':[dict(id='c',date='2026-10-29'),dict(id='d',date='2026-11-01')]}
    r=dict(outstanding=800,bills=[dict(id='opening',bill_date=None,remaining=1000),dict(id='d',bill_date=None,remaining=500)],
        credit_sources=[dict(id='c',remaining_paise=500),dict(id='p',remaining_paise=200)],unapplied_credit=700,unknown=1500,issues=['unallocated_credits','unknown_bill_dates'])
    result=policy.allocate(r,ev,{},[dict(credit='c',debit='d',amount=500)])
    self.assertEqual(result['applied'],0)
    self.assertEqual(len(result['confirmed_bounces']),1)
    self.assertEqual(r['bills'][0]['remaining'],1000)
    self.assertEqual(r['unapplied_credit'],200)
    self.assertEqual(r['outstanding'],800)
 def test_pair_refuses_partial(self):
    ev={'events':[dict(id='c',date='2026-10-29'),dict(id='d',date='2026-11-01')]}
    r=dict(outstanding=100,bills=[dict(id='d',bill_date=None,remaining=500)],credit_sources=[dict(id='c',remaining_paise=400)],
           unapplied_credit=400,unknown=500,issues=[])
    a=policy.allocate(r,ev,{},[dict(credit='c',debit='d',amount=500)])
    self.assertEqual(a['confirmed_bounces'],[])
    self.assertEqual(r['unapplied_credit'],400)
 def test_local_review_queue_scope_and_exact_match(self):
    from test_v43 import voucher
    db=sqlite3.connect(':memory:');self.addCleanup(db.close);db.row_factory=sqlite3.Row
    db.executescript("CREATE TABLE collection_sources(company,month,run_id,scope,calculation_status);CREATE TABLE tally_payment_review_items(company,month,run_id,evidence);")
    cfg=dict(verified_guid=COMPANY,dealer_group='Sundry Debtors',from_date='2026-04-01',to_date='2026-12-19')
    scope=dict(dealer_group='Sundry Debtors',from_date='2026-04-01',to_date='2026-04-30')
    v=voucher(DECISIONS[0])
    db.execute('INSERT INTO collection_sources VALUES(?,?,?,?,?)',(COMPANY,'2026-04',1,json.dumps(scope),'review'))
    db.execute('INSERT INTO tally_payment_review_items VALUES(?,?,?,?)',(COMPANY,'2026-04',1,json.dumps(dict(voucher=v,root='Sundry Debtors',company=COMPANY))))
    self.assertEqual(confirmed_review_months(db,cfg),['2026-04'])
    self.assertEqual(confirmed_review_months(db,dict(cfg,dealer_group='Other')),[])
    db.execute('DELETE FROM tally_payment_review_items')
    self.assertEqual(confirmed_review_months(db,cfg),[])
