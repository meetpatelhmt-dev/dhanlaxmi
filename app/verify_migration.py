"""Offline comparison of two consistent SQLite copies, run separately on each machine."""
import sqlite3,hashlib,sys,json
from pathlib import Path
def check(path):
    p=Path(path).resolve(strict=True)
    if any(Path(str(p)+ext).exists() for ext in ['-wal','-journal']):raise ValueError('Use a consistent offline SQLite snapshot.')
    db=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)
    try:
        if db.execute('pragma integrity_check').fetchall()!=[('ok',)]:raise ValueError('Database check failed')
        cfg=json.loads(db.execute('select value from tally_settings where id=1').fetchone()[0])
        if not cfg.get('json7_verified') or not cfg.get('verified_guid'):raise ValueError('Unverified company.')
        print('Company',cfg['company'],cfg['verified_guid'])
        for t in ['users','collection_targets','collection_plan_history','season_mappings','tally_ledgers','shared_sync_jobs']:
            print(t,db.execute('select count(*) from '+t).fetchone()[0])
        digest=hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda:f.read(1048576),b''):digest.update(block)
        print('Compare before startup',digest.hexdigest())
    finally:db.close()
if __name__=='__main__':check(sys.argv[1])
