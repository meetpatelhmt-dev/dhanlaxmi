"""Read-only comparison of accepted, indexed receipt publications."""
from bank_hold import COMPANY

def compare(db,cfg):
    if cfg.get("verified_guid")!=COMPANY or cfg.get("dealer_group")!="Sundry Debtors":
        return None
    args=(COMPANY,cfg["dealer_group"])
    if not db.execute("select 1 from sqlite_master where type='table' and name='sc16_receipts'").fetchone():
        return dict(status="No saved receipt index")
    # The historic comparison uses the pre-V45 dealer definition.
    sql="""SELECT r.run,sum(r.paise),sum(r.paise*r.dealer),
      exists(select 1 from collection_sync_checkpoints h where h.company=r.company
        and h.root=r.root and h.source_run=r.run)
      FROM sc16_receipts r JOIN collection_sources s ON r.run=s.run_id and s.company=r.company
      WHERE r.company=? AND r.root=? AND s.month='2026-10'
      AND r.day BETWEEN '2026-10-01' AND '2026-10-31'
      GROUP BY r.company,r.root,r.run ORDER BY r.run"""
    pubs=list(db.execute(sql,args))
    current=[r for r in pubs if r[3]]
    if len(current)!=1:return dict(status="October checkpoint missing or ambiguous")
    run,total,dealer,_=current[0]
    matches=[r for r in pubs if r[0]<run and r[1]==3772553500 and r[2]==3768053500]
    out=dict(current_run=run,register_paise=total,legacy_dealer_paise=dealer,
             difference_paise=3768053500-dealer,comparison="Historical dealer scope before V45",changes=[])
    def rows(n):
        return {g:dict(number=num,date=day,amount=amount,dealer=bool(d),revision=rev)
           for g,num,day,amount,d,rev in db.execute("""select guid,number,day,paise,dealer,revision
           from sc16_receipts where company=? and root=? and run=? and day between '2026-10-01' and '2026-10-31'""",(*args,n))}
    now=rows(run)
    outside=[dict(v,guid=g) for g,v in now.items() if not v['dealer']]
    out['outside_receipts']=outside
    expected={('1863','2026-10-05',3000000),('2060','2026-10-27',1500000),
              ('2128','2026-10-29',1000000),('2200','2026-10-31',700)}
    if (not matches and len(outside)==4 and total==3772553500 and dealer==3767052800 and
        {(str(v['number']),v['date'],v['amount']) for v in outside}==expected):
        out['status']='Historical reference omitted two outside receipts. No reclassification inferred.'
        out['reference_difference_receipts']=[v for v in outside if str(v['number']) in ('2128','2200')]
        out['earliest_matching_total_run']=next((p[0] for p in pubs if p[1:3]==(total,dealer)),None)
        return out
    if not matches:
        out.update(status="Reference publication unavailable. Amount matches are clues only",
            candidates=[dict(v,guid=g) for g,v in now.items() if v["amount"]==1000700])
        return out
    oldrun=matches[-1][0]
    before=rows(oldrun)
    out["reference_run"]=oldrun
    for g in sorted(before.keys()|now.keys()):
        a,b=before.get(g),now.get(g)
        def value(x):return x["amount"] if x and x["dealer"] else 0
        delta=value(a)-value(b)
        if delta or (a or {}).get("amount")!=(b or {}).get("amount"):
            out["changes"].append(dict(guid=g,before=a,after=b,dealer_drop_paise=delta))
    out["status"]="Compared saved receipt versions"
    if sum(r["dealer_drop_paise"] for r in out["changes"])!=out["difference_paise"]:
        out["status"]="Indexed details do not reconcile"
    elif len(out["changes"])==1 and out["difference_paise"]==1000700 and total==3772553500:
        change=out["changes"][0]
        if change["before"] and change["after"] and not change["after"]["dealer"]:
            out["status"]="Single receipt moved from dealer to outside scope"
    return out
