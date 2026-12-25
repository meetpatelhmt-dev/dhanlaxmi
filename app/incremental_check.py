"""Replay-based, independently reconciled monthly Admin acceptance candidate."""
from datetime import datetime

import office_control_transport as native


def ensure(condition, reason):
    if not condition:
        from tally_errors import ConnectorError
        raise ConnectorError(reason)


def collect(reader, cfg, current, baseline, previous, exchange, report):
    period = (cfg['_receipt_from'], cfg['_receipt_to'])
    ensure(period == (baseline['coverage_from'], baseline['coverage_to']),
           'The Admin scope differs from the accepted November month.')
    ensure(all(current[key] >= previous[key] for key in ('masters', 'vouchers')),
           'Tally counters regressed. Preserve the accepted checkpoint and review restore history.')
    if current['masters'] != previous['masters']:
        report['read_path'] = 'full_november_master_refresh'
        reference = reader.snapshot(cfg['verified_guid'])
        old = baseline['source_evidence']['monthly']
        new = reference['source_evidence']['monthly']
        report['full_reference_changed_collection_vouchers'] = sum(
            old.get(key) != new.get(key) for key in old.keys() | new.keys())
        return reference
    report['read_path'] = 'alterid_with_full_reference'
    changed = read_changes(reader, cfg, baseline, previous['vouchers'], current['vouchers'],
                           exchange, report)
    reference = reader.snapshot(cfg['verified_guid'])
    if any(int(row['alter_id']) > current['vouchers']
           for bucket in ('monthly', 'histories')
           for row in reference['source_evidence'][bucket].values()):
        from tally_errors import ConnectorError
        raise ConnectorError('November reference contains a voucher newer than the opening counter.')
    reference['source_evidence'] = reconcile(baseline, reference, changed)
    report['independent_full_reference_matched'] = True
    return reference


def read_changes(reader, cfg, baseline, lower_bound, upper_bound, exchange, report, *,
                 allowed_day=None):
    import tally_ledger_reconcile as money
    import tally_reports

    period = (cfg['_receipt_from'], cfg['_receipt_to'])
    gap = upper_bound - lower_bound
    ensure(0 <= gap <= 200, 'Voucher counter exceeds the qualified 200-revision window.')
    original = baseline['source_evidence']
    selected, seen_guids, seen_ids = {}, set(), set()
    for lower in range(lower_bound, upper_bound, 50):
        upper = min(lower + 50, upper_bound)
        headers, request = native.delta_request(cfg, lower, upper)
        raw = exchange('xml:VoucherRevisionIndex', cfg, headers, request)
        rows = native.delta(raw, lower, upper, retain_unresolved=True)
        ensure(len(rows) < 51, 'Voucher revision page reached its source limit.')
        for row in rows:
            key = row['guid']
            ensure(key.startswith(cfg['verified_guid'] + '-') and key not in seen_guids
                   and row['masterid'] not in seen_ids, 'Voucher index identity differs or repeats.')
            seen_guids.add(key)
            seen_ids.add(row['masterid'])
            old = original['monthly'].get(key)
            family = row['kind'].lower() if row['kind'] in {f.title() for f in money.FAMILIES} else None
            if old is None and family is None and key not in original['histories']:
                continue
            day = datetime.strptime(row['date'], '%Y%m%d').date().isoformat()
            flags = row['flags']
            ensure(key not in original['histories'], 'A cheque-history voucher changed and needs revalidation.')
            ensure((old is None or old['kind'] == row['kind']) and period[0] <= day <= period[1],
                   'A collection voucher changed type or moved into another month.')
            ensure(all(flags[k] == 'No' for k in ('ISDELETED','ISOPTIONAL','ISPOSTDATED'))
                   and (flags['ISCANCELLED'] == 'No' or old is not None),
                   'A collection voucher has unqualified lifecycle evidence.')
            selected[key] = (row, day, old['family'] if old else family)

    ledger_directory = baseline['ledgers']
    days = sorted({day for _, day, _ in selected.values()})
    if allowed_day is not None:
        ensure(days == [allowed_day], 'Indexed changes differ from the historical posting day.')
    ensure(len(days) <= 4, 'Changed voucher details span more than four posting days.')
    changed = {}
    for day in days:
        _, records, _ = money.read_month(reader, dict(reader.cfg, from_date=day, to_date=day),
                                         ledger_directory, tally_reports)
        for key, (indexed, posted, family) in selected.items():
            if posted != day:
                continue
            detail = records.get(key)
            if detail is not None and int(detail['alter_id']) > upper_bound:
                from tally_errors import ConnectorError
                raise ConnectorError('Voucher detail advanced beyond the opening counter.')
            expected_flags = {name: indexed['flags'][field] == 'Yes' for name, field in
                              [('cancelled','ISCANCELLED'), ('deleted','ISDELETED'),
                               ('optional','ISOPTIONAL'), ('postdated','ISPOSTDATED')]}
            ensure(detail is not None and detail['date'] == day and detail['family'] == family
                   and detail['kind'] == indexed['kind'] and detail['number'] == indexed['number']
                   and detail['alter_id'] == str(indexed['alterid'])
                   and detail['source_flags'] == expected_flags,
                   'A voucher detail differs from the indexed revision.')
            if family != 'receipt':
                detail['dealer_context'] = {
                    line['ledger_guid']: {key: ledger_directory[line['ledger_guid']][key]
                                          for key in ('name', 'parent')} for line in detail['rows']}
            changed[key] = detail

    report.update(indexed_vouchers=len(seen_guids), changed_collection_vouchers=len(changed),
                  incremental_pilot_report_requests=reader.request_count)
    return changed


def reconcile(baseline, reference, changed):
    import actual_refresh as refresh

    original = baseline['source_evidence']
    monthly = dict(original['monthly'], **changed)
    merged = dict(original, monthly=monthly,
                  money_entry_count=sum(len(v['entry_evidence']) for v in monthly.values()))
    for key in ('groups', 'ledgers'):
        if key == 'ledgers':
            def identities(rows):
                return {guid: tuple(row.get(k) for k in ('name','parent','dealer','cash'))
                        for guid, row in rows.items()}
            ensure(identities(reference[key]) == identities(baseline[key]),
                   'Dealer identities or collection ledger roles changed.')
        else:
            ensure(reference[key] == baseline[key], 'Dealer group hierarchy changed.')
    reference_evidence = reference['source_evidence']
    merged['source_slices'] = reference_evidence['source_slices']
    ensure(refresh.encoded(merged) == refresh.encoded(reference_evidence),
           'The merged incremental source differs from the full November reference.')
    return merged


def restart_reader(store, exchange, report, *, require_complete_revisions=True, verify_unchanged=False):
    """Construct an isolated Admin reader; the requested month comes from Admin Sync."""
    import collection_checkpoint

    def read(reader, cfg, current):
        month = cfg['_receipt_from'][:7]
        with store.db() as db:
            try:
                saved = collection_checkpoint.restored_source(db, cfg, month)
            except collection_checkpoint.SupersededCheckpoint:
                saved = None
        if saved is None:
            report['read_path'] = 'first_full_month'
            return reader.snapshot(cfg['verified_guid'])
        report['restored_run'], prior, baseline = saved
        return collect_after_restart(reader, dict(cfg, guid=cfg['verified_guid']),
                                     current, baseline, prior, exchange, report,
                                     require_complete_revisions=require_complete_revisions,
                                     verify_unchanged=verify_unchanged)
    return read


def collect_after_restart(reader, cfg, current, baseline, previous, exchange, report, *,
                          require_complete_revisions=True, verify_unchanged=False):
    """Isolated candidate for ordinary receipt additions within verified month coverage."""
    import tally_ledger_reconcile as money

    def refresh(reason):
        report.update(read_path='full_month_verification', reason=reason)
        return reader.snapshot(cfg['verified_guid'])

    period = cfg['_receipt_from'], cfg['_receipt_to']
    if (period != (baseline['coverage_from'], baseline['coverage_to'])
            or current['masters'] != previous['masters']
            or current['vouchers'] - previous['vouchers'] > 200):
        return refresh('Coverage, master data or revision window requires verification.')
    if verify_unchanged and current['vouchers'] == previous['vouchers']:
        saved_evidence = baseline['source_evidence']
        snapshot = reader.verify_saved_month(cfg['verified_guid'], saved_evidence)
        report['read_path'] = ('verified_unchanged_month' if snapshot['source_evidence'] is saved_evidence
                               else 'full_month_verification')
        return snapshot
    from tally_errors import ConnectorError
    try:
        changed = read_changes(reader, cfg, baseline, previous['vouchers'], current['vouchers'],
                               exchange, report)
    except ConnectorError:
        # The caller must obtain a complete reference before any publication.
        return refresh('The changed voucher could not be reconciled within this month.')
    source = baseline['source_evidence']
    if require_complete_revisions and {int(row['alter_id']) for row in changed.values()} != set(
            range(previous['vouchers'] + 1, current['vouchers'] + 1)):
        return refresh('Unaccounted voucher revisions require full month verification.')
    if (not changed or report['indexed_vouchers'] != len(changed)
            or any(key in source['monthly'] or row['family'] != 'receipt'
                   or any(row['source_flags'].values()) or money.reference(row, True)
                   for key, row in changed.items())):
        return refresh('A change requires purchase, history, lifecycle or cross-month verification.')
    # Prior histories can include earlier receipts of return parties.
    history_ledgers = {entry['ledger_guid'] for voucher in source['histories'].values()
                       for entry in voucher['entry_evidence'] if entry.get('dealer')}
    if any(row['ledger_guid'] in history_ledgers for voucher in changed.values() for row in voucher['rows']):
        return refresh('A receipt touches saved cheque history.')
    directory = reader.masters(cfg['verified_guid'])
    if directory['groups'] != baseline['groups'] or set(directory['ledgers']) != set(baseline['ledgers']):
        return refresh('Directory membership changed.')
    for guid, ledger in directory['ledgers'].items():
        if any(ledger.get(k) != baseline['ledgers'][guid].get(k) for k in ('name','parent','cash','dealer')):
            return refresh('A ledger identity or role changed.')
    directory.pop('ledger_signature',None)
    monthly = dict(source['monthly'], **changed)
    slices = [dict(item) for item in source['source_slices']]
    for voucher in changed.values():
        matches = [item for item in slices if item['start'] <= voucher['date'] <= item['end']]
        if len(matches) != 1:
            return refresh('A posting date requires new month coverage.')
        matches[0]['voucher_count'] += 1
        matches[0]['line_count'] += len(voucher['entry_evidence'])
    evidence = dict(source, monthly=monthly, source_slices=slices,
                    money_entry_count=sum(len(v['entry_evidence']) for v in monthly.values()))
    report['read_path'] = 'saved_month_plus_new_receipts'
    return dict(directory, source_evidence=evidence, mode='receipts',
                coverage_from=period[0], coverage_to=period[1])
