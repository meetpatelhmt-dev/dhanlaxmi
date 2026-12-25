"""Private, local snapshots. No connector or web server dependencies."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import shutil
import sqlite3
import tempfile
import time

RESERVE = 1024**3


def read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)


def verify(path):
    with closing(read_only(path)) as db:
        if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('SQLite verification failed')
        if not db.execute('SELECT id FROM shared_sync_jobs LIMIT 1').fetchone():
            raise ValueError('Missing sync history')
        db.execute('SELECT id FROM users LIMIT 1').fetchone()


def copy_database(source, destination):
    with closing(read_only(source)) as db:
        size = db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0]
        if shutil.disk_usage(destination.parent).free < size + RESERVE:
            raise OSError('Insufficient space for a copy plus 1 GiB reserve')
        deadline = time.monotonic() + 1800
        def progress(status, remaining, total):
            if time.monotonic() > deadline:
                raise TimeoutError('Backup exceeded 30 minutes')
        with closing(sqlite3.connect(destination)) as output:
            db.backup(output, pages=256, progress=progress, sleep=0.2)
            output.execute('PRAGMA journal_mode=DELETE')
    verify(destination)


def snapshots(folder):
    from datetime import date
    files=[]
    for p in folder.glob('auto-????-??-??.sqlite3'):
        try: stamp=date.fromisoformat(p.stem[5:])
        except ValueError: continue
        if p.name=='auto-'+stamp.isoformat()+'.sqlite3' and p.is_file() and not p.is_symlink():
            files.append(p)
    return sorted(files,reverse=True)


def prune(folder,verified):
    # Only exact dated auto files older than a verified replacement.
    for p in snapshots(folder):
        if p.name < verified.name:
            p.unlink()



def run(database, restore=False):
    folder = database.parent.parent / 'app_backups'
    if not database.is_file() or database.is_symlink():
        raise ValueError('Active database unavailable')
    if folder.resolve()!=database.parent.parent.resolve()/'app_backups':
        raise ValueError('Unexpected backup directory redirection')
    folder.mkdir(exist_ok=True)
    today = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    if restore:
        for source in snapshots(folder):
            try:
                verify(source)
            except (sqlite3.Error, ValueError) as error:
                print('Skipping invalid snapshot', source.name, error)
                continue
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                target = Path(tmp) / 'review.sqlite3'
                copy_database(source, target)
                recovered = folder / ('recovered-' + today.strftime('%Y%m%d-%H%M%S-%f') + '.sqlite3')
                target.rename(recovered)
            print('Verified recovery from', source.name, 'saved separately at', recovered)
            return recovered
        raise ValueError('No valid automatic backup available')
    report = folder / 'storage.json'
    try:
        previous = json.loads(report.read_text(encoding='utf8'))['database_bytes']
    except (OSError, ValueError, TypeError, KeyError):
        previous = None
    size = database.stat().st_size
    free = shutil.disk_usage(folder).free
    status = dict(date=today.isoformat(), database_bytes=size, free_bytes=free,
                  growth_bytes=size-previous if type(previous) is int else None,
                  wal_bytes=sum(p.stat().st_size for p in database.parent.glob('review.sqlite3-wal')))
    print('Database and disk check', status, flush=True)
    target = folder / ('auto-' + today.date().isoformat() + '.sqlite3')
    try:
        valid=False
        if target.is_symlink():raise ValueError('Unexpected backup link')
        if target.exists():
            try:
                verify(target)
                valid=True
            except (sqlite3.DatabaseError,ValueError):
                status['replacing_invalid']=True
        if valid:
            status['backup']='Verified existing daily snapshot'
        else:
            # If disk is tight, verify the most recent good old snapshot first.
            if free<size+RESERVE:
                for prior in snapshots(folder):
                    if prior.name>=target.name:continue
                    try:verify(prior)
                    except (sqlite3.Error,ValueError):continue
                    prune(folder,prior)
                    break
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                candidate=Path(tmp)/'review.sqlite3'
                copy_database(database,candidate)
                candidate.replace(target)
            status['backup']='Created and verified'
        prune(folder,target)
        status['retained']=target.name
    except Exception as error:
        status['error'] = str(error)
        raise
    finally:
        status['free_after_bytes'] = shutil.disk_usage(folder).free
        report.write_text(json.dumps(status,indent=2),encoding='utf8')
    print(status['backup'], target, flush=True)
    return target
