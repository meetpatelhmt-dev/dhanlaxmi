import sqlite3
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import sync_diagnostics
import tally_connector


class PerformanceTests(unittest.TestCase):
    def test_progress_skips_history(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE shared_sync_jobs(id,company,status,detail,completed)')
        db.execute("INSERT INTO shared_sync_jobs VALUES(1,'co','running','Inventory',zeroblob(500000))")
        connector = SimpleNamespace(guard=Mock(), settings=lambda db: {'verified_guid':'co'},
                                    store=SimpleNamespace(db=lambda: db))
        progress = tally_connector.Connector.status(connector, {'role':'admin'}, compact=True)
        self.assertEqual(progress, {'shared_sync':dict(id=1,status='running',detail='Inventory')})

    def test_request_spacing(self):
        trace = sync_diagnostics.Trace()
        token = sync_diagnostics.ACTIVE.set(trace)
        self.addCleanup(sync_diagnostics.ACTIVE.reset, token)
        clock = [100.]
        def sleep(seconds):
            clock[0] += seconds
        with patch('time.monotonic', side_effect=lambda:clock[0]), patch('time.sleep', side_effect=sleep):
            for duration in (0.1, 8, 0.1):
                sync_diagnostics.connect(Mock())
                clock[0] += duration
                sync_diagnostics.finished()
        report = trace.load.report()
        self.assertEqual(report['pacing_seconds'], 2.25)
        self.assertEqual(report['requests'], 3)
        self.assertEqual(len(report['recent_slow_requests']), 1)
