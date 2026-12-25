"""Local review only. No connector writes, balance changes or historical exports."""
import json,re,hashlib
from decimal import Decimal
from tally_access import Access
from bank_hold import held

SCHEMA="""
CREATE TABLE IF NOT EXISTS bell_issue(event INTEGER PRIMARY KEY,signature TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS bell_solved(event INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS bell_links(scope TEXT,bill TEXT,g TEXT,PRIMARY KEY(scope,bill,g));
CREATE INDEX IF NOT EXISTS bell_link_guid ON bell_links(scope,g);
CREATE TABLE IF NOT EXISTS bell_pending(scope TEXT,g TEXT,rev INTEGER,prior TEXT,fresh TEXT,PRIMARY KEY(scope,g));
CREATE TABLE IF NOT EXISTS bell_book(scope TEXT,g TEXT,rev INTEGER,day TEXT,ref TEXT,number TEXT,data TEXT,PRIMARY KEY(scope,g));
CREATE INDEX IF NOT EXISTS bell_day ON bell_book(scope,day);
CREATE INDEX IF NOT EXISTS bell_ref ON bell_book(scope,ref);
CREATE INDEX IF NOT EXISTS bell_number ON bell_book(scope,number);
CREATE TABLE IF NOT EXISTS bell_prices(scope TEXT,g TEXT,state TEXT,item TEXT,unit TEXT,day TEXT,PRIMARY KEY(scope,g,item,unit));
CREATE INDEX IF NOT EXISTS bell_compare ON bell_prices(scope,state,item,unit,day);

CREATE TABLE IF NOT EXISTS bell_events(id INTEGER PRIMARY KEY,scope TEXT,job INTEGER,g TEXT,rev INTEGER,alert INTEGER,parties TEXT,title TEXT,body TEXT,UNIQUE(scope,g,rev,alert,parties,title,body));
CREATE TABLE IF NOT EXISTS bell_delivery(uid INTEGER,event INTEGER,seen INTEGER DEFAULT 0,PRIMARY KEY(uid,event));
"""
def amount(s):
    s=(s or '').strip()
    if re.fullmatch(r'[+-]?\d{1,16}(?:\.\d{1,2})?',s):
        return abs(int(Decimal(s)*100))

def extract(v):
    amounts={}
    for leg in v.findall('ALLLEDGERENTRIES.LIST'):
        name=leg.findtext('LEDGERNAME')
        amounts[name]=amount(leg.findtext('AMOUNT')) if name not in amounts else None
    memo=v.findtext('NARRATION') or ''
    # A bare instrument number can be a cheque number or a bank-local ID.
    # Require a labelled electronic reference, or a recognisable reference
    # in an explicitly electronic bank allocation.
    refs=set(re.findall(r'\b(?:UTR|UPI|IMPS|NEFT|RTGS)[ /:#-]+([A-Z0-9]{8,40})\b',memo.upper()))
    # Actual bank narration in the Maharashtra ledger uses
    # UPI/<payer>/<handle>/.../<12 digit RRN>/<PSP transaction identifier>.
    upi=re.search(r'\bUPI/[^\r\n]*?/(\d{12})/[A-Z]{3}[A-F0-9]{20,40}\b',memo.upper().replace('\r','').replace('\n',''))
    if upi:refs={upi[1]}
    for allocation in v.findall('.//BANKALLOCATIONS.LIST'):
        mode=(allocation.findtext('TRANSACTIONTYPE') or '').upper()
        instrument=(allocation.findtext('INSTRUMENTNUMBER') or '').strip().upper()
        if not upi and any(k in mode for k in ('NEFT','RTGS','IMPS','UPI')) and re.fullmatch(r'[A-Z0-9]{8,40}',instrument):
            refs.add(instrument)
    bank=next(iter(refs)) if len(refs)==1 else ''
    if not re.fullmatch(r'(?=.*\d)[A-Z0-9]{8,40}',bank) or not bank.strip('0'):bank=''
    lines=[]
    for i in v.findall('ALLINVENTORYENTRIES.LIST')+v.findall('INVENTORYENTRIES.LIST'):
        name=(i.findtext('STOCKITEMNAME') or '').strip()
        qty=(i.findtext('BILLEDQTY') or '').strip()
        m=re.fullmatch(r'(\d[\d,]{0,15}(?:\.\d{1,6})?)\s*/\s*(.+)',(i.findtext('RATE') or '').strip())
        lines.append([name,qty,m[2].strip() if m else '',str(Decimal(m[1].replace(',','')).normalize()) if m else ''])
    bills={x.findtext('NAME').strip() for x in v.findall('.//BILLALLOCATIONS.LIST')
           if (x.findtext('NAME') or '').strip() and (x.findtext('BILLTYPE') or '').strip().casefold()=='agst ref'}
    return dict(amounts=amounts,bank=bank,lines=sorted(lines),bills=sorted(bills),
        memo=' '.join(memo.upper().split()),
        freight=any(re.search(r'\bfreight\b',n or '',re.I) for n in amounts),
        freight_bill=re.findall(r'\bINVOICE\s*(?:NO\.?|NUMBER)?\s*[:#-]?\s*([A-Z]+/[\d-]+/\d+)\b',memo.upper()),
        bounce=bool(re.search(r'\b(?:funds? insufficient|insufficient funds?|cheque (?:bounce[d]?|return(?:ed)?))\b',memo,re.I)))

def category(kind,d):
    k=kind.casefold().replace('-',' ')
    if 'return' in k and 'sal' in k or 'credit note' in k and d.get('lines'):return 'Sales return'
    if 'credit note' in k:return 'Credit note'
    if 'debit note' in k:return 'Debit note'
    if 'receipt' in k or 'collection' in k:return 'Collection'
    if 'payment' in k and d.get('bounce'):return 'Cheque bounce'
    if re.search(r'\bsales?\b',k) or re.fullmatch(r'(?:gujarat|maharashtra|ts\s*&\s*ap)[ -]+invoice',k):return 'Sale'
    return ''

def directory(db,c):
    return {r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=? AND dealer=1 AND active=1',(c,)) if not held(c,r['guid'])}

def snapshot(row,d,names):
    flags=row['flags']
    state='Deleted' if flags.get('ISDELETED')=='Yes' else 'Cancelled' if flags.get('ISCANCELLED')=='Yes' else ''
    day=row['date']
    return dict(g=row['guid'],rev=row['alterid'],number=row.get('number') or '',day=day,
        kind=category(row['kind'],d),raw=row['kind'],state=state,lines=d.get('lines',[]),
        ref=d.get('bank',''),bills=d.get('bills',[]),memo=d.get('memo',''),evidence_version=2,
        freight=d.get('freight',False),freight_bill=d.get('freight_bill',[]),
        parties={names[n]:d.get('amounts',{}).get(n) for n in row['ledger_names'] if n in names})

def stage(db,key,cfg,row,old,d):
    if any(row['flags'].get(k)=='Yes' for k in ('ISOPTIONAL','ISPOSTDATED')):return
    if not cfg['from_date'].replace('-','')<=row['date']<=cfg['to_date'].replace('-',''):return
    c=cfg['verified_guid']
    names={}
    for n in set(row['ledger_names']+(old or {}).get('ledger_names',[])):
        matches=db.execute('SELECT guid FROM tally_ledgers WHERE company=? AND name=? AND dealer=1 AND active=1',(c,n)).fetchall()
        if len(matches)==1 and not held(c,matches[0][0]):names[n]=matches[0][0]
    new=snapshot(row,d,names)
    prior=db.execute('SELECT data FROM bell_book WHERE scope=? AND g=?',(key,row['guid'])).fetchone()
    before=json.loads(prior[0]) if prior else None
    if not before and old:
        before=snapshot(old,{},names)
        for p in before['parties']:
            saved=db.execute('SELECT payload FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',(c,cfg['dealer_group'],p)).fetchone()
            if saved:
                hits=[e for e in json.loads(saved[0]).get('raw') or [] if e.get('guid')==row['guid'] and str(e.get('revision'))==str(old['alterid'])]
                if len(hits)==1:before['parties'][p]=abs(hits[0]['amount'])
    new['names']=row['ledger_names']
    new['values']=d.get('amounts',{})
    db.execute('''INSERT INTO bell_pending VALUES(?,?,?,?,?) ON CONFLICT(scope,g) DO UPDATE SET
       rev=excluded.rev,fresh=excluded.fresh WHERE excluded.rev>bell_pending.rev''',
       (key,row['guid'],row['alterid'],json.dumps(before),json.dumps(new)))

def rupees(v):
    return '₹%.2f'%(v/100) if v is not None else 'Amount unavailable'

def window(periods,state,name,unit,day):
    found=[(a,b) for st,n,u,a,b in periods if (st,n,u)==(state,name,unit) and a<=day<=b]
    return found[0] if len(found)==1 else (day,day)

def periods_file():
    from pathlib import Path
    from datetime import datetime
    try:
        periods=json.loads(Path(__file__).with_name('pricing_periods.json').read_text('utf-8-sig'))
        for st,n,u,a,b in periods:
            if not all(isinstance(x,str) and x for x in (st,n,u,a,b)) or a>b:return []
            for day in (a,b):datetime.strptime(day,'%Y%m%d')
        return periods
    except (OSError,ValueError,TypeError):return []

def complete_items(v):
    lines=v.get('lines',[])
    return bool(lines) and all(n and q and u and r and Decimal(r)>0
                               for n,q,u,r in lines)

def strong_reference(v):
    # Existing V54 snapshots may have used a bare instrument number.
    return v.get('ref','') if v.get('evidence_version')==2 else ''

def goods(v):
    return sorted((n.strip().casefold(),' '.join(q.lower().split()),u.lower()) for n,q,u,r in v['lines'])

def freight_refs(v):
    if v['raw'].casefold()!='journal' or not v.get('freight'):return []
    refs=v.get('freight_bill') or v['bills']
    return sorted(set(refs))

def karishma(state,name,unit,day,rate):
    return (state.strip().casefold() in ('telangana','telangana customers','telengana')
            and '20260401'<=day<='20260930' and unit.casefold() in ('pkt','packet','pkts')
            and re.fullmatch(r'(?:peddy|paddy)\s+res\.?\s+karishma\s*(?:\(5\s*x\s*10\s*kg\)|10\s*kg)',name.strip(),re.I)
            and Decimal(rate) in (700,1050))

def warnings(v,old,peers,states,periods=(),check_rates=True,paired=None):
    parties=v['parties']
    kind=v['kind']
    if v['state']:
        yield 10,v['state']+' financial voucher',set(parties),''
        return
    if kind=='Collection' and strong_reference(v) and len(parties)>1:
        yield 7,'Bank reference across dealers',set(parties),strong_reference(v)
    if old and not old['state']:
        previous=old['parties']
        if kind==old['kind']=='Sale' and previous and parties:
            if previous.keys()!=parties.keys():
                yield 13,'Sales invoice dealer changed',set(previous)|set(parties),''
            if (old['lines'] and v['lines'] and all(n and q for n,q,u,r in old['lines']+v['lines'])
                and [z[:2] for z in goods(old)]!=[z[:2] for z in goods(v)]):
                def describe(z):
                    return ', '.join(n+' '+q for n,q,u,r in z['lines'])
                yield 14,'Invoice product or quantity changed',set(previous)|set(parties),describe(old)+' → '+describe(v)
        if kind==old['kind']=='Collection' and previous and previous.keys()!=parties.keys():
            yield 8,'Collection dealer changed',set(previous)|set(parties),''
            if len(previous)==len(parties)==1:
                a,b=next(iter(previous.values())),next(iter(parties.values()))
                if None not in (a,b) and a!=b:yield 9,'Financial amount changed',set(previous)|set(parties),rupees(a)+' → '+rupees(b)
        for p in parties.keys() & previous.keys():
            a,b=previous[p],parties[p]
            if None not in (a,b) and a!=b:
                yield 9,'Financial amount changed',{p},rupees(a)+' → '+rupees(b)
    code={'Sale':1,'Sales return':2,'Collection':3,'Credit note':4,'Debit note':4}.get(kind)
    peers=list(peers)
    for x in peers:
        if x['state'] or x['g']==v['g']:continue
        if paired is not None:paired[0]=x
        other=x['parties']
        common=parties.keys() & other.keys()
        same_ref=strong_reference(v) and strong_reference(v)==strong_reference(x)
        if (same_ref and v['raw'].casefold()!=x['raw'].casefold()
            and 'Collection' in (kind,x['kind']) and 'Cheque bounce' not in (kind,x['kind'])):
            yield 12,'Bank reference reused across voucher types',set(parties)|set(other),(
                v['raw']+' / '+x['raw']+' #'+x['number']+' · '+v['ref'])
        if freight_refs(v) and freight_refs(v)==freight_refs(x):
            for p in common:
                if parties[p] and parties[p]==other[p]:
                    yield 11,'Possible duplicate freight adjustment',{p},(
                        'Journal #'+x['number']+' · '+', '.join(freight_refs(v)))
        link=f"Compared with {x['kind']} #{x['number']} · {x['day']}"
        if kind==x['kind']=='Collection' and same_ref and parties.keys()!=other.keys():
            yield 7,'Bank reference across dealers',set(parties)|set(other),link+' · '+v['ref']
        if code and kind==x['kind']:
            for p in common:
                exact=v['number'] and v['number']==x['number'] and v['raw']==x['raw']
                same=parties[p] and parties[p]==other[p] and v['day']==x['day']
                stock_match=(kind in ('Sale','Sales return') and same and complete_items(v)
                             and complete_items(x) and v['lines']==x['lines']
                             and v['raw']==x['raw'])
                note_match=(kind in ('Credit note','Debit note') and parties[p] and parties[p]==other[p]
                            and v['bills'] and v['bills']==x['bills']
                            and (v['day'][4:6] in ('04','05','06','07','08','09'))==
                                (x['day'][4:6] in ('04','05','06','07','08','09')))
                if kind in ('Sale','Sales return') and v['lines'] and x['lines']:
                    exact=exact and {z[0] for z in v['lines']}=={z[0] for z in x['lines']}
                # Equal receipt amounts and empty inventory rows never qualify.
                if exact or kind=='Collection' and same_ref or stock_match or note_match:
                    yield code,'Possible duplicate '+kind.lower(),{p},link
        if x['kind']!='Sale' or len(other)!=1 or len(parties)!=1:continue
        p,q=next(iter(parties)),next(iter(other))
        for name,qty,unit,rate in v['lines']:
            if not name or not unit or not rate or rate=='0':continue
            rates={r for n,_,u,r in x['lines'] if n==name and u==unit and r}
            if len(rates)!=1 or rate in rates:continue
            info=f"{name} · ₹{rate}/{unit} vs ₹{next(iter(rates))}/{unit} · {link}"
            if (kind=='Sales return' and p==q and x['number'] and v['bills']==[x['number']]
                and x['day']<=v['day'] and complete_items(v) and complete_items(x)
                and all(any(n==a and u==b for a,_,b,_ in x['lines']) for n,_,u,_ in v['lines'])
                and sum(y['kind']=='Sale' and not y['state'] and p in y['parties']
                        and y['number']==x['number'] for y in peers)==1
                and v.get('evidence_version')==2):
                yield 5,'Return rate differs from linked invoice',{p},info
    if check_rates:
        yield from rate_warnings(v,peers,states,periods)

def rate_warnings(v,peers,states,periods=()):
    kind=v['kind'];parties=v['parties']
    # An isolated pair of different rates does not establish the usual price.
    # Compare only identical invoice types and the same state/pricing window.
    if kind=='Sale' and not v['state'] and len(parties)==1 and complete_items(v):
        p=next(iter(parties));state=states.get(p)
        if not state:return
        for name,qty,unit,rate in v['lines']:
            votes={}
            if rate and karishma(state,name,unit,v['day'],rate):continue
            for x in peers:
                if (x['kind']!='Sale' or x['state'] or x['g']==v['g'] or len(x['parties'])!=1
                    or x['raw']!=v['raw']):continue
                q=next(iter(x['parties']))
                if p==q or states.get(q)!=state:continue
                if window(periods,state,name,unit,v['day'])!=window(periods,state,name,unit,x['day']):continue
                observed={r for n,_,u,r in x['lines'] if n==name and u==unit and r and r!='0'}
                if observed:votes.setdefault(q,set()).update(observed)
            counts={}
            for q,rr in votes.items():
                if len(rr)==1:
                    r=next(iter(rr));counts.setdefault(r,[]).append(q)
            if not counts:continue
            usual,dealers=max(counts.items(),key=lambda item:len(item[1]))
            if usual!=rate and len(dealers)>=3 and len(dealers)*5>=len(votes)*4:
                # Do not disclose other dealer names to a narrowly scoped manager.
                yield 6,'Billing rate differs from prevailing rate in '+state,{p},(
                    f'{name}: {rate}/{unit} vs {usual}/{unit} across {len(dealers)} other dealers; review')
def allowed(user,alert,ids,access,dealers):
    role=user['role']
    if not user['active'] or not ids:return False
    if role=='admin':return True
    if role!='manager' and (alert or role!='salesperson'):return False
    return all(p in dealers and access.visible(user,dealers[p]) for p in ids)

def context(db,cfg):
    people={r['id']:dict(r) for r in db.execute('SELECT id,role,active,manager_id FROM users')}
    return Access(db,cfg,people),directory(db,cfg['verified_guid'])

def publish(db,cfg,job):
    from company_changes import scope_key
    key=scope_key(cfg)
    pending=db.execute('SELECT prior,fresh FROM bell_pending WHERE scope=? ORDER BY rev',(key,)).fetchall()
    if not pending:return
    access,dealers=context(db,cfg)
    names={x['name']:p for p,x in dealers.items()}
    periods=periods_file()
    states={}
    for p,x in dealers.items():
        path=access.paths.get(x['parent'],())
        if len(path)>1:states[p]=path[1]
    def emit(v,code,title,ids,detail,peer=None):
        ids=sorted(ids)
        if code:
            def evidence(z):
                return [z['g'],z['kind'],z['number'],z['parties'],z['lines'],z['bills'],z['ref'],z['state'],freight_refs(z)]
            pair=sorted([evidence(v)]+([evidence(peer)] if peer else []))
            identity=[key,code,ids,pair,detail.split(' across ')[0] if code==6 else detail if not peer or code==5 else title]
            signature=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
            if db.execute('SELECT 1 FROM bell_issue WHERE signature=?',(signature,)).fetchone():return
        body=f"{v['kind']} #{v['number']} · {v['day'][6:]}/{v['day'][4:6]}/{v['day'][:4]}"
        for p in ids:
            body+=' · '+dealers.get(p,{}).get('name','Inactive dealer')
            if p in v['parties']:body+=' '+rupees(v['parties'][p])
        if detail:body+=' · '+detail
        cur=db.execute('INSERT OR IGNORE INTO bell_events(scope,job,g,rev,alert,parties,title,body) VALUES(?,?,?,?,?,?,?,?)',
          (key,job,v['g'],v['rev'],code,json.dumps(ids),title,body))
        if cur.rowcount:
            if code:db.execute('INSERT INTO bell_issue VALUES(?,?)',(cur.lastrowid,signature))
            db.executemany('INSERT INTO bell_delivery(uid,event) VALUES(?,?)',[(u['id'],cur.lastrowid) for u in access.people.values() if allowed(u,code,ids,access,dealers)])
    new_sales=[]
    for prior,fresh in pending:
        old,v=json.loads(prior),json.loads(fresh)
        if old and v['rev']<=old['rev']:continue
        vals=v.pop('values')
        for n in v.pop('names'):
            if n in names:v['parties'][names[n]]=vals.get(n)
        if v['state'] and old:
            for k in ('kind','number','parties'):
                if old[k]:v[k]=old[k]
        if not v['kind'] and v['raw'].lower() in ('journal','payment','purchase'):
            v['kind']=v['raw']
        db.execute('DELETE FROM bell_prices WHERE scope=? AND g=?',(key,v['g']))
        db.execute('DELETE FROM bell_links WHERE scope=? AND g=?',(key,v['g']))
        if not v['kind'] or not v['parties']:
            db.execute('DELETE FROM bell_book WHERE scope=? AND g=?',(key,v['g']))
            continue
        if old or v['state'] or v['kind'] in ('Sale','Sales return','Collection','Credit note','Debit note','Cheque bounce'):
            for p in v['parties']:
                emit(v,0,(v['state'] or ('Edited' if old else 'New'))+' · '+v['kind'],[p],'')
        if old and not v['state']:
            for p in old['parties'].keys()-v['parties'].keys():
                emit(v,0,'Edited · removed from dealer',[p],'')
        peers={}
        links=freight_refs(v) or (v['bills'] if v['kind'] in ('Credit note','Debit note') else [])
        for bill in links:
            for g,data in db.execute('SELECT l.g,b.data FROM bell_links l JOIN bell_book b USING(scope,g) WHERE l.scope=? AND l.bill=?',(key,bill)):
                peers[g]=json.loads(data)
            if not v['state']:db.execute('INSERT OR IGNORE INTO bell_links VALUES(?,?,?)',(key,bill,v['g']))
        probes=[('day',v['day']),('number',v['number']),('ref',v['ref'])]
        if len(v['bills'])==1:probes.append(('number',v['bills'][0]))
        for col,value in probes:
            if value:
                for g,data in db.execute('SELECT g,data FROM bell_book WHERE scope=? AND '+col+'=?',(key,value)):
                    peers[g]=json.loads(data)
        if v['kind']=='Sale' and not v['state'] and len(v['parties'])==1:
            state=states.get(next(iter(v['parties'])))
            for name,qty,unit,rate in v['lines']:
                if not (state and name and unit and rate):continue
                db.execute('INSERT OR IGNORE INTO bell_prices VALUES(?,?,?,?,?,?)',(key,v['g'],state,name,unit,v['day']))
        paired=[None]
        for code,title,ids,detail in warnings(v,old,peers.values(),states,periods,check_rates=False,paired=paired):
            if code in (8,13):detail='From '+', '.join(dealers.get(p,{}).get('name','Inactive dealer') for p in old['parties'])
            emit(v,code,title,ids,detail,paired[0])
        db.execute('INSERT OR REPLACE INTO bell_book VALUES(?,?,?,?,?,?,?)',(key,v['g'],v['rev'],v['day'],v['ref'],v['number'],json.dumps(v)))
        if v['kind']=='Sale' and not v['state'] and len(v['parties'])==1:new_sales.append(v)
    # Evaluate new sale rates after the whole accepted batch is indexed, so
    # the ordering of the changed vouchers cannot hide an early outlier.
    for v in new_sales:
        state=states.get(next(iter(v['parties'])))
        if not state:continue
        peers={}
        for name,qty,unit,rate in v['lines']:
            if not (name and unit and rate):continue
            first,last=window(periods,state,name,unit,v['day'])
            for g,data in db.execute('''SELECT p.g,b.data FROM bell_prices p JOIN bell_book b USING(scope,g)
               WHERE p.scope=? AND p.state=? AND p.item=? AND p.unit=? AND p.day BETWEEN ? AND ?''',
               (key,state,name,unit,first,last)):
                peers[g]=json.loads(data)
        for code,title,ids,detail in rate_warnings(v,peers.values(),states,periods):
            emit(v,code,title,ids,detail)
    db.execute('DELETE FROM bell_pending WHERE scope=?',(key,))

def feed(store,user,query,data=None):
    from company_changes import scope_key
    empty=dict(items=[],count=0,management=False,more=False)
    if user['must_change']:return empty
    uid=user['id']
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE' if data is not None else 'BEGIN')
        cfg=store.connector.settings(db)
        if not cfg.get('verified_guid'):return empty
        key=scope_key(cfg)
        if not db.execute('SELECT 1 FROM bell_delivery WHERE uid=? LIMIT 1',(uid,)).fetchone():
            return dict(empty,management=user['role'] in ('admin','manager'))
        access,dealers=context(db,cfg)
        actor=access.people.get(uid)
        if not actor or not actor['active'] or actor['role']!=user['role']:return empty
        management=actor['role'] in ('admin','manager')
        alerts=management and query.get('alerts')==['1']
        cursor=query.get('before',[''])[0]
        before=int(cursor) if re.fullmatch('[0-9]{1,18}',cursor) else 2**63-1
        items=[];count=0
        for r in db.execute("""SELECT e.*,d.seen FROM bell_delivery d JOIN bell_events e ON e.id=d.event
            WHERE d.uid=? AND e.scope=? AND NOT EXISTS(SELECT 1 FROM bell_solved s WHERE s.event=e.id)
            AND (d.seen=0 OR (e.id<? AND (e.alert>0)=?) OR e.id=?) ORDER BY d.event DESC""",
            (uid,key,before,alerts,data.get('id') if data and type(data.get('id')) is int else -1)):
            if not allowed(actor,r['alert'],json.loads(r['parties']),access,dealers):continue
            if data and data.get('markAll') is True and not r['seen']:
                db.execute('UPDATE bell_delivery SET seen=1 WHERE uid=? AND event=?',(uid,r['id']))
                continue
            if data is not None and data.get('id')==r['id']:
                if data.get('solved') is True:
                    if management and r['alert']:
                        db.execute('INSERT OR IGNORE INTO bell_solved VALUES(?)',(r['id'],))
                        return dict(empty,solved=True)
                    return empty
                db.execute('UPDATE bell_delivery SET seen=1 WHERE uid=? AND event=?',(uid,r['id']))
                return empty
            count+=not r['seen']
            if r['id']<before and bool(r['alert'])==alerts and len(items)<=40:
                items.append({k:r[k] for k in ('id','title','body','seen','job','alert')})
        return dict(items=items[:40],count=count,management=management,more=len(items)>40)
