import io,json,sqlite3,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import company_changes as cc,storage_audit as sa,october_audit as oa,ageing_policy as ap
class V47(unittest.TestCase):
 def test_stream(self):
    payload=json.dumps(dict(source_evidence=dict(monthly={'old':dict(memo='x'*80000)},histories={'h':dict(entry_evidence=[dict(ledger_name='A',dealer=True)])}))).encode()
    for key,names,match in [('old',set(),True),('h',set(),True),('new',{'A'},True),('new',{'B'},False)]:
        self.assertEqual(cc.touches_month(io.BytesIO(payload),{key:1},names),match)
 def test_storage(self):
    db=sqlite3.connect(':memory:');self.addCleanup(db.close)
    db.executescript("create table collection_sources(payload);insert into collection_sources values(zeroblob(8192));pragma query_only=on;")
    self.assertGreaterEqual(sum(sa.measure(db).values()),8192)
 def test_october(self):
    db=sqlite3.connect(':memory:');self.addCleanup(db.close)
    db.executescript("""create table sc16_receipts(company,root,run,guid,day,number,revision,paise,dealer);
    create table collection_sources(company,run_id,month);
    create table collection_sync_checkpoints(company,root,source_run);""")
    co=oa.COMPANY;r='Sundry Debtors';cfg=dict(verified_guid=co,dealer_group=r)
    db.execute('insert into collection_sync_checkpoints values(?,?,2)',(co,r))
    db.execute("insert into collection_sources values(?,2,'2026-10')",(co,))
    for g,day,a in [('demo','01',3767052800),('1863','05',3000000),('2060','27',1500000),('2128','29',1000000),('2200','31',700)]:
        db.execute('insert into sc16_receipts values(?,?,?,?,?,?,?,?,?)',(co,r,2,g,'2026-10-'+day,g,2,a,int(g=='demo')))
    db.execute('pragma query_only=on')
    self.assertEqual(sum(x['amount'] for x in oa.compare(db,cfg)['reference_difference_receipts']),1000700)
 def test_link(self):
    a=53864200;c=oa.COMPANY+'-00025638'
    events=[dict(id=c+':0:1',kind='credit',amount=a),dict(id='p:0:1',kind='debit',amount=a)]
    debit=dict(guid='p',number='demo',date='2026-12-06',voucher_type='Journal',master_id=2,allocations=[dict(amount=a)],invoice=False)
    raw=[dict(guid=c,number='2624',date='2026-12-05',voucher_type='Receipt',master_id=3,allocations=[dict(amount=-a)]),debit]
    review={}
    def pair():return ap.confirmed_pair(None,dict(verified_guid=oa.COMPANY),dict(guid=oa.COMPANY+'-00003913'),dict(events=events),[dict(events=raw)],review)
    self.assertIsNone(pair())
    debit['allocations'][0].update(kind='Agst Ref',name='2624')
    self.assertIsNotNone(pair())
    debit['invoice']=True
    self.assertIsNone(pair())
