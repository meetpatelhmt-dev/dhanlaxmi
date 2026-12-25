"""Local projections of accepted sources. No live exports or financial writeback."""
import json
import sync_diagnostics
from receipt_stream import Document
from actual_refresh import digest
from tally_errors import ConnectorError

def index_source(db, row, root):
    scope = json.loads(row['scope'])
    if scope.get('dealer_group') != root or scope.get('verified_guid') != row['company']:
        return
    if digest(row['scope']) != row['scope_sha256']:
        raise ConnectorError('Collection audit source failed publication digest verification.')
    with db.blobopen('collection_sources','payload',row['source_id'],readonly=True) as blob:
        for guid,voucher in Document(blob).monthly(row['source_sha256']):
            index_voucher(db,row,root,guid,voucher)


def index_voucher(db,row,root,guid,voucher):
        db.execute('INSERT INTO sc16_money VALUES(?,?,?,?,?,?,?,?)',
                   (row['company'],root,row['run_id'],guid,voucher['date'],voucher['number'],
                    str(voucher['alter_id']),voucher['family']))
        if voucher['family'] == 'receipt' and voucher['cash_bank_net'] < 0:
            db.execute('INSERT INTO sc16_receipts VALUES(?,?,?,?,?,?,?,?,?)',
                       (row['company'],root,row['run_id'],guid,voucher['date'],voucher['number'],
                        str(voucher['alter_id']),-voucher['cash_bank_net'],int(bool(voucher['rows']))))
        db.executemany('INSERT INTO sc16_lines VALUES(?,?,?,?,?,?)',
                       [(row['run_id'],guid,i,line['ledger_guid'],line['amount'],int(line['dealer']))
                        for i,line in enumerate(voucher['entry_evidence'])])

def audit(connector,cfg,check):
    company, root = cfg['verified_guid'], cfg['dealer_group']
    with connector.store.db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS sc16_imports(run INTEGER PRIMARY KEY,sha TEXT,scope_sha TEXT);
        CREATE TABLE IF NOT EXISTS sc16_money(company TEXT,root TEXT,run INTEGER,guid TEXT,
            day TEXT,number TEXT,revision TEXT,family TEXT,PRIMARY KEY(run,guid));
        CREATE INDEX IF NOT EXISTS sc16_money_history ON sc16_money(company,root,guid,run);
        CREATE TABLE IF NOT EXISTS sc16_receipts(company TEXT,root TEXT,run INTEGER,guid TEXT,
            day TEXT,number TEXT,revision TEXT,paise INTEGER,dealer INTEGER,PRIMARY KEY(run,guid));
        CREATE INDEX IF NOT EXISTS sc16_history ON sc16_receipts(company,root,guid,run);
        CREATE TABLE IF NOT EXISTS sc16_lines(run INTEGER,guid TEXT,position INTEGER,ledger TEXT,
            paise INTEGER,dealer INTEGER,PRIMARY KEY(run,guid,position));
        CREATE INDEX IF NOT EXISTS sc16_ledger ON sc16_lines(ledger,run);
        """)
        sync_diagnostics.point('Find unindexed receipt publications')
        ids = db.execute("""SELECT DISTINCT s.run_id FROM collection_sources s
            JOIN collection_publications p ON p.source_run=s.run_id
            LEFT JOIN sc16_imports i ON i.run=s.run_id
            WHERE s.company=? AND i.run IS NULL AND s.month BETWEEN ? AND ?""",
            (company,cfg['from_date'][:7],cfg['to_date'][:7])).fetchall()
        for run, in ids:
            check()
            with db:
                row = db.execute("""SELECT s.rowid AS source_id,s.run_id,s.company,s.scope,p.source_sha256,p.scope_sha256 FROM collection_sources s
                    JOIN collection_publications p ON p.source_run=s.run_id WHERE s.run_id=?""",(run,)).fetchone()
                if json.loads(row['scope']).get('dealer_group') != root:
                    continue
                sync_diagnostics.point('Stream receipt source '+str(run))
                db.execute('BEGIN IMMEDIATE')
                index_source(db,row,root)
                db.execute('INSERT INTO sc16_imports VALUES(?,?,?)',(run,row['source_sha256'],row['scope_sha256']))
        sync_diagnostics.point('Compare accepted receipt classifications')
        changes = []
        moves = []
        # Indexed join compares the earliest publication once per voucher.
        def allocations(run, guid):
            return [dict(ledger=ledger, paise=amount) for ledger,amount in db.execute(
                'SELECT ledger,sum(paise) FROM sc16_lines WHERE run=? AND guid=? AND dealer=1 GROUP BY ledger ORDER BY ledger',
                (run,guid))]

        indexed = db.execute('SELECT count(*) FROM sc16_money WHERE company=? AND root=?',(company,root)).fetchone()[0]
        for r in db.execute("""SELECT c.*,a.dealer AS prior,a.run AS old_run,a.revision AS old_revision
            FROM sc16_receipts c JOIN collection_sync_checkpoints h ON h.source_run=c.run
            AND h.company=c.company AND h.root=c.root
            JOIN sc16_receipts a ON a.guid=c.guid AND a.run=(
              SELECT min(x.run) FROM sc16_receipts x WHERE x.company=c.company AND x.root=c.root AND x.guid=c.guid)
            AND a.company=c.company AND a.root=c.root
            WHERE c.company=? AND c.root=? AND c.day BETWEEN ? AND ? AND (a.dealer<>c.dealer OR (a.dealer=1 AND c.dealer=1 AND a.run<>c.run))
            """,
            (company,root,cfg['from_date'],cfg['to_date'])):
            old = allocations(r['old_run'],r['guid'])
            new = allocations(r['run'],r['guid'])
            if r['prior'] == r['dealer']:
                if old != new:
                    moves.append(dict(guid=r['guid'], date=r['day'], number=r['number'],
                                      first_run=r['old_run'],current_run=r['run'],before=old,after=new))
                continue
            changes.append(dict(old_legs=old,new_legs=new,guid=r['guid'],date=r['day'],number=r['number'],paise=r['paise'],
                                before='Dealer' if r['prior'] else 'Outside',after='Dealer' if r['dealer'] else 'Outside',
                                first_run=r['old_run'],current_run=r['run'],revision_changed=r['old_revision']!=r['revision']))
    return dict(message=f'{len(moves)} dealer allocation changes and {len(changes)} receipt scope changes between earliest indexed publications and current checkpoints. Current checkpoint classifications drive the dashboard. Historical differences are recorded automatically.',
                coverage=dict(dealer_changes=moves,count=len(changes),changes=changes,indexed_money_versions=indexed),calculation_status='history' if changes or moves else 'ready')
