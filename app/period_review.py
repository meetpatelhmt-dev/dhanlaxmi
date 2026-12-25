"""Compare complete indexed receipt snapshots, including one-sided records."""
from calendar import monthrange
from datetime import date
import json


def snapshot(db, run):
    receipts = {}
    for guid, number, day, amount, dealer, ledger, value, is_dealer in db.execute("""
        SELECT r.guid,r.number,r.day,r.paise,r.dealer,l.ledger,l.paise,l.dealer
        FROM sc16_receipts r LEFT JOIN sc16_lines l ON l.run=r.run AND l.guid=r.guid
        WHERE r.run=? ORDER BY r.guid,l.position""", (run,)):
        row = receipts.setdefault(guid, dict(number=number, date=day, bank_paise=amount,
                                             dealer=bool(dealer), lines=[]))
        if ledger:
            row['lines'].append(dict(ledger=ledger, paise=value, dealer=bool(is_dealer)))
    return receipts


def totals(rows):
    bank = sum(r['bank_paise'] for r in rows.values())
    outside = sum(r['bank_paise'] for r in rows.values() if not r['dealer'])
    dealer = sum(line['paise'] for r in rows.values() for line in r['lines']
                 if line['dealer'] and line['paise'] > 0)
    return dict(bank_paise=bank, outside_paise=outside, positive_dealer_lines_paise=dealer,
                unexplained_paise=bank-outside-dealer)


def compare(db, cfg):
    company, root = cfg['verified_guid'], cfg['dealer_group']
    names = dict(db.execute('SELECT guid,name FROM tally_ledgers WHERE company=?',(company,)))
    result = {}
    for month, current in db.execute("""SELECT month,source_run FROM collection_sync_checkpoints
            WHERE company=? AND root=? AND month BETWEEN ? AND ?""",
            (company,root,cfg['from_date'][:7],cfg['to_date'][:7])):
        start = date.fromisoformat(month+'-01')
        end = start.replace(day=monthrange(start.year,start.month)[1]).isoformat()
        if end > cfg['to_date']:
            continue
        runs = []
        for run, raw in db.execute("""SELECT s.run_id,s.scope FROM collection_sources s
                JOIN sc16_imports i ON s.run_id=i.run
                WHERE s.company=? AND s.month=? AND s.run_id<=? ORDER BY s.run_id""",
                (company,month,current)):
            scope = json.loads(raw)
            if (scope.get('verified_guid'),scope.get('dealer_group'),scope.get('from_date'),
                scope.get('to_date')) == (company,root,start.isoformat(),end):
                runs.append(run)
        if current not in runs:
            result[month] = dict(status='missing_full_checkpoint')
            continue
        before = snapshot(db,runs[0])
        after = snapshot(db,current)
        changes = []
        outside = []
        def describe(row):
            if row is None:
                return None
            return dict(row,lines=[dict(line,name=names.get(line['ledger'])) for line in row['lines']])
        for guid in sorted(before.keys() | after.keys()):
            old, new = before.get(guid), after.get(guid)
            if old != new:
                changes.append(dict(guid=guid,first=describe(old),current=describe(new)))
            if new and not new['dealer']:
                outside.append(describe(new))
        result[month] = dict(first_run=runs[0],current_run=current,first=totals(before),
                             current=totals(after),changes=changes,outside=outside,
                             distinct_snapshots=runs[0]!=current)
    return result
