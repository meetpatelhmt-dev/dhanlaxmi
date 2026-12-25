"""Read-only ageing policies for old invoice references and verified cancellations."""
import json,re
from ageing_bank_pairs import signature,raw_match
from app_collections import leg

def genuine_receipt(db,cfg,party,e,raw):
    if e['voucher_type']!='Receipt' or e['invoice'] or e['amount']>=0:return False
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tally_vouchers'").fetchone():return False
    row=db.execute("SELECT payload FROM tally_vouchers WHERE company=? AND guid=? AND active=1",(cfg['verified_guid'],e['guid'])).fetchone()
    if not row:return False
    v=json.loads(row[0])
    a=leg(v,1)
    if v.get('family')!='receipt' or v.get('kind')!='Receipt' or not a or a[0]!=party or a[2]!=-e['amount']:return False
    if len(raw_match(raw,signature(v),e['amount']))!=1:return False
    # Do not use this fallback when the evidence contains a possible return.
    # An unrelated outward payment can be resolved separately; never guess.
    if any(x['voucher_type']=='Payment' and x['amount']>0 for x in raw):return False
    if any(x['amount']>0 and not x['invoice'] and x['voucher_type'] not in ('Receipt','Debit Note') for x in raw):return False
    return True

def previous_fy(name,start):
    m=re.fullmatch(r'[A-Z]{2,8}/(\d{2})-(\d{2})/\d+',str(name or '').strip(),re.I)
    if not m or not start.endswith('-04-01'):return False
    y=int(start[:4]); end=2000+int(m[2])
    return 2000+int(m[1])+1==end and end<=y

def old_receipts(db,cfg,party,ev,raw,details,receipts):
    if not ev['complete'] or not ev['coverage_start'].endswith('-04-01'):return
    for e in raw:
        if e['voucher_type']!='Receipt' or len(e['allocations'])!=1:continue
        a=e['allocations'][0]
        if a['kind']!='New Ref' or a['amount']!=e['amount'] or not previous_fy(a.get('name'),ev['coverage_start']):continue
        if e['date']<ev['coverage_start'] or e['amount']>=0 or e['voucher_type']!='Receipt':continue
        name=str(a['name']).strip().casefold()
        if any(p['amount']>0 and (str(p.get('name','')).strip().casefold()==name or (a.get('id') and a['id']==p.get('id'))) for x in raw for p in x['allocations']):continue
        es=[x for x in ev['events'] if x['voucher_id']==e['guid']]
        if len(es)!=1:continue
        c=es[0]
        if c['kind']!='credit' or c['amount']!=-e['amount'] or c.get('allocations'):continue
        if not genuine_receipt(db,cfg,party,e,raw):continue
        receipts[c['id']]=dict(number=str(e['number']),category='Receipt (prior FY reference)')

def kuldevi_cancellation(db,cfg,party,ev,raw,r,receipts):
    from financial_checks import COMPANY
    if cfg['verified_guid']!=COMPANY or party!=COMPANY+'-000050f1' or not ev['complete'] or r['difference']!=0:return None
    if r['as_of']<'2026-07-08':return None
    sr,pay=COMPANY+'-00022b1c',COMPANY+'-00023403'
    amount=15767500
    matches=[x for x in raw if x['guid']==sr and x['revision']=='347510' and x['date']=='2026-06-04' and x['number']=='GJ/SRN/26-27/0043' and x['voucher_type']=='Gujarat-Sales Return' and x['invoice'] and x['amount']==-amount]
    reversals=[x for x in raw if x['guid']==pay and x['revision']=='352322' and x['date']=='2026-07-08' and str(x['number'])=='2' and x['voucher_type']=='Debit Note' and not x['invoice'] and x['amount']==amount]
    if len(matches)!=1 or len(reversals)!=1:return None
    if reversals[0]['allocations']!=[dict(amount=amount,date='2026-07-08',id='41245',kind='New Ref',name='2')]:return None
    cs=[e for e in ev['events'] if e['voucher_id']==sr]
    ds=[e for e in ev['events'] if e['voucher_id']==pay]
    if len(cs)!=4 or len(ds)!=1 or ds[0]['kind']!='debit' or ds[0]['amount']!=amount or ds[0].get('bill_date'):return None
    if any(c['kind']!='credit' for c in cs) or sum(c['amount'] for c in cs)!=amount:return None
    restore=0;rem=[]
    for c in cs:
        links=c.get('allocations',[])
        if any(x['bill_id']!='opening' for x in links):return None
        opening=sum(x['amount'] for x in links)
        left=c['amount']-opening
        actual=[x for x in r['credit_sources'] if x['id']==c['id']]
        if (left and (len(actual)!=1 or actual[0]['remaining_paise']!=left)) or (not left and actual):return None
        if any(x.get('credit_id')==c['id'] and x['date']<=r['as_of'] for x in ev['events']):return None
        restore+=opening;rem+=actual
    if restore!=8291000 or sum(x['remaining_paise'] for x in rem)!=7476500:return None
    b=next((x for x in r['bills'] if x['id']==ds[0]['id']),None)
    ob=next((x for x in r['bills'] if x['id']=='opening'),None)
    if not b or b['remaining']!=amount or b['bill_date'] or (ob and ob['bill_date']):return None
    if (ob['remaining'] if ob else 0)+restore>ev['opening_balance']:return None
    # Only redirect credits whose exact raw reference targets the cancelled DN.
    # Retain any other unexplained credit for review.
    for e in raw:
        if e['date']>r['as_of'] or e['guid'] in (sr,pay):continue
        parts=[a for a in e['allocations'] if a.get('id')=='41245' and a.get('name')=='2' and a['kind']=='Agst Ref' and a['amount']<0]
        if len(parts)!=1:continue
        a=parts[0]
        candidates=[x for x in ev['events'] if x['voucher_id']==e['guid'] and x['kind']=='credit' and x['amount']==-a['amount'] and not x.get('allocations')]
        if len(candidates)!=1:continue
        if e['voucher_type']=='Receipt':
            if not genuine_receipt(db,cfg,party,e,raw):continue
            category='Receipt (cancelled debit note)'
        elif e['invoice'] and e['voucher_type']=='Gujarat-Sales Return' and len(e['allocations'])==1:
            category='Sales Return (cancelled debit note)'
        else:continue
        receipts[candidates[0]['id']]=dict(number=str(e['number']),category=category)
    # Restore the exact previous opening and remove only the two matched legs.
    if not ob:
        ob=dict(id='opening',reference='Undated opening balance',bill_date=None,original=ev['opening_balance'],remaining=0,days=None,selected=False)
        r['bills'].append(ob)
    ob['remaining']+=restore
    r['bills'].remove(b)
    for c in rem:
        r['credit_sources'].remove(c)
        receipts.pop(c['id'],None)
    r['unapplied_credit']-=amount-restore
    r['unknown']=sum(x['remaining'] for x in r['bills'] if not x['bill_date'])
    r['issues']=[x for x in r['issues'] if not (x=='unknown_bill_dates' and not r['unknown']) and not (x=='unallocated_credits' and not r['unapplied_credit'])]
    assert sum(x['remaining'] for x in r['bills'])-r['unapplied_credit']==r['outstanding']
    return dict(sales_return=matches[0]['number'],debit_note='2',amount=amount,restored_opening=restore)

