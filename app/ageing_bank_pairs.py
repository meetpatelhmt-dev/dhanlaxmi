"""Ageing-only matching of verified bank reversals. Never alters Tally or collections."""
import json
from collections import defaultdict
from app_collections import leg, pair_history
from pathlib import Path
from functools import lru_cache

# Evidence from the offline 52-dealer review. Exact vouchers and revisions only.
# Normal future returns use the already-published receipt/reversal proof.
@lru_cache(maxsize=1)
def saved_matches():
    return json.loads(Path(__file__).with_name('ageing_bank_matches.json').read_text(encoding='utf-8'))

def signature(v):
    return dict(guid=v['guid'],revision=str(v['alter_id']),date=v['date'],
                number=str(v['number']),kind=v['kind'])

def bank_proof(receipt,payment,*,confirmed_short=False):
    if receipt.get('family')!='receipt' or payment.get('family')!='payment':
        return None
    if receipt.get('kind')!='Receipt' or payment.get('kind')!='Payment':
        return None
    a,b=leg(receipt,1),leg(payment,-1)
    if not a or a!=b or receipt['date']>payment['date']:return None
    if not confirmed_short and pair_history({receipt['guid']:receipt,payment['guid']:payment})!={payment['guid']:receipt['guid']}:
        return None
    return dict(party=a[0],amount=a[2],receipt=signature(receipt),payment=signature(payment),
                proof='owner_confirmed_bank_reference' if confirmed_short else 'unique_bank_cheque_reference')

def raw_match(raw,ref,amount):
    return [e for e in raw if e['guid']==ref['guid'] and str(e['revision'])==ref['revision']
            and e['date']==ref['date'] and str(e['number'])==ref['number']
            and e['voucher_type']==ref['kind'] and not e['invoice'] and e['amount']==amount
            and sum(a['amount'] for a in e['allocations'])==amount]

def pair_from_proof(party,ev,raw,proof):
    if proof['party']!=party or proof['amount']<=0:return None
    a=proof['amount'];rec,pay=proof['receipt'],proof['payment']
    if rec['date']>pay['date'] or rec['guid']==pay['guid']:return None
    if len(raw_match(raw,rec,-a))!=1 or len(raw_match(raw,pay,a))!=1:return None
    cs=[e for e in ev['events'] if e['voucher_id']==rec['guid']]
    ds=[e for e in ev['events'] if e['voucher_id']==pay['guid']]
    if len(ds)!=1:return None
    d=ds[0]
    if d['kind']!='debit' or d['amount']!=a or d.get('bill_date'):return None
    base=dict(debit=d['id'],amount=a,receipt=rec['number'],payment=pay['number'],date=pay['date'],
              bank_proof=proof['proof'])
    if len(cs)==1 and cs[0]['kind']=='credit' and cs[0]['amount']==a and not cs[0].get('allocations'):
        return dict(base,credit=cs[0]['id'])
    # An exact return of a receipt fully allocated to the consolidated opening.
    # Restore the original opening residual instead of creating a new bill date.
    if ev['opening_balance']>0 and cs and all(c['kind']=='credit' and c.get('allocations')
          and sum(x['amount'] for x in c['allocations'])==c['amount']
          and all(x['bill_id']=='opening' for x in c['allocations']) for c in cs) and sum(c['amount'] for c in cs)==a:
        return dict(base,restore_opening=True,credits=[c['id'] for c in cs])
    return None

def pairs(db,cfg,party,ev,periods):
    raw=[e for p in periods for e in p['events']]
    if not raw:return []
    proofs=[p for p in saved_matches() if p['party']==party['guid']]
    # Only read specific saved payment IDs, never scan historical sources or Tally.
    # Published pairs already passed the unique chronology check over bank history.
    available=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tally_vouchers'").fetchone()
    for e in raw if available else ():
        if e['voucher_type']!='Payment' or e['amount']<=0:continue
        row=db.execute('SELECT payload FROM tally_vouchers WHERE company=? AND guid=? AND active=1',(cfg['verified_guid'],e['guid'])).fetchone()
        if not row:continue
        v=json.loads(row[0])
        if v.get('reversal_evidence')!='unique_chronological_party_bank_amount_cheque_history_v1':continue
        original=v.get('original_receipt')
        if not original or v.get('reversal_of')!=original.get('guid'):continue
        p=bank_proof(original,v)
        if p:proofs.append(p)
    out={}
    for p in proofs:
        item=pair_from_proof(party['guid'],ev,raw,p)
        if item:out[(p['receipt']['guid'],p['payment']['guid'])]=item
    # Never choose between competing pairs or consume a receipt twice.
    counts=defaultdict(int)
    for rec,pay in out:counts[rec]+=1;counts[pay]+=1
    return [p for (rec,pay),p in out.items() if counts[rec]==counts[pay]==1]

def payment_only_debit(ev,periods,r):
    # With a credit opening and exclusively outward payments, a positive
    # closing balance is an excess payment / debit balance, not a sales bill.
    # Do not infer purpose for mixed ledgers, credit receipts or journals.
    if not ev['complete'] or not ev['coverage_start'].endswith('-04-01') or ev['opening_balance']>=0:return 0
    events=[e for p in periods for e in p['events'] if e['date']<=r['as_of']]
    if not events or any(e['voucher_type']!='Payment' or e['invoice'] or e['amount']<=0 for e in events):return 0
    # Require the full period history through the financial cut and a reconciled ledger.
    if r['difference']!=0 or not r['control'] or r['control']<=0 or r['unapplied_credit']:return 0
    if ev['opening_balance']+sum(e['amount'] for e in events)!=r['outstanding']:return 0
    if any(b['bill_date'] or b['id']=='opening' for b in r['bills']):return 0
    return r['outstanding'] if sum(b['remaining'] for b in r['bills'])==r['outstanding'] else 0

def self_referenced_invoices(ev,periods,result,projection_date):
    """Recover a posted sales invoice date only from its exact own bill reference."""
    from datetime import date
    import re
    raw=[e for p in periods for e in p['events']]
    changed=[]
    for e in raw:
        if not e['invoice'] or e['amount']<=0 or e['date']>result['as_of']:
            continue
        if not re.fullmatch(r'(?:(?:gujarat|rajasthan|maharashtra|indore|ts & ap|co marketing)\s*[- ]\s*)?invoice',e['voucher_type'].casefold()):
            continue
        parts=e['allocations']
        if len(parts)!=1:continue
        a=parts[0]
        if (a['kind']!='Agst Ref' or a['name']!=str(e['number']) or a['date']!=e['date'] or a['amount']!=e['amount']):
            continue
        es=[x for x in ev['events'] if x['voucher_id']==e['guid']]
        if len(es)!=1:continue
        x=es[0]
        if x['kind']!='debit' or x.get('bill_date') or x['amount']!=e['amount']:continue
        bills=[b for b in result['bills'] if b['id']==x['id'] and b['bill_date'] is None and b['original']==x['amount']]
        if len(bills)!=1:continue
        bill=bills[0]
        days=(date.fromisoformat(projection_date)-date.fromisoformat(e['date'])).days
        if days<0:continue
        bill.update(bill_date=e['date'],days=days,selected=days>=result['min_days'] and (result['max_days'] is None or days<=result['max_days']))
        changed.append(dict(voucher=e['number'],date=e['date'],amount=bill['remaining']))
    if changed:
        result['unknown']=sum(b['remaining'] for b in result['bills'] if not b['bill_date'])
        if not result['unknown']:result['issues']=[i for i in result['issues'] if i!='unknown_bill_dates']
        result['gross_range_amount']=sum(b['remaining'] for b in result['bills'] if b.get('selected'))
    return changed
