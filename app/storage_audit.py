"""Offline measurements. Never delete, vacuum, or modify application data."""
import sqlite3,json
from contextlib import closing
from local_backup import read_only,snapshots

def measure(db):
    try:
        return dict(db.execute("SELECT name,pgsize FROM dbstat WHERE aggregate=1"))
    except sqlite3.OperationalError:
        # Some Windows SQLite distributions omit dbstat. Compare logical
        # evidence bytes instead. Only columns present in each file are used.
        sizes={}
        for t in ('collection_sources','season_sources','debtor_ageing_sources','ageing_incremental_checks','sync_identity_rows','shared_sync_jobs','company_change_rows','collection_actual_versions','raw_staging'):
            columns={x[1] for x in db.execute('pragma table_info('+t+')')}
            fields=[x for x in ('payload','completed','snapshot','evidence') if x in columns]
            if fields:
                expr='+'.join('coalesce(length(cast('+x+' as blob)),0)' for x in fields)
                sizes[t]=db.execute('select coalesce(sum('+expr+'),0) from '+t).fetchone()[0]
        return {'payload_only/'+t:n for t,n in sizes.items()}

def compare(db,root,company):
    now=measure(db)
    out=dict(current_bytes=now,mode='logical payload only' if any(k.startswith('payload_only/') for k in now) else 'SQLite object pages')
    folder=root/'app_backups'
    if folder.resolve()!=root.resolve()/'app_backups':return out
    for p in snapshots(folder):
        with closing(read_only(p)) as prev:
            if not prev.execute('select 1 from shared_sync_jobs where company=? limit 1',(company,)).fetchone():continue
            earlier=measure(prev)
            if not earlier or not now:break
            delta={k:now.get(k,0)-earlier.get(k,0) for k in set(now)|set(earlier)}
            out.update(baseline=p.name,change_bytes=dict(sorted(delta.items(),key=lambda r:-r[1])))
            break
    return out
