"""App-only target obligation flow. Receipts are allocated oldest carry first.

Each carried rupee consumes capacity at its source month/root. Strictly forward
edges form a DAG; original months never become new roots during forwarding.
"""
import json
import calendar
from datetime import date
import collection_planning as cp
from tally_errors import ConnectorError

SCHEMA='''
CREATE TABLE IF NOT EXISTS collection_carry_decisions(id INTEGER PRIMARY KEY,company TEXT NOT NULL,ledger_guid TEXT NOT NULL,source_month TEXT NOT NULL,to_month TEXT,action TEXT NOT NULL,amount INTEGER NOT NULL,overlap_amount INTEGER NOT NULL,basis_token TEXT NOT NULL,snapshot TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collection_carry_allocations(id INTEGER PRIMARY KEY,decision_id INTEGER NOT NULL,company TEXT NOT NULL,ledger_guid TEXT NOT NULL,origin_month TEXT NOT NULL,source_month TEXT NOT NULL,to_month TEXT NOT NULL,amount INTEGER NOT NULL,basis_token TEXT NOT NULL,status TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS carry_incoming ON collection_carry_allocations(company,ledger_guid,to_month,status);
CREATE INDEX IF NOT EXISTS carry_outgoing ON collection_carry_allocations(company,ledger_guid,source_month,status);
'''


def migrate(db):db.executescript(SCHEMA)


def next_month(month):
    y,m=map(int,month.split('-'));return f'{y+1:04d}-01' if m==12 else f'{y:04d}-{m+1:02d}'


def previous_month(month):
    y,m=map(int,month.split('-'));return f'{y-1:04d}-12' if m==1 else f'{y:04d}-{m-1:02d}'


def rows(db,company,month,ledger=None,direction='incoming'):
    field='to_month' if direction=='incoming' else 'source_month'
    sql='SELECT * FROM collection_carry_allocations WHERE company=? AND '+field+"=? AND status='approved'";args=[company,month]
    if ledger is not None:sql+=' AND ledger_guid=?';args.append(ledger)
    return [dict(r) for r in db.execute(sql+' ORDER BY id',args)]


def totals(db,company,month):
    out={}
    for r in rows(db,company,month):out[r['ledger_guid']]=out.get(r['ledger_guid'],0)+r['amount']
    return out


def token_rows(db,company,month):
    return [dict(r) for r in db.execute('SELECT * FROM collection_carry_allocations WHERE company=? AND (source_month=? OR to_month=?) ORDER BY id',(company,month,month))]


def month_data(db,company,month,ledger,cache):
    if month not in cache:
        st=cp.state(db,company,month);source=db.execute('SELECT calculation_status FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(company,month)).fetchone()
        source_ok=bool(source and source['calculation_status']=='ready')
        if st['state']=='closed':
            row=db.execute('SELECT snapshot FROM collection_month_versions WHERE id=?',(st['closed_id'],)).fetchone()
            if not row:raise ConnectorError('Closed-month proof is missing.')
            cache[month]=dict(closed=json.loads(row['snapshot']),ready=source_ok)
        else:
            period=db.execute('SELECT * FROM tally_periods WHERE company=? AND month=?',(company,month)).fetchone();year,num=map(int,month.split('-'));end=month+'-'+str(calendar.monthrange(year,num)[1])
            complete=bool(period and period['coverage_from']<=month+'-01' and period['coverage_to']>=end and period['feed']=='party-ledger-v3')
            actual={}
            for v in cp.accepted_vouchers(db,company,month).values():
                for r in v['rows']:
                    if r['category'] in ('receipt','reversal'):actual[r['ledger_guid']]=actual.get(r['ledger_guid'],0)+r['amount']
            targets={r['ledger_guid']:dict(r) for r in db.execute('SELECT * FROM collection_targets WHERE company=? AND month=?',(company,month))}
            cache[month]=dict(closed=None,ready=source_ok and complete,actual=actual,targets=targets)
    base=cache[month];snap=base['closed']
    if snap:
        target=snap['target_details'].get(ledger,{});fresh=snap.get('fresh_targets',snap['targets']).get(ledger,0);actual=snap['party_collections'].get(ledger,{}).get('net_collections',0);frozen=snap.get('carry_components',{}).get(ledger,[])
    else:
        target=base['targets'].get(ledger,{});fresh=target.get('target',0);actual=base['actual'].get(ledger,0);frozen=None
    return dict(fresh=fresh,actual=actual,ready=base['ready'],proof=cp.digest(dict(company=company,ledger=ledger,month=month,fresh=fresh,revision=target.get('revision',0),net=actual)),frozen_components=frozen)


class Flow:
    def __init__(self,db,company):self.db=db;self.company=company;self.cache={};self.visiting=set();self.visits=0;self.month_cache={}
    def node(self,ledger,month):
        key=(ledger,month)
        if key in self.cache:return self.cache[key]
        self.visits+=1
        if self.visits>100000 or len(self.visiting)>240 or key in self.visiting:raise ConnectorError('Carry lineage exceeds the supported bound or contains a cycle; no partial review is accepted.')
        self.visiting.add(key);data=month_data(self.db,self.company,month,ledger,self.month_cache);incoming=rows(self.db,self.company,month,ledger);valid=True;roots={}
        for r in incoming:
            if not r['origin_month']<=r['source_month']<month:raise ConnectorError('Carry lineage dates are inconsistent.')
            parent=self.node(ledger,r['source_month'])
            if not parent['ready'] or not parent['supported'] or parent['basis_token']!=r['basis_token']:valid=False
            roots[r['origin_month']]=roots.get(r['origin_month'],0)+r['amount']
        if data['frozen_components'] is not None:
            frozen={}
            for r in data['frozen_components']:frozen[r['origin_month']]=frozen.get(r['origin_month'],0)+r['amount']
            if frozen!=roots:valid=False
        if data['fresh']:roots[month]=roots.get(month,0)+data['fresh']
        pay=max(0,data['actual']);residual={}
        for origin,amount in sorted(roots.items()):
            used=min(amount,pay);pay-=used;residual[origin]=amount-used
        outgoing=rows(self.db,self.company,month,ledger,'outgoing');claimed={}
        for r in outgoing:claimed[r['origin_month']]=claimed.get(r['origin_month'],0)+r['amount']
        supported=all(amount<=residual.get(origin,0) for origin,amount in claimed.items())
        basis=cp.digest(dict(proof=data['proof'],roots=roots,incoming=[dict(id=r['id'],origin=r['origin_month'],amount=r['amount']) for r in incoming],upstream_valid=valid))
        result=dict(month=month,fresh=data['fresh'],carried=sum(r['amount'] for r in incoming),net=data['actual'],ready=data['ready'] and valid,supported=supported,roots=roots,residual=residual,claimed=claimed,available={o:max(0,a-claimed.get(o,0)) for o,a in residual.items()},basis_token=basis,outgoing_ids=[r['id'] for r in outgoing])
        last_decision=self.db.execute('SELECT COALESCE(MAX(id),0) FROM collection_carry_decisions WHERE company=? AND ledger_guid=? AND source_month=?',(self.company,ledger,month)).fetchone()[0]
        result['review_token']=cp.digest(dict(basis=basis,outgoing=outgoing,last_decision=last_decision))
        self.cache[key]=result;self.visiting.remove(key);return result


def destination_token(db,company,month,ledger):
    return cp.digest(dict(state=cp.state(db,company,month),fresh=cp.target_row(db,company,month,ledger),draft=cp.draft_row(db,company,month,ledger),incoming=rows(db,company,month,ledger)))


def preview(connector,user,month,to_month,ledger):
    connector.guard(user);month=cp.month_value(month);to_month=cp.month_value(to_month)
    if to_month<=month:raise ConnectorError('Carry must move to a later month.')
    with connector.store.db() as db:
        cfg,company,access,_=cp.context(connector,db,user);l=cp.party(db,company,access,user,ledger);node=Flow(db,company).node(ledger,month)
        return dict(party_name=l['name'],ledger_guid=ledger,source_month=month,to_month=to_month,node=node,destination_token=destination_token(db,company,to_month,ledger),destination_fresh=(cp.target_row(db,company,to_month,ledger) or {}).get('target',0),can_decide=cp.may_approve(access,user,l),history=[dict(r) for r in db.execute('SELECT * FROM collection_carry_decisions WHERE company=? AND ledger_guid=? AND source_month=? ORDER BY id DESC LIMIT 100',(company,ledger,month))])


def action(connector,user,data):
    from tally_connector import now
    connector.guard(user)
    if user['role'] not in ('admin','manager'):raise ConnectorError('Assigned state head or administrator required for carry decisions.')
    required={'operation','ledger_guid','source_month','to_month','amount','overlap_mode','overlap_amount','source_token','destination_token','note'}
    if set(data)!=required:raise ConnectorError('Exact carry review fields are required.')
    month=cp.month_value(data['source_month']);dest=cp.month_value(data['to_month']);note=cp.note_value(data['note']);amount=cp.amount_value(data['amount']);overlap=cp.amount_value(data['overlap_amount']);op=data['operation']
    if op not in ('carry','defer','revalidate','cancel') or dest<=month:raise ConnectorError('Choose a supported forward carry decision.')
    if op in ('revalidate','cancel') and (amount or overlap):raise ConnectorError('Review/cancellation cannot add an amount.')
    if next_month(month)+'-01'>date.today().isoformat():raise ConnectorError('Review carry-forward only after the source calendar month has ended.')
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the current operation to finish.')
    try:
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE');cfg,company,access,_=cp.context(connector,db,user);l=cp.party(db,company,access,user,data['ledger_guid'])
            if not cp.may_approve(access,user,l):raise ConnectorError('Carry decision is outside your assigned state/HQ.')
            ledger=l['guid'];flow=Flow(db,company);node=flow.node(ledger,month)
            if node['review_token']!=data['source_token'] or destination_token(db,company,dest,ledger)!=data['destination_token']:raise ConnectorError('Carry evidence or destination plan changed. Reload before deciding.')
            if op=='cancel':
                cp.ensure_open(db,company,dest)
                candidates=[r for r in rows(db,company,month,ledger,'outgoing') if r['to_month']==dest]
                if not candidates:raise ConnectorError('No active allocation exists for this destination.')
                pending_source=db.execute('SELECT calculation_status FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(company,dest)).fetchone()
                if pending_source and pending_source['calculation_status']!='ready':raise ConnectorError('Resolve destination collection evidence before cancelling a carry.')
                dest_node=flow.node(ledger,dest)
                if dest_node['outgoing_ids'] or dest_node['net']>0:raise ConnectorError('This destination already has receipts or forwarded obligations. A reconciled correction is required; allocations are retained.')
                if cp.draft_row(db,company,dest,ledger) and cp.draft_row(db,company,dest,ledger)['status'] in ('draft','submitted'):raise ConnectorError('Resolve the destination draft before cancellation.')
                if any(json.loads(r['snapshot']).get('overlap_amount',0) for r in db.execute("SELECT snapshot FROM collection_carry_decisions WHERE company=? AND ledger_guid=? AND source_month=? AND to_month=? AND action='carry'",(company,ledger,month,dest))):raise ConnectorError('This allocation adjusted a fresh target for overlap. Review that target explicitly; automatic cancellation is refused.')
                db.execute("UPDATE collection_carry_allocations SET status='cancelled' WHERE company=? AND ledger_guid=? AND source_month=? AND to_month=? AND status='approved'",(company,ledger,month,dest))
            else:
                if not node['ready']:raise ConnectorError('Full accepted source-month collections and valid upstream obligations are required. No estimate is carried.')
                if not node['supported']:raise ConnectorError('A source correction reduced an already carried obligation. Review/cancel its unexposed destination allocation; amounts are not silently reduced.')
                if op=='revalidate':
                    db.execute("UPDATE collection_carry_allocations SET basis_token=? WHERE company=? AND ledger_guid=? AND source_month=? AND status='approved'",(node['basis_token'],company,ledger,month))
                elif op=='defer':
                    if amount or overlap:raise ConnectorError('Deferment does not add an amount to another target.')
                    if not sum(node['available'].values()):raise ConnectorError('No unallocated shortfall remains to defer.')
                else:
                    cp.ensure_open(db,company,dest)
                    if not 0<amount<=sum(node['available'].values()):raise ConnectorError('Carry amount exceeds the remaining source obligation or is zero.')
                    draft=cp.draft_row(db,company,dest,ledger)
                    if draft and draft['status'] in ('draft','submitted'):raise ConnectorError('Resolve the destination target draft first, then review whether it overlaps this carry.')
                    old=cp.target_row(db,company,dest,ledger);fresh=old['target'] if old else 0
                    if data['overlap_mode'] not in ('additional','includes'):raise ConnectorError('Explicitly confirm whether fresh target includes this obligation.')
                    if data['overlap_mode']=='additional' and overlap or data['overlap_mode']=='includes' and not 0<overlap<=min(fresh,amount):raise ConnectorError('Overlap must be positive and no larger than both this carry and the approved fresh target.')
                    if overlap:cp.approve_amount(connector,db,user,cfg,company,dest,l,fresh-overlap,old,note+' | Existing fresh target reduced by reviewed overlap.')
            snapshot=dict(node=node,overlap_amount=overlap,destination_fresh=(cp.target_row(db,company,dest,ledger) or {}).get('target',0))
            decision=db.execute('INSERT INTO collection_carry_decisions(company,ledger_guid,source_month,to_month,action,amount,overlap_amount,basis_token,snapshot,actor,at,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(company,ledger,month,dest,op,amount,overlap,node['basis_token'],json.dumps(snapshot,sort_keys=True),user['id'],now(),note)).lastrowid
            if op=='carry':
                left=amount
                for origin,available in sorted(node['available'].items()):
                    take=min(left,available)
                    if take:db.execute("INSERT INTO collection_carry_allocations(decision_id,company,ledger_guid,origin_month,source_month,to_month,amount,basis_token,status) VALUES(?,?,?,?,?,?,?,?,'approved')",(decision,company,ledger,origin,month,dest,take,node['basis_token']))
                    left-=take
                    if not left:break
            cp.check_total(db,company,dest)
            connector.store.audit(db,user['id'],'carry_'+op,dict(company=company,ledger_guid=ledger,source_month=month,to_month=dest,amount=amount,overlap=overlap,note=note,decision=decision))
        return {'message':{'carry':'Distinct carry-forward approved. Source month achievement is unchanged.','defer':'Shortfall deferred with reason; it remains visible for later review.','revalidate':'Existing allocations revalidated against current accepted source evidence.','cancel':'Unexposed allocation cancelled with history. Original source lineage remains.'}[op]}
    finally:connector.lock.release()


def decorate(db,cfg,user,result):
    company=cfg.get('verified_guid','');month=result['month'];ids={d['guid'] for d in result['dealers']};current=cp.state(db,company,month);frozen=None
    if current['state']=='closed':
        row=db.execute('SELECT snapshot FROM collection_month_versions WHERE id=?',(current['closed_id'],)).fetchone();frozen=json.loads(row['snapshot']) if row else None
    fresh=result['collection_targets'].copy();components={};carry={};issues=[];flow=Flow(db,company)
    for r in rows(db,company,month):
        if r['ledger_guid'] not in ids:continue
        components.setdefault(r['ledger_guid'],[]).append(r);carry[r['ledger_guid']]=carry.get(r['ledger_guid'],0)+r['amount']
        source=flow.node(r['ledger_guid'],r['source_month'])
        if not source['ready'] or not source['supported'] or source['basis_token']!=r['basis_token']:issues.append(r['ledger_guid'])
    if frozen:
        fresh=frozen.get('fresh_targets',frozen['targets']);fresh={k:v for k,v in fresh.items() if k in ids}
        components={k:v for k,v in frozen.get('carry_components',{}).items() if k in ids};carry={k:sum(r['amount'] for r in v) for k,v in components.items()}
    result['collection_fresh_targets']=fresh;result['collection_carried_targets']=carry;result['carry_components']=components
    result['collection_targets']={k:fresh.get(k,0)+carry.get(k,0) for k in set(fresh)|set(carry)}
    result['carry_issues']=sorted(set(issues))
    if issues and current['state']!='closed':result['achievement_ready']=False


def review_summary(db,cfg,user,result):
    from payment_promises import today
    company=cfg.get('verified_guid','');selected=result['month'];current=today()[:7];source_limit=min(selected,previous_month(current));destination=selected if selected>source_limit else next_month(source_limit)
    ledgers={d['guid']:d for d in result['dealers'] if d['active']};people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active FROM users')};access=cp.Access(db,cfg,people);flow=Flow(db,company);pending=[];accountability={}
    candidates=db.execute("SELECT month,ledger_guid FROM collection_targets WHERE company=? AND month<=? AND target>0 UNION SELECT to_month,ledger_guid FROM collection_carry_allocations WHERE company=? AND to_month<=? AND status='approved' ORDER BY 1,2",(company,source_limit,company,source_limit))
    for month,ledger in candidates:
        if ledger not in ledgers:continue
        node=flow.node(ledger,month)
        fact=accountability.setdefault(ledger,dict(months={},missed_months=0,consecutive_missed_months=0))
        if node['ready']:
            goal=node['fresh']+node['carried'];shortfall=max(0,goal-node['net']);fact['months'][month]=dict(target=goal,net=node['net'],shortfall=shortfall)
            if goal>0 and shortfall:fact['missed_months']+=1
        amount=sum(node['available'].values());out=rows(db,company,month,ledger,'outgoing');stale=any(r['basis_token']!=node['basis_token'] for r in out)
        if amount or stale or not node['ready'] or not node['supported']:
            last=db.execute('SELECT action,note FROM collection_carry_decisions WHERE company=? AND ledger_guid=? AND source_month=? ORDER BY id DESC LIMIT 1',(company,ledger,month)).fetchone()
            pending.append(dict(ledger_guid=ledger,party_name=ledgers[ledger]['name'],source_month=month,to_month=destination,available=amount if node['ready'] else None,ready=node['ready'],needs_review=stale or not node['supported'],deferred=bool(last and last['action']=='defer'),note=last['note'] if last else '',can_decide=cp.may_approve(access,user,ledgers[ledger])))
    for fact in accountability.values():
        cursor=source_limit
        while cursor in fact['months'] and fact['months'][cursor]['target']>0 and fact['months'][cursor]['shortfall']>0:
            fact['consecutive_missed_months']+=1;cursor=previous_month(cursor)
    result['collection_accountability']=accountability
    result['carry_review']=dict(total_rows=len(pending),rows=pending[:200],source_limit=source_limit)
