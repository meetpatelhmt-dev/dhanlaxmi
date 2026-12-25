"""Bounded local bill residuals. Cache only calculations tied to a saved source digest."""
from collections import OrderedDict, Counter
from threading import Lock
import json
from debtor_ageing import calculate, day

_lock = Lock()
_saved = OrderedDict()
_size = 0
_limit = 12 * 1024 * 1024


def residuals(evidence, digest, cutoff):
    global _size
    key = (digest, evidence['company'], evidence['party'], cutoff,
           evidence['controls'].get(cutoff), evidence['complete'])
    with _lock:
        raw = _saved.get(key)
        if raw is not None:
            _saved.move_to_end(key)
    if raw is not None:
        return json.loads(raw)
    result = calculate(evidence, cutoff)
    raw = json.dumps(result, separators=(',', ':')).encode()
    if len(raw) <= 256 * 1024:
        with _lock:
            if key not in _saved:
                _saved[key] = raw
                _size += len(raw)
                while _size > _limit or len(_saved) > 5000:
                    _size -= len(_saved.popitem(last=False)[1])
    return result


def buckets(evidence, source, financial_cut, cut, lo, hi):
    # An extension with no movements has exactly the source-end residuals.
    base = min(financial_cut, source['end'])
    result = residuals(evidence, source['digest'], base)
    date = day(cut)
    gross = 0
    for bill in result['bills']:
        days = (date-day(bill['bill_date'])).days if bill['bill_date'] else None
        selected = days is not None and lo <= days and (hi is None or days <= hi)
        bill.update(days=days, selected=selected)
        if selected:
            gross += bill['remaining']
    result.update(min_days=lo, max_days=hi, gross_range_amount=gross,
                  range_amount=gross if result['status']=='supported' else None)
    return result


def reconcile_pending(db, cfg, key, boundary, check):
    import ageing_integration as age
    import ageing_incremental as inc
    import ageing_carry
    from company_identity import indexed_rows, memberships
    company, root, end = cfg['verified_guid'], cfg['dealer_group'], cfg['to_date']
    counts = Counter()
    tasks = db.execute("""SELECT l.guid,l.name,l.balance FROM company_change_work w
        JOIN tally_ledgers l ON l.company=? AND l.guid=w.target
        WHERE w.scope=? AND w.module='ageing' AND l.active=1 AND l.dealer=1""",
        (company,key)).fetchall()
    if not tasks:
        return {}
    db.execute(ageing_carry.SCHEMA)
    dated = db.execute('SELECT balance_date FROM tally_companies WHERE guid=?',(company,)).fetchone()
    if not dated or dated[0] != end:
        return {'directory_date_unavailable':len(tasks)}
    for i,(party,name,balance) in enumerate(tasks):
        if i%50 == 0:
            check()
        source = db.execute("""SELECT * FROM debtor_ageing_sources WHERE company=? AND root=?
            AND party=? ORDER BY id DESC LIMIT 1""",(company,root,party)).fetchone()
        if not source or source['start']!=cfg['from_date'] or source['end']>end:
            counts['missing_source'] += 1
            continue
        proof = db.execute("""SELECT payload,digest FROM ageing_incremental_checks WHERE company=?
            AND root=? AND party=? AND source_id=? AND source_digest=? ORDER BY id DESC LIMIT 1""",
            (company,root,party,source['id'],source['digest'])).fetchone()
        if not proof:
            counts['missing_checkpoint'] += 1
            continue
        value=json.loads(proof[0])
        payload=json.loads(source['payload'])
        if age.digest(value)!=proof[1] or age.digest(payload)!=source['digest']:
            counts['digest_mismatch'] += 1
            continue
        marker=value.get('company_marker') or {}
        masters=boundary['masters']
        if marker.get('masters') != masters:
            revisions=dict(db.execute("""SELECT masters,revision FROM age_master_history
                WHERE scope=? AND party=? AND masters IN (?,?)""",(key,party,marker.get('masters'),masters)))
            if masters not in revisions or not revisions[masters] or revisions.get(marker.get('masters'))!=revisions[masters]:
                counts['master_recheck'] += 1
                continue
        ev=payload['evidence']
        periods=value.get('periods')
        if (not periods or value.get('party_name',name)!=name or ev['party']!=party or ev['company']!=company
                or ev['coverage_end']!=source['end'] or age.digest(periods)!=ev['source_version']):
            counts['source_recheck'] += 1
            continue
        rows={r['guid']:r for r in indexed_rows(db,key,name)}
        expected=sorted(memberships(rows)[name])
        if sorted(r for period in periods for r in inc.period_index(period))!=expected:
            counts['voucher_changes'] += 1
            continue
        result=residuals(ev,source['digest'],source['end'])
        if result['outstanding']!=balance or result['difference'] not in (None,0):
            counts['balance_recheck'] += 1
            continue
        # A NULL control preserves provisional status for missing historical evidence.
        close=result['control'] if ev['complete'] else None
        db.execute('INSERT OR REPLACE INTO ageing_carry VALUES(?,?,?,?,?,?,?,?,?)',
            (key,party,source['id'],source['digest'],end,boundary['vouchers'],masters,close,json.dumps(sorted(rows))))
        db.execute("DELETE FROM company_change_work WHERE scope=? AND module='ageing' AND target=?",(key,party))
        counts['verified_reuse' if close is not None else 'provisional_reuse'] += 1
    return dict(counts)
