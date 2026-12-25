"""Offline December comparison. No connector initialization or network requests."""
import json, sqlite3, sys, traceback
from pathlib import Path
root=Path(__file__).resolve().parent
sys.path.insert(0,str(root/'app'))
month='2026-12'
def focus(name):
    key=''.join(c for c in name.lower() if c.isalpha())
    return any(k in key for k in ('surendr','surender','ballari','bellari','bellary','ballary','balari'))
def compare(db,out):
    import app_collections as ac, actual_refresh, tally_payment_review, company_changes
    from performance_cache import group_net
    cfg=json.loads(db.execute('SELECT value FROM tally_settings WHERE id=1').fetchone()[0])
    co=cfg['verified_guid']
    src=db.execute('SELECT * FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(co,month)).fetchone()
    if not src: raise ValueError('December source missing')
    out.update(run=src['run_id'],status=src['calculation_status'],synced=src['synced_at'])
    scope=json.loads(src['scope'])
    if scope['dealer_group']!=cfg['dealer_group'] or scope['verified_guid']!=co:raise ValueError('Different source scope')
    out['through']=scope['to_date']
    ev=json.loads(src['payload'])['source_evidence']
    ds=[dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=? AND dealer=1',(co,))]
    lookup={d['guid']:d for d in ds}
    parents=dict(db.execute('SELECT name,parent FROM tally_groups WHERE company=? AND active=1',(co,)))
    parents[cfg['dealer_group']]=None
    nodes=[dict(id=n,name=n,parent=p) for n,p in parents.items()]
    def relevant(d):
        n=d.get('parent')
        seen=set()
        while n and n not in seen:
            if focus(n):return True
            seen.add(n)
            n=parents.get(n)
        return False
    old=actual_refresh.accepted(db,co,month) or {}
    _,preview=ac.calculate(ev,scope)
    dec=tally_payment_review.effective_decisions(db,co,month,preview['_payment_review_items'])
    scope['_payment_approvals']={k:v['decision'] for k,v in dec.items()}
    latest,_=ac.calculate(ev,scope)
    out['newer_movement']=actual_refresh.newer_movement(db,co,cfg['dealer_group'],src['run_id'],latest)
    def totals(vs):
        parties=ac.daily_totals(ds,vs)
        return {n['name']:n['receipts'] for n in group_net(nodes,ds,parties)}
    a,b=totals(old),totals(latest)
    out['groups']={n:dict(accepted=a[n],recalculated=b[n],delta=b[n]-a[n]) for n in b if focus(n) or b[n]!=a[n]}
    out['lines']=[]
    for key,v in ev['monthly'].items():
        if v['family']!='receipt' and not v['cash_bank_net']:continue
        for x in v['entry_evidence']:
            if x['cash_bank']:continue
            g=x['ledger_guid']
            d=lookup.get(g,{})
            if not relevant(d) and abs(x['amount']) not in (30000000,20000000):continue
            def categories(vs):
                return [[r['category'],r['amount']] for r in vs.get(key,{}).get('rows',[]) if r['ledger_guid']==g]
            out['lines'].append(dict(date=v['date'],number=v['number'],kind=v['kind'],voucher=key,party=x.get('ledger_name'),guid=g,group=d.get('parent'),active=d.get('active'),dealer=x.get('dealer'),amount=x['amount'],bank_net=v['cash_bank_net'],flags=v.get('source_flags'),accepted=categories(old),latest=categories(latest)))
    names={d['name'] for d in ds if relevant(d)}
    out['matched_dealers']=len(names)
    out['index_only']=[]
    out['indexed_december']=0
    for k,raw in db.execute('SELECT guid,payload FROM sync_identity_rows WHERE scope=?',(company_changes.scope_key(cfg),)):
        r=json.loads(raw)
        if not str(r['date']).replace('-','').startswith('202612'):continue
        out['indexed_december']+=1
        matches=names.intersection(r['ledger_names'])
        if k not in ev['monthly'] and matches and 'receipt' in r['kind'].lower():
            out['index_only'].append(dict(guid=k,date=r['date'],number=r.get('number'),parties=sorted(matches)))
if __name__=='__main__':
    out=dict(month=month,units='paise',complete=False)
    try:
        import compact_storage
        path=root.parent/'test_data_compact'/'review.sqlite3'
        db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
        db.row_factory=compact_storage.decoded_row
        db.execute('BEGIN')
        compare(db,out)
        db.close()
        out['complete']=True
    except Exception:
        out['error']=traceback.format_exc()
        print(out['error'])
    dest=root/'December_groups.json'
    dest.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf8')
    for n,v in out.get('groups',{}).items():
        if focus(n):print(ascii(n),'Accepted INR',v['accepted']/100,'Recalculated INR',v['recalculated']/100)
    print('Saved',dest)
