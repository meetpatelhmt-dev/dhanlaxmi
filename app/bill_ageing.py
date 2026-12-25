"""Isolated export-only pending-bill evidence and financial-year ageing.

Does not apply dealer balances, collections, plans, permissions or approvals.
Native report qualification is fail-closed; live Windows acceptance is separate.
"""
import hashlib
import json
import re
import threading
import time
from datetime import date, datetime, timezone, timedelta
from tally_errors import ConnectorError

BATCH=128
MAX_PARTY_BILLS=2000
MAX_BATCH_BILLS=20000
MAX_BILLS=100000
SCHEMA='''CREATE TABLE IF NOT EXISTS bill_ageing_sources(
 id INTEGER PRIMARY KEY, company TEXT NOT NULL, dealer_group TEXT NOT NULL,
 fy INTEGER NOT NULL, as_of TEXT NOT NULL, saved_at TEXT NOT NULL,
 actor INTEGER NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL);
 CREATE INDEX IF NOT EXISTS bill_ageing_lookup ON bill_ageing_sources(company,as_of,id);'''


def today():
    return datetime.now(timezone(timedelta(hours=5,minutes=30))).date()


def period(fy,as_of):
    if type(fy) is str and re.fullmatch(r'\d{4}',fy):fy=int(fy)
    if type(fy) is not int or not 1900<=fy<=2098:raise ConnectorError('Choose a financial year starting on 1 April.')
    try:end=date.fromisoformat(as_of)
    except (TypeError,ValueError):raise ConnectorError('Choose a valid as-at date.')
    start=date(fy,4,1);last=date(fy+1,3,31)
    if not start<=end<=last or end>today():raise ConnectorError('As-at date must be within the selected April–March financial year and not in the future.')
    return dict(fy=fy,from_date=start.isoformat(),to_date=end.isoformat(),fy_end=last.isoformat())


def boundaries(values):
    if not isinstance(values,list) or not 1<=len(values)<=8 or any(type(v) is not int or not 1<=v<=3650 for v in values) or values!=sorted(set(values)):
        raise ConnectorError('Enter 1–8 increasing, distinct whole-day boundaries between 1 and 3650.')
    return values


def batch_token(dealers):
    return hashlib.sha256(json.dumps([(d['guid'],d['name']) for d in dealers],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def request(kind,cfg,api):
    if kind not in ('BillCensus','BillReport'):raise ConnectorError('Unknown pending-bill read.')
    p=period(cfg.get('_age_fy'),cfg.get('to_date'))
    if cfg.get('from_date')!=p['from_date']:raise ConnectorError('Ageing starts on 1 April; no request sent.')
    dealers=cfg.get('_age_dealers')
    if not isinstance(dealers,list) or not 1<=len(dealers)<=BATCH or len({d['guid'] for d in dealers})!=len(dealers):raise ConnectorError('Invalid bounded bill party batch.')
    import secrets
    prefix='SC7Age'+secrets.token_hex(4);control=prefix+'Control';sources=[];defs=[]
    for i,d in enumerate(dealers):
        source=prefix+'B'+str(i);sources.append(source)
        defs.append(api.definition(source,'Collection',[
            {'Type':'Bills'},{'Child Of':api.tdl_literal(d['name'])},{'Cleared':'No'},
            {'Max':str(MAX_PARTY_BILLS+1)},
            {'Fetch':'Name,BillDate,ClosingBalance,DueDate,FinalDueDate'},
            {'Compute':'sc7ledgerguid : '+api.tdl_literal(d['guid'])}]))
    union=prefix+'Union'
    defs.append(api.definition(union,'Collection',[{'Collection':','.join(sources)},{'Max':str(MAX_BATCH_BILLS+1)}]))
    defs.append(api.definition(control,'Collection',[{'List':'"SC7BillEnvelope"'}]))
    # Embedded $$NumItems evaluated to 1 for 447 exported rows on the owner's
    # Tally. Export grouped aggregate methods instead of UI-context counts.
    summary=prefix+'Counts'
    if kind=='BillCensus':
        defs.append(api.definition(summary,'Collection',[
            {'Source Collection':union},{'By':'sc7party : $sc7ledgerguid'},
            {'Aggr Compute':'sc7count : Sum : 1'},
            {'Native Method':'sc7party,sc7count'}]))
    meta=dict(protocol='"SC7BILLS2"',companyguid='$GUID:Company:##SVCurrentCompany',
        groupname='$Name:Group:'+api.tdl_literal(cfg['dealer_group']),scope=api.tdl_literal(kind),
        fromdate=api.tdl_literal(p['from_date']),todate=api.tdl_literal(p['to_date']),
        batch=api.tdl_literal(batch_token(dealers)))
    parts=[prefix+'Meta'];defs+=api.part(parts[0],'sc7meta',control,meta)
    if kind=='BillCensus':
        parts.append(prefix+'CountsPart');defs+=api.part(parts[-1],'sc7counts',summary,dict(ledgerguid='$sc7party',count=api.num('$sc7count')))
    if kind=='BillReport':
        cols=dict(ledgerguid='$sc7ledgerguid',name='$Name',billdate='If $$IsEmpty:$BillDate Then "" Else $$String:$BillDate:UniversalDate',
            duedate='If NOT $$IsEmpty:$DueDate Then $$String:$DueDate:UniversalDate Else If NOT $$IsEmpty:$FinalDueDate Then $$String:$FinalDueDate:UniversalDate Else ""',
            balance='If $ClosingBalance = 0 Then "0.00" Else $$String:$ClosingBalance',
            balancezero=api.flag('$ClosingBalance = 0'),balancedr=api.flag('$$IsDr:$ClosingBalance'))
        parts.append(prefix+'Rows');defs+=api.part(parts[-1],'sc7bills',union,cols)
    parts.append(prefix+'End');defs+=api.part(parts[-1],'sc7end',control,{'complete':'"SC7BILLEND2"'})
    defs += [api.definition(prefix,'Report',[{'Form':prefix+'Form'},{'Plain JSON':'Yes'},{'Export Empty Fields':'Yes'}]),api.definition(prefix+'Form','Form',[{'Parts':','.join(parts)}])]
    body={'static_variables':[{'name':'svExportFormat','value':'jsonex'},{'name':'svCurrentCompany','value':cfg['company']},
        {'name':'svFromDate','type':'Date','value':p['from_date'].replace('-','')},{'name':'svToDate','type':'Date','value':p['to_date'].replace('-','')}],
        'tdlmessage':[{'definitions':defs}]}
    return {'Content-Type':'application/json;charset=utf-8','version':'1','tallyrequest':'Export','type':'Data','id':prefix,'Connection':'close'},b'\xef\xbb\xbf'+json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()


def parse(data,kind,cfg,api,expected_counts=None):
    tag='sc7counts' if kind=='BillCensus' else 'sc7bills'
    keys={'sc7meta','sc7end'}|({tag} if tag in data else set())
    if set(data)!=keys:raise ConnectorError('Bill report envelope mismatch. REPORT-SHAPE '+json.dumps(api.schema_shape(data,{'sc7meta','sc7end',tag}),sort_keys=True,separators=(',',':'))+'. No ageing applied.')
    meta=api.one(data['sc7meta'],{'protocol','companyguid','groupname','scope','fromdate','todate','batch'},'Bill metadata')
    expected=dict(protocol='SC7BILLS2',companyguid=cfg['verified_guid'],groupname=cfg['dealer_group'],scope=kind,
        fromdate=cfg['from_date'],todate=cfg['to_date'],batch=batch_token(cfg['_age_dealers']))
    if any(meta[k]!=v for k,v in expected.items()) or api.one(data['sc7end'],{'complete'},'Bill completion')['complete']!='SC7BILLEND2':raise ConnectorError('Bill company, period, party batch or completion mismatch. No ageing applied.')
    ids={d['guid'] for d in cfg['_age_dealers']}
    if kind=='BillCensus':
        rows=data.get('sc7counts',[])
        if isinstance(rows,dict):rows=[rows]
        if not isinstance(rows,list) or len(rows)>len(ids):raise ConnectorError('Invalid pending-bill census shape.')
        counts={}
        for raw in rows:
            row=api.record(raw,{'ledgerguid','count'},'Bill census')
            party=row['ledgerguid']
            if party not in ids or party in counts:raise ConnectorError('Unknown or duplicate party in pending-bill census.')
            n=api.integer(row['count'],MAX_PARTY_BILLS,'party bill count')
            if n==0:raise ConnectorError('Empty aggregate in pending-bill census.')
            counts[party]=n
        if sum(counts.values())>MAX_BATCH_BILLS:raise ConnectorError('Pending-bill batch limit exceeded.')
        return counts
    if not isinstance(expected_counts,dict) or any(k not in ids or type(v) is not int or not 1<=v<=MAX_PARTY_BILLS for k,v in expected_counts.items()):
        raise ConnectorError('Validated independent bill census required before bill rows.')
    count=sum(expected_counts.values())
    if count>MAX_BATCH_BILLS:raise ConnectorError('Pending-bill batch limit exceeded.')
    rows=data.get('sc7bills',[])
    if isinstance(rows,dict):rows=[rows]
    if not isinstance(rows,list) or len(rows)!=count:
        actual=str(len(rows)) if isinstance(rows,list) else type(rows).__name__
        raise ConnectorError('Pending-bill count mismatch: independent='+str(count)+', returned='+actual+'. No ageing applied.')
    ids={d['guid'] for d in cfg['_age_dealers']};seen=set();counts={};result=[]
    for raw in rows:
        r=api.record(raw,{'ledgerguid','name','billdate','duedate','balance','balancezero','balancedr'},'Pending bill')
        if r['ledgerguid'] not in ids or not r['name']:raise ConnectorError('Unknown party or unnamed bill in pending-bill evidence.')
        for field in ('billdate','duedate'):
            v=r[field]
            if v:
                try:
                    parsed=date.fromisoformat(v) if '-' in v else datetime.strptime(v,'%Y%m%d').date()
                except ValueError:raise ConnectorError('Invalid pending-bill date; no ageing applied.')
                if field=='billdate' and parsed>date.fromisoformat(cfg['to_date']):raise ConnectorError('Future bill in pending-bill snapshot.')
                r[field]=parsed.isoformat()
        key=(r['ledgerguid'],r['name'],r['billdate'])
        if key in seen:raise ConnectorError('Duplicate pending-bill identity; no ageing applied.')
        seen.add(key);counts[r['ledgerguid']]=counts.get(r['ledgerguid'],0)+1
        if counts[r['ledgerguid']]>MAX_PARTY_BILLS:raise ConnectorError('Party pending-bill limit exceeded.')
        magnitude=api.validate_balance(r)
        # validate_balance returns signed Tally amount: debit negative.
        r['amount']=-magnitude
        result.append({k:r[k] for k in ('ledgerguid','name','billdate','duedate','amount')})
    if counts!=expected_counts:raise ConnectorError('Pending-bill party counts do not match independent census. No ageing applied.')
    return sorted(result,key=lambda r:(r['ledgerguid'],r['name'],r['billdate']))


def read(reader,guid,fy):
    import tally_reports as api
    before=reader.masters(guid)
    dealers=sorted((d for d in before['ledgers'].values() if d['balance']>0),key=lambda r:r['guid'])
    # Existing hard request budget is unchanged; stop before starting bill reads.
    required=((len(dealers)+BATCH-1)//BATCH)*3+10
    if reader.request_count+required>api.MAX_REQUESTS:raise ConnectorError('Dealer count exceeds the bounded ageing job budget. No ageing applied.')
    bills=[];manifests=[]
    for start in range(0,len(dealers),BATCH):
        scope=dict(_age_fy=fy,_age_dealers=dealers[start:start+BATCH]);cfg=dict(reader.cfg,**scope)
        reader.progress('Reading pending bills: parties '+str(start+1)+'–'+str(min(start+BATCH,len(dealers)))+' of '+str(len(dealers)))
        count=parse(reader.fetch('BillCensus',scope),'BillCensus',cfg,api)
        first=parse(reader.fetch('BillReport',scope),'BillReport',cfg,api,count)
        second=parse(reader.fetch('BillReport',scope),'BillReport',cfg,api,count)
        if len(first)!=sum(count.values()) or first!=second:raise ConnectorError('Pending bills changed or rows were omitted during read. Previous ageing retained.')
        manifests.append(dict(parties=[d['guid'] for d in scope['_age_dealers']],count=sum(count.values()),digest=hashlib.sha256(json.dumps(first,sort_keys=True,separators=(',',':')).encode()).hexdigest()))
        bills.extend(first)
        if len(bills)>MAX_BILLS:raise ConnectorError('Ageing evidence exceeds the total bill limit.')
    after=reader.masters(guid)
    if before['ledger_signature']!=after['ledger_signature'] or before['groups']!=after['groups']:raise ConnectorError('Dealer balances, revisions or hierarchy changed during ageing read. Previous ageing retained.')
    return dict(protocol='SC7BILLS2',dealers=before['ledgers'],bills=bills,group_root=reader.cfg['dealer_group'],ledger_signature=before['ledger_signature'],groups=before['groups'],batches=manifests)


def summarize(payload,p,basis='bill',cuts=None):
    cuts=boundaries(cuts if cuts is not None else [30,60,120,180])
    if basis not in ('bill','due'):raise ConnectorError('Age by bill date or due date.')
    as_of=date.fromisoformat(p['to_date']);start=date.fromisoformat(p['from_date'])
    by_id={}
    for key,d in payload['dealers'].items():
        by_id[key]=dict(guid=key,name=d['name'],parent=d['parent'],balance=d['balance'],buckets=[0]*(len(cuts)+1),not_due=0,unknown=0,credit=0,bill_total=0,older_fy=0,current_fy=0,over120=0,bills=[])
    for b in payload['bills']:
        r=by_id[b['ledgerguid']];value=b['amount'];r['bill_total']+=value
        item=dict(b);r['bills'].append(item)
        if value<=0:r['credit']-=value;continue
        raw=b['billdate' if basis=='bill' else 'duedate']
        if b['billdate']:
            r['older_fy' if date.fromisoformat(b['billdate'])<start else 'current_fy']+=value
        if not raw:r['unknown']+=value;item['days']=None;continue
        days=(as_of-date.fromisoformat(raw)).days;item['days']=days
        if days<0:r['not_due']+=value;continue
        # Non-overlapping buckets: 0–30, 31–60, 61–120, 121–180, 181+.
        index=next((i for i,c in enumerate(cuts) if days<=c),len(cuts));r['buckets'][index]+=value
        if days>120:r['over120']+=value
    for r in by_id.values():
        r['unallocated']=r['balance']-r['bill_total']
        r['status']='ready' if r['unallocated']==0 and r['unknown']==0 and r['credit']==0 else 'review'
        r['priority120']=r['over120'] if r['status']=='ready' and r['balance']>0 else 0
        r['bills'].sort(key=lambda b:(b['billdate'] or '9999',b['name']))
    return dict(status='ready',period=p,basis=basis,boundaries=cuts,parties=by_id,
        message='Pending-bill evidence as at '+p['to_date']+'. Bills from earlier years retain their original dates. Review/unallocated amounts are excluded from verified ageing priority.')


def view(connector,user,fy,as_of,basis='bill',cuts=None):
    connector.guard(user);p=period(fy,as_of);boundaries(cuts if cuts is not None else [30,60,120,180])
    if basis not in ('bill','due'):raise ConnectorError('Age by bill date or due date.')
    with connector.store.db() as db:
        cfg=connector.settings(db);guid=cfg.get('verified_guid','')
        source=db.execute('SELECT * FROM bill_ageing_sources WHERE company=? AND dealer_group=? AND fy=? AND as_of=? ORDER BY id DESC LIMIT 1',(guid,cfg['dealer_group'],p['fy'],as_of)).fetchone()
        if not source:return dict(status='unavailable',period=p,basis=basis,boundaries=cuts or [30,60,120,180],parties={},message='No saved pending-bill snapshot for this financial year and as-at date. Read FY ageing once.',can_read=user['role']=='admin')
        payload=json.loads(source['payload'])
        from tally_access import Access
        people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active FROM users')};access=Access(db,cfg,people)
        current={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=? AND dealer=1 AND active=1',(guid,))}
        allowed={key for key,d in current.items() if access.visible(user,d)}
        # Scope by current grants/assignments, never frozen stored membership.
        payload['dealers']={key:value for key,value in payload['dealers'].items() if key in allowed}
        payload['bills']=[b for b in payload['bills'] if b['ledgerguid'] in payload['dealers']]
        out=summarize(payload,p,basis,cuts);out.update(saved_at=source['saved_at'],source_id=source['id'],can_read=user['role']=='admin')
        return out


def start(connector,user,data,asynchronous=True):
    connector.guard(user,True)
    p=period(data.get('fy'),data.get('as_of'))
    if time.monotonic()<connector.cooldown_until:raise ConnectorError('Connector is cooling down after a failed read. Wait before another manual attempt.')
    if not connector.lock.acquire(False):raise ConnectorError('A Tally read is already running.')
    try:
        with connector.store.db() as db:
            cfg=connector.ready(db)
            if not cfg.get('json7_verified'):raise ConnectorError('Verify company with Native7 first.')
            if not cfg['from_date']<=p['to_date']<=cfg['to_date']:
                raise ConnectorError('As-at date is outside the authorised connector coverage. Select a covered date or have the administrator review the loaded financial year and coverage first.')
            guid=cfg['verified_guid'];cfg=dict(cfg,from_date=p['from_date'],to_date=p['to_date'],_age_fy=p['fy'])
            run=db.execute("INSERT INTO tally_runs(at,company,status,detail) VALUES(?,?,'running','Queued FY pending-bill export')",(datetime.now(timezone.utc).isoformat(),guid)).lastrowid
        connector.cancel_event.clear();connector.current_run=run
    except Exception:connector.lock.release();raise
    def progress(message):
        with connector.store.db() as db:db.execute('UPDATE tally_runs SET detail=? WHERE id=? AND status=?',(message,run,'running'))
    def work():
        try:
            reader=connector.reader_factory(cfg);reader.progress=progress;reader.cancelled=connector.cancel_event.is_set
            payload=read(reader,guid,p['fy']);reader.checkpoint()
            encoded=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'));saved=datetime.now(timezone.utc).isoformat()
            with connector.store.db() as db:
                # No financial/directory apply. Keep every accepted evidence version.
                db.execute('INSERT INTO bill_ageing_sources(company,dealer_group,fy,as_of,saved_at,actor,payload,digest) VALUES(?,?,?,?,?,?,?,?)',(guid,cfg['dealer_group'],p['fy'],p['to_date'],saved,user['id'],encoded,hashlib.sha256(encoded.encode()).hexdigest()))
                db.execute("UPDATE tally_runs SET status='ageing',finished=?,detail=? WHERE id=?",(saved,'FY ageing evidence saved. Monthly collections, targets and party balances unchanged.',run))
                connector.store.audit(db,user['id'],'bill_ageing_saved',dict(run=run,fy=p['fy'],as_of=p['to_date'],bills=len(payload['bills'])))
            return dict(message='FY ageing saved. Open Outstanding ageing to review bill dates and unmatched amounts.',run_id=run)
        except Exception as e:
            connector.cooldown_until=time.monotonic()+60
            detail=str(e) if isinstance(e,ConnectorError) else 'Pending-bill export failed safely ('+type(e).__name__+'). Previous ageing retained.'
            with connector.store.db() as db:db.execute('UPDATE tally_runs SET status=?,finished=?,detail=? WHERE id=?',('stopped' if connector.cancel_event.is_set() else 'failed',datetime.now(timezone.utc).isoformat(),detail,run))
            if not asynchronous:raise ConnectorError(detail) from e
        finally:connector.current_run=None;connector.lock.release()
    if asynchronous:
        threading.Thread(target=work,daemon=True,name='tally-ageing-export').start()
        return dict(message='FY pending-bill read started. Check progress; no repeated clicking is needed.',run_id=run)
    return work()


def priority(db,cfg,dealers,company):
    result=dict(status='unavailable',parties={},message='120+ day priority awaits verified unpaid bill dates. Open Outstanding ageing for the financial-year bill read.')
    if not company or not company['balance_date']:return result
    stamp=company['balance_date']
    try:p=period(str(int(stamp[:4])-(stamp[5:7]<'04')),stamp)
    except (ConnectorError,ValueError):return result
    source=db.execute('SELECT * FROM bill_ageing_sources WHERE company=? AND dealer_group=? AND as_of=? ORDER BY id DESC LIMIT 1',(cfg['verified_guid'],cfg['dealer_group'],stamp)).fetchone()
    if not source:return result
    if company['last_success'] and source['saved_at']<company['last_success']:
        result['message']='Ageing predates the latest Tally balance sync. Read FY ageing again before using 120+ priority.';return result
    payload=json.loads(source['payload']);ids={d['guid']:d for d in dealers if d['active']}
    payload['dealers']={k:v for k,v in payload['dealers'].items() if k in ids and v['balance']==ids[k]['balance']}
    payload['bills']=[b for b in payload['bills'] if b['ledgerguid'] in payload['dealers']]
    summary=summarize(payload,p)
    result.update(status='ready',as_of=stamp,parties={k:dict(priority120=v['priority120'],status=v['status']) for k,v in summary['parties'].items()},message='Verified bills older than 120 days come first, then outstanding highest to lowest. Parties needing bill-allocation review have no verified age priority.')
    return result
