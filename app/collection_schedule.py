"""Dated collection commitments; app-only, preserving monthly accounting totals."""
import json
from datetime import datetime, timezone, timedelta, date
from tally_errors import ConnectorError
import collection_planning as cp

SCHEMA='''CREATE TABLE IF NOT EXISTS collection_schedule_plans(
company TEXT NOT NULL,month TEXT NOT NULL,ledger_guid TEXT NOT NULL,revision INTEGER NOT NULL,
approved TEXT NOT NULL,proposed TEXT NOT NULL,status TEXT NOT NULL,actor INTEGER NOT NULL,
reviewer_id INTEGER,baseline_revision INTEGER NOT NULL,at TEXT NOT NULL,fresh_confirmed INTEGER NOT NULL DEFAULT 0,
PRIMARY KEY(company,month,ledger_guid));'''

def migrate(db):
    db.executescript(SCHEMA)
    if 'fresh_confirmed' not in {r['name'] for r in db.execute('PRAGMA table_info(collection_schedule_plans)')}:
        db.execute('ALTER TABLE collection_schedule_plans ADD COLUMN fresh_confirmed INTEGER NOT NULL DEFAULT 0')

def today():return datetime.now(timezone(timedelta(hours=5,minutes=30))).date()
def initial_window(month):return month==today().strftime('%Y-%m') and today().day<=3

def next_month(month):
    return (date.fromisoformat(month+'-01').replace(day=28)+timedelta(days=4)).isoformat()[:7]

def lines(value,month):
    if not isinstance(value,list) or not 0<=len(value)<=100:raise ConnectorError('Enter up to 100 collection dates.')
    out=[]
    for row in value:
        if not isinstance(row,dict) or set(row)!={'date','amount'}:raise ConnectorError('Each collection needs a date and amount.')
        d=row['date']
        try:valid=isinstance(d,str) and len(d)==10 and date.fromisoformat(d).isoformat()==d and d[:7] in (month,next_month(month))
        except ValueError:valid=False
        if not valid:raise ConnectorError('Choose collection dates in the target month or the following month.')
        amount=cp.amount_value(row['amount'])
        if amount<=0:raise ConnectorError('Each dated collection amount must be positive.')
        out.append(dict(date=d,amount=amount))
    if len({r['date'] for r in out})!=len(out):raise ConnectorError('Combine amounts on the same collection date.')
    out.sort(key=lambda r:r['date'])
    if sum(r['amount'] for r in out)>cp.MAX_AMOUNT:raise ConnectorError('Combined target is too large.')
    return out

def row(db,company,month,guid):
    r=db.execute('SELECT * FROM collection_schedule_plans WHERE company=? AND month=? AND ledger_guid=?',(company,month,guid)).fetchone()
    return dict(r) if r else None

def has_schedule(db,company,month,guid):
    r=row(db,company,month,guid)
    return bool(r and (json.loads(r['approved']) or r['status']=='submitted'))

def mutate(connector,user,data):
    connector.guard(user)
    if user['role'] not in ('admin','manager','salesperson'):raise ConnectorError('Collection planning access required.')
    allowed={'operation','month','ledger_guid','revision','target_revision','lines','fresh_only_confirmed'}
    if set(data)-allowed or not {'operation','month','ledger_guid','revision','target_revision'}<=set(data):raise ConnectorError('Exact schedule and current revisions required.')
    op=data['operation'];month=cp.month_value(data['month']);guid=data['ledger_guid']
    if op not in ('schedule-save','schedule-approve','schedule-reject','schedule-withdraw'):raise ConnectorError('Unknown schedule action.')
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the current operation to finish.')
    try:
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE');cfg,company,access,people=cp.context(connector,db,user);cp.ensure_open(db,company,month)
            ledger=cp.party(db,company,access,user,guid);old=cp.target_row(db,company,month,guid);saved=row(db,company,month,guid)
            cp.check_revision(old,data['target_revision'],'Monthly target');cp.check_revision(saved,data['revision'],'Dated target')
            reviewer=cp.may_approve(access,user,ledger)
            if user['role']=='salesperson' and not cp.may_draft(access,people,user,ledger):raise ConnectorError('Target is outside your assigned State/HQ team.')
            if user['role']=='manager' and not reviewer:raise ConnectorError('Target is outside your State/HQ authority.')
            legacy=cp.draft_row(db,company,month,guid)
            if legacy and legacy['status'] in ('draft','submitted'):raise ConnectorError('Resolve the existing monthly draft before adding dated targets.')
            before=saved.copy() if saved else None
            approved=json.loads(saved['approved']) if saved else []
            proposed=json.loads(saved['proposed']) if saved else []
            head=cp.reviewer_for(people,user)
            baseline=old['revision'] if old else 0
            actor=user['id'];reviewer_id=head['id'] if head else None
            fresh_confirmed=int(data.get('fresh_only_confirmed') is True) if op=='schedule-save' else saved['fresh_confirmed'] if saved else 0
            if op=='schedule-save':
                proposed=lines(data.get('lines'),month)
                current=today().isoformat()[:7]
                allowed_months=(current,next_month(current))
                if month not in allowed_months or any(x['date'][:7] not in allowed_months for x in proposed):
                    raise ConnectorError('Choose this month or next month for the target and dates.')
                from carry_forward import rows as carried
                if carried(db,company,month,guid) and data.get('fresh_only_confirmed') is not True:raise ConnectorError('Keep fresh dated targets separate from carried obligations.')
                if saved and saved['status']=='submitted':raise ConnectorError('A proposed target is awaiting review. Withdraw or review it first.')
                activate=reviewer or user['role']=='salesperson'
                if activate:
                    cp.approve_amount(connector,db,user,cfg,company,month,ledger,sum(r['amount'] for r in proposed),old,'Dated collection target saved.')
                    approved=proposed;proposed=[];status='active';baseline=(cp.target_row(db,company,month,guid) or {}).get('revision',0)
                else:status='submitted'
            else:
                if not saved or saved['status']!='submitted':raise ConnectorError('No pending dated target to review.')
                author=people.get(saved['actor']);head_now=cp.reviewer_for(people,author) if author else None
                if op in ('schedule-approve','schedule-reject'):
                    if not reviewer or user['role']=='manager' and saved['reviewer_id']!=user['id']:raise ConnectorError('Only the responsible State Head or admin can review this change.')
                    if op=='schedule-approve':
                        from carry_forward import rows as carried
                        if carried(db,company,month,guid) and not saved['fresh_confirmed']:raise ConnectorError('Carried obligations changed. Prepare a distinct fresh target again.')
                        if not author or not author['active'] or author['role']!='salesperson' or not cp.may_draft(access,people,author,ledger) or not head_now or head_now['id']!=saved['reviewer_id']:raise ConnectorError('Author or team authority changed. Reject this request and prepare a current target.')
                        if baseline!=saved['baseline_revision']:raise ConnectorError('Approved target changed. Reject and prepare the proposal again.')
                        cp.approve_amount(connector,db,user,cfg,company,month,ledger,sum(r['amount'] for r in proposed),old,'Dated target change approved.')
                        approved=proposed;proposed=[];status='active';baseline=cp.target_row(db,company,month,guid)['revision']
                    else:proposed=[];status='rejected';baseline=saved['baseline_revision']
                else:
                    if saved['actor']!=user['id']:raise ConnectorError('Only the proposal author can withdraw it.')
                    proposed=[];status='withdrawn';baseline=saved['baseline_revision']
                actor=saved['actor'];reviewer_id=saved['reviewer_id']
            revision=(saved['revision'] if saved else 0)+1
            db.execute('INSERT INTO collection_schedule_plans VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(company,month,ledger_guid) DO UPDATE SET revision=excluded.revision,approved=excluded.approved,proposed=excluded.proposed,status=excluded.status,actor=excluded.actor,reviewer_id=excluded.reviewer_id,baseline_revision=excluded.baseline_revision,at=excluded.at,fresh_confirmed=excluded.fresh_confirmed',
                (company,month,guid,revision,json.dumps(approved),json.dumps(proposed),status,actor,reviewer_id,baseline,datetime.now(timezone.utc).isoformat(),fresh_confirmed))
            cp.history(connector,db,user,company,month,guid,op,before,row(db,company,month,guid),'Dated target '+status+'.')
            cp.check_total(db,company,month)
        return dict(message='Target active.' if status=='active' else 'Change sent to State Head.' if status=='submitted' else 'Request '+status+'.')
    finally:connector.lock.release()

def decorate(db,company,user,result,closed_snapshot=None):
    visible={d['guid'] for d in result['dealers']};out={}
    source=closed_snapshot.get('collection_schedules',{}) if closed_snapshot is not None else None
    rows=source.values() if source is not None else db.execute('SELECT * FROM collection_schedule_plans WHERE company=? AND month=?',(company,result['month']))
    for r in rows:
        r=dict(r)
        if r['ledger_guid'] not in visible:continue
        for k in ('approved','proposed'):
            if isinstance(r[k],str):r[k]=json.loads(r[k])
        current=result.get('target_details',{}).get(r['ledger_guid'],{}).get('revision',0)
        r['aligned']=current==r['baseline_revision'] and sum(x['amount'] for x in r['approved'])==result.get('target_details',{}).get(r['ledger_guid'],{}).get('target',0)
        out[r['ledger_guid']]=r
    result['collection_schedules']=out
    result['planning']['initial_window']=initial_window(result['month'])
