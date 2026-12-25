"""V57. Derived views over local evidence. No score snapshots to go stale."""
import calendar,json,math,hashlib,base64,re
from datetime import date,timedelta
from collections import defaultdict,OrderedDict
from threading import RLock
import field_activities as field
import ageing_integration as age
import ageing_policy,debtor_ageing,seasonal_sales
from tally_errors import ConnectorError

SCHEMA="""
CREATE TABLE IF NOT EXISTS score_rules(company TEXT,rev INTEGER,actor INTEGER,at TEXT,value TEXT,PRIMARY KEY(company,rev));
CREATE TABLE IF NOT EXISTS score_rates(company TEXT,start TEXT,end TEXT,hq TEXT,product INTEGER,rate REAL,PRIMARY KEY(company,start,end,hq,product));
CREATE TABLE IF NOT EXISTS score_photo(activity INTEGER PRIMARY KEY,company TEXT,sha TEXT,photo TEXT,latitude REAL,longitude REAL,UNIQUE(company,sha));
CREATE TABLE IF NOT EXISTS score_dates(company TEXT,party TEXT,month TEXT,plan INTEGER,original TEXT,revision INTEGER,due TEXT,PRIMARY KEY(company,party,month,plan,original,revision));
"""
DEFAULT=dict(marks=[45,20,10,25],days=[90,120,180],credit=[100,75,50,25,25],
             slabs=[[20,10],[30,7],[40,5]],above=0,red=['Gram','Paddy','Wheat','Soyabean','Soybean'],
             reminder=1,escalate=3,repeats=3,capProduct=True)
def check(ok,msg='Invalid performance settings.'):
    if not ok:raise ConnectorError(msg)
def num(x,limit=100):
    return type(x) in (float,int) and 0<=x<=limit and math.isfinite(x)
def validate(p):
    check(type(p)==dict and p.keys()==DEFAULT.keys())
    for k,n in [('marks',4),('days',3),('credit',5)]:
        check(type(p[k])==list and len(p[k])==n)
    m=p['marks']
    check(all(num(x) for x in m) and abs(sum(m)-100)<1e-8,'The four marks must total 100.')
    check(all(type(x)==int and 0<x<=3650 for x in p['days']) and p['days']==sorted(set(p['days'])),'Use three increasing day limits.')
    check(all(num(x) for x in p['credit']) and p['credit'][:4]==sorted(p['credit'][:4],reverse=True),'Check recovery percentages and order.')
    check(type(p['slabs'])==list and 1<=len(p['slabs'])<=20)
    last=-1;maximum=m[2]
    for pair in p['slabs']:
        check(type(pair)==list and len(pair)==2 and num(pair[0],10000) and pair[0]>last and num(pair[1],maximum),'Return limits must increase and marks must not increase or exceed the return maximum.')
        last,maximum=pair
    check(num(p['above'],maximum) and type(p['capProduct'])==bool)
    check(type(p['red'])==list and all(type(x)==str and 0<len(x)<=100 for x in p['red']))
    check(all(type(p[k])==int and 0<=p[k]<=365 for k in ('reminder','escalate','repeats')))
def rules(db,c):
    r=db.execute('SELECT rev,value FROM score_rules WHERE company=? ORDER BY rev DESC LIMIT 1',(c,)).fetchone()
    return (r[0],json.loads(r[1])) if r else (0,DEFAULT)

def save_photo(db,c,key,data):
    s=data.get('photo','');lat=lon=None
    check(type(s)==str and s.startswith('data:image/jpeg;base64,') and len(s)<=750000,'A meeting photo is required.')
    try:b=base64.b64decode(s.split(',')[1],validate=True)
    except ValueError:raise ConnectorError('Invalid photo.')
    check(b.startswith(b'\xff\xd8\xff') and b.endswith(b'\xff\xd9') and len(b)>500,'Choose a valid JPEG photo.')
    sha=hashlib.sha256(b).hexdigest()
    check(not db.execute('SELECT 1 FROM score_photo WHERE company=? AND sha=? AND activity<>?',(c,sha,key)).fetchone(),'Photo already submitted.')
    db.execute('INSERT OR REPLACE INTO score_photo VALUES(?,?,?,?,?,?)',(key,c,sha,s,lat,lon))

def settlement(db,cfg,party,source,end):
    payload=json.loads(db.execute('SELECT payload FROM debtor_ageing_sources WHERE id=?',(source['id'],)).fetchone()[0])
    check(age.digest(payload)==source['digest'],'Source changed')
    ev=payload['evidence'];cut=min(source['end'],end)
    check(ev['party']==party['guid'] and ev['company']==cfg['verified_guid'] and (ev['complete'] or ageing_policy.early_gap(ev,payload.get('report_dates',[]),source['end'])),'Incomplete ageing')
    trace={}
    r=debtor_ageing.calculate(ev,cut,trace=trace)
    check(r['difference'] in (0,None) and ev['coverage_end']>=cut,'Closing difference')
    info={};pairs=[];events={x['id']:x for x in ev['events']}
    receipts=ageing_policy.eligible(db,cfg,party,source,ev,payload.get('raw'),info,pairs,result=r,projection_date=cut) if events else {}
    check(receipts is not None,'Missing voucher proof')
    links=[]
    a=ageing_policy.allocate(r,ev,receipts,pairs,trace=links)
    skipped=set();cancel=set()
    for pair in a['confirmed_bounces']:
        skipped.add(pair['debit'])
        cancel.update(pair.get('credits',[]))
        cancel.add(pair.get('credit'))
    paid=defaultdict(list);cash=defaultdict(int)
    for k,x in trace['credits'].items():
        if k in cancel or k not in events:continue
        e=events[k];kind=str(info.get(k,{}).get('voucher_type','')).lower().strip()
        if kind=='receipt':cash[e['date']]+=x['original']-sum(x['reversed'].values())-x['reversed_unused']
        for bill,amount in x['applied'].items():
            n=amount-x['reversed'].get(bill,0)
            if n and kind=='receipt':paid[bill].append((e['date'],n))
            elif n and 'credit note' not in kind and 'sales return' not in kind:raise ConnectorError('Check credit type')
    for k,bill,n in links:
        if receipts[k]['category'].lower().startswith('receipt'):paid[bill].append((events[k]['date'],n))
    rows=[]
    pending={b['id']:b['remaining'] for b in r['bills']}
    for k,b in trace['items'].items():
        if k in skipped:continue
        check(k=='opening' or b['bill_date'],'Undated debit')
        if pending.get(k) or paid[k]:
            rows.append((b['reference'],b['bill_date'],pending.get(k,0),paid[k]))
    return rows,sorted(cash.items())

_cache=OrderedDict()
_lock=RLock()
def evidence(db,s,d,src,end):
    key=(s.company,s.cfg['dealer_group'],d['guid'],src['id'],src['digest'],min(end,src['end']))
    with _lock:
        if key in _cache:return _cache[key]
    v=settlement(db,s.cfg,d,src,end)
    with _lock:
        _cache[key]=v
        if len(_cache)>6500:_cache.popitem(last=False)
    return v

def recovery(rows,start,end,p,annual):
    eligible=earned=0;detail=[]
    for ref,bill,left,paid in rows:
        due=(date.fromisoformat(bill)+timedelta(days=p['days'][0])).isoformat() if bill else 'Opening'
        if bill and due>end:
            if not annual:continue
            left=0
        n=left;w=0;parts=[]
        for day,amt in paid:
            if day>end or (not annual and day<start and (not bill or due<start)):continue
            days=(date.fromisoformat(day)-date.fromisoformat(bill)).days if bill else None
            credit=p['credit'][sum(days>limit for limit in p['days']) if bill else 4] if annual else 100
            n+=amt;w+=amt*credit/100
            parts.append([day,amt,credit])
        if n:
            eligible+=n;earned+=w
            detail.append([ref,bill or 'Opening',due,n,left,parts])
    return eligible,earned,detail

def sales(rows,p):
    target=earned=supply=ret=weighted=0
    bad_sales=bad_returns=False
    for r in rows:
        t=r['target'];net=r['net'];q=r['supply'];back=r['returns'];rate=r['rate']
        pct=100*back/q if q>0 else None
        r['pct']=pct
        r['red']=back>0 and any(re.search(r'\b'+re.escape(x)+r'\b',r['crop'],re.I) for x in p['red'])
        r['points']=None if pct is None else next((m for lim,m in p['slabs'] if pct<=lim),p['above'])
        if t:
            if not rate or not r['ready']:bad_sales=True
            else:
                target+=t*rate
                earned+=max(0,min(net,t) if p['capProduct'] else net)*rate
        if q or back:
            if not rate or q<=0 or not r['ready']:bad_returns=True
            else:
                supply+=q*rate;ret+=back*rate;weighted+=q*rate*r['points']
    return (None if not target or bad_sales else min(1,earned/target)*p['marks'][1],
            None if not supply or bad_returns else weighted/supply,
            None if not supply or bad_returns else 100*ret/supply)


def followups(db,c,guid,cash,end,p):
    plans=[]
    for r in db.execute("SELECT * FROM collection_schedule_plans WHERE company=? AND ledger_guid=? AND month<=? ORDER BY month",(c,guid,end[:7])):
        for x in json.loads(r['approved']):
            key=(c,guid,r['month'],r['revision'],x['date'])
            last=db.execute("SELECT revision,due FROM score_dates WHERE company=? AND party=? AND month=? AND plan=? AND original=? ORDER BY revision DESC LIMIT 1",key).fetchone()
            n,due=tuple(last) if last else (0,x['date'])
            plans.append(dict(target_month=r['month'],original=x['date'],amount=x['amount'],left=x['amount'],revision=n,due=due,plan=r['revision'],party=guid))
    for day,amt in cash:
        for x in plans:
            if day[:7]<x['target_month'] or not amt:break
            part=min(x['left'],amt);x['left']-=part;amt-=part
    for x in plans:
        gap=(date.fromisoformat(end)-date.fromisoformat(x['due'])).days
        x.update(missed=gap>0 and x['left']>0,alert=x['left']>0 and (gap>=p['escalate'] or x['revision']>=p['repeats']),
                 status='Completed' if not x['left'] else 'New date required' if gap>0 else 'Due today' if not gap else 'Due soon' if -gap<=p['reminder'] else 'Upcoming')
    return [x for x in plans if x['left'] or x['original'][:7]==end[:7]]

def collections(db,s,dealers,start,end,p,annual):
    import ageing_carry,company_changes,actual_refresh
    cfg=s.cfg;key=company_changes.scope_key(cfg)
    indexed=db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_identity_head'").fetchone()
    head=db.execute('SELECT horizon FROM sync_identity_head WHERE scope=?',(key,)).fetchone() if indexed else None
    end=min(end,head[0]) if head and head[0] else end
    if end<start:return None,[],['No saved coverage'],[],end
    pending={r[0] for r in db.execute("SELECT target FROM company_change_work WHERE scope=? AND module='ageing'",(key,))} if indexed else set()
    sources,cover=age.latest_visible_sources(db,cfg,dealers,end)
    carried=ageing_carry.projections(db,cfg,end)
    blockers=actual_refresh.ageing_blockers(db,cfg,sources,end)
    den=weight=0;details=[];missing=[];plans=[]
    scheduled={r[0] for r in db.execute('SELECT DISTINCT ledger_guid FROM collection_schedule_plans WHERE company=?',(s.company,))}
    for d in dealers:
        g=d['guid'];src=sources.get(g)
        try:
            check(src and g not in pending and g not in blockers and src['start']<=start and (g in cover or (src['id'],src['digest']) in carried),'Missing or stale evidence')
            rows,cash=evidence(db,s,d,src,end)
            n,w,detail=recovery(rows,start,end,p,annual)
            den+=n;weight+=w
            if n:details.append([d['name'],n,w,detail])
            if not annual and g in scheduled:
                plans.extend(dict(x,name=d['name']) for x in followups(db,s.company,g,cash,end,p))
        except (ConnectorError,ValueError,TypeError,KeyError,IndexError) as exc:
            missing.append(d['name']+' / '+(str(exc) if isinstance(exc,ConnectorError) else 'Review ageing'))
    return (weight*p['marks'][0]/den if den and not missing else None),details,missing,plans,end

def report(db,s,user,q,p):
    m=field.month(q.get('month') or field.today().isoformat()[:7])
    year=int(m[:4])-int(int(m[5:])<4)
    mode=q.get('mode','month');annual=mode=='annual'
    check(mode in ('month','annual','season'))
    start=f'{year}-04-01' if annual else m+'-01'
    stop=f'{year+1}-03-31' if annual else m+'-'+str(calendar.monthrange(int(m[:4]),int(m[5:]))[1])
    end=min(stop,field.today().isoformat())
    check(start<=end or mode=='season','Choose a current or past month.')
    c=s.company
    staff={i:s.choices(i) for i in s.staff}
    staff={i:h for i,h in staff.items() if h}
    allowed=set().union(*staff.values())
    periods=sorted({(r[0],r[1]) for r in db.execute('SELECT DISTINCT start,end,hq FROM season_targets WHERE company=?',(c,)) if r[2] in allowed})
    chosen=[]
    if mode=='season' and periods:
        selected=next((x for x in periods if x[0]+'|'+x[1]==q.get('season')),periods[-1])
        chosen=[selected];start,stop=selected;end=min(stop,field.today().isoformat())
    if annual:chosen=[x for x in periods if start<=x[0]<=end]
    lines=defaultdict(list);errors=[];seen=defaultdict(list)
    for a,b in chosen:
        try:r=seasonal_sales.calculate(db,s.cfg,user,a,b)
        except ConnectorError as exc:
            errors.append(str(exc));continue
        crops={x['id']:x['crop'] for x in r['products']}
        rates={(x['hq'],x['product']):x['rate'] for x in db.execute('SELECT * FROM score_rates WHERE company=? AND start=? AND end=?',(c,a,b))}
        for x in r['rows']:
            h=x['hq'];pid=x['product']
            if h not in allowed:continue
            if annual and any(a<=prev for prev in seen[h,pid]):errors.append('Overlapping target periods for '+x['product_name'])
            seen[h,pid].append(b)
            lines[h].append(dict(start=a,end=b,hq=h,group=s.hqs[h]['name'],product=pid,name=x['product_name'],crop=crops.get(pid,''),rate=rates.get((h,pid)),ready=x['status']=='ready',**{k:float(x[k] or 0) for k in ('target','net','returns','supply','ipt_in','ipt_out')}))
    scores=[]
    for i,hqs in staff.items():
        person=s.staff[i];products=[x for h in hqs for x in lines[h]]
        sale,ret,pct=sales(products,p)
        if errors:sale=ret=pct=None
        coll=act=None;details=[];missing=[];plans=[];target=done=0;through=end;activities=[]
        if mode!='season':
            dealers=[d for d in s.dealers.values() if s.access.ids.get(d['parent']) in hqs and s.access.visible(person,d) and s.access.visible(user,d)]
            coll,details,missing,plans,through=collections(db,s,dealers,start,end,p,annual)
            targets={(x['month'],x['hq']):x['target'] for x in db.execute("SELECT * FROM field_targets WHERE company=? AND person=? AND kind='farmer_meeting' AND month BETWEEN ? AND ?",(c,i,start[:7],end[:7])) if x['hq'] in hqs and x['target']}
            target=sum(targets.values())
            for x in db.execute("""SELECT a.* FROM field_activities a JOIN score_photo f ON f.activity=a.id AND f.company=a.company WHERE a.company=? AND a.person=? AND a.kind='farmer_meeting' AND a.date BETWEEN ? AND ? AND a.status IN ('submitted','approved')""",(c,i,start,end)):
                if (x['date'][:7],x['hq']) in targets:
                    done+=1;activities.append([x['id'],x['date'],x['location'],x['outcome']])
            if target:act=min(1,done/target)*p['marks'][3]
        marks=[coll,sale,ret,act]
        total=sum(v or 0 for v in marks) if annual and all(v!=None or not maximum for v,maximum in zip(marks,p['marks'])) else None
        scores.append(dict(id=i,name=person['name'],groups=sorted(s.hqs[h]['name'] for h in hqs),marks=marks,total=total,products=products,pct=pct,details=details,missing=missing,plans=plans,target=target,done=done,activities=activities,through=through))
    hierarchy=[]
    if mode!='month' and s.role in ('admin','manager'):
        roll=defaultdict(list)
        for h in allowed:
            path=s.hqs[h]['path']
            for j in range(1,len(path)+1):
                roll[' / '.join(path[:j])].extend(lines[h])
        for label,items in sorted(roll.items()):
            if not items:continue
            _,_,pct=sales(items,p)
            hierarchy.append([label,None if errors else pct,any(x['red'] for x in items)])
    return dict(hierarchy=hierarchy,scores=scores,periods=periods,chosen=chosen,errors=sorted(set(errors)),start=start,stop=stop,end=end,mode=mode,month=m)

def request(connector,user,q,data=None):
    connector.guard(user)
    with connector.store.db() as db:
        db.execute('BEGIN IMMEDIATE' if data else 'BEGIN')
        s=field.Scope(db,connector,user);c=s.company
        check(c and s.role in ('admin','manager','salesperson'),'Configure the company first.')
        rev,p=rules(db,c)
        if not data and q.get('version')=='1':return dict(rev=rev)
        if data:
            op=data.get('op')
            if op=='date':
                g=data.get('party');d=s.dealers.get(g)
                check(d and s.role=='salesperson' and s.access.visible(user,d),'Only the assigned officer can postpone this commitment.')
                original=field.iso(data.get('original'),'original date').isoformat()
                due=field.iso(data.get('due'),'revised date')
                import collection_schedule as schedule
                month=data.get('target_month') or original[:7]
                check(isinstance(month,str) and len(month)==7 and due.isoformat()[:7]<=schedule.next_month(field.today().isoformat()[:7]),'Choose a date by the end of next month.')
                row=db.execute('SELECT * FROM collection_schedule_plans WHERE company=? AND ledger_guid=? AND month=?',(c,g,month)).fetchone()
                check(row and row['revision']==data.get('plan') and any(x['date']==original for x in json.loads(row['approved'])),'Plan changed. Refresh.')
                key=(c,g,month,row['revision'],original)
                last=db.execute('SELECT revision,due FROM score_dates WHERE company=? AND party=? AND month=? AND plan=? AND original=? ORDER BY revision DESC LIMIT 1',key).fetchone()
                n,old=tuple(last) if last else (0,original)
                _,_,missing,plans,cut=collections(db,s,[d],month+'-01',field.today().isoformat(),p,False)
                check(not missing and any(x['original']==original and x['target_month']==month and x['missed'] for x in plans),'Commitment is no longer overdue or requires a fresh sync.')
                check(n==data.get('revision') and date.fromisoformat(old)<field.today()<=due,'Use today or a future date for a missed commitment.')
                db.execute('INSERT INTO score_dates VALUES(?,?,?,?,?,?,?)',(*key,n+1,due.isoformat()))
                return dict(message='Revised date saved.')
            check(s.role=='admin' and data.get('rev')==rev,'Admin only. Refresh if settings have changed.')
            if op=='rates':
                for x in data['rates']:
                    check(num(x['rate'],10000000) and x['hq'] in s.hqs and db.execute('SELECT 1 FROM season_products WHERE company=? AND id=?',(c,x['product'])).fetchone(),'Invalid product rate.')
                    db.execute('INSERT OR REPLACE INTO score_rates VALUES(?,?,?,?,?,?)',(c,field.iso(x['start'],'start').isoformat(),field.iso(x['end'],'end').isoformat(),x['hq'],x['product'],x['rate']))
            else:
                check(op in ('settings','preview'));p=data['policy'];validate(p)
                if op=='preview':return report(db,s,user,data['query'],p)
            db.execute('INSERT INTO score_rules VALUES(?,?,?,?,?)',(c,rev+1,s.uid,field.now(),json.dumps(p)))
            connector.store.audit(db,s.uid,'performance_'+op,dict(company=c,revision=rev+1,changes=data.get('rates',p)))
            return dict(message='Saved. All periods now use revision '+str(rev+1))
        history=[dict(x) for x in db.execute('SELECT rev,actor,at,value FROM score_rules WHERE company=? ORDER BY rev DESC LIMIT 30',(c,))] if s.role=='admin' else []
        return dict(report(db,s,user,q,p),policy=p,rev=rev,history=history)

