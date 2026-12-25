"""Reporting only. Never mutate Tally or the saved voucher membership."""
COMPANY='1ce5c26c-322d-475d-a0e6-3c5346324003'
HOLD=COMPANY+'-00000236'

def held(company,ledger):
    return company==COMPANY and ledger==HOLD

def report(vouchers,month):
    rows=[]
    if vouchers is None:return None
    for key,v in vouchers.items():
        if v.get('inactive') or any(v.get('source_flags',{}).values()) or v['date'][:7]!=month:continue
        amount=sum(e['amount'] for e in v['rows'] if e['ledger_guid']==HOLD and e['category']=='receipt' and e['amount']>0)
        if amount:rows.append(dict(date=v['date'],number=str(v['number']),amount=amount))
    rows.sort(key=lambda r:(r['date'],r['number']))
    return dict(rows=rows,total=sum(r['amount'] for r in rows))
