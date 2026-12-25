"""Use only the existing V5 database beside this package."""
import json
from pathlib import Path
import socket
import sqlite3
import sys
import threading
import webbrowser

ROOT = Path(__file__).resolve().parent
DATA = ROOT.parent / 'test_data_compact'
DB = DATA / 'review.sqlite3'
PORT = 8845


def check():
    sys.path.insert(0, str(ROOT))
    OLD = ROOT.parent / 'test_data' / 'review.sqlite3'
    if not DB.is_file() or not (DATA/'storage_result.json').is_file():
        raise ValueError('Existing verified Update 14 compact database required. Check the folder location.')
    report = json.loads((DATA/'storage_result.json').read_text(encoding='utf-8'))
    if report['status']!='verified' or (OLD.exists() and [OLD.stat().st_size, OLD.stat().st_mtime_ns]!=report['original_signature']):
        raise ValueError('The original database changed or verification is missing. Check both copies before continuing.')
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1', PORT)) == 0:
            raise ValueError('Close the current Sales & Collection app terminal first.')
    conn = sqlite3.connect(DB.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
    try:
        row = conn.execute('SELECT id,status FROM shared_sync_jobs ORDER BY id DESC LIMIT 1').fetchone()
        if not row:
            raise ValueError('Selected V5 database has no saved sync history.')
        print('Existing V5 database:', DB, '\nPrevious sync recorded in database:', *row, flush=True)
    finally:
        conn.close()


def main():
    sys.path.insert(0, str(ROOT / 'app'))
    import local_backup
    if sys.argv[1:] == ['--recover']:
        local_backup.run(DB, restore=True)
        return
    print('Checking existing database and port...', flush=True)
    check()
    if sys.argv[1:] == ['--backup']:
        local_backup.run(DB)
        return
    sys.path.insert(0, str(ROOT / 'app'))
    from app import make_server
    if len(sys.argv)>1:
        if sys.argv[1] != '--check':
            raise ValueError('Unknown launch option.')
        if len(sys.argv)>2:
            old = Path(sys.argv[2]).resolve()
            for path in [sys.executable,sys.base_prefix,*sys.path]:
                if path and (Path(path).resolve()==old or old in Path(path).resolve().parents):
                    raise ValueError('Python still depends on the old installation: '+path)
        return
    print('Opening local V59 web server...', flush=True)
    server=make_server('127.0.0.1', PORT, DATA, collections_checkpoint_trial=True)
    server.store.connector.v49_selective=True
    print('Automatic backup disabled during testing.',flush=True)
    try:
        print('V59 ready | http://127.0.0.1:8845',flush=True)
        threading.Timer(.5,lambda:webbrowser.open('http://127.0.0.1:8845')).start()
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

if __name__=='__main__':
    main()
