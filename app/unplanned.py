import json
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))

def day(stamp):
    try:
        dt = datetime.fromisoformat(stamp)
        return dt.astimezone(IST).date().isoformat() if dt.tzinfo else None
    except (TypeError, ValueError):
        return None

def timeline(db, company, month, visible):
    events = {}
    for key, before, after in db.execute(
            "SELECT ledger_guid,before_value,after_value FROM collection_plan_history WHERE company=? AND month=? AND action='approved' ORDER BY id",
            (company, month)):
        if key not in visible:
            continue
        rows = events.setdefault(key, [])
        prior = json.loads(before or 'null')
        if not rows and prior:
            rows.append(prior)
        rows.append(json.loads(after))
    for key, amount, stamp, revision in db.execute(
            'SELECT ledger_guid,target,at,revision FROM collection_targets WHERE company=? AND month=?', (company, month)):
        if key in visible and key not in events:
            events[key] = [dict(target=amount, at=stamp, revision=revision)]
    carry = {}
    for key, stamp, status in db.execute(
            "SELECT a.ledger_guid,d.at,a.status FROM collection_carry_allocations a JOIN collection_carry_decisions d ON d.id=a.decision_id WHERE a.company=? AND a.to_month=? AND a.amount>0 ORDER BY d.id",
            (company, month)):
        if key in visible:
            carry.setdefault(key, []).append((day(stamp),status))
    return events, carry

def classify(data, key, date):
    events, carry = data
    rows = events.get(key, [])
    active = None if rows and rows[0].get('revision',1)>1 else False
    for row in rows:
        when = day(row.get('at'))
        if when and when > date:
            break
        value = row['target'] > 0
        if not when or when == date:
            if value != active:
                active = None
        else:
            active = value
    for when, status in carry.get(key, []):
        if when and when > date:
            continue
        if when and when < date and status == 'approved':
            return 'planned'
        if not active:
            active = None
    return 'timing_review' if active is None else 'planned' if active else 'unplanned'

def split(db, company, parties, entries):
    months = {}
    for p in parties.values():
        p.update(planned=0, unplanned=0, timing_review=0, review_count=0)
    for entry in entries:
        key = entry['ledger_guid']
        kind = entry['category']
        if key not in parties or kind not in ('receipt','reversal'):
            continue
        date = (entry if kind=='receipt' else entry.get('receipt_reference') or {}).get('date')
        bucket = 'timing_review'
        if date and len(date)==10:
            if date[:7] not in months:
                months[date[:7]] = timeline(db, company, date[:7], parties)
            bucket = classify(months[date[:7]], key, date)
        parties[key][bucket] += entry['amount']
        parties[key]['review_count'] += int(bucket=='timing_review')
    for p in parties.values():
        if p['planned']+p['unplanned']+p['timing_review'] != p['net_collections']:
            p.update(planned=0,unplanned=0,timing_review=p['net_collections'],review_count=1)
