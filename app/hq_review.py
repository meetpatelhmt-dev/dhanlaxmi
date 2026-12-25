"""Private operator diagnostic. No writes or Tally transport."""
import json
import re
from collections import Counter
from receipt_stream import Document

def branch(parent,groups):
    seen=set()
    while parent and parent not in seen:
        seen.add(parent)
        label=re.sub('[^a-z]','',parent.lower())
        for alias,key in [('surendranagar','Surendranagar'),('ballari','Ballari'),('bellary','Ballari')]:
            if alias in label:
                return key
        parent=groups.get(parent)
    return None

def compare(db,cfg):
    import actual_refresh
    from app_collections import daily_projection,daily_totals
    from collection_planning import state
    company=cfg['verified_guid']
    month='2026-12'
    row=db.execute("SELECT rowid,run_id,scope,calculation_status FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1",(company,month)).fetchone()
    if not row:
        return dict(status='December source missing')
    rid,run,raw,status=row
    scope=json.loads(raw)
    if scope['dealer_group']!=cfg['dealer_group'] or scope['verified_guid']!=company:
        raise ValueError('Source scope changed')
    groups=dict(db.execute('SELECT name,parent FROM tally_groups WHERE company=? AND active=1',(company,)))
    dealers=[dict(r) for r in db.execute('SELECT guid,name,parent,active,balance FROM tally_ledgers WHERE company=? AND dealer=1 AND active=1',(company,))]
    names={d['guid']:d for d in dealers}
    hq={g:branch(d['parent'],groups) for g,d in names.items()}
    expected={'Surendranagar':120500000,'Ballari':20000000}
    result={key:dict(active_dealers=list(hq.values()).count(key),receipts=[],reference_paise=amount) for key,amount in expected.items()}
    candidates=[]
    with db.blobopen('collection_sources','payload',rid,readonly=True) as blob:
        for guid,v in Document(blob).monthly_entries():
            if v.get('family') not in ('receipt','payment'):continue
            for x in v.get('entry_evidence',[]):
                if x.get('cash_bank'):continue
                g=x.get('ledger_guid')
                item=dict(voucher=guid,date=v['date'],number=v['number'],family=v['family'],party=x.get('ledger_name'),
                          ledger=g,current_parent=names.get(g,{}).get('parent'),dealer_at_source=x.get('dealer'),
                          amount_paise=x['amount'],inactive=bool(v.get('inactive') or any(v.get('source_flags',{}).values())))
                if hq.get(g):
                    result[hq[g]]['receipts'].append(item)
                if abs(x['amount']) in (20000000,30000000):
                    candidates.append(item)
    planning=state(db,company,month)
    projection=daily_projection(db,cfg,dict(month=month,dealers=dealers,planning=planning,
                         collection_source=dict(run_id=run,calculation_status=status)))
    accepted=actual_refresh.accepted(db,company,month)
    totals=daily_totals(dealers,accepted) if accepted is not None else None
    current=projection['parties'] if projection else totals if status=='ready' and planning['state']=='open' else None
    for key,report in result.items():
        for label,data in [('accepted',totals),('current_open_month',current)]:
            if data is None or not report['active_dealers']:continue
            sums=Counter()
            for g,t in data.items():
                if hq.get(g)==key:
                    for k in ('gross_receipts','returned_amount','net_collections'):sums[k]+=t[k]
            report[label+'_paise']=dict(sums)
            if label=='current_open_month':
                report['reference_minus_net_paise']=expected[key]-sums['net_collections']
    return dict(run=run,through=scope['to_date'],status=status,planning=planning['state'],groups=result,
                amount_candidates=candidates,basis='Current active HQ ancestry. Reference figures supplied by owner, verify same cutoff. Raw payment and receipt lines are evidence only. Amount alone cannot assign a voucher.')

