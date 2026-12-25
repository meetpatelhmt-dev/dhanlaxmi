"""Read saved dashboard evidence without publishing new financial results."""
from collections import Counter
import json
import re
from financial_checks import outgoing
from receipt_stream import Document


def matched_empty(row, start, end):
    return (row.get('directory_cutoff_match') is True
            and row.get('current_balance_date') == end
            and row.get('coverage_start','9999') <= start
            and row.get('current_balance') == row.get('reconstructed_outstanding') == 0
            and row.get('open_bill_count') == row.get('unapplied_credit') == row.get('unknown') == 0
            and set(row.get('issues', [])) == {'incomplete_coverage','missing_cutoff_control'})


def gap_evidence(ev,missing,cut):
    # Report observations only. Never replace absent controls with a calculated zero.
    dates=sorted(d for d in missing if d<=cut)
    if not dates:return {}
    first=min((e['date'] for e in ev.get('events',[]) if e['date']<=cut),default=None)
    opening=ev.get('opening_balance')
    later=sorted(dt for dt in ev.get('controls',{}) if dates[-1]<dt<=cut)
    if opening is None:reason='opening_unknown'
    elif opening!=0:reason='opening_balance_present'
    elif not first:reason='zero_opening_no_saved_activity'
    elif dates[-1]<first:reason='zero_opening_before_first_saved_activity'
    else:reason='gap_after_activity_started'
    return dict(reason=reason,opening_paise=opening,first_saved_activity=first,
                next_available_close=later[0] if later else None,
                missing_after_activity=[d for d in dates if first and d>=first])

def ageing(rows, start, end):
    reasons = Counter()
    details = []
    for row in rows:
        issues = list(row.get('issues', []))
        if row.get('coverage_start', '9999') > start:
            issues.append('opening_coverage_missing')
        if not issues and row.get('column_reconciled') and row.get('unknown') == 0 and row.get('coverage_start','9999') <= start:
            continue
        if not issues:
            issues.append(row['status'])
        reasons.update(issues)
        comparison = None
        if row.get('current_balance_date') == end and row.get('reconstructed_outstanding') is not None:
            comparison = row['reconstructed_outstanding'] - row['current_balance']
        empty_matched = matched_empty(row, start, end)
        details.append(dict(allocation_policy=row.get('allocation_policy'),pre_activity_gap=row.get('pre_activity_gap',False),
                            collection_basis=row.get('collection_basis','review'),
                            old_debt_bounds=row.get('old_debt_bounds',[]),party=row['guid'],name=row.get('name'),group=row.get('parent'),
                            opening_debit_paise=row.get('opening_debit_remaining'),
                            opening_credit_remaining_paise=row.get('opening_credit_remaining'),
                            opening_separate_paise=row.get('opening_separate'),
                            opening_min_days=row.get('opening_min_days'),
                            maintenance_paise=row.get("maintenance_paise",0), other_undated_paise=row.get('other_undated'), payment_only_debit_paise=row.get('payment_only_debit',0), empty_matched=empty_matched,
                            gap_evidence=row.get('gap_evidence',{}),
                            missing_controls=row.get('missing_controls',[]),
                            undated_opening_paise=row.get('undated_opening_paise'),
                            opening_credit_paise=sum(c['remaining_paise'] for c in row.get('credit_sources',[])
                                                     if c['id']=='opening'), cutoff_match=row.get('directory_cutoff_match'),
                            credit_sources=row.get('credit_sources', []), issues=issues, dated_balance_difference_paise=comparison,
                            unknown_paise=row.get('unknown'), credit_paise=row.get('unapplied_credit')))
    matched_only = sum(d['cutoff_match'] is True and
                       set(d['issues']) == {'incomplete_coverage','missing_cutoff_control'}
                       for d in details)
    needs=[d for d in details if d['collection_basis']=='review' and not d['empty_matched']]
    uncertain=[d for d in details if d['collection_basis']=='bounded']
    unresolved=Counter()
    for d in uncertain:
        for credit in d['credit_sources']:
            origin=credit.get('origin',{})
            label='Opening credit' if credit['id']=='opening' else str(origin.get('voucher_type','Unknown'))+' / '+str(origin.get('kind','Unknown'))
            unresolved[label]+=credit['remaining_paise']
    by_category=Counter()
    for r in rows:
        for link in r.get('allocation_policy',{}).get('links',[]):
            by_category[link['category']]+=link['amount']
    return dict(allocated_paise_by_category=dict(by_category),bounded_credit_paise_by_origin=dict(unresolved),receipt_policy=dict(
                    applied_paise=sum(r.get('allocation_policy',{}).get('applied',0) for r in rows),
                    dealers_applied=sum(bool(r.get('allocation_policy',{}).get('applied')) for r in rows),
                    reasons=dict(Counter(r['allocation_policy']['reason'] for r in rows if 'allocation_policy' in r)),
                    pre_activity_gaps=sum(bool(r.get('pre_activity_gap')) for r in rows),
                    reversal_dealers=sum(bool(r.get('allocation_policy',{}).get('confirmed_bounces')) for r in rows),
                    reversal_pairs=sum(len(r.get('allocation_policy',{}).get('confirmed_bounces',[])) for r in rows),
                    payment_only_dealers=sum(bool(r.get('payment_only_debit')) for r in rows),
                    payment_only_debit_paise=sum(r.get('payment_only_debit',0) for r in rows),
                    self_referenced_invoice_count=sum(len(r.get('allocation_policy',{}).get('self_referenced_invoices',[])) for r in rows)),
                coverage_review_count=len(needs),
                gap_reasons=dict(Counter(d['gap_evidence'].get('reason','other') for d in needs)),
                coverage_review_by_date=dict(Counter(dt for d in needs for dt in d['missing_controls'])),
                coverage_review_by_group=dict(Counter(d.get('group') or 'Unknown' for d in needs)),
                bounded_count=len(uncertain),
                uncertainty_by_threshold={str(n):sum(b['maximum']-b['minimum'] for d in uncertain for b in d['old_debt_bounds'] if b['over']==n) for n in (60,90,120,150,180)},
                collection_basis_counts=dict(Counter('matched_zero_history_gaps' if matched_empty(r,start,end) else r.get('collection_basis','review') for r in rows)),
                matched_credit_only=sum(r.get('collection_basis')=='no_net_debit' and r.get('control',0)<0 for r in rows),
                active=len(rows),fully_reconciled=len(rows)-len(details),
                review_by_group=dict(Counter(d['group'] or 'Unknown' for d in details if not d['empty_matched'])),
                issue_counts=dict(reasons), dealers=details,
                opening_in_range_paise=sum(r['opening_debit_remaining'] for r in rows
                                           if r.get('opening_range_index') is not None),
                separate_opening_paise=sum(r.get('opening_separate',0) for r in rows),
                other_undated_paise=sum(r.get('other_undated',0) for r in rows),
                no_open_items_matched=sum(d['empty_matched'] for d in details),
                missing_control_dates=dict(Counter(day for d in details for day in d['missing_controls'])),
                matched_cutoff_only=matched_only, other_review=len(details)-matched_only,
                dated_cutoffs_matched=sum(d['cutoff_match'] is True for d in details),
                dated_cutoffs_different=sum(d['cutoff_match'] is False for d in details))


def payments(db, cfg):
    company = cfg['verified_guid']
    month = cfg['to_date'][:7]
    row = db.execute('''SELECT rowid AS source_id,run_id,scope,calculation_status FROM collection_sources
                        WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1''',
                     (company, month)).fetchone()
    if not row or row['calculation_status'] not in ('review','ready'):
        return dict(month=month, status=row['calculation_status'] if row else 'missing')
    scope = json.loads(row['scope'])
    if scope['dealer_group'] != cfg['dealer_group'] or scope['verified_guid'] != company:
        return dict(month=month,status='scope_changed')
    excluded = [] if row['calculation_status']=='ready' else db.execute("""SELECT voucher,amount,reason FROM dashboard_payment_exclusions
                             WHERE company=? AND root=? AND month=? AND source_run=?""",
                          (company,cfg['dealer_group'],month,row['run_id'])).fetchall()
    needed = {item[0] for item in excluded}
    previously_pending=needed.copy()
    vouchers = {}
    # Confirmed payments bypass the pending table. Scan the same source.
    if row is not None:
        with db.blobopen('collection_sources','payload',row['source_id'],readonly=True) as blob:
            for guid, voucher in Document(blob).monthly_entries():
                if guid in needed:
                    vouchers[guid] = voucher
                elif voucher.get('family')=='payment' and outgoing(company,voucher,'unclassified_outgoing')=='vendor_payment':
                    vouchers[guid]=voucher
                    excluded.append((guid,voucher['cash_bank_net'],'vendor_payment'))
    result = []
    new_confirmations=0
    for key,amount,reason in excluded:
        v = vouchers[key]
        if amount != v['cash_bank_net']:
            raise ValueError('Excluded amount disagrees with source.')
        reason = outgoing(company, v, reason)
        if key in previously_pending and reason=='vendor_payment':
            new_confirmations+=1
        text = v.get('narration') or ''
        keywords = re.findall(r'\b(?:reject(?:ed)?|insufficient|return(?:ed)?|bounce[d]?|purchase|production|refund|advance|supplier|seed|transfer|rtgs|neft)\b', text.lower())
        result.append(dict(number=v['number'],date=v['date'],amount_paise=v['cash_bank_net'],
                           parties=[x.get('ledger_name') for x in v['entry_evidence'] if x.get('dealer')],
                           reason=reason,keywords=sorted(set(keywords))))
    return dict(month=month,source_run=row['run_id'],through=scope['to_date'],
                new_confirmations=new_confirmations, vendor_count=sum(x['reason']=='vendor_payment' for x in result),
                unresolved_count=sum(x['reason']!='vendor_payment' for x in result),
                excluded=result,excluded_count=len(result),total_paise=sum(x['amount_paise'] for x in result))
