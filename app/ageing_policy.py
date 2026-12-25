"""Read-only ageing projection. Explicit settlements have priority."""
import json
from collections import defaultdict
from tally_errors import ConnectorError

def credit_kind(event,part):
    # A new credit reference creates a credit, not a settlement against a bill.
    # allocate() sees only its residual after all explicit links and reversals.
    import re
    typ=' '.join(str(event.get('voucher_type','')).casefold().split())
    on_account=(part['kind']=='On Account' and not part.get('date') and
                str(part.get('name') or '').strip().casefold() in
                ('','on account','unreferenced non-bill-wise movement'))
    if typ=='receipt' and on_account:return 'Receipt'
    if not on_account and part['kind']!='New Ref':return None
    if typ=='credit note':return 'Credit Note'
    if re.fullmatch(r'(?:(?:gujarat|rajasthan|maharashtra|co marketing|ts & ap)(?:\s*-\s*|\s+))?sales return(?: invoice)?',typ):
        return 'Sales Return'
    return None


# Owner-confirmed bounced receipts, anchored to exact saved identities.
BOUNCES={
 '00006665':('000250d8','2129','2026-10-29',294350000),
 '00003913':('00025638','2624','2026-12-05',53864200),
 # Nirupama awaits a credit note. Do not infer a bounce.
}

def confirmed_pair(db,cfg,party,ev,periods,review=None):
    from financial_checks import COMPANY
    if cfg.get('verified_guid')!=COMPANY:return None
    guid=party['guid']
    if not guid.startswith(COMPANY+'-'):return None
    rec=BOUNCES.get(guid[len(COMPANY)+1:])
    if not rec:return None
    suffix,number,day,amount=rec
    rid=COMPANY+'-'+suffix
    raw=[e for p in periods for e in p['events']]
    audit=review if review is not None else {}
    audit.update(receipt=number,date=day,paise=amount,status='Receipt identity or amount mismatch')
    def total(e):return sum(a['amount'] for a in e['allocations'])
    audit['receipt_components']=[dict(number=e['number'],date=e['date'],voucher_type=e['voucher_type'],total=total(e),parts=[dict(amount=a['amount'],reference=a.get('name')) for a in e['allocations']]) for e in raw if e['guid']==rid]
    receipts=[e for e in raw if e['guid']==rid and str(e['number'])==number and e['date']==day and e['voucher_type'].strip().casefold()=='receipt' and total(e)==-amount]
    component=False
    if not receipts and suffix=='000250d8':
        receipts=[e for e in raw if e['guid']==rid and str(e['number'])==number and e['date']==day and e['voucher_type'].strip().casefold()=='receipt' and sum(1 for a in e['allocations'] if a['amount']==-amount and a.get('kind')=='Agst Ref' and str(a.get('name'))=='248')==1]
        component=bool(receipts)
    if len(receipts)!=1:return None
    receipt=receipts[0]
    # Receipt 2129 is a later allocation entry. Preserve the separate 98,500.
    july_link=False
    if component:
        parts=receipt['allocations']
        july_link=(len(parts)==3 and total(receipt)==-9850000 and
            {(str(a.get('name')),a['amount']) for a in parts}==
            {('1289',amount),('248',-amount),('RJ/25-26/215',-9850000)} and
            any(str(a.get('name'))=='248' and a.get('date')=='2026-07-31' for a in parts))
        audit['july_reference_verified']=july_link
        if not july_link:
            audit['status']='Split receipt reference changed'
            return None
    audit['status']='No unique eligible reversal'
    candidates=[]
    audit['debits']=[]
    for e in raw:
        if total(e)!=amount or e['guid']==rid:continue
        # Master IDs only break same-day ties. A later posting may have
        # been entered before the original receipt was backdated.
        later=(e['date'],int(e['master_id']))>(day,int(receipt['master_id']))
        refs={str(a.get('name','')).strip() for a in e['allocations'] if a.get('kind')=='Agst Ref'}
        typ=' '.join(e['voucher_type'].casefold().split())
        linked=number in refs
        same_day_return=(suffix=='00025638' and str(e['number'])=='537' and e['date']==day and typ=='payment')
        eligible=(later or same_day_return) and not e['invoice'] and (typ=='payment' or (linked and typ in ('journal','cheque return','cheque bounce')))
        if component:
            eligible=(july_link and not e['invoice'] and typ=='payment' and
                      e['date']=='2026-07-31' and str(e['number'])=='248')
        audit['debits'].append(dict(number=str(e['number']),date=e['date'],voucher_type=typ,later=later,invoice=e['invoice'],eligible=eligible,receipt_reference=linked))
        if eligible:candidates.append(e)
    if len(candidates)!=1:return None
    payment=candidates[0]
    def legs_for(g):return [e for e in ev['events'] if e['id'].startswith(g+':')]
    credits,debits=legs_for(rid),legs_for(payment['guid'])
    if component:
        debits=[e for e in debits if e['kind']=='debit' and e['amount']==amount and not e.get('bill_date')]
        # Sequence numbers span the entire posting day. The exact raw split above identifies one credit of this size.
        credits=[e for e in credits if e['kind']=='credit' and e['amount']==amount and e['date']==day]
    audit['status']='Split or missing normalized entries'
    if len(credits)!=1 or len(debits)!=1:return None
    c,d=credits[0],debits[0]
    audit['status']='Already allocated, dated or amount mismatch'
    if c.get('allocations') or c['kind']!='credit' or d['kind']!='debit' or c['amount']!=amount or d['amount']!=amount or d.get('bill_date'):return None
    audit['status']='Candidate requires both intact residuals'
    return dict(credit=c['id'],debit=d['id'],amount=amount,receipt=number,payment=str(payment['number']),date=payment['date'],owner_confirmed=True)

def eligible(db,cfg,party,source,ev,raw,info=None,pairs=None,result=None,projection_date=None):
    from ageing_integration import digest,normalize
    import ageing_incremental as inc
    record=None
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ageing_incremental_checks'").fetchone():
        record=db.execute("""SELECT payload,digest FROM ageing_incremental_checks
            WHERE company=? AND root=? AND party=? AND source_id=? AND source_digest=?
            ORDER BY id DESC LIMIT 1""",(cfg['verified_guid'],cfg['dealer_group'],party['guid'],source['id'],source['digest'])).fetchone()
    periods=None
    if record:
        proof=json.loads(record['payload'])
        if digest(proof)!=record['digest']:return None
        periods=proof.get('periods')
    if not periods and raw:
        periods,_=inc.saved_periods({'payload':json.dumps(dict(evidence=ev,raw=raw))},party)
    if not periods or digest(periods)!=ev['source_version']:return None
    for legacy in (False,True):
        receipts={};details={}
        rebuilt=normalize(cfg['verified_guid'],party['guid'],periods,legacy=legacy,receipt_map=receipts,credit_info=details)['evidence']
        if rebuilt==ev:
            if info is not None:info.update(details)
            if pairs is not None:
                review={}
                pair=confirmed_pair(db,cfg,party,ev,periods,review)
                if review and info is not None:info['bounce_review']=review
                if pair:pairs.append(pair)
                from ageing_bank_pairs import pairs as bank_pairs
                for candidate in bank_pairs(db,cfg,party,ev,periods):
                    if not any(p['debit']==candidate['debit'] or (p.get('credit') and p.get('credit')==candidate.get('credit')) for p in pairs):
                        pairs.append(candidate)
            if result is not None and info is not None:
                from ageing_bank_pairs import payment_only_debit,self_referenced_invoices
                info['self_referenced_invoices']=self_referenced_invoices(ev,periods,result,projection_date or result['as_of'])
                info['payment_only_debit']=payment_only_debit(ev,periods,result)
            if result is not None and info is not None:
                from ageing_credit_policy import old_receipts,kuldevi_cancellation
                raw_events=[e for period in periods for e in period['events']]
                old_receipts(db,cfg,party['guid'],ev,raw_events,details,receipts)
                correction=kuldevi_cancellation(db,cfg,party['guid'],ev,raw_events,result,receipts)
                if correction:info['sales_return_cancellation']=correction
                from ageing_adjustments import adjust
                from copy import deepcopy
                trial=deepcopy(result)
                info['adjustments']=adjust(db,cfg,party['guid'],ev,raw_events,trial,receipts,projection_date or result['as_of'])
                result.update(trial)
            return receipts
    return None

def early_gap(ev,report_dates,cut):
    missing=[d for d in report_dates if d<=cut and d not in ev['controls']]
    if not missing or ev['opening_balance']!=0 or not ev['coverage_start'].endswith('-04-01'):return False
    first=min((e['date'] for e in ev['events'] if e['date']<=cut),default=None)
    return bool(first and max(missing)<first and cut in ev['controls'] and
                all(v==0 for d,v in ev['controls'].items() if d<first))

def allocate(r,ev,receipts,pairs=(),trace=None):
    # Work on the residual copy after all explicit links and reversals.
    posting={e['id']:e['date'] for e in ev['events']}
    links=[]
    outstanding=r['outstanding']
    bills=r['bills']
    cancelled=[]
    for pair in pairs:
        # Both original amounts must still exist, in full, at the chosen cutoff.
        bs=[b for b in bills if b['id']==pair['debit'] and b['remaining']==pair['amount'] and not b['bill_date']]
        if pair.get('restore_opening'):
            if len(bs)!=1 or any(c['id'] in pair['credits'] for c in r['credit_sources']):continue
            original=ev.get('opening_balance',0)
            opening=next((b for b in bills if b['id']=='opening'),None)
            if (opening and opening['bill_date']) or (opening['remaining'] if opening else 0)+pair['amount']>original:continue
            if not opening:
                opening=dict(id='opening',reference='Undated opening balance',bill_date=None,original=original,remaining=0,days=None,selected=False)
                bills.append(opening)
            bs[0]['remaining']=0;opening['remaining']+=pair['amount']
            cancelled.append(pair)
            continue
        cs=[c for c in r['credit_sources'] if c['id']==pair['credit'] and c['remaining_paise']==pair['amount']]
        if len(bs)!=1 or len(cs)!=1:continue
        bs[0]['remaining']=0;cs[0]['remaining_paise']=0
        r['unapplied_credit']-=pair['amount']
        cancelled.append(pair)
    blocked=any(b['remaining'] and b['id']!='opening' and not b['bill_date'] for b in bills)
    grouped=defaultdict(list)
    for b in bills:
        if not b['remaining']:continue
        grouped['' if b['id']=='opening' else b['bill_date']].append(b)
    paid=0
    for c in sorted(r['credit_sources'],key=lambda x:(posting.get(x['id'],''),x['id'])):
        if blocked or c['id'] not in receipts:continue
        when=posting[c['id']]
        for date,group in sorted(grouped.items()):
            if not c['remaining_paise'] or date>when:break
            due=[b for b in group if b['remaining'] and (b['id']=='opening' or posting[b['id']]<=when)]
            total=sum(b['remaining'] for b in due)
            if not total:continue
            amount=min(total,c['remaining_paise'])
            # Equal-date bills share proportionally. Assign spare paise deterministically.
            parts=[divmod(amount*b['remaining'],total) for b in due]
            extra=amount-sum(x[0] for x in parts)
            winners=set(sorted(range(len(due)),key=lambda i:(-parts[i][1],due[i]['id']))[:extra])
            for i,b in enumerate(due):
                n=parts[i][0]+int(i in winners)
                if not n:continue
                b['remaining']-=n
                c['remaining_paise']-=n
                if trace is not None:trace.append((c['id'],b['id'],n))
                paid+=n
                links.append(dict(receipt=receipts[c['id']]['number'],category=receipts[c['id']]['category'],date=when,bill=b.get('reference',b['id']),amount=n))
    if paid or cancelled:
        r['bills']=[b for b in bills if b['remaining']]
        r['credit_sources']=[c for c in r['credit_sources'] if c['remaining_paise']]
        r['unapplied_credit']-=paid
        r['unknown']=sum(b['remaining'] for b in bills if not b['bill_date'])
        r['issues']=[x for x in r['issues'] if not (x=='unallocated_credits' and not r['unapplied_credit']) and not (x=='unknown_bill_dates' and not r['unknown'])]
        r['issues'].append('app_allocated_credit')
        r['gross_range_amount']=sum(b['remaining'] for b in bills if b.get('selected'))
        if (sum(b['remaining'] for b in bills)-r['unapplied_credit']!=outstanding or
            sum(c['remaining_paise'] for c in r['credit_sources'])!=r['unapplied_credit']):
            raise ConnectorError('Ageing allocation failed to preserve dealer balance.')
    return dict(reason='opening_then_oldest' if paid else 'confirmed_bounce_pair' if cancelled else 'undated_debit_or_possible_return' if blocked else 'no_eligible_debt_or_credit',applied=paid,links=links,confirmed_bounces=cancelled)

