from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'app'))
import local_backup as backup
import ageing_integration as age
from tally_errors import ConnectorError


class OfflineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/'test_data_compact'/'review.sqlite3'
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE users(id,role,active,must_change,manager_id);
                CREATE TABLE shared_sync_jobs(id,status);
                INSERT INTO shared_sync_jobs VALUES(1,'success');
                CREATE TABLE tally_access_users(company,user_id);
                CREATE TABLE tally_group_grants(company,id);
                CREATE TABLE tally_groups(company,guid,active);
                CREATE TABLE tally_hierarchies(company,root);
                CREATE TABLE tally_ledgers(company,guid,active,dealer,salesperson_id,parent);
                INSERT INTO users VALUES(1,'admin',1,0,NULL),(2,'salesperson',1,0,4),
                (3,'salesperson',1,0,NULL),(4,'manager',1,0,NULL),(5,'salesperson',0,0,NULL);
                INSERT INTO tally_ledgers VALUES('co','a',1,1,2,'HQ'),('co','b',1,1,3,'HQ'),
                ('other','c',1,1,2,'HQ');
            """)

    def test_concurrent(self):
        def read(uid):
            with closing(backup.read_only(self.db)) as db:
                db.row_factory=sqlite3.Row
                user=dict(db.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone())
                rows=age.context(db,dict(verified_guid='co',dealer_group='Root'),user)
                self.assertEqual({row['guid'] for row in rows},{1:{'a','b'},2:{'a'},3:{'b'},4:{'a'}}[uid])
                if uid!=1:
                    with self.assertRaises(ConnectorError):
                        age.authority(db,user,True)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(read,[1,2,3,4]*25))
        with self.assertRaises(ConnectorError):
            read(5)

    def test_recovery(self):
        original=self.db.read_bytes()
        saved=backup.run(self.db)
        self.assertEqual(saved,backup.run(self.db))
        saved.rename(saved.parent/'auto-2025-01-01.sqlite3')
        saved.write_bytes(b'damaged')
        copy=backup.run(self.db,restore=True)
        backup.verify(copy)
        self.assertEqual(self.db.read_bytes(),original)
        self.assertNotEqual(self.db,copy)

    def test_space(self):
        with patch('local_backup.shutil.disk_usage') as usage:
            usage.return_value.free=0
            with self.assertRaises(OSError):
                backup.run(self.db)
        self.assertFalse(backup.snapshots(self.db.parent.parent/'app_backups'))
