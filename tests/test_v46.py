import sys, unittest, sqlite3, tempfile, threading, json, io, os
from types import SimpleNamespace as NS
from unittest.mock import patch,Mock
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'app'),str(root)]
import local_backup as bk,october_audit as octa,company_changes as changes, seasonal_setup as setup, sync_diagnostics as diag, launcher,app,ageing_policy as policy

class V46(unittest.TestCase):
 def db(self):
    db=sqlite3.connect(':memory:');self.addCleanup(db.close);return db
 def source(self):
    tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
    p=Path(tmp.name)/'test_data_compact'/'review.sqlite3';p.parent.mkdir()
    db=sqlite3.connect(p)
    db.executescript('CREATE TABLE users(id); CREATE TABLE shared_sync_jobs(id); INSERT INTO shared_sync_jobs VALUES(1);')
    db.close()
    return p
 def test_rotation(self):
    db=self.source()
    a=bk.run(db);a.rename(a.parent/'auto-2025-01-01.sqlite3')
    manual=a.parent/'manual.sqlite3';manual.write_bytes(b'manual')
    same=a.parent/'auto-2026-99-99.sqlite3';same.write_bytes(b'keep')
    bk.run(db);bk.verify(a)
    self.assertEqual(bk.snapshots(a.parent),[a])
    self.assertEqual(manual.read_bytes(),b'manual')
    self.assertEqual(same.read_bytes(),b'keep')
 def test_failed_backup_keeps_good_copy(self):
    db=self.source();a=bk.run(db);old=a.rename(a.parent/'auto-2025-01-01.sqlite3')
    with patch.object(bk,'copy_database',side_effect=OSError('space')):
        with self.assertRaises(OSError):bk.run(db)
    bk.verify(old);self.assertFalse(a.exists())
 def test_startup_never_takes_sync_lock(self):
    connector=NS(lock=threading.Lock(),shared_sync_active=None)
    server=Mock();server.store.connector=connector
    def serve():
        self.assertTrue(connector.lock.acquire(False));connector.lock.release()
    server.serve_forever.side_effect=serve
    with patch.object(launcher,'check'),patch.object(app,'make_server',return_value=server),patch.object(threading,'Timer'),patch.object(sys,'argv',['launcher.py']),patch.object(bk,'run') as run:
        launcher.main();run.assert_not_called()
 def test_wheat(self):
    self.assertTrue(setup.bulk_seed('Wheat 303 Row Seeds','kgs'))
    self.assertFalse(setup.bulk_seed('Wheat 303 Row Seeds','pkt'))
    self.assertFalse(setup.bulk_seed('Wheat 303','kgs'))
 def test_timeout(self):
    self.assertTrue(diag.interrupted_transport(Exception('VoucherMasterDependencies failed while response headers (TimeoutError, OS None); read stopped.')))
    self.assertFalse(diag.interrupted_transport(Exception('mismatch')))
 def test_compare(self):
    db=self.db();db.executescript("""create table sc16_receipts(company,root,run,guid,day,number,revision,paise,dealer);
    create table collection_sources(company,run_id,month);
    create table collection_sync_checkpoints(company,root,source_run);""")
    co=octa.COMPANY;r='Sundry Debtors';cfg=dict(verified_guid=co,dealer_group=r)
    db.execute('insert into collection_sync_checkpoints values(?,?,2)',(co,r))
    for n in [1,2]:
        db.execute("insert into collection_sources values(?,?,'2026-10')",(co,n))
        for g,a,d in [('a',3767052800,1),('b',1000700,int(n==1)),('c',4500000,0)]:
            db.execute('insert into sc16_receipts values(?,?,?,?,?,?,?,?,?)',(co,r,n,g,'2026-10-15',g,n,a,d))
    out=octa.compare(db,cfg)
    self.assertTrue(out['status'].startswith('Single'))
    self.assertEqual(out['changes'][0]['guid'],'b')
    db.execute('delete from sc16_receipts where run=1')
    self.assertIn('clues',octa.compare(db,cfg)['status'])
 def test_resume(self):
    db=self.db();db.executescript(changes.SCHEMA)
    c=NS(store=NS(db=lambda:db));cfg=dict(from_date='2026-04-01',to_date='2026-04-07')
    proof=dict(ledgers={'L':['id',1]},types={'T':['t',1]})
    def run(m):return changes.resumable_census(c,cfg,'key',10,m,lambda:None,None,{},proof)
    with patch.object(changes.identity,'census',return_value=({'a':dict(kind='T',ledger_names=['L'])},1)),patch.object(changes,'marker',side_effect=[(10,1),(10,3)]):
        self.assertEqual(run(1)[1:],(1,0))
        self.assertEqual(run(2)[1:],(0,1))
        proof['ledgers']['L'][1]=2
        self.assertEqual(run(3)[1:],(1,0))
 def test_pooja(self):
    a=294350000;c=octa.COMPANY+'-000250d8'
    ev=dict(events=[dict(id=c+':0:2',kind='credit',amount=a,date='2026-10-29'),dict(id='p:0:1',kind='debit',amount=a,date='2026-10-30'),dict(id='later',date='2026-11-01')])
    raw=[dict(guid=c,number='2129',date='2026-10-29',voucher_type='Receipt',master_id=1,allocations=[dict(amount=-a)]),dict(guid='p',number='test',date='2026-10-30',voucher_type='Payment',master_id=2,allocations=[dict(amount=a)],invoice=False)]
    p=policy.confirmed_pair(None,dict(verified_guid=octa.COMPANY),dict(guid=octa.COMPANY+'-00006665'),ev,[dict(events=raw)])
    r=dict(bills=[dict(id='opening',remaining=249945000,bill_date=None),dict(id='p:0:1',remaining=a,bill_date=None)],credit_sources=[dict(id=c+':0:2',remaining_paise=a),dict(id='later',remaining_paise=20000)],unapplied_credit=a+20000,outstanding=249925000,issues=[])
    policy.allocate(r,ev,{'later':dict(number='sample',category='Receipt')},[p])
    self.assertEqual(r['bills'][0]['remaining'],249925000)
    self.assertEqual(r['unapplied_credit'],0)
 def test_download_admin_only(self):
    db=self.source()
    cn=sqlite3.connect(db);self.addCleanup(cn.close)
    cn.executescript("alter table shared_sync_jobs add company;alter table shared_sync_jobs add finished;update shared_sync_jobs set company='co',finished='done';")
    data=json.dumps(dict(id=1,company='co',test='ok')).encode()
    (db.parent.parent/'V5_sync_1.json').write_bytes(data)
    h=Mock();h.path='/api/tally/latest-report';h.wfile=io.BytesIO()
    st=h.server.store;st.directory=db.parent;st.db.return_value=cn
    st.connector.settings.return_value={'verified_guid':'co'}
    st.auth.return_value=dict(role='salesperson',must_change=False)
    app.Handler.do_GET(h)
    self.assertEqual(h.send.call_args.args[0],403)
    st.auth.return_value=dict(role='admin',must_change=False)
    app.Handler.do_GET(h)
    self.assertEqual(h.wfile.getvalue(),data)
