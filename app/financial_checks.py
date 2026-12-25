"""Company-specific confirmed exclusions and local checks of dashboard evidence."""
from collections import Counter
from decimal import Decimal
import re

COMPANY = '1ce5c26c-322d-475d-a0e6-3c5346324003'
# Owner-confirmed exclusions in December run 126. Names alone never qualify.
CONFIRMED = {
    ('577','2026-12-15',100000000): 'Blessy Seeds & Pesticides, Nandikotkur',
    ('584','2026-12-17',4365900): 'Darshankumar Jagdishbhai Patel,Berna,Himatnagar',
    ('510','2026-12-04',300000000): 'Jagar Farmers Producer Company Ltd',
    ('559','2026-12-12',66751700): 'Booster Plant Genetics Pvt Ltd',
    ('570','2026-12-14',40000000): 'Tukaram Laxman Popalghat',
    ('574','2026-12-15',750000000): 'Jagar Farmers Producer Company Ltd',
}


# Verified from the saved review of the owner-confirmed voucher.
CONFIRMED_DEBITS = {
    ('574', '2026-12-15', 750000000): (450000000, (100000000, 200000000)),
}


# Confirmed against the 19 December offline review. Exact split required.
DECISIONS = [["2","2026-04-02",588878300,"Bhumi Traders,Keshod,Junagadh",110000000,[200000,488300,1460000,3705000,4845000,6000000,10000000,12180000,20000000,30000000,50000000,50000000,50000000,100000000,140000000],"vendor_payment"],
["4","2026-04-04",314769100,"Bhumi Traders,Keshod,Junagadh",80000000,[736000,967600,1000000,1749700,2910000,3000000,6277700,8200000,9985000,12960000,26090600,29290000,31602500,100000000],"vendor_payment"],
["8","2026-04-06",360683100,"Bhumi Traders,Keshod,Junagadh",50000000,[30000,12960000,26090600,31602500,40000000,200000000],"vendor_payment"],
["10","2026-04-08",210805000,"Bhumi Traders,Keshod,Junagadh",50000000,[1090000,16565000,27020000,34540000,40000000,41590000],"vendor_payment"],
["41","2026-04-28",15700000,"Shri Sai Krishi Kendra, Patkul, Solapur",15700000,[],"cheque_return"],
["153","2026-06-13",26180000,"Sri Trishakti Agro Agencies, Ranebennur",20000000,[1180000,5000000],"vendor_payment"],
["207","2026-07-06",270579500,"Bhumi Traders,Keshod,Junagadh",50000000,[200000,1872600,2110000,7988300,8408600,200000000],"vendor_payment"],
["218","2026-07-10",17200000,"Jakir Agro Agencies,Bagalkote",17200000,[],"cheque_return"],
["219","2026-07-10",7960000,"Sri Shiva Kumar Agro Center, Dhavangiri",7960000,[],"cheque_return"],
["239","2026-07-24",920000000,"Karnavati Seeds Pvt.Ltd.,Ahmedabad",920000000,[],"vendor_payment"],
["293","2026-08-22",70800,"Direct Deposite in Bank",70800,[],"bank_adjustment"],
["334","2026-09-21",20000000,"Kartavya Agritech Pvt.Ltd.,Ahmedabad",20000000,[],"vendor_payment"],
["338","2026-09-25",79847700,"Devesh Khad Beej Bhandar,Gopalgarh,Karauli",4913900,[1102800,1492000,2080700,2231000,2233100,2800000,2812800,3000000,7181400,20000000,30000000],"vendor_payment"]]
def confirmed_decision(company,v):
    if company!=COMPANY or v.get('family')!='payment' or v.get('inactive'):return None
    key=(str(v.get('number')),v.get('date'),v.get('cash_bank_net'))
    for num,day,total,name,debit,others,decision in DECISIONS:
        if key!=(num,day,total):continue
        lines=v.get('entry_evidence',[])
        if len(lines)!=2+len(others) or not confirmed_legs(v,name,(debit,tuple(others))):return None
        memo=v.get('narration') or ''
        if decision=='cheque_return':
            if not re.match(r'^\s*REJECT\s*:\s*[0-9]{1,20}\s*:',memo,re.I):return None
            if num!='218' and 'insufficient' not in memo.lower():return None
        elif re.search(r'reject|dishonou?r|bounc|return|insufficient|revers|refund',memo,re.I):return None
        return decision

def outgoing(company, voucher, reason):
    decision=confirmed_decision(company,voucher)
    if decision and (reason!='unlinked_bank_return' or decision=='cheque_return'):return decision
    if reason == 'unlinked_bank_return':
        return reason
    if reason == 'vendor_payment':
        reason = 'unclassified_outgoing'
    if company != COMPANY or voucher.get('family') != 'payment' or voucher.get('inactive'):
        return reason
    text = voucher.get('narration') or ''
    if re.search(r'reject|dishonou?r|bounc|return|insufficient|revers|refund', text, re.I):
        return reason
    amount = voucher['cash_bank_net']
    key = (str(voucher['number']), voucher['date'], amount)
    name = CONFIRMED.get(key)
    if not name:
        return reason
    return 'vendor_payment' if confirmed_legs(voucher, name, CONFIRMED_DEBITS.get(key)) else reason


def confirmed_legs(voucher, name, confirmed_split=None):
    # A payment may split the same vendor debit or use multiple bank credits.
    lines = voucher.get('entry_evidence', [])
    if any(voucher.get('source_flags', {}).values()):
        return False
    dealers = [x for x in lines if x['dealer'] and not x['cash_bank']]
    banks = [x for x in lines if x['cash_bank'] and not x['dealer']]
    other = [x for x in lines if not x['dealer'] and not x['cash_bank']]
    if not dealers or not banks or len(dealers)+len(banks)+len(other) != len(lines):
        return False
    party = dealers[0]['ledger_guid']
    if not party or any(x['ledger_guid'] != party or x['ledger_name'] != name
                        or x['amount'] >= 0 for x in dealers):
        return False
    if any(not x['ledger_guid'] or x['ledger_guid']==party or x['amount']<=0 for x in banks):
        return False
    vendor_debit = -sum(x['amount'] for x in dealers)
    if confirmed_split is not None:
        if any(not x['ledger_guid'] or x['amount'] >= 0 for x in other):
            return False
        amounts = tuple(sorted(-x['amount'] for x in other))
        if (vendor_debit, amounts) != confirmed_split:
            return False
    elif other:
        return False
    total_debit = vendor_debit - sum(x['amount'] for x in other)
    return sum(x['amount'] for x in banks) == voucher['cash_bank_net'] == total_debit


def products(report):
    fields = ('supply','returns','ipt_in','ipt_out','net')
    names = {p['id']:p['name'] for p in report['products']}
    totals = {}
    differences = []
    for row in report['rows']:
        pid = row['product']
        values = totals.setdefault(pid, Counter())
        for field in fields:
            amount = Decimal(row[field])
            detail = sum(Decimal(d[field]) for d in row['dealers'])
            values[field] += amount
            if detail != amount:
                differences.append(dict(product=pid, hq=row['hq'], field=field,
                                        difference=str(amount-detail)))
    items = []
    for pid, values in totals.items():
        calculated = values['supply'] - values['returns'] + values['ipt_in'] - values['ipt_out']
        items.append(dict(product=pid, name=names[pid], net_difference=str(calculated-values['net']),
                          **{key:str(values[key]) for key in fields}))
    return dict(direct_groups=report.get('direct_groups',[]),source_id=report['source_id'], unit='packets', products=items, excluded_bulk=report.get('excluded_bulk',[]),
                dealer_hq_differences=differences, unallocated=report['unallocated_parties'],
                unmapped=report['unmapped_count'], issues=report['issue_count'],
                issue_counts=report.get('issue_counts',{}),unallocated_names=report.get('unallocated_names',[]),
                mapping_review=report.get('unmapped',[]),basis='Saved mapped dealer lines compared with HQ totals')


def cutoff(row, end, carried=False):
    if (row.get('current_balance_date') != end or (not carried and
            (row.get('financial_as_of') != end or row.get('coverage_end','') < end)) or row.get('control') is not None
            or row.get('reconstructed_outstanding') is None or row.get('current_balance') is None):
        return
    difference = row['reconstructed_outstanding'] - row['current_balance']
    row.update(total_outstanding=row['current_balance'], control_source='dated_dealer_balance',
               review_difference=difference, directory_cutoff_match=difference == 0)
    if difference:
        row['issues'].append('directory_balance_difference')


def confirmed_review_months(db,cfg):
    """Find historical review items newly resolved by exact owner decisions.
    Read only lightweight staged voucher evidence; never schedule a full export.
    """
    import json
    if cfg.get('verified_guid')!=COMPANY:return []
    months=[]
    for month in sorted({x[1][:7] for x in DECISIONS}):
        source=db.execute('SELECT run_id,scope,calculation_status FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(COMPANY,month)).fetchone()
        if not source or source['calculation_status']!='review':continue
        scope=json.loads(source['scope'])
        if scope.get('dealer_group')!=cfg['dealer_group'] or not cfg['from_date']<=scope.get('from_date','')<=scope.get('to_date','')<=cfg['to_date']:continue
        matches=[]
        for row in db.execute('SELECT evidence FROM tally_payment_review_items WHERE company=? AND month=? AND run_id=?',(COMPANY,month,source['run_id'])):
            evidence=json.loads(row['evidence'])
            v=evidence.get('voucher',{})
            if evidence.get('root')==cfg['dealer_group'] and evidence.get('company')==COMPANY and confirmed_decision(COMPANY,v):
                matches.append((v['number'],v['date'],v['cash_bank_net']))
        if matches and len(matches)==len(set(matches)):months.append(month)
    return months
