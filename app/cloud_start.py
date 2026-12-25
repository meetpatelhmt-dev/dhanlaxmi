"""Pilot entry point. Trusted TLS reverse proxy required. Never create a sample store."""
import os,sqlite3,json
from pathlib import Path
import app,office_link

def serve():
    key=os.environ['DHANLAXMI_PAIR']
    directory=Path(os.environ['DHANLAXMI_DATA']).resolve(strict=True)
    dbfile=directory/'review.sqlite3'
    if len(key)<40 or not key.isascii() or not dbfile.is_file() or dbfile.is_symlink():
        raise ValueError('Verified migration and pairing required.')
    db=sqlite3.connect(dbfile.as_uri()+'?mode=ro',uri=True)
    try:
        cfg=json.loads(db.execute('SELECT value FROM tally_settings WHERE id=1').fetchone()[0])
        if not cfg.get('json7_verified') or cfg.get('verified_guid')!=os.environ['DHANLAXMI_COMPANY']:
            raise ValueError('Company verification required.')
        if not db.execute("SELECT 1 FROM shared_sync_jobs WHERE company=? AND status='success'",(cfg['verified_guid'],)).fetchone():
            raise ValueError('Missing accepted sync history.')
        if not db.execute("SELECT 1 FROM users WHERE role='admin' AND active=1 AND must_change=0").fetchone():
            raise ValueError('Admin setup required.')
    finally:db.close()
    host=os.environ.get('DHANLAXMI_HOST','127.0.0.1').strip() or '127.0.0.1'
    port=int(os.environ.get('DHANLAXMI_APP_PORT','18845'))
    if host not in ('127.0.0.1','::1','0.0.0.0'):
        raise ValueError('Bind only to loopback or the container interface.')
    server=app.make_server(host,port,directory,collections_checkpoint_trial=True)
    server.cloud=server.store.cloud=True
    server.store.connector.v49_selective=True
    office_link.ACTIVE=office_link.Link(server.store,key)
    try:server.serve_forever()
    finally:server.server_close()
if __name__=='__main__':serve()
