import unittest, copy
from unittest.mock import patch, Mock
import test_company_sync as f
from test_company_sync import sync, proof, ConnectorError

class Stability(unittest.TestCase):
 def setUp(self):
    self.p=dict(copy.deepcopy(f.PROOF),groups_v49='G',stock_v49='S')
    self.q=copy.deepcopy(self.p)
    self.q['ledgers']['Dealer'][1]=21
 def test_only_affected_dates_and_existing_queue(self):
    c=f.CompanyTests()
    c.setUp()
    self.addCleanup(c.doCleanups)
    c.connector.v49_selective=True
    with c.store.db() as db:
        proof.save(db,f.KEY,20,self.p)
        db.execute("INSERT INTO company_change_work VALUES(?,?,?)",(f.KEY,'ageing','pending'))
    c.live.return_value=self.q
    with patch.object(proof,'enrich',return_value=self.q):
        out=c.capture()
    self.assertEqual(out['ledger_edit_dates'],['2026-10-14'])
    self.assertEqual(c.state()[1],{('collections','2026-10'),('stock','2026-10-14'),('directory','all'),('ageing','pending')})
 def test_moved_postings_and_gaps(self):
    def run(end=21,r=f.ROW):
        return proof.ledger_revision_days(self.p,self.q,20,end,{'a':r},{'a':dict(r,date='20261201')})
    self.assertEqual(run(),['2026-10-14','2026-12-01'])
    self.assertIsNone(run(22))
    self.assertEqual(run(r=dict(f.ROW,ledger_names=['Bank'],membership_issues=['missing'])),['2026-10-14','2026-12-01'])
    self.assertEqual(run(r=dict(f.ROW,ledger_names=[])),['2026-10-14','2026-12-01'])
    for k in ('stock_v49','groups_v49','types'):
        with patch.dict(self.q,{k:'changed'}): self.assertIsNone(run())
    self.q['ledgers']['Dealer'][0]='different'
    self.assertIsNone(run())
 def test_recovery_limit_and_resume(self):
    error=ConnectorError('Invoice ageing failed: json:CompanyRevisionControls export failed during headers: timed out')
    for end in (None,error):
        trace=sync.sync_diagnostics.Trace()
        with patch.object(sync,'process_boundary',side_effect=[error]*3+[end]) as work, patch.object(sync.time,'monotonic',side_effect=[0,4,4,15,15,41]), patch.object(sync.sync_diagnostics,'ACTIVE',Mock(get=lambda:trace)):
            def go(): sync.process(Mock(cooldown_until=0),{},f.CFG,lambda name,fn,export:fn(),lambda:None)
            if end:self.assertRaises(sync.PendingChanges,go)
            else:go()
            self.assertEqual(work.call_count,4)
            self.assertEqual(trace.boundary_recoveries,3)
 def test_integrity_never_retried(self):
    with patch.object(sync,'process_boundary',side_effect=ConnectorError('Company GUID mismatch')) as work:
        self.assertRaises(ConnectorError,sync.process,Mock(),{},f.CFG,Mock(),Mock())
        self.assertEqual(work.call_count,1)

 def test_unrelated_day_skipped_and_unknown_day_verified(self):
    rows={'bank':dict(f.ROW,ledger_names=['Bank']),'unknown':dict(f.ROW,date='20261102',ledger_names=[],membership_status='unresolved')}
    self.assertEqual(proof.ledger_revision_days(self.p,self.q,20,21,rows,rows),['2026-11-02'])
 def test_control_deadline(self):
    self.assertEqual(sync.transport.READ_SECONDS,35)
