"""Compact verification of previously saved dealer histories."""
import json
from datetime import date, timedelta

import ageing_export_transport as transport
import ageing_incremental as incremental
import ageing_integration as age
from native_ageing_source import control, document
from tally_errors import ConnectorError

SCHEMA = """CREATE TABLE IF NOT EXISTS ageing_carry(
 scope TEXT, party TEXT, source INTEGER, digest TEXT, cutoff TEXT,
 vouchers INTEGER, masters INTEGER, closing INTEGER, members TEXT,
 PRIMARY KEY(scope,party))"""

def schedule(db,cfg,key,boundary):
    db.execute(SCHEMA)
    db.execute("""INSERT OR IGNORE INTO company_change_work
        SELECT ?, 'ageing', l.guid FROM tally_ledgers l
        JOIN debtor_ageing_sources s ON s.id=(SELECT max(d.id) FROM debtor_ageing_sources d
        WHERE d.company=l.company AND d.root=? AND d.party=l.guid)
        LEFT JOIN ageing_carry p ON p.scope=? AND p.party=l.guid AND p.source=s.id AND p.digest=s.digest
            AND p.cutoff=? AND p.vouchers=? AND p.masters=?
        WHERE l.company=? AND l.active=1 AND l.dealer=1 AND s.end<? AND p.source IS NULL""",
        (key,cfg['dealer_group'],key,cfg['to_date'],boundary['vouchers'],boundary['masters'],
         cfg['verified_guid'],cfg['to_date']))

def verify(connector,cfg,party,key,boundary,check):
    from company_changes import marker
    start,end=cfg['from_date'],cfg['to_date']
    old,proof=incremental.baseline(connector,cfg,party,start,end)
    if not old or old['start']!=start or old['end']>=end:
        return False
    evidence=json.loads(old['payload'])['evidence']
    closing=evidence['controls'].get(old['end'])
    if closing is None:
        return False
    with connector.store.db() as db:
        prior=db.execute("""SELECT cutoff,members FROM ageing_carry WHERE scope=? AND party=?
            AND source=? AND digest=? AND masters=? AND vouchers=? AND cutoff<?""",
            (key,party['guid'],old['id'],old['digest'],boundary['masters'],boundary['vouchers'],end)).fetchone()
    if prior:
        index_start=(date.fromisoformat(prior[0])+timedelta(days=1)).isoformat()
        expected=[]
        members=prior[1]
    else:
        index_start=start
        periods=json.loads(proof['payload']).get('periods') if proof else None
        if periods is None:
            periods,_=incremental.saved_periods(old,party)
        if not periods or age.digest(periods)!=evidence['source_version']:
            return False
        expected=sorted(row for period in periods for row in incremental.period_index(period))
        members=json.dumps([row[0] for row in expected])
    name=party['name']
    def fetch(request):
        check()
        return transport.fetch(cfg['port'],request)
    opening,current=control(fetch(transport.request(cfg['company'],name,'ledger',start,end)),party['guid'],name)
    if opening!=evidence['opening_balance'] or current!=closing:
        return False
    slices=age.months(start,end) if len(expected)>=51 else [(index_start,end)]
    observed=[]
    for a,b in slices:
        raw=fetch(incremental.index_request(cfg['company'],name,a,b))
        collection=document(raw).find('./BODY/DATA/COLLECTION')
        if collection is None or any(node.tag!='VOUCHER' for node in collection):
            raise ConnectorError('Unexpected objects in dealer voucher index. Verification stopped.')
        try:
            observed.extend(incremental.index(raw,a,b))
        except incremental.IndexShapeError:
            return False
    if sorted(observed)!=expected:
        return False
    if marker(cfg)!=(boundary['vouchers'],boundary['masters']):
        raise ConnectorError('Company changed during ageing verification. Pending work retained.')
    with connector.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        head=db.execute('SELECT id,digest FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',
                        (cfg['verified_guid'],cfg['dealer_group'],party['guid'])).fetchone()
        if tuple(head or ())!=(old['id'],old['digest']):
            raise ConnectorError('Saved ageing source changed during verification.')
        db.execute('INSERT OR REPLACE INTO ageing_carry VALUES(?,?,?,?,?,?,?,?,?)',
                   (key,party['guid'],old['id'],old['digest'],end,boundary['vouchers'],boundary['masters'],closing,members))
    return True

def projections(db,cfg,cut):
    from company_changes import scope_key
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ageing_carry'").fetchone():
        return {}
    rows=db.execute("""SELECT p.source,p.digest,p.closing FROM ageing_carry p
        JOIN company_change_intake i ON i.scope=p.scope AND i.vouchers=p.vouchers AND i.masters=p.masters
        WHERE p.scope=? AND p.cutoff=? AND i.horizon=p.cutoff""",(scope_key(cfg),cut))
    return {(row[0],row[1]):row[2] for row in rows}

def advance_untouched(db,key,prior,high,masters,changes):
    """Reuse proof only across a completely accounted interval with stable masters."""
    db.execute(SCHEMA)
    if (not prior or high==prior[0] or prior[1]!=masters or high-prior[0]!=len(changes)
            or any(r.get('membership_issues') or r.get('membership_status')
                   or not r['ledger_names'] for r in changes.values())):
        return
    rows=db.execute("""SELECT p.party,p.members,l.name FROM ageing_carry p
        JOIN tally_ledgers l ON l.guid=p.party AND l.company=json_extract(p.scope,'$[0]')
        WHERE p.scope=? AND p.vouchers=? AND p.masters=?""",(key,prior[0],masters)).fetchall()
    names={name for r in changes.values() for name in r['ledger_names']}
    for party,members,name in rows:
        if name not in names and changes.keys().isdisjoint(json.loads(members)):
            db.execute('UPDATE ageing_carry SET vouchers=? WHERE scope=? AND party=?',(high,key,party))
