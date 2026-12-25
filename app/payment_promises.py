"""Operational promise/follow-up history. Never writes financial actuals."""
import json
from datetime import datetime,timezone,timedelta,date
import collection_planning as cp
from tally_errors import ConnectorError

SCHEMA='''
CREATE TABLE IF NOT EXISTS collection_promises(id INTEGER PRIMARY KEY,company TEXT NOT NULL,ledger_guid TEXT NOT NULL,amount INTEGER NOT NULL,promised_on TEXT NOT NULL,due_date TEXT NOT NULL,parent_id INTEGER,status TEXT NOT NULL,revision INTEGER NOT NULL,actor INTEGER NOT NULL,reviewer_id INTEGER,at TEXT NOT NULL,note TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_promise ON collection_promises(company,ledger_guid) WHERE status='open';
CREATE INDEX IF NOT EXISTS promise_party_history ON collection_promises(company,ledger_guid,id);
CREATE TABLE IF NOT EXISTS collection_followups(id INTEGER PRIMARY KEY,promise_id INTEGER NOT NULL,company TEXT NOT NULL,ledger_guid TEXT NOT NULL,kind TEXT NOT NULL,contact_date TEXT NOT NULL,outcome TEXT NOT NULL,next_action TEXT NOT NULL,next_date TEXT,actor INTEGER NOT NULL,at TEXT NOT NULL,note TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS followup_promise ON collection_followups(company,promise_id,id);
CREATE TABLE IF NOT EXISTS collection_escalation_settings(company TEXT,head_id INTEGER,threshold INTEGER NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,PRIMARY KEY(company,head_id));
CREATE TABLE IF NOT EXISTS collection_escalation_reviews(id INTEGER PRIMARY KEY,company TEXT NOT NULL,ledger_guid TEXT NOT NULL,through_id INTEGER NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,note TEXT NOT NULL);
'''


def migrate(db):db.executescript(SCHEMA)
def today():return datetime.now(timezone(timedelta(hours=5,minutes=30))).date().isoformat()


def day(value):
    try:return date.fromisoformat(value).isoformat()
    except (TypeError,ValueError):raise ConnectorError('Use valid calendar dates.')


def can_work(access,people,user,ledger):return cp.may_approve(access,user,ledger) or cp.may_draft(access,people,user,ledger)


def responsible_head(people,promise):
    if not promise:return None
    author=people.get(promise['actor'])
    return author if author and author['role']=='manager' else people.get(author['manager_id']) if author and author['role']=='salesperson' else people.get(promise['reviewer_id'])


def supervises(access,people,user,ledger,promise=None):
    if user['role']=='admin':return True
    if not cp.may_approve(access,user,ledger):return False
    if not promise:return True
    head=responsible_head(people,promise)
    if head and head['active'] and head['role']=='manager' and cp.may_approve(access,head,ledger):return head['id']==user['id']
    return True


def settings(db,company,head):
    row=db.execute('SELECT threshold FROM collection_escalation_settings WHERE company=? AND head_id IN (0,?) ORDER BY head_id DESC LIMIT 1',(company,head or 0)).fetchone()
    return row['threshold'] if row else 2


def inspect(db,company,ledger,as_of=None):
    as_of=as_of or today();promises=[dict(r) for r in db.execute('SELECT * FROM collection_promises WHERE company=? AND ledger_guid=? ORDER BY id',(company,ledger))]
    events=[dict(r) for r in db.execute('SELECT * FROM collection_followups WHERE company=? AND ledger_guid=? ORDER BY id',(company,ledger))];by={}
    for e in events:by.setdefault(e['promise_id'],[]).append(e)
    for p in promises:
        es=by.get(p['id'],[]);terminal=next((e for e in reversed(es) if e['kind'] in ('fulfilled','cancelled','superseded')),None)
        end=terminal['contact_date'] if terminal else as_of
        p['missed']=p['due_date']<end
        p['display_status']=('Fulfilled late · original deadline missed' if p['missed'] else 'Fulfilled on time') if p['status']=='fulfilled' else ('Revised after due · missed' if p['missed'] else 'Revised before due') if p['status']=='superseded' else ('Cancelled after due · missed' if p['missed'] else 'Cancelled before due') if p['status']=='cancelled' else 'Overdue / unconfirmed' if p['due_date']<as_of else 'Due today' if p['due_date']==as_of else 'Open'
        p['events']=es;p['followup_due']=es[-1]['next_date'] if es else None
    missed=[p for p in promises if p['missed']];ack=db.execute('SELECT * FROM collection_escalation_reviews WHERE company=? AND ledger_guid=? ORDER BY id DESC LIMIT 1',(company,ledger)).fetchone()
    token=cp.digest(dict(promises=[{k:v for k,v in p.items() if k!='events'} for p in promises],events=events,ack=dict(ack) if ack else None))
    return dict(promises=promises,missed_count=len(missed),latest_missed=max((p['id'] for p in missed),default=0),ack=dict(ack) if ack else None,token=token)


def view(connector,user,ledger):
    connector.guard(user)
    with connector.store.db() as db:
        cfg,company,access,people=cp.context(connector,db,user);l=cp.party(db,company,access,user,ledger,allow_inactive=user['role'] in ('admin','accounts'));data=inspect(db,company,ledger)
        head=cp.reviewer_for(people,user);threshold=settings(db,company,head['id'] if head else 0)
        data.update(ledger_guid=ledger,party_name=l['name'],today=today(),can_work=bool(l['active'] and can_work(access,people,user,l)),can_confirm=bool(l['active'] and supervises(access,people,user,l,data['promises'][-1] if data['promises'] else None)),threshold=threshold)
        if user['role'] in ('admin','accounts'):
            responsible=responsible_head(people,data['promises'][-1] if data['promises'] else None)
            threshold=settings(db,company,responsible['id'] if responsible and responsible['active'] and cp.may_approve(access,responsible,l) else 0);data['threshold']=threshold
        data['escalated']=data['missed_count']>=threshold and data['latest_missed']>((data['ack'] or {}).get('through_id',0))
        data['history_count']=len(data['promises']);data['promises']=data['promises'][-200:]
        return data


def action(connector,user,data):
    from tally_connector import now
    connector.guard(user)
    if user['role'] not in ('admin','manager','salesperson'):raise ConnectorError('Assigned team member or state head required for follow-ups.')
    op=data.get('operation');note=cp.note_value(data.get('note',''))
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the current operation to finish.')
    try:
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE');cfg,company,access,people=cp.context(connector,db,user)
            if op=='settings':
                if user['role'] not in ('admin','manager') or set(data)!={'operation','threshold','note'}:raise ConnectorError('State head sets its own escalation threshold; administrator sets company default.')
                threshold=data['threshold']
                if type(threshold) is not int or not 1<=threshold<=20:raise ConnectorError('Choose an escalation threshold from 1 to 20 missed promises.')
                head=0 if user['role']=='admin' else user['id']
                db.execute('INSERT INTO collection_escalation_settings VALUES(?,?,?,?,?) ON CONFLICT(company,head_id) DO UPDATE SET threshold=excluded.threshold,actor=excluded.actor,at=excluded.at',(company,head,threshold,user['id'],now()))
                connector.store.audit(db,user['id'],'promise_threshold',dict(company=company,head=head,threshold=threshold,note=note))
                return {'message':'Escalation threshold saved. Original missed-promise history is unchanged.'}
            ledger=data.get('ledger_guid');l=cp.party(db,company,access,user,ledger)
            if not can_work(access,people,user,l):raise ConnectorError('Follow-up is outside your assigned team/state/HQ.')
            status=inspect(db,company,ledger)
            if op=='ack':
                if set(data)!={'operation','ledger_guid','token','note'} or not supervises(access,people,user,l,status['promises'][-1] if status['promises'] else None):raise ConnectorError('State head acknowledgment required.')
                if data['token']!=status['token']:raise ConnectorError('Promise history changed. Reload before acknowledging.')
                if not status['latest_missed']:raise ConnectorError('There is no missed promise to acknowledge.')
                db.execute('INSERT INTO collection_escalation_reviews(company,ledger_guid,through_id,actor,at,note) VALUES(?,?,?,?,?,?)',(company,ledger,status['latest_missed'],user['id'],now(),note))
                connector.store.audit(db,user['id'],'promise_escalation_ack',dict(company=company,ledger_guid=ledger,through=status['latest_missed'],note=note))
                return {'message':'State head review recorded. Missed deadlines remain in history; a new miss can escalate again.'}
            if op in ('create','revise'):
                expected={'operation','ledger_guid','amount','promised_on','due_date','note'}|({'promise_id','revision'} if op=='revise' else set())
                if set(data)!=expected:raise ConnectorError('Exact promise amount/date fields required.')
                amount=cp.amount_value(data['amount']);promised=day(data['promised_on']);due=day(data['due_date'])
                if not amount or promised>today() or due<promised:raise ConnectorError('Promise amount must be positive; promise date cannot be future or after its due date.')
                parent=None
                if op=='revise':
                    parent=next((p for p in status['promises'] if p['id']==data['promise_id']),None)
                    if parent is None or parent['status']!='open' or type(data['revision']) is not int or parent['revision']!=data['revision']:raise ConnectorError('Open promise changed. Reload before revising.')
                    if parent['actor']!=user['id'] and not supervises(access,people,user,l,parent):raise ConnectorError('Only the author or assigned state head can revise this promise.')
                    if promised<parent['promised_on']:raise ConnectorError('A revised promise cannot predate the original promise.')
                    db.execute("UPDATE collection_promises SET status='superseded',revision=revision+1 WHERE id=?",(parent['id'],))
                    db.execute('INSERT INTO collection_followups(promise_id,company,ledger_guid,kind,contact_date,outcome,next_action,next_date,actor,at,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(parent['id'],company,ledger,'superseded',today(),'Revised promise','',None,user['id'],now(),note))
                elif any(p['status']=='open' for p in status['promises']):raise ConnectorError('A current promise already exists. Use Revise promise to preserve its history.')
                head=cp.reviewer_for(people,user)
                key=db.execute("INSERT INTO collection_promises(company,ledger_guid,amount,promised_on,due_date,parent_id,status,revision,actor,reviewer_id,at,note) VALUES(?,?,?,?,?,?,'open',1,?,?,?,?)",(company,ledger,amount,promised,due,parent['id'] if parent else None,user['id'],head['id'] if head else None,now(),note)).lastrowid
                connector.store.audit(db,user['id'],'promise_'+op,dict(company=company,ledger_guid=ledger,id=key,parent=parent['id'] if parent else None,amount=amount,due=due,note=note))
                return {'message':'Promise recorded. Previous dates and missed commitments are preserved; collections are unchanged.'}
            if op not in ('followup','fulfilled','cancelled') or set(data)!={'operation','ledger_guid','promise_id','revision','contact_date','outcome','next_action','next_date','note'}:raise ConnectorError('Exact follow-up fields required.')
            promise=next((p for p in status['promises'] if p['id']==data['promise_id']),None)
            if promise is None or promise['status']!='open' or type(data['revision']) is not int or promise['revision']!=data['revision']:raise ConnectorError('Open promise changed. Reload before updating.')
            contact=day(data['contact_date']);nxt=day(data['next_date']) if data['next_date'] else None
            if contact>today() or contact<promise['promised_on'] or nxt and nxt<today():raise ConnectorError('Contact/fulfilment date must be real and not future; next action cannot be in the past.')
            for key in ('outcome','next_action'):
                if not isinstance(data[key],str) or len(data[key])>300:raise ConnectorError('Use outcome/next action text up to 300 characters.')
            if op in ('fulfilled','cancelled') and not supervises(access,people,user,l,promise):raise ConnectorError('Only the assigned state head can confirm fulfilment or cancellation. Team reports are follow-up notes only.')
            if op=='cancelled':contact=today()  # A late cancellation cannot erase a missed deadline.
            db.execute('INSERT INTO collection_followups(promise_id,company,ledger_guid,kind,contact_date,outcome,next_action,next_date,actor,at,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(promise['id'],company,ledger,op,contact,data['outcome'],data['next_action'],nxt,user['id'],now(),note))
            db.execute('UPDATE collection_promises SET revision=revision+1,status=? WHERE id=?',('open' if op=='followup' else op,promise['id']))
            connector.store.audit(db,user['id'],'promise_'+op,dict(company=company,ledger_guid=ledger,promise_id=promise['id'],contact_date=contact,next_date=nxt,note=note))
        return {'message':'Follow-up/outcome recorded. This does not create or change Tally collection achievement.'}
    finally:connector.lock.release()


def decorate(db,cfg,user,result):
    company=cfg.get('verified_guid','');summaries=[];people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active FROM users')};access=cp.Access(db,cfg,people)
    head=cp.reviewer_for(people,user);threshold=settings(db,company,head['id'] if head else 0)
    candidates={r[0] for r in db.execute('SELECT DISTINCT ledger_guid FROM collection_promises WHERE company=?',(company,))}
    for l in result['dealers']:
        if l['guid'] not in candidates:continue
        data=inspect(db,company,l['guid'])
        if user['role']=='manager' and not supervises(access,people,user,l,data['promises'][-1] if data['promises'] else None):continue
        open_p=next((p for p in reversed(data['promises']) if p['status']=='open'),None)
        overdue=bool(open_p and open_p['due_date']<today());followup_due=bool(open_p and open_p['followup_due'] and open_p['followup_due']<=today())
        party_threshold=threshold
        if user['role'] in ('admin','accounts'):
            responsible=responsible_head(people,data['promises'][-1] if data['promises'] else None)
            party_threshold=settings(db,company,responsible['id'] if responsible and responsible['active'] and cp.may_approve(access,responsible,l) else 0)
        escalated=data['missed_count']>=party_threshold and data['latest_missed']>((data['ack'] or {}).get('through_id',0))
        if open_p or escalated:summaries.append(dict(ledger_guid=l['guid'],party_name=l['name'],promise={k:v for k,v in open_p.items() if k!='events'} if open_p else None,missed_count=data['missed_count'],threshold=party_threshold,escalated=escalated,overdue=overdue,followup_due=followup_due,can_work=can_work(access,people,user,l)))
    result['promise_attention']=dict(threshold=threshold,today=today(),open_count=sum(bool(r['promise']) for r in summaries),overdue_count=sum(r['overdue'] for r in summaries),escalated_count=sum(r['escalated'] for r in summaries),rows=sorted(summaries,key=lambda r:(not r['escalated'],not r['overdue'],r['party_name']))[:200],total_rows=len(summaries))
