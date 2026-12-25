"""Read-only Tally change intake and durable work for Admin Sync latest."""
import json
import time
from datetime import date, timedelta

import sync_diagnostics
import voucher_master_dependencies as master_proof
import company_identity as identity
import actual_refresh
import ageing_integration as ageing
import comparison_control
import office_control_transport as transport
import saved_inventory
from collections_admin_trial import exchange
from tally_errors import ConnectorError

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_census_week(
 scope TEXT,start TEXT,end TEXT,vouchers INTEGER,masters INTEGER,payload TEXT,
 PRIMARY KEY(scope,start,end));
CREATE TABLE IF NOT EXISTS company_change_intake(
 scope TEXT PRIMARY KEY, vouchers INTEGER, masters INTEGER, horizon TEXT);
CREATE TABLE IF NOT EXISTS company_change_work(
 scope TEXT, module TEXT, target TEXT, PRIMARY KEY(scope,module,target));
CREATE TABLE IF NOT EXISTS company_change_rows(
 scope TEXT, revision INTEGER, payload TEXT, PRIMARY KEY(scope,revision));
"""

def scope_key(cfg):
    return json.dumps([cfg[k] for k in ('verified_guid','company','port','dealer_group','from_date')])

def marker(cfg):
    row = comparison_control.probe(None, cfg)
    sync_diagnostics.observed(row['vouchers'], row['masters'])
    return row['vouchers'], row['masters']

def pages(cfg, low, high, check, read):
    changes = {}
    masters = set()
    revisions = set()
    for start in range(low, high, 50):
        check()
        end = min(start + 50, high)
        rows = read(start, end)
        for row in rows:
            key = row['guid']
            rev = row['alterid']
            if (not key.startswith(cfg['verified_guid'] + '-') or key in changes
                    or row['masterid'] in masters or rev in revisions or not start < rev <= end):
                raise ConnectorError('Change export identity or revision differs. Intake retained.')
            changes[key] = row
            masters.add(row['masterid'])
            revisions.add(rev)
    return changes

def touches_month(blob,changes,names):
    # Keep at most one voucher in memory. A changed history or a matching
    # return ledger must route the month even when the new date moved.
    from receipt_stream import Document
    doc=Document(blob)
    for k in doc.members():
        if k=='source_evidence':break
        doc.skip()
    else:raise ConnectorError('Missing saved collection evidence')
    seen=set()
    for k in doc.members():
        if k not in ('monthly','histories'):
            doc.skip()
            continue
        seen.add(k)
        for guid in doc.members():
            if guid in changes:return True
            v=doc.value()
            if k=='histories' and any(line['dealer'] and line['ledger_name'] in names for line in v['entry_evidence']):return True
        if len(seen)==2:return False
    raise ConnectorError('Incomplete saved collection evidence')


def route(db, cfg, changes, horizon, indexed=False,all_months=False):
    company, root = cfg['verified_guid'], cfg['dealer_group']
    start, end = cfg['from_date'], cfg['to_date']
    work = set()
    def month_work(module, day):
        if start <= day <= end:
            work.add((module, day if module == 'stock' else day[:7]))
    names = set()
    for row in changes.values():
        day = row['date'][:4]+'-'+row['date'][4:6]+'-'+row['date'][6:]
        month_work('collections', day)
        month_work('stock', day)
        names.update(row['ledger_names'])
    if changes and not all_months:
        latest = db.execute("""SELECT s.month,s.rowid FROM collection_sources s
            JOIN (SELECT month,max(run_id) id FROM collection_sources WHERE company=?
            GROUP BY month UNION SELECT month,source_run FROM collection_sync_checkpoints
            WHERE company=? AND root=?) h ON h.id=s.run_id""",(company,company,root))
        for month, rid in latest:
            if not start[:7]<=month<=end[:7] or ('collections',month) in work:continue
            with db.blobopen('collection_sources','payload',rid,readonly=True) as blob:
                if touches_month(blob,changes,names):
                    work.add(('collections',month))
    if changes and not all_months:
        actual_refresh.index_inventory(db)
        for key in changes:
            for row in db.execute('SELECT date FROM season_identity_latest WHERE company=? AND root=? AND voucher=?',(company,root,key)):
                month_work('stock',row[0])
    # Read only normalized events from the latest local source of each dealer.
    for party, name, source in db.execute("""SELECT l.guid,l.name,s.id FROM tally_ledgers l
        LEFT JOIN debtor_ageing_sources s ON s.id=(SELECT max(id) FROM debtor_ageing_sources
        WHERE company=l.company AND root=? AND party=l.guid)
        WHERE l.company=? AND l.active=1 AND l.dealer=1""",(root,company)):
        if not source or name in names:
            work.add(('ageing',party))
        elif changes and not indexed:
            events = db.execute("SELECT json_extract(sc_unpack(payload),'$.evidence.events') FROM debtor_ageing_sources WHERE id=?",(source,)).fetchone()[0]
            if any(e.get('voucher_id') in changes for e in json.loads(events or '[]')):
                work.add(('ageing',party))
    if all_months:return work
    for a,b in saved_inventory.missing(db,cfg,start,end):
        work.add(('stock',a+'..'+b))
    for a,b in __import__('shared_sync').ranges(start,end):
        record = db.execute('SELECT scope FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(company,a[:7])).fetchone()
        saved = json.loads(record[0]) if record else {}
        if saved.get('dealer_group')!=root or saved.get('from_date','9999')>a or saved.get('to_date','')<b:
            work.add(('collections',a[:7]))
    if horizon and horizon < end:
        for a,b in __import__('shared_sync').ranges((date.fromisoformat(horizon)+timedelta(days=1)).isoformat(),end):
            work.update([('collections',a[:7]),('stock',a+'..'+b)])
    return work

class PendingChanges(ConnectorError):
    """Live activity prevented verification of the remaining work."""


class LaterVouchers(PendingChanges):
    """A completed boundary can be followed by one bounded catch-up."""


class MasterChanged(PendingChanges):
    """An observed master advance requires a fresh, consistent capture."""


class RevisionGap(PendingChanges):
    def __init__(self, low, high):
        super().__init__(f'Unexplained voucher revision gap between {low} and {high}.')
        self.high = high


def apply_tail(cfg, current, changes, tail):
    for guid, row in tail.items():
        changes[guid] = row
        if (row['flags']['ISDELETED'] == 'Yes' or
                not cfg['from_date'] <= identity.day(row) <= cfg['to_date']):
            current.pop(guid, None)
        else:
            current[guid] = row


def catch_up(cfg, high, masters, current, changes, check, read):
    # A consecutive tail accounts for every revision since the census began.
    # Overlay absolute identities, including edits to rows already scanned.
    start = high
    for attempt in range(8):
        observed, master = marker(cfg)
        if observed < high or master < masters:
            raise ConnectorError('Tally counters regressed during verification.')
        if master != masters:
            raise MasterChanged(f'Master revision advanced from {masters} to {master} during voucher verification.')
        if observed == high:
            return high
        if observed - start > 500:
            break
        tail = pages(cfg, high, observed, check, read)
        if len(tail) != observed - high:
            raise RevisionGap(high, observed)
        apply_tail(cfg, current, changes, tail)
        high = observed
    raise PendingChanges('Voucher revisions are still advancing. Identity reconciliation is pending.')


def dependency_stamp(proof):
    # Never use a master counter change alone as proof of ledger equivalence.
    if not proof or not proof.get('ledgers') or not proof.get('types'):return None
    from hashlib import sha256
    return sha256(json.dumps([proof['ledgers'],proof['types']],sort_keys=True).encode()).hexdigest()


def resumable_census(connector, cfg, key, high, masters, check, read, previous, proof=None):
    rows = {}
    requests = reused = 0
    start, finish = map(date.fromisoformat, (cfg['from_date'], cfg['to_date']))
    stamp=dependency_stamp(proof)
    with connector.store.db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS v46_week_proof(scope TEXT,start TEXT,end TEXT,vouchers INTEGER,masters INTEGER,stamp TEXT,PRIMARY KEY(scope,start,end))")
        certificates={(s,e):(v,m,h) for s,e,v,m,h in db.execute("SELECT start,end,vouchers,masters,stamp FROM v46_week_proof WHERE scope=?",(key,))}
    tails = {}
    by_week = {}
    for row in previous.values():
        offset = (date.fromisoformat(identity.day(row)) - start).days
        if offset >= 0:
            by_week.setdefault(offset // 7, []).append(int(row['alterid']))
    week = 0
    while start <= finish:
        end = min(start + timedelta(days=6), finish)
        bounds = (key, start.isoformat(), end.isoformat())
        check()
        with connector.store.db() as db:
            saved = db.execute('SELECT vouchers,masters,payload FROM sync_census_week WHERE scope=? AND start=? AND end=?',bounds).fetchone()
        chunk = None
        # A retry can cross a master tick only when all exported ledger and
        # voucher type identities and revisions are identical and vouchers have
        # not moved. This certificate never authorises financial publication.
        unchanged=bool(saved and stamp and saved[0]==high and saved[1]<masters and
            certificates.get(bounds[1:])==(high,saved[1],stamp))
        if saved and (saved[1] == masters or unchanged) and 0 <= high - saved[0] <= 500:
            low = saved[0]
            if low not in tails:
                tails[low] = pages(cfg, low, high, check, read) if low < high else {}
            if len(tails[low]) == high - low:
                chunk = json.loads(saved[2])
                if unchanged and not master_proof.covers(chunk,proof):
                    chunk=None
            if chunk is not None:
                apply_tail(dict(cfg,from_date=bounds[1],to_date=bounds[2]),chunk,{},tails[low])
                reused += 1
        if chunk is None:
            chunk, n = identity.census(dict(cfg,from_date=bounds[1],to_date=bounds[2]),high,check, by_week.get(week, ()))
            requests += n
            # Cache only pages read before the opening marker moved.
            live_high, live_masters = marker(cfg)
            if live_high < high or live_masters < masters:
                raise ConnectorError('Tally counters regressed during the weekly voucher read.')
            if live_masters != masters:
                raise MasterChanged(f'Master revision advanced from {masters} to {live_masters} during the weekly voucher read ending {end}.')
            if live_high == high:
                with connector.store.db() as db:
                    db.execute('INSERT OR REPLACE INTO v46_week_proof VALUES(?,?,?,?,?,?)',(*bounds,high,masters,stamp))
                    db.execute('INSERT OR REPLACE INTO sync_census_week VALUES(?,?,?,?,?,?)',(*bounds,high,masters,json.dumps(chunk)))
        if rows.keys() & chunk.keys():
            raise ConnectorError('Duplicate voucher across identity weeks.')
        rows.update(chunk)
        week += 1
        start = end + timedelta(days=1)
    return rows, requests, reused


def validate_census(cfg, low, high, masters, changes, current, requests):
    counts = {}
    examples = []
    for guid, row in changes.items():
        if not cfg['from_date'] <= identity.day(row) <= cfg['to_date'] or row['flags']['ISDELETED']=='Yes':
            continue
        other = current.get(guid)
        if other is None:
            keys = ['missing_from_census']
        else:
            keys = sorted(k for k in row.keys() | other.keys() if row.get(k) != other.get(k))
            if 'ledger_names' in keys and sorted(row['ledger_names']) == sorted(other['ledger_names']):
                keys.remove('ledger_names')
        for key in keys:
            counts[key] = counts.get(key, 0) + 1
        if keys and len(examples) < 4:
            examples.append(f"revision {row['alterid']}, {identity.day(row)}: {','.join(keys)}")
    if counts:
        detail = ', '.join(f'{k}={v}' for k, v in sorted(counts.items()))
        raise ConnectorError(
            f'Voucher identity disagreement with stable Tally counters {high}/{masters}. '
            f'Revision window {low}–{high}, delta rows {len(changes)}, '
            f'census rows {len(current)} across {requests} requests. '
            f'{detail}. Examples: {"; ".join(examples)}. Previous checkpoint retained.'
        )


def capture(connector,cfg,check):
    key = scope_key(cfg)
    with connector.store.db() as db:
        db.executescript(SCHEMA + identity.SCHEMA + master_proof.SCHEMA + __import__("inbox").SCHEMA)
        prior = db.execute('SELECT vouchers,masters,horizon FROM company_change_intake WHERE scope=?',(key,)).fetchone()
        bounds = [json.loads(r[0]) for r in db.execute('SELECT boundary FROM collection_sync_checkpoints WHERE company=? AND root=?',(cfg['verified_guid'],cfg['dealer_group']))]
    if not prior and not bounds:
        raise ConnectorError('No saved company change boundary. Previous results retained.')
    low = prior[0] if prior else min(b['vouchers'] for b in bounds)
    sync_diagnostics.point('read opening Tally revisions')
    high,masters = marker(cfg)
    if (high < low or prior and (masters < prior[1] or cfg['to_date'] < prior[2])
            or any(high < b['vouchers'] or masters < b['masters'] for b in bounds)):
        raise ConnectorError('Company counters or coverage regressed. Previous results retained.')
    details={}
    def read(a,b):
        headers,body = transport.delta_request(cfg,a,b)
        with sync_diagnostics.request('xml:VoucherRevisionIndex',
                                      alterid_after=a, alterid_through=b) as record:
            raw = exchange('xml:VoucherRevisionIndex', cfg, headers, body)
            record.update(phase='xml_validation', response_bytes=len(raw))
            rows = transport.delta(raw, a, b, retain_unresolved=True,details=details)
            record['rows'] = len(rows)
        for row in rows:
            row['ledger_names'].sort()
        return rows
    sync_diagnostics.point('read voucher revision delta')
    changes = pages(cfg,low,high,check,read)
    with connector.store.db() as db:
        head = db.execute('SELECT vouchers,masters,horizon FROM sync_identity_head WHERE scope=?',(key,)).fetchone()
        old = {guid:json.loads(raw) for guid,raw in db.execute('SELECT guid,payload FROM sync_identity_rows WHERE scope=?',(key,))}
        baseline = master_proof.saved(db, key, prior[1]) if prior else None
    opening_high = high
    master_changed = bool(prior and prior[1] != masters)
    proof = baseline if not master_changed else None
    proof_status = 'stored_at_current_master' if proof is not None else 'not_available'
    if proof is None:
        sync_diagnostics.point('verify voucher master dependencies')
        check()
        try:
            proof = master_proof.collect(cfg, masters)
        except ConnectorError as error:
            # A new optional report must pass its contract on this Tally build.
            # Connection failures remain connection failures.
            if sync_diagnostics.interrupted_transport(error) or 'failed while connecting' in str(error):
                raise
            proof_status = 'master_dependency_report_unavailable'
        else:
            proof_status = 'captured'
        check()
        live_vouchers, live_masters = marker(cfg)
        if live_vouchers < high or live_masters < masters:
            raise ConnectorError('Tally counters regressed during master dependency verification.')
        if live_masters > masters:
            raise MasterChanged(
                f'Master revision advanced from {masters} to {live_masters} during dependency verification.')
    # Bootstrap at the accepted counter, or capture alongside a changed counter.
    # A missing baseline or an unsupported export requires normal verification.
    if (proof and getattr(connector,'v49_selective',False) is True and
            (master_changed or 'stock_v49' not in proof or 'groups_v49' not in proof)):
        proof=master_proof.enrich(cfg,masters,proof,check)
        observed=marker(cfg)
        if observed[1]!=masters:raise MasterChanged('Master revision moved during dependency verification.')
    reuse_money,reuse_stock=master_proof.reusable_modules(baseline,proof)
    if not head or not prior or tuple(head)!=tuple(prior) or not master_changed:
        reuse_money=reuse_stock=False
    if not head or not prior or tuple(head) != tuple(prior):
        rebuild_reason = 'voucher_index_baseline_missing_or_mismatched'
    elif high - low != len(changes):
        rebuild_reason = 'unexplained_voucher_revision_gap'
    elif master_changed and proof is None:
        rebuild_reason = 'master_dependency_report_unavailable'
    elif master_changed:
        proof_status = master_proof.compare(old, baseline, proof)
        rebuild_reason = (None if proof_status == 'verified_voucher_master_dependencies'
                          else proof_status)
    else:
        rebuild_reason = None
    rebuild = rebuild_reason is not None
    requests = reused_weeks = reconciliations = 0
    while True:
        if rebuild:
            sync_diagnostics.point('reconcile voucher membership')
            current, reads, reused = resumable_census(connector,cfg,key,high,masters,check,read,old,proof)
            requests += reads
            reused_weeks += reused
        else:
            current = old.copy()
            if prior[2] < cfg['to_date']:
                extension = dict(cfg,from_date=(date.fromisoformat(prior[2])+timedelta(days=1)).isoformat())
                extra, reads = identity.census(extension,high,check)
                requests += reads
                current.update(extra)
            apply_tail(cfg, current, {}, changes)
        try:
            sync_diagnostics.point('verify voucher revision tail')
            high = catch_up(cfg, high, masters, current, changes, check, read)
        except RevisionGap as gap:
            if reconciliations == 2:
                raise PendingChanges(
                    f'{gap} Two in-run identity reconciliations attempted. '
                    f'Used {requests} identity requests and reused {reused_weeks} saved week reads. '
                    'The last accepted checkpoint is retained.'
                ) from gap
            check()
            high, live_masters = marker(cfg)
            if high < gap.high or live_masters < masters:
                raise ConnectorError('Tally counters regressed during identity reconciliation.')
            if live_masters != masters:
                raise MasterChanged(f'Master revision advanced from {masters} to {live_masters} during gap reconciliation.')
            # Read a fresh delta from the accepted checkpoint. A sparse tail can
            # hide a removal in any week, so only reuse independently proven weeks.
            changes = pages(cfg, low, high, check, read)
            rebuild = True
            rebuild_reason = 'unexplained_voucher_revision_during_verification'
            reconciliations += 1
        else:
            if (master_changed and not rebuild and
                    not master_proof.covers(current, proof)):
                rebuild = True
                rebuild_reason = 'current_voucher_master_dependency_missing'
                continue
            break
    changed_boundary = not prior or tuple(prior)!=(high,masters,cfg['to_date'])
    if len({r['masterid'] for r in current.values()})!=len(current):
        raise ConnectorError('Company identity index contains a duplicate MasterID.')
    for guid in old.keys() & current.keys():
        if (old[guid]['masterid']!=current[guid]['masterid'] or
                old[guid]['alterid']>current[guid]['alterid'] or
                old[guid]['alterid']==current[guid]['alterid'] and old[guid]!=current[guid] and prior and prior[1]==masters):
            raise ConnectorError('Saved voucher identity or revision disagrees with the current index.')
    if rebuild:
        validate_census(cfg, low, high, masters, changes, current, requests)
    ledger_days = None
    if (master_changed and not rebuild and not reuse_money and
            getattr(connector,'v49_selective',False) is True and
            proof_status=='verified_voucher_master_dependencies'):
        ledger_days = master_proof.ledger_revision_days(baseline,proof,prior[1],masters,old,current)
        if ledger_days is not None:
            reuse_money = reuse_stock = True
    diffs = identity.differences(old,current) if head else {g:[r] for g,r in changes.items()}
    sync_diagnostics.point('save voucher intake and queue affected work')
    skipped = None
    observed, live_masters = marker(cfg)
    if observed < high or live_masters < masters:
        raise ConnectorError('Company counters regressed before intake commit.')
    if live_masters > masters:
        raise MasterChanged(f'Master revision advanced from {masters} to {live_masters} before intake commit.')
    with connector.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        if tuple(db.execute('SELECT vouchers,masters,horizon FROM company_change_intake WHERE scope=?',(key,)).fetchone() or ())!=tuple(prior or ()):
            raise ConnectorError('Saved intake advanced during identity comparison.')
        routed = {g:items[-1] for g,items in diffs.items()}
        if rebuild and not head:
            # Legacy sources also identify vouchers that vanished before this upgrade.
            for month,raw in db.execute("""SELECT month,payload FROM collection_sources s WHERE company=?
                 AND run_id=(SELECT max(run_id) FROM collection_sources WHERE company=s.company AND month=s.month)""",(cfg['verified_guid'],)):
                evidence=json.loads(raw)['source_evidence']
                for bucket in ('monthly','histories'):
                    for guid,v in evidence[bucket].items():
                        if guid not in current or str(current[guid]['alterid'])!=str(v['alter_id']):
                            db.execute("INSERT OR IGNORE INTO company_change_work VALUES(?,'collections',?)",(key,month))
            inventory,_=saved_inventory.voucher_baseline(db,cfg,cfg['from_date'],cfg['to_date'],masters)
            for guid,v in inventory.items():
                if guid not in current or identity.day(current[guid])!=v['date'] or str(current[guid]['alterid'])!=str(v['alterid']):
                    db.execute("INSERT OR IGNORE INTO company_change_work VALUES(?,'stock',?)",(key,v['date']))
                    if guid in current:
                        db.execute("INSERT OR IGNORE INTO company_change_work VALUES(?,'stock',?)",(key,identity.day(current[guid])))
        work = route(db,cfg,routed,prior[2] if prior else None,indexed=True,all_months=bool(prior and prior[1]!=masters and not reuse_money)) if changed_boundary or rebuild else set()
        for posting in ledger_days or ():
            if cfg['from_date']<=posting<=cfg['to_date']:
                work.update([('stock',posting),('collections',posting[:7])])
        for items in diffs.values():
            for item in items:
                posting=identity.day(item)
                if cfg['from_date']<=posting<=cfg['to_date']:
                    work.update([('stock',posting),('collections',posting[:7])])
        names={name for items in diffs.values() for item in items for name in item['ledger_names']}
        for guid,name in db.execute('SELECT guid,name FROM tally_ledgers WHERE company=? AND active=1 AND dealer=1',(cfg['verified_guid'],)):
            if name in names:
                work.add(('ageing',guid))
        if changed_boundary or not db.execute('SELECT 1 FROM age_master_history WHERE scope=? AND masters=? LIMIT 1',(key,masters)).fetchone():
            work.add(('directory','all'))
        if prior and prior[1]!=masters:
            for a,b in __import__('shared_sync').ranges(cfg['from_date'],cfg['to_date']):
                if not reuse_money:work.add(('collections',a[:7]))
                if not reuse_stock:work.add(('stock',a+'..'+b))
        db.executemany('INSERT OR IGNORE INTO company_change_work VALUES(?,?,?)',[(key,m,t) for m,t in work])
        if changed_boundary or rebuild:
            if not head or not prior or prior[1]!=masters or prior[2]!=cfg['to_date']:
                skipped = identity.reconcile_ageing(db,cfg,key,current,high,masters,
                    prior=prior if head and prior and prior[1]==masters else None,changed_names=names)
            else:
                identity.memberships({g:current[g] for g in diffs if g in current})
                db.execute("""UPDATE ageing_carry SET vouchers=? WHERE scope=? AND masters=? AND vouchers=?
                    AND NOT EXISTS(SELECT 1 FROM company_change_work w WHERE w.scope=ageing_carry.scope
                    AND w.module='ageing' AND w.target=ageing_carry.party)""",(high,key,masters,low))
            # A validated census may prove that a sparse revision changed
            # no voucher. Preserve the index if both rows and memberships agree.
            keep_index=False
            if rebuild and head and not diffs and old==current and tuple(head)==tuple(prior or ()):
                expected={g:set(r['ledger_names']) for g,r in current.items()}
                for name,g in db.execute('SELECT name,guid FROM sync_identity_members WHERE scope=?',(key,)):
                    if name not in expected.get(g,()):
                        break
                    expected[g].remove(name)
                else:
                    keep_index=not any(expected.values())
                del expected
            if rebuild and not keep_index:
                db.execute('DELETE FROM sync_identity_rows WHERE scope=?',(key,))
                db.execute('DELETE FROM sync_identity_members WHERE scope=?',(key,))
                updates=current
            else:
                db.executemany('DELETE FROM sync_identity_members WHERE scope=? AND guid=?',[(key,g) for g in diffs])
                updates={g:current[g] for g in diffs if g in current}
                db.executemany('DELETE FROM sync_identity_rows WHERE scope=? AND guid=?',[(key,g) for g in diffs if g not in current])
            db.executemany('INSERT OR REPLACE INTO sync_identity_rows VALUES(?,?,?)',((key,g,json.dumps(r)) for g,r in updates.items()))
            db.executemany('INSERT INTO sync_identity_members VALUES(?,?,?)',((key,name,g) for g,row in updates.items() for name in set(row['ledger_names'])))
            db.execute('INSERT OR REPLACE INTO sync_identity_head VALUES(?,?,?,?)',(key,high,masters,cfg['to_date']))
        for row in changes.values():
            if prior:
                __import__('inbox').stage(db,key,cfg,row,old.get(row['guid']),details.get((row['guid'],row['alterid']),{}))
            db.execute('INSERT INTO company_change_rows VALUES(?,?,?)',(key,row['alterid'],json.dumps(row)))
        db.execute('INSERT OR REPLACE INTO company_change_intake VALUES(?,?,?,?)',(key,high,masters,cfg['to_date']))
        if proof is not None:
            if not master_proof.covers(current, proof):
                proof_status = 'current_voucher_master_dependency_missing'
            elif proof is not baseline:
                master_proof.save(db, key, masters, proof)
        db.execute('DELETE FROM sync_census_week WHERE scope=?',(key,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='v46_week_proof'").fetchone():
            db.execute('DELETE FROM v46_week_proof WHERE scope=?',(key,))
    deleted = [r['guid'] for r in changes.values() if r['flags']['ISDELETED']=='Yes']
    master_review = not prior or masters != prior[1]
    return dict(
        message=f'Checked revisions {low} to {high}. {len(changes)} changed voucher identities saved with pending work.',
        coverage=dict(in_run_gap_reconciliations=reconciliations, opening_voucher_revision=opening_high,
                      caught_up_revisions=high-opening_high, reused_identity_weeks=reused_weeks,
                      identity_requests=requests, identity_count=len(current), identity_checkpoint_reused=bool(head),
                      identity_rebuild_reason=rebuild_reason, master_dependency_status=proof_status,
                      master_dependency_changes=master_proof.change_counts(baseline, proof) if master_changed else None,
                      checkpoint_unchanged=not changed_boundary, locally_verified_dealers=skipped, previous=low,
                      vouchers=high, masters=masters, changed=len(changes),
                      revision_positions_without_current_row=high-low-len(changes), deleted_voucher_guids=deleted,
                      master_scope_requires_review=master_review,
                      ledger_edit_dates=ledger_days,
                      selective_collections=reuse_money,selective_stock=reuse_stock,
                      group_baseline=bool(proof and proof.get('groups_v49')),stock_baseline=bool(proof and proof.get('stock_v49')), financial_checkpoint_advanced=False),
        read_path='company_revision_export')


def process(connector,user,cfg,stage,check):
    transport_retries = 0
    revision_retries = 0
    while True:
        try:
            return process_boundary(connector,user,cfg,stage,check)
        except (LaterVouchers, MasterChanged) as error:
            if revision_retries >= (1 if isinstance(error, LaterVouchers) else 2):
                raise PendingChanges(str(error) + ' Remaining work is queued.') from error
            revision_retries += 1
            check()
            stage('Voucher catch-up' if isinstance(error, LaterVouchers) else 'Master revision retry', lambda: dict(message=str(error)), export=False)
        except (ConnectorError, OSError) as error:
            if not sync_diagnostics.interrupted_transport(error):
                raise
            if transport_retries >= 3:
                raise PendingChanges('Tally read interrupted after three recoveries. Verification incomplete. '
                                     'Resume Sync Latest Data when Tally is available. '+str(error)[:260]) from error
            transport_retries += 1
            trace = sync_diagnostics.ACTIVE.get()
            if trace is not None:
                trace.boundary_recoveries += 1
            stage('Connection recovery', lambda: dict(message='Connection interrupted. Resuming saved work after cooldown.'), export=False)
            resume_at = max(connector.cooldown_until, time.monotonic() + (3, 10, 25)[transport_retries-1])
            while time.monotonic() < resume_at:
                check()
                time.sleep(min(1, max(0, resume_at - time.monotonic())))
            check()


def partition_stock_work(db, key):
    """Union overlapping tasks and commit bounded, independently resumable reads."""
    targets = {row[0] for row in db.execute(
        "SELECT target FROM company_change_work WHERE scope=? AND module='stock'", (key,))}
    spans = []
    for target in sorted(targets):
        first, _, last = target.partition('..')
        start, end = date.fromisoformat(first), date.fromisoformat(last or first)
        if end < start:
            raise ConnectorError('Invalid stock work range. Queue retained.')
        if spans and start <= spans[-1][1] + timedelta(days=1):
            spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
        else:
            spans.append((start, end))
    batches = set()
    for start, end in spans:
        while start <= end:
            # Four detail exports per posting day plus weekly controls and directory.
            from calendar import monthrange
            stop = min(end, start + timedelta(days=13),
                       start.replace(day=monthrange(start.year, start.month)[1]))
            batches.add(str(start) if start == stop else f'{start}..{stop}')
            start = stop + timedelta(days=1)
    db.executemany("DELETE FROM company_change_work WHERE scope=? AND module='stock' AND target=?",
                   [(key, target) for target in targets - batches])
    db.executemany("INSERT INTO company_change_work VALUES(?, 'stock', ?)",
                   [(key, target) for target in batches - targets])


def process_boundary(connector,user,cfg,stage,check):
    key = scope_key(cfg)
    result = stage('Company voucher changes',lambda:capture(connector,cfg,check))
    boundary = result['coverage']
    with connector.store.db() as db:
        import ageing_carry
        # Intake atomically queued any dealer without reusable evidence.
        refresh_directory=db.execute("SELECT 1 FROM company_change_work WHERE scope=? AND module='directory'",(key,)).fetchone()
    if refresh_directory:
        stage('directory all',lambda:connector.sync(user,mode='dealers',asynchronous=False))
        sync_diagnostics.point('verify dealer directory revisions')
        expected=(boundary['vouchers'],boundary['masters'])
        if marker(cfg)[1]!=expected[1]:
            raise MasterChanged('Tally masters changed during directory refresh. Pending work retained.')
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            revisions=dict(db.execute('SELECT party,revision FROM directory_age_revisions WHERE company=?',(cfg['verified_guid'],)))
            previous=db.execute('SELECT 1 FROM age_master_history WHERE scope=? AND masters=? LIMIT 1',(key,expected[1])).fetchone()
            if not previous and revisions:
                # Only previously recorded per-ledger revisions may bridge two master checkpoints.
                has_history=db.execute('SELECT 1 FROM age_master_history WHERE scope=? LIMIT 1',(key,)).fetchone()
                if not has_history:
                    # Earlier inventory reads already saved verified ledger revisions at dated master checkpoints.
                    seen=set()
                    for record in db.execute("SELECT payload,digest FROM season_sources WHERE company=? AND root=? ORDER BY id DESC",(cfg['verified_guid'],cfg['dealer_group'])):
                        raw=record['payload']
                        payload=json.loads(raw)
                        stamp=payload.get('masters')
                        if type(stamp) is not int or stamp>=expected[1] or stamp in seen:
                            continue
                        if __import__('hashlib').sha256(raw.encode()).hexdigest()!=record['digest']:
                            raise ConnectorError('Saved inventory signature failed integrity verification.')
                        signatures=payload.get('dealer_signature') or {}
                        entries=[(key,stamp,g,r['alterid']) for g,r in signatures.items() if r.get('guid')==g and r.get('alterid')]
                        if entries:
                            db.executemany('INSERT INTO age_master_history VALUES(?,?,?,?)',entries)
                            seen.add(stamp)
                if revisions:
                    rows={g:json.loads(v) for g,v in db.execute('SELECT guid,payload FROM sync_identity_rows WHERE scope=?',(key,))}
                    identity.reconcile_ageing(db,cfg,key,rows,*expected,dealer_revisions=revisions,pending_only=not boundary['master_scope_requires_review'])
                db.executemany('INSERT INTO age_master_history VALUES(?,?,?,?)',[(key,expected[1],g,r) for g,r in revisions.items()])
            if marker(cfg)[1]!=expected[1]:
                raise MasterChanged('Tally masters changed during directory reconciliation. Pending work retained.')
            db.execute("DELETE FROM company_change_work WHERE scope=? AND module='directory'",(key,))
    sync_diagnostics.point('prepare saved work queue')
    with connector.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("""INSERT OR IGNORE INTO company_change_work
            SELECT ?, 'ageing', l.guid FROM tally_ledgers l
            WHERE l.company=? AND l.active=1 AND l.dealer=1 AND NOT EXISTS (
                SELECT 1 FROM debtor_ageing_sources s
                WHERE s.company=l.company AND s.root=? AND s.party=l.guid)""",
            (key,cfg['verified_guid'],cfg['dealer_group']))
        db.execute("""INSERT OR IGNORE INTO company_change_work
            SELECT ?, 'collections', s.month
            FROM collection_sources s WHERE s.company=?
            AND s.calculation_status IN ('pending','needs_refresh')
            AND s.run_id=(SELECT max(n.run_id) FROM collection_sources n
                          WHERE n.company=s.company AND n.month=s.month)
            AND json_valid(s.scope) AND json_extract(s.scope,'$.dealer_group')=?""",
            (key,cfg['verified_guid'],cfg['dealer_group']))
        import invoice_residuals
        reuse = invoice_residuals.reconcile_pending(db,cfg,key,boundary,check)
        partition_stock_work(db, key)
        # Exact owner-confirmed historical payment decisions can be applied locally.
        from financial_checks import confirmed_review_months
        for month in confirmed_review_months(db,cfg):
            db.execute("INSERT OR IGNORE INTO company_change_work VALUES(?,'collection_review',?)",(key,month))
        # Re-evaluate the saved December review only if its pending items now
        # have matching evidence. A normal collection refresh takes precedence.
        if cfg['verified_guid']=='1ce5c26c-322d-475d-a0e6-3c5346324003' and cfg['from_date']<='2026-12-01' and cfg['to_date']>='2026-12-17':
            saved=db.execute("SELECT run_id,calculation_status FROM collection_sources WHERE company=? AND month='2026-12' ORDER BY run_id DESC LIMIT 1",(cfg['verified_guid'],)).fetchone()
            if saved and tuple(saved)==(24667,'review') and not db.execute("SELECT 1 FROM company_change_work WHERE scope=? AND module='collections' AND target='2026-12'",(key,)).fetchone():
                import reconciliation_audit
                audit=reconciliation_audit.payments(db,dict(cfg,to_date='2026-12-17'))
                if audit.get('new_confirmations'):
                    db.execute("INSERT OR IGNORE INTO company_change_work VALUES(?,'collection_review','2026-12')",(key,))
        db.execute("""DELETE FROM company_change_work WHERE scope=? AND module='collection_review'
            AND target IN (SELECT target FROM company_change_work WHERE scope=? AND module='collections')""",(key,key))
        pending = db.execute("""SELECT module,target FROM company_change_work WHERE scope=?
            ORDER BY CASE module WHEN 'directory' THEN 0 WHEN 'collections' THEN 1 WHEN 'stock' THEN 2 ELSE 3 END,target""",(key,)).fetchall()
    with connector.store.db() as db:
        total = db.execute('SELECT count(*) FROM tally_ledgers WHERE company=? AND active=1 AND dealer=1',(cfg['verified_guid'],)).fetchone()[0]
    queued = sum(m=='ageing' for m,t in pending)
    stage('Ageing work plan',lambda:dict(message=f'{queued} dealer tasks pending at dispatch.',coverage=dict(active_dealers=total,queued=queued,skipped_at_dispatch=total-queued,local_checks=reuse)),export=False)
    for code,label in [('collections','Collections'),('stock','Inventory / Seasonal Sales'),('ageing','Ageing')]:
        if not any(m==code or (code=='collections' and m=='collection_review') for m,t in pending) and not (code=='ageing' and any(m=='directory' for m,t in pending)):
            stage(label,lambda:dict(message='No queued change for this stage. Saved results reused.',read_path='no_queued_work'),export=False)
    previous_boundary = None
    for module,target in pending:
        deferred = False
        if module=='ageing':
            def call():
                nonlocal deferred
                with connector.store.db() as db:
                    active=db.execute('SELECT guid,name FROM tally_ledgers WHERE company=? AND guid=? AND active=1 AND dealer=1',(cfg['verified_guid'],target)).fetchone()
                if not active:return dict(message='Dealer is outside the current active roster.')
                try:
                    return ageing.start(connector,user,dict(start=cfg['from_date'],end=cfg['to_date'],parties=[target]),False,_incremental=True,_reuse_verified_months=True,_warm=False)
                except ConnectorError as error:
                    cause = error.__cause__ if isinstance(error.__cause__, ConnectorError) else error
                    if not isinstance(cause, ConnectorError) or not str(cause).startswith((
                        'Ageing source: unsupported response encoding.',
                        'Ageing source: automatic GUID retry pending.',
                        'Ageing source: conflicting bill identity',
                        'Ageing source: ambiguous party leg',
                        'Ageing: bill identity changed across periods.',
                        'Ageing source: saved ledger name is unavailable in Tally.',
                        'A previously saved voucher is missing;',
                        'A voucher revision regressed;',
                        'Ageing source: saved ageing coverage differs',
                        'Ageing source: saved bill allocations could not be verified',
                        'Ageing source: monthly checkpoint integrity mismatch',
                        'Ageing incremental baseline integrity failed',
                        'Ageing incremental checkpoint integrity failed',
                        'Previous ageing evidence failed integrity verification',
                        'New closing control is blank;',
                        'An explicit ageing control became blank;',
                    )):
                        raise
                    check()
                    deferred = True
                    return dict(message='Automatic retry on next sync. '+str(cause), calculation_status='retry',
                                read_path='previous_ageing_retained')
        elif module=='collection_review':
            from app_collections import calculate_saved
            call=lambda:calculate_saved(connector,user,dict(month=target))
        elif module=='collections':
            call=lambda:connector.sync(user,month=target,asynchronous=False,checkpoint_trial=True)
        else:
            import seasonal_sales
            a,_,b=target.partition('..')
            b=b or a
            call=lambda:seasonal_sales.start_read(connector,user,dict(start=a,end=b),False,verify_saved=True)
        sync_diagnostics.point('verify revisions before queued read')
        # A verified closing probe can open the next task. Its own closing
        # probe still detects any intervening change before acknowledgement.
        before = previous_boundary or marker(cfg)
        previous_boundary = None
        if before[1] < boundary['masters'] or before[0] < boundary['vouchers']:
            raise ConnectorError('Company counters regressed before a queued read.')
        if before[1] > boundary['masters']:
            raise MasterChanged(f"Master revision advanced from {boundary['masters']} to {before[1]} before a queued read.")
        try:
            outcome=stage(module+' '+target,call,export=module!='collection_review')
        except ConnectorError as error:
            if sync_diagnostics.interrupted_transport(error):
                raise
            check()
            after = marker(cfg)
            if after[1] > before[1] and __import__('time').monotonic() >= connector.cooldown_until:
                raise MasterChanged(f'Master revision advanced from {before[1]} to {after[1]} during a queued read.') from error
            if after != before:
                if __import__('time').monotonic() < connector.cooldown_until:
                    raise PendingChanges('Reader cooldown after live changes. Remaining tasks are queued.') from error
                if module=='ageing' and after[0]>before[0] and after[1]==before[1]:
                    raise LaterVouchers('Voucher changed during ageing. Rechecking saved work.') from error
                stage('Pending '+module+' '+target,lambda:dict(message='Live revisions changed during read. '+str(error),calculation_status='review'),export=False)
                continue
            raise
        if outcome.get('calculation_status') in ('error','review','retry','needs_refresh'):
            deferred=True
        if deferred and not (module=='collections' and outcome.get('calculation_status')=='review'):
            continue
        sync_diagnostics.point('verify revisions before acknowledging queued work')
        verified = outcome.get('verified_revision') if module == 'ageing' else None
        after = tuple(verified) if verified else marker(cfg)
        if after[0] < before[0] or after[1] < before[1]:
            raise ConnectorError('Company counters regressed before acknowledging queued work.')
        if after[1] > before[1]:
            raise MasterChanged(f'Master revision advanced from {before[1]} to {after[1]} before acknowledging queued work.')
        if after != before:
            if module=='ageing':
                raise LaterVouchers('Voucher advanced before ageing confirmation. Rechecking saved work.')
            # Keep this task for revalidation; independent queued work may proceed.
            stage('Pending '+module+' '+target,lambda:dict(message='Changed during verification; queued for retry.',calculation_status='review'),export=False)
            continue
        previous_boundary = after
        # The source reader has committed. On interruption before acknowledgement
        # this task is replayed through the same replacement-based reader.
        with connector.store.db() as db:
            if module=='collections' and deferred:
                db.execute("INSERT OR IGNORE INTO company_change_work VALUES(?,'collection_review',?)",(key,target))
            db.execute('DELETE FROM company_change_work WHERE scope=? AND module=? AND target=?',(key,module,target))
    last_vouchers, last_masters = marker(cfg)
    if last_vouchers < boundary['vouchers'] or last_masters < boundary['masters']:
        raise ConnectorError('Company counters regressed after queued work.')
    if last_masters > boundary['masters']:
        raise MasterChanged(f"Master revision advanced from {boundary['masters']} to {last_masters} after queued work.")
    if last_vouchers > boundary['vouchers']:
        raise LaterVouchers('Later Tally voucher revisions await the next sync. Verified tasks have been saved.')


def confirmed_ledger_moves(db,cfg,marker,party,periods,missing,saved_revisions,saved_dates):
    """Require company revision evidence and reconciled dealer periods."""
    if marker is None or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='company_change_intake'"
    ).fetchone():
        return False
    key = scope_key(cfg)
    boundary = db.execute('SELECT vouchers,masters,horizon FROM company_change_intake WHERE scope=?',(key,)).fetchone()
    if boundary is None or tuple(boundary) != (marker['vouchers'],marker['masters'],cfg['to_date']):
        return False
    reconciled = {p['start'][:7] for p in periods if p['closing'] is not None}
    if any(saved_dates[guid][:7] not in reconciled for guid in missing):
        return False
    latest = {}
    for payload, in db.execute('SELECT payload FROM company_change_rows WHERE scope=? ORDER BY revision',(key,)):
        row = json.loads(payload)
        if row['guid'] in missing:
            latest[row['guid']] = row
    flags = {name:'No' for name in ('ISCANCELLED','ISOPTIONAL','ISPOSTDATED','ISDELETED')}
    for guid in missing:
        row = latest.get(guid)
        if row and str(saved_revisions[guid]).isdigit() and int(saved_revisions[guid]) < row['alterid'] <= marker['vouchers'] and (row['flags']['ISDELETED']=='Yes' or row['flags']['ISCANCELLED']=='Yes'):
            continue
        if (not row or row['flags'] != flags
                or row.get('membership_issues') or row.get('membership_status')
                or not row['ledger_names'] or party['name'] in row['ledger_names']
                or not str(saved_revisions[guid]).isdigit()
                or not int(saved_revisions[guid]) < row['alterid'] <= marker['vouchers']
):
            return False
    return True
