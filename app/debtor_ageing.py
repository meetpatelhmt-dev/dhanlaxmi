"""Internal invoice-age reconstruction. Pure, exact-paise, no Tally/DB writes.

Input is a complete, versioned raw-ledger evidence contract, NOT the existing
monthly collection export or Tally pending-bill report. See INTERNAL_AGEING.md.
Unallocated credits are never assigned FIFO without a separate approved policy.
"""
from datetime import date
from tally_errors import ConnectorError

MAX_MONEY = 9_000_000_000_000_000


def fail(message):
    raise ConnectorError('Ageing evidence: ' + message)


def day(value):
    if not isinstance(value, str):
        fail('date must be YYYY-MM-DD.')
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        fail('invalid date.')
    if parsed.isoformat() != value:
        fail('date must be YYYY-MM-DD.')
    return parsed


def money(value, positive=False):
    if type(value) is not int or abs(value) > MAX_MONEY or positive and value <= 0:
        fail('amount must be exact integer paise within range.')
    return value


def identity(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        fail('missing or invalid stable identity.')
    return value


def fields(row, required, optional=()):
    if not isinstance(row, dict) or not set(required) <= row.keys() or row.keys() - set(required) - set(optional):
        fail('missing or unexpected fields.')


def bounds(min_days=0, max_days=None):
    # Inclusive endpoints. To request >200, use minimum 201.
    if type(min_days) is not int or not 0 <= min_days <= 100000:
        fail('minimum days must be a nonnegative integer.')
    if max_days is not None and (type(max_days) is not int or not min_days <= max_days <= 100000):
        fail('maximum days must be at least minimum days.')
    return min_days, max_days


def calculate(evidence, as_of, min_days=0, max_days=None, *, age_on=None, trace=None):
    """Reconstruct a single company/party/currency; never aggregate other parties.

    Complete financial evidence can still have uncertain age allocation. Only a
    reconciled, complete, dated report with no unused credits exposes a certified
    range amount; otherwise gross open bills remain inspectable as provisional.
    'supported' means supported by supplied evidence, not live Tally acceptance.
    """
    lo, hi = bounds(min_days, max_days)
    cut = day(as_of)
    age_date = day(age_on) if age_on else cut
    if age_date < cut:
        fail("Bill age date precedes the financial cutoff.")
    fields(evidence, ('schema', 'company', 'party', 'currency', 'source_version',
                      'coverage_start', 'coverage_end', 'complete', 'opening_balance',
                      'opening_items', 'events', 'controls'))
    if evidence['schema'] != 'SC-LEDGER-AGE-1' or evidence['currency'] != 'INR':
        fail('unsupported schema or currency.')
    for key in ('company', 'party', 'source_version'):
        identity(evidence[key])
    start, end = day(evidence['coverage_start']), day(evidence['coverage_end'])
    if not start <= cut <= end:
        fail('cut-off outside supplied coverage.')
    if type(evidence['complete']) is not bool:
        fail('coverage completeness must be explicit.')
    opening_balance = money(evidence['opening_balance'])
    for key in ('opening_items', 'events'):
        if not isinstance(evidence[key], list) or len(evidence[key]) > 100000:
            fail('invalid or oversized evidence list.')
    if not isinstance(evidence['controls'], dict):
        fail('dated per-party controls required.')
    for stamp, value in evidence['controls'].items():
        if not start <= day(stamp) <= end:
            fail('control outside coverage.')
        money(value)
    items, credits, seen, positions = {}, {}, set(), set()

    def register(row):
        key = identity(row['id'])
        if key in seen:
            fail('duplicate source/item identity.')
        seen.add(key)
        return key

    def debit(key, row, posted):
        origin = row.get('bill_date')
        if origin is not None and day(origin) > posted:
            fail('bill date after posting/baseline.')
        items[key] = dict(id=key, reference=row.get('reference', key),
                          bill_date=origin, original=money(row['amount'], True),
                          remaining=row['amount'])
        if not isinstance(items[key]['reference'], str) or len(items[key]['reference']) > 256:
            fail('invalid bill reference.')

    opening_sum = 0
    for row in evidence['opening_items']:
        fields(row, ('id', 'kind', 'amount', 'bill_date'), ('reference',))
        key = register(row)
        amount = money(row['amount'], True)
        if row['bill_date'] is not None and day(row['bill_date']) >= start:
            fail('opening bill must predate coverage start; avoid overlapping history.')
        if row['kind'] == 'debit':
            debit(key, row, start)
            opening_sum += amount
        elif row['kind'] == 'credit':
            credits[key] = dict(original=amount, unused=amount, applied={}, reversed={}, reversed_unused=0)
            opening_sum -= amount
        else:
            fail('opening kind must be debit or credit.')
    if opening_sum != opening_balance:
        fail('opening items do not equal opening ledger control; supply undated residual explicitly.')

    events = []
    source_lines = set()
    for row in evidence['events']:
        fields(row, ('id', 'voucher_id', 'line_id', 'revision', 'date', 'sequence', 'kind', 'amount'),
               ('bill_date', 'reference', 'allocations', 'credit_id', 'unapplied'))
        key = register(row)
        for name in ('voucher_id', 'line_id', 'revision'):
            identity(row[name])
        source_line = (row['voucher_id'], row['line_id'])
        if source_line in source_lines:
            fail('duplicate voucher line or mixed revisions; supply one authoritative version.')
        source_lines.add(source_line)
        stamp = day(row['date'])
        if not start <= stamp <= end:
            fail('event outside coverage; opening/history may overlap.')
        if type(row['sequence']) is not int or row['sequence'] < 0:
            fail('explicit nonnegative event sequence required.')
        position = (row['date'], row['sequence'])
        if position in positions:
            fail('ambiguous same-date sequence.')
        positions.add(position)
        money(row['amount'], True)
        if row['kind'] not in ('debit', 'credit', 'reversal', 'allocation'):
            fail('unsupported monetary event kind.')
        if row['kind'] == 'debit' and any(k in row for k in ('allocations', 'credit_id', 'unapplied')):
            fail('debit cannot carry settlement instructions.')
        if row['kind'] != 'debit' and any(k in row for k in ('bill_date', 'reference')):
            fail('credits/reversals cannot invent bill origin dates.')
        if row['kind'] == 'credit' and any(k in row for k in ('credit_id', 'unapplied')):
            fail('credit cannot carry reversal instructions.')
        events.append(row)

    def allocations(row):
        rows = row.get('allocations', [])
        if not isinstance(rows, list):
            fail('allocations must be a list.')
        result = {}
        for allocation in rows:
            fields(allocation, ('bill_id', 'amount'))
            key = identity(allocation['bill_id'])
            if key in result or key not in items:
                fail('duplicate, future or missing bill allocation.')
            result[key] = money(allocation['amount'], True)
        return result

    # Validate/replay the ENTIRE source, and capture at cut-off, so invalid later
    # entries cannot hide in a source used for historical reporting.
    import copy
    captured = None
    net = opening_balance
    for row in sorted(events, key=lambda r: (r['date'], r['sequence'])):
        if captured is None and day(row['date']) > cut:
            captured = copy.deepcopy((items, credits, net))
        key, amount = row['id'], row['amount']
        if row['kind'] == 'debit':
            debit(key, row, day(row['date']))
            net += amount
        elif row['kind'] == 'credit':
            links = allocations(row)
            if sum(links.values()) > amount:
                fail('credit allocations exceed source amount.')
            for bill, value in links.items():
                if value > items[bill]['remaining']:
                    fail('allocation over-clears bill.')
                items[bill]['remaining'] -= value
            credits[key] = dict(original=amount, unused=amount-sum(links.values()),
                                applied=links, reversed={}, reversed_unused=0)
            net -= amount
        elif row['kind'] == 'allocation':
            credit_id = identity(row.get('credit_id'))
            if credit_id not in credits or 'unapplied' in row:
                fail('allocation requires an existing credit.')
            original = credits[credit_id]
            links = allocations(row)
            if sum(links.values()) != amount or amount > original['unused']:
                fail('allocation exceeds unused credit or differs from allocated amount.')
            for bill, value in links.items():
                if value > items[bill]['remaining']:
                    fail('allocation over-clears bill.')
                items[bill]['remaining'] -= value
                original['applied'][bill] = original['applied'].get(bill, 0)+value
            original['unused'] -= amount
        else:
            credit_id = identity(row.get('credit_id'))
            if credit_id not in credits:
                fail('reversal origin missing or later than reversal.')
            original = credits[credit_id]
            links = allocations(row)
            unused = money(row.get('unapplied', 0))
            if unused < 0 or sum(links.values()) + unused != amount:
                fail('reversal amount must equal explicit restored allocations plus unused credit.')
            if unused > original['unused']:
                fail('reversal exceeds remaining unapplied credit.')
            for bill, value in links.items():
                available = original['applied'].get(bill, 0)-original['reversed'].get(bill, 0)
                if value > available:
                    fail('reversal exceeds original bill settlement.')
                items[bill]['remaining'] += value
                original['reversed'][bill] = original['reversed'].get(bill, 0)+value
            original['unused'] -= unused
            original['reversed_unused'] += unused
            net += amount
    if captured is not None:
        items, credits, net = captured
    if trace is not None:trace.update(items=items,credits=credits)
    bills, unknown, gross = [], 0, 0
    for row in items.values():
        if not row['remaining']:
            continue
        days = (age_date-day(row['bill_date'])).days if row['bill_date'] is not None else None
        selected = days is not None and days >= lo and (hi is None or days <= hi)
        if days is None:
            unknown += row['remaining']
        if selected:
            gross += row['remaining']
        bills.append(dict(row, days=days, selected=selected))
    unused = sum(c['unused'] for c in credits.values())
    reconstructed = sum(b['remaining'] for b in bills)-unused
    if reconstructed != net:
        fail('internal conservation failure.')
    control = evidence['controls'].get(as_of)
    difference = reconstructed-control if control is not None else None
    issues = []
    if not evidence['complete']:
        issues.append('incomplete_coverage')
    if control is None:
        issues.append('missing_cutoff_control')
    elif difference:
        issues.append('ledger_difference')
    if unknown:
        issues.append('unknown_bill_dates')
    if unused:
        issues.append('unallocated_credits')
    return dict(company=evidence['company'], party=evidence['party'], currency='INR',
                source_version=evidence['source_version'], as_of=as_of, age_basis='bill_date',
                min_days=lo, max_days=hi, status='review' if issues else 'supported',
                issues=issues, outstanding=reconstructed, control=control, difference=difference,
                credit_sources=[dict(id=key, remaining_paise=value['unused'])
                                for key,value in credits.items() if value['unused']],
                unknown=unknown, unapplied_credit=unused, gross_range_amount=gross,
                range_amount=None if issues else gross,
                bills=sorted(bills, key=lambda b: (b['bill_date'] or '9999', b['id'])))
