"""A bounded, read-only company voucher membership index for Sync latest."""
import json
import time
from collections import defaultdict
from datetime import date, timedelta

import sync_diagnostics
import ageing_carry
import ageing_incremental as inc
import ageing_integration as age
import office_control_transport as wire
from collections_admin_trial import exchange
from tally_errors import ConnectorError

SCHEMA = """
CREATE TABLE IF NOT EXISTS age_master_history(scope TEXT,masters INTEGER,party TEXT,revision TEXT,PRIMARY KEY(scope,masters,party));
CREATE TABLE IF NOT EXISTS sync_identity_head(scope TEXT PRIMARY KEY, vouchers INTEGER, masters INTEGER, horizon TEXT);
CREATE TABLE IF NOT EXISTS sync_identity_members(scope TEXT,name TEXT,guid TEXT,PRIMARY KEY(scope,name,guid));
CREATE INDEX IF NOT EXISTS sync_identity_member_guid ON sync_identity_members(scope,guid);
CREATE TABLE IF NOT EXISTS sync_identity_rows(scope TEXT, guid TEXT, payload TEXT, PRIMARY KEY(scope,guid));
"""

def indexed_rows(db,key,name):
    return [json.loads(r[0]) for r in db.execute("""SELECT r.payload FROM sync_identity_members m
        JOIN sync_identity_rows r ON r.scope=m.scope AND r.guid=m.guid
        WHERE m.scope=? AND m.name=?""",(key,name))]


def census(cfg, high, check, previous_revisions=()):
    result = {}
    master_ids = set()
    requests = 0
    timeout_recoveries = 0

    def walk(start, end, low, upper):
        nonlocal requests, timeout_recoveries
        check()
        headers, body = wire.membership_request(cfg, start.strftime('%Y%m%d'),
                                                end.strftime('%Y%m%d'), low, upper)
        requests += 1
        try:
            with sync_diagnostics.request('xml:CompanyVoucherMembership',
                                          start=start.isoformat(), end=end.isoformat(),
                                          alterid_after=low, alterid_through=upper) as record:
                raw = exchange('xml:CompanyVoucherMembership', cfg, headers, body)
                record.update(phase='xml_validation', response_bytes=len(raw))
                rows = wire.delta(raw, low, upper, retain_unresolved=True)
                record['rows'] = len(rows)
        except ConnectorError as error:
            failure = error.__cause__
            if not (isinstance(failure, wire.ExchangeFailure)
                    and failure.info.get('phase') == 'headers'
                    and isinstance(failure.__cause__, TimeoutError)):
                raise
            if timeout_recoveries >= 2:
                raise ConnectorError(
                    f'Voucher membership header timeout for {start} through {end}, '
                    f'revisions ({low}, {upper}]. Two recovery attempts used in this census.'
                ) from error
            timeout_recoveries += 1
            check()
            time.sleep(2 * timeout_recoveries)
            if start == end:
                walk(start, end, low, upper)
            else:
                middle = start + (end - start) // 2
                walk(start, middle, low, upper)
                walk(middle + timedelta(days=1), end, low, upper)
            return
        for row in rows:
            if (not row['guid'].startswith(cfg['verified_guid']+'-')
                    or not start.strftime('%Y%m%d') <= row['date'] <= end.strftime('%Y%m%d')):
                raise ConnectorError('Company identity export exceeded its requested scope.')
        if len(rows) == 51:
            pivot = sorted(r['alterid'] for r in rows)[25]
            if not low < pivot < upper:
                raise ConnectorError('Company identity export cannot split a saturated revision window.')
            walk(start, end, low, pivot)
            walk(start, end, pivot, upper)
            return
        for row in rows:
            if row['guid'] in result or row['masterid'] in master_ids:
                raise ConnectorError('Duplicate identity in company voucher index.')
            row['ledger_names'].sort()
            result[row['guid']] = row
            master_ids.add(row['masterid'])

    start, end = map(date.fromisoformat,(cfg['from_date'],cfg['to_date']))
    while start <= end:
        last = min(start + timedelta(days=6), end)
        if high:
            # Hints only. Always cover (0, high], including new and moved rows.
            hints = sorted({r for r in previous_revisions if 0 < r <= high})
            low = 0
            for pivot in hints[44:-1:45]:
                walk(start, last, low, pivot)
                low = pivot
            walk(start, last, low, high)
        start = last + timedelta(days=1)
    return result, requests


def day(row):
    return date.fromisoformat(row['date'][:4]+'-'+row['date'][4:6]+'-'+row['date'][6:]).isoformat()


def differences(old, current):
    affected = {}
    for guid in old.keys() | current.keys():
        before, after = old.get(guid), current.get(guid)
        if before == after:
            continue
        for row in (before, after):
            if row:
                affected.setdefault(guid, []).append(row)
    return affected


def memberships(rows):
    parties = defaultdict(list)
    for row in rows.values():
        if any(value == 'Yes' for value in row['flags'].values()):
            continue
        if row.get('membership_status') or row.get('membership_issues'):
            if row['kind'] != 'Stock Journal' or row['ledger_names'] or row.get('membership_status')!='stock_journal_membership_unresolved':
                raise ConnectorError('Unresolved active voucher ledger membership: '+row['guid'])
        for name in set(row['ledger_names']):
            parties[name].append([row['guid'],str(row['alterid']),str(row['masterid']),day(row),*['No']*4])
    return parties


def reconcile_ageing(db, cfg, key, rows, high, masters, prior=None, changed_names=(), dealer_revisions=None, pending_only=False):
    current = memberships(rows)
    db.execute(ageing_carry.SCHEMA)
    roster = db.execute("""SELECT guid,name FROM tally_ledgers WHERE company=? AND active=1 AND dealer=1""",
                        (cfg['verified_guid'],)).fetchall()
    skipped = 0
    reusable = set()
    if prior:
        reusable = {r[0] for r in db.execute("""SELECT p.party FROM ageing_carry p
            JOIN debtor_ageing_sources s ON s.id=p.source AND s.digest=p.digest
            WHERE p.scope=? AND p.vouchers=? AND p.masters=? AND p.cutoff=? AND p.closing IS NOT NULL
            AND s.id=(SELECT max(id) FROM debtor_ageing_sources WHERE company=s.company AND root=s.root AND party=s.party)
            AND NOT EXISTS(SELECT 1 FROM company_change_work w WHERE w.scope=p.scope AND w.module='ageing' AND w.target=p.party)""",
            (key,prior[0],prior[1],prior[2]))}

    pending = {r[0] for r in db.execute("SELECT target FROM company_change_work WHERE scope=? AND module='ageing'",(key,))} if pending_only else None
    for party in roster:
        if pending is not None and party['guid'] not in pending:
            continue
        if party['guid'] in reusable and party['name'] not in changed_names:
            db.execute('UPDATE ageing_carry SET vouchers=?,cutoff=? WHERE scope=? AND party=?',
                       (high,cfg['to_date'],key,party['guid']))
            skipped += 1
            continue
        params = (cfg['verified_guid'],cfg['dealer_group'],party['guid'])
        source = db.execute('SELECT * FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',params).fetchone()
        valid = False
        if source and source['start']==cfg['from_date'] and source['end']<=cfg['to_date']:
            proof = db.execute('SELECT payload,digest FROM ageing_incremental_checks WHERE company=? AND root=? AND party=? AND source_id=? AND source_digest=? ORDER BY id DESC LIMIT 1',(*params,source['id'],source['digest'])).fetchone()
            value = json.loads(proof['payload']) if proof else {}
            if proof and age.digest(value)!=proof['digest']:
                raise ConnectorError('Saved dealer checkpoint digest differs.')
            payload = json.loads(source['payload'])
            if age.digest(payload)!=source['digest']:
                raise ConnectorError('Saved dealer source digest differs.')
            ev = payload['evidence']
            closing = ev['controls'].get(source['end'])
            expected = sorted(current[party['name']])
            carry = db.execute('SELECT masters FROM ageing_carry WHERE scope=? AND party=? AND source=? AND digest=?',(key,party['guid'],source['id'],source['digest'])).fetchone()
            anchored = (value.get('company_marker') or {}).get('masters')==masters or carry and carry[0]==masters
            if not anchored and dealer_revisions and party['guid'] in dealer_revisions:
                old_markers={(value.get('company_marker') or {}).get('masters')}
                if carry:
                    old_markers.add(carry[0])
                for saved_marker in old_markers:
                    saved=db.execute('SELECT revision FROM age_master_history WHERE scope=? AND masters=? AND party=?',
                                     (key,saved_marker,party['guid'])).fetchone()
                    if saved and saved[0]==dealer_revisions[party['guid']]:
                        anchored=True
                        break
            if anchored and ((ev['complete'] and closing is not None) or source['end']==cfg['to_date']) and value.get('party_name',party['name'])==party['name']:
                periods = value.get('periods')
                if periods is None:
                    periods,_ = inc.saved_periods(source,party)
                valid = bool(periods and age.digest(periods)==ev['source_version'] and
                             sorted(r for p in periods for r in inc.period_index(p))==expected)
            if valid:
                if ev['complete'] and closing is not None:
                    db.execute('INSERT OR REPLACE INTO ageing_carry VALUES(?,?,?,?,?,?,?,?,?)',(key,party['guid'],source['id'],source['digest'],cfg['to_date'],high,masters,closing,json.dumps([r[0] for r in expected])))
                db.execute("DELETE FROM company_change_work WHERE scope=? AND module='ageing' AND target=?",(key,party['guid']))
                skipped += 1
        if not valid:
            db.execute("INSERT OR IGNORE INTO company_change_work VALUES(?,'ageing',?)",(key,party['guid']))
    return skipped
