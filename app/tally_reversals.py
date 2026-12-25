"""Bounded Payment-family evidence and strict same-day cheque rejection pairing.

No persistence or network implementation. Unknown dealer Payments are staged for
app-only, evidence-bound review after all source checks; financial apply is held.
Only the CLG/reference + REJECT/reference/FUNDS INSUFFICIENT pattern has live
qualification. A Payment voucher is never inferred to be a reversal by type alone.
"""
import re
import copy
import hashlib
import json
from datetime import datetime
import tally_receipts as receipts

FEED='receipts-reversals-v2'
PAYMENT_KINDS={'PaymentCensus':'ReceiptCensus','PaymentEntryCensus':'EntryCensus',
               'PaymentVoucherEntryCensus':'VoucherEntryCensus','PaymentReport':'ReceiptReport'}


def request(kind,cfg,api):
    return receipts.request(PAYMENT_KINDS[kind],dict(cfg,_reversal_evidence=True),api,family='payment')


def explicit_count(data,api):
    rows=data.get('collection')
    if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict) or api.scalar(rows[0],'sc7bucket',True)!='all':
        raise api.ConnectorError('Payment census needs an explicit independent count; empty/missing summaries are not assumed to be zero. Saved data retained.')
    return api.integer(api.scalar(rows[0],'sc7count',True),receipts.MAX_VOUCHERS,'independent Payment count')


def read_payments(reader,cfg,dealers,api):
    scope=dict(cfg,_family='payment',_reversal_evidence=True)
    count=explicit_count(reader.fetch('PaymentCensus',scope),api)
    # Zero is accepted only when Tally explicitly returns a marked zero summary
    # twice. Empty collections remain unqualified; no zero guessed from absence.
    if count==0:
        if explicit_count(reader.fetch('PaymentCensus',scope),api)!=0:
            raise api.ConnectorError('Payment count changed during read; no data applied.')
        return {},dict(payment_voucher_count=0,payment_entry_count=0)
    lines=receipts.census(reader.fetch('PaymentEntryCensus',scope),api,receipts.MAX_ENTRIES)
    counts=receipts.voucher_entry_counts(reader.fetch('PaymentVoucherEntryCensus',scope),api)
    if len(counts)!=count or sum(counts.values())!=lines:
        raise api.ConnectorError('Independent Payment voucher/entry counts disagree.')
    headers,vouchers,signature,_=receipts.details(reader.fetch('PaymentReport',scope),scope,count,lines,dealers,api,counts)
    h2,_,s2,_=receipts.details(reader.fetch('PaymentReport',scope),scope,count,lines,dealers,api,counts)
    if headers!=h2 or signature!=s2:
        raise api.ConnectorError('Payment identities/revisions/amounts/narrations changed; no data applied.')
    if receipts.voucher_entry_counts(reader.fetch('PaymentVoucherEntryCensus',scope),api)!=counts or receipts.census(reader.fetch('PaymentEntryCensus',scope),api,receipts.MAX_ENTRIES)!=lines or explicit_count(reader.fetch('PaymentCensus',scope),api)!=count:
        raise api.ConnectorError('Independent Payment counts changed during read; no data applied.')
    # All header amounts must agree with the balanced cash/bank side for a
    # candidate. Nondealer expense/supplier payments do not enter dealer totals.
    for key,v in vouchers.items():
        h=headers[key]
        v['source_amount']=abs(api.validate_balance(dict(balance=h['amount'],balancezero=h['amountzero'],balancedr=h['amountdr'])))
    return vouchers,dict(payment_voucher_count=count,payment_entry_count=lines)


def legs(v,direction):
    items=v.get('entry_evidence',[])
    if v.get('inactive') or len(items)!=2 or len(v['rows'])!=1:return None
    party=[x for x in items if x['dealer'] and not x['cash_bank']]
    bank=[x for x in items if x['cash_bank'] and not x['dealer']]
    if len(party)!=1 or len(bank)!=1:return None
    p,b=party[0],bank[0];amount=direction*p['amount']
    if amount<=0 or b['amount']!=-p['amount'] or p['ledger_guid']==b['ledger_guid']:return None
    if v.get('source_amount',amount)!=amount:return None
    return p['ledger_guid'],b['ledger_guid'],amount


def receipt_reference(v):
    match=re.fullmatch(r'\s*CLG/[^/\r\n]+/([0-9]{1,20})/[^/\r\n]+/(\d{2}\.\d{2}\.\d{4})\s*',v.get('narration',''),re.I)
    if not match:return None
    try:dt=datetime.strptime(match[2],'%d.%m.%Y').date().isoformat()
    except ValueError:return None
    if dt!=v['date']:return None
    return match[1].lstrip('0') or '0'


def rejection_reference(v):
    match=re.fullmatch(r'\s*REJECT\s*:\s*([0-9]{1,20})\s*:\s*FUNDS\s+INSUFFICIENT\s*',v.get('narration',''),re.I)
    return (match[1].lstrip('0') or '0') if match else None


def review_item(v,cfg):
    """Bind an app-only decision to immutable source/context evidence."""
    voucher=copy.deepcopy(v)
    for key in ('entry_evidence','rows'):
        voucher[key]=sorted(voucher[key],key=lambda row:json.dumps(row,sort_keys=True,separators=(',',':')))
    evidence=dict(company=cfg['verified_guid'],root=cfg['dealer_group'],
                  coverage_from=cfg['from_date'],coverage_to=cfg['to_date'],voucher=voucher)
    raw=json.dumps(evidence,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
    return dict(voucher_guid=v['guid'],fingerprint=hashlib.sha256(raw).hexdigest(),evidence=evidence)


def match(receipt_vouchers,payment_vouchers,api,*,cfg=None,collect_reviews=False):
    if set(receipt_vouchers)&set(payment_vouchers):
        raise api.ConnectorError('A voucher identity appears in both Receipt and Payment sources.')
    index={}
    for key,v in receipt_vouchers.items():
        leg=legs(v,1);reference=receipt_reference(v)
        if leg and reference and all(r['category']=='receipt' for r in v['rows']):
            index.setdefault((v['date'],*leg,reference),[]).append(key)
    proposed={};review_items=[];pending=0;approved=0
    for key,v in payment_vouchers.items():
        if not v['rows']:continue
        leg=legs(v,-1);reference=rejection_reference(v)
        candidates=index.get((v['date'],*leg,reference),[]) if leg and reference else []
        if len(candidates)!=1 or not all(r['category']=='refund' for r in v['rows']):
            if collect_reviews:
                item=review_item(v,cfg);review_items.append(item)
                if cfg.get('_payment_approvals',{}).get(item['fingerprint'])=='production_purchase':approved+=1
                else:pending+=1
                continue
            raise api.ConnectorError('Dealer Payment '+v['number']+' on '+v['date']+' needs accounts review: no unique qualified same-day cheque reversal. Cross-month, mixed or other adjustments are not guessed; saved snapshot retained.')
        proposed[key]=candidates[0]
    if len(set(proposed.values()))!=len(proposed):
        raise api.ConnectorError('Multiple Payments refer to the same Receipt; no reversal applied.')
    # Match the complete set before annotating any in-memory voucher.
    result={};reversal_amount=0
    for payment,receipt in proposed.items():
        p=payment_vouchers[payment];r=receipt_vouchers[receipt]
        for line in p['rows']:line['category']='reversal'
        p['reversal_of']=receipt;r['reversed_by']=payment
        p['reversal_evidence']='same_day_party_bank_amount_cheque_rejection_v1'
        result[payment]=p;reversal_amount-=sum(x['amount'] for x in p['rows'])
    summary=dict(reversal_count=len(result),reversal_amount=reversal_amount)
    if collect_reviews:summary.update(_payment_review_items=review_items,pending_payment_reviews=pending,approved_production_payments=approved)
    return result,summary


def read(reader,cfg,dealers,api):
    scope=dict(cfg,_reversal_evidence=True)
    incoming,summary=receipts.read(reader,scope,dealers,api)
    payments,payment_summary=read_payments(reader,scope,dealers,api)
    # Re-read incoming evidence after the Payment read so late incoming edits
    # cannot be paired with an earlier receipt version without detection.
    # Compare the original raw headers and complete ledger multiset in read().
    repeated,s2=receipts.read(reader,scope,dealers,api)
    if incoming!=repeated or summary!=s2:
        raise api.ConnectorError('Receipt evidence changed across the reversal read; no data applied.')
    p2,ps2=read_payments(reader,scope,dealers,api)
    if payments!=p2 or payment_summary!=ps2:
        raise api.ConnectorError('Payment evidence changed across the final Receipt read; no data applied.')
    for v in payments.values():
        v['dealer_context']={r['ledger_guid']:dict(name=dealers[r['ledger_guid']]['name'],parent=dealers[r['ledger_guid']]['parent']) for r in v['rows']}
    matched,reversal_summary=match(incoming,payments,api,cfg=scope,collect_reviews=True)
    gross=summary['dealer_receipts']
    summary.update(payment_summary,**reversal_summary,gross_dealer_receipts=gross)
    summary['dealer_receipts']=gross-summary['reversal_amount']
    incoming.update(matched)
    return incoming,summary
