"""App-only monthly target governance. No Tally transport or writeback."""
import calendar
import csv
import hashlib
import io
import json
import re
from datetime import date
from decimal import Decimal,ROUND_HALF_UP
from tally_errors import ConnectorError
from tally_access import Access

MAX_AMOUNT=9000000000000000
SCHEMA='''
CREATE TABLE IF NOT EXISTS collection_plan_drafts(company TEXT,month TEXT,ledger_guid TEXT,amount INTEGER NOT NULL,baseline_revision INTEGER NOT NULL,revision INTEGER NOT NULL,status TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,note TEXT NOT NULL,review_note TEXT NOT NULL,root TEXT NOT NULL,PRIMARY KEY(company,month,ledger_guid));
CREATE TABLE IF NOT EXISTS collection_plan_history(id INTEGER PRIMARY KEY,company TEXT NOT NULL,month TEXT NOT NULL,ledger_guid TEXT,action TEXT NOT NULL,before_value TEXT,after_value TEXT,actor INTEGER NOT NULL,at TEXT NOT NULL,note TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS collection_plan_history_month ON collection_plan_history(company,month,id);
CREATE TABLE IF NOT EXISTS collection_month_states(company TEXT,month TEXT,state TEXT NOT NULL,revision INTEGER NOT NULL,closed_id INTEGER,PRIMARY KEY(company,month));
CREATE TABLE IF NOT EXISTS collection_month_versions(id INTEGER PRIMARY KEY,company TEXT NOT NULL,month TEXT NOT NULL,snapshot TEXT NOT NULL,financial_digest TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,note TEXT NOT NULL);
'''


def migrate(db):
    db.executescript(SCHEMA)
    import collection_schedule
    collection_schedule.migrate(db)
    columns={r['name'] for r in db.execute('PRAGMA table_info(collection_targets)')}
    for key,definition in [('revision','INTEGER NOT NULL DEFAULT 1'),('reason',"TEXT NOT NULL DEFAULT ''"),('owner_snapshot','INTEGER'),('owner_basis',"TEXT NOT NULL DEFAULT 'unknown_legacy'")]:
        if key not in columns:db.execute('ALTER TABLE collection_targets ADD COLUMN '+key+' '+definition)
    draft_columns={r['name'] for r in db.execute('PRAGMA table_info(collection_plan_drafts)')}
    for key,definition in [('reviewer_id','INTEGER'),('author_role',"TEXT NOT NULL DEFAULT ''"),('fresh_only_confirmed','INTEGER NOT NULL DEFAULT 0')]:
        if key not in draft_columns:db.execute('ALTER TABLE collection_plan_drafts ADD COLUMN '+key+' '+definition)
    # Existing Phase 3 drafts were created only by managers. Route their own
    # pending plans back to those state heads without touching approved targets.
    db.execute("UPDATE collection_plan_drafts SET reviewer_id=actor,author_role='manager' WHERE author_role='' AND EXISTS (SELECT 1 FROM users u WHERE u.id=actor AND u.role='manager')")



def month_value(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}',value):raise ConnectorError('Choose a valid calendar month.')
    try:date.fromisoformat(value+'-01')
    except ValueError:raise ConnectorError('Choose a valid calendar month.')
    return value


def note_value(value,required=False):
    if not isinstance(value,str) or len(value)>1000 or required and not value.strip():raise ConnectorError('Enter a reason (up to 1000 characters).')
    return value.strip()


def amount_value(value):
    if type(value) is not int or not 0<=value<=MAX_AMOUNT:raise ConnectorError('Target must be a nonnegative amount in whole paise.')
    return value


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def state(db,company,month):
    row=db.execute('SELECT * FROM collection_month_states WHERE company=? AND month=?',(company,month)).fetchone()
    return dict(row) if row else dict(company=company,month=month,state='open',revision=0,closed_id=None)


def ensure_open(db,company,month):
    if state(db,company,month)['state']=='closed':raise ConnectorError('This month is closed. Administrator must reopen it with a reason before changes.')


def accepted_vouchers(db,company,month):
    return {r['guid']:json.loads(r['payload']) for r in db.execute('SELECT v.guid,v.payload FROM tally_vouchers v JOIN tally_receipt_members m ON m.company=v.company AND m.voucher_guid=v.guid WHERE m.company=? AND m.month=? AND v.active=1',(company,month))}


def close_token(db,company,month):
    source=db.execute('SELECT run_id,calculation_status FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(company,month)).fetchone()
    targets=[dict(r) for r in db.execute('SELECT * FROM collection_targets WHERE company=? AND month=? ORDER BY ledger_guid',(company,month))]
    drafts=[dict(r) for r in db.execute('SELECT * FROM collection_plan_drafts WHERE company=? AND month=? ORDER BY ledger_guid',(company,month))]
    from carry_forward import token_rows
    schedules=[dict(r) for r in db.execute('SELECT * FROM collection_schedule_plans WHERE company=? AND month=? ORDER BY ledger_guid',(company,month))]
    return digest(dict(schedules=schedules,carry=token_rows(db,company,month),state=state(db,company,month),source=dict(source) if source else None,targets=targets,drafts=drafts,vouchers=accepted_vouchers(db,company,month),directory=[dict(r) for r in db.execute('SELECT guid,name,parent,active,salesperson_id FROM tally_ledgers WHERE company=? ORDER BY guid',(company,))]))


def context(connector,db,user):
    connector.guard(user)
    cfg=connector.settings(db);company=cfg.get('verified_guid','')
    if not company:raise ConnectorError('Read the Tally dealer directory first.')
    people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active FROM users')}
    actor=people.get(user['id'])
    if not actor or not actor['active'] or actor['role']!=user['role']:raise ConnectorError('User authority changed; sign in again.')
    return cfg,company,Access(db,cfg,people),people


def party(db,company,access,user,guid,allow_inactive=False):
    if not isinstance(guid,str) or not guid:raise ConnectorError('Choose a saved party.')
    from bank_hold import held
    if held(company,guid):raise ConnectorError('Unidentified receipts cannot be assigned a dealer target.')
    row=db.execute('SELECT * FROM tally_ledgers WHERE company=? AND guid=? AND dealer=1',(company,guid)).fetchone()
    if row is None or not row['active'] and not allow_inactive or not access.visible(user,dict(row)):raise ConnectorError('Party is outside your authorised active dealers.')
    return dict(row)


def may_approve(access,user,ledger):
    if user['role']=='admin':return True
    return bool(user['role']=='manager' and ledger['active'] and access.covering(user['id'],access.ids.get(ledger['parent'])))


def reviewer_for(people,user):
    actor=people.get(user['id'])
    if user['role']=='manager':return actor if actor and actor['active'] else None
    head=people.get(actor['manager_id']) if actor else None
    return head if head and head['active'] and head['role']=='manager' else None


def may_draft(access,people,user,ledger):
    if user['role']!='salesperson' or not access.visible(user,ledger):return False
    head=reviewer_for(people,user)
    return bool(head and may_approve(access,head,ledger))


def may_review(access,user,draft,ledger):
    return bool(user['role']=='admin' or may_approve(access,user,ledger) and draft['reviewer_id']==user['id'])


def valid_author(access,people,draft,ledger):
    author=people.get(draft['actor'])
    if not author or not author['active'] or author['role']!=draft['author_role'] or not access.visible(author,ledger):return False
    if author['role']=='manager':return bool(draft['reviewer_id']==author['id'] and may_approve(access,author,ledger))
    if author['role']=='salesperson':
        head=reviewer_for(people,author)
        return bool(head and head['id']==draft['reviewer_id'] and may_approve(access,head,ledger))
    return False


def target_row(db,company,month,guid):
    row=db.execute('SELECT * FROM collection_targets WHERE company=? AND month=? AND ledger_guid=?',(company,month,guid)).fetchone()
    return dict(row) if row else None


def draft_row(db,company,month,guid):
    row=db.execute('SELECT * FROM collection_plan_drafts WHERE company=? AND month=? AND ledger_guid=?',(company,month,guid)).fetchone()
    return dict(row) if row else None


def history(connector,db,user,company,month,guid,action,before,after,note):
    from tally_connector import now
    db.execute('INSERT INTO collection_plan_history(company,month,ledger_guid,action,before_value,after_value,actor,at,note) VALUES(?,?,?,?,?,?,?,?,?)',
        (company,month,guid,action,json.dumps(before,sort_keys=True),json.dumps(after,sort_keys=True),user['id'],now(),note))
    connector.store.audit(db,user['id'],'collection_plan_'+action,dict(company=company,month=month,ledger_guid=guid,before=before,after=after,note=note))


def check_revision(old,value,label):
    if type(value) is not int or value<0 or value!=(old['revision'] if old else 0):raise ConnectorError(label+' changed since you opened it. Reload before saving.')


def check_total(db,company,month):
    # Keep JSON/browser arithmetic exact for the combined target too.
    from carry_forward import totals
    if sum(r['target'] for r in db.execute('SELECT target FROM collection_targets WHERE company=? AND month=?',(company,month)))+sum(totals(db,company,month).values())>9007199254740991:
        raise ConnectorError('Combined monthly target exceeds the supported exact amount. Nothing saved.')


def approve_amount(connector,db,user,cfg,company,month,ledger,amount,old,note):
    from tally_connector import now
    if old and old['target']==amount:
        history(connector,db,user,company,month,ledger['guid'],'confirmed_unchanged',old,old,note)
        return
    revision=(old['revision'] if old else 0)+1
    db.execute('INSERT INTO collection_targets(company,month,ledger_guid,target,actor,at,revision,reason,owner_snapshot,owner_basis) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(company,month,ledger_guid) DO UPDATE SET target=excluded.target,actor=excluded.actor,at=excluded.at,revision=excluded.revision,reason=excluded.reason,owner_snapshot=excluded.owner_snapshot,owner_basis=excluded.owner_basis',
        (company,month,ledger['guid'],amount,user['id'],now(),revision,note,ledger['salesperson_id'],'at_approval'))
    history(connector,db,user,company,month,ledger['guid'],'approved',old,target_row(db,company,month,ledger['guid']),note)


def save_items(connector,db,user,cfg,company,access,month,items,note,fresh_confirmed=False):
    people=access.people
    from tally_connector import now
    if not isinstance(items,list) or not 1<=len(items)<=10000:raise ConnectorError('Choose between 1 and 10,000 parties.')
    ensure_open(db,company,month);prepared=[];seen=set()
    for item in items:
        if not isinstance(item,dict) or set(item)!={'ledger_guid','target','expected_revision','expected_draft_revision'}:raise ConnectorError('Exact party amount and plan revisions required.')
        guid=item['ledger_guid']
        if not isinstance(guid,str) or guid in seen:raise ConnectorError('Duplicate or invalid party. Nothing saved.')
        from carry_forward import rows as carry_rows
        seen.add(guid);ledger=party(db,company,access,user,guid)
        if carry_rows(db,company,month,guid) and not fresh_confirmed:raise ConnectorError('Confirm this fresh target is additional to carried obligations; it must not include them again.')
        amount=amount_value(item['target']);old=target_row(db,company,month,guid);draft=draft_row(db,company,month,guid)
        check_revision(old,item['expected_revision'],'Approved target');check_revision(draft,item['expected_draft_revision'],'Draft plan')
        import collection_schedule
        if collection_schedule.has_schedule(db,company,month,guid):raise ConnectorError('This party has dated targets. Use its dated target editor.')
        if user['role']=='manager' and not may_approve(access,user,ledger):raise ConnectorError('State/HQ approval authority is required for this party.')
        if user['role']=='salesperson' and not may_draft(access,people,user,ledger):raise ConnectorError('Prepare targets only for your authorised parties under your assigned state head.')
        if user['role']=='manager' and draft and draft['status'] in ('draft','submitted') and not may_review(access,user,draft,ledger):raise ConnectorError('This draft belongs to another state head/team.')
        if user['role']=='manager' and draft and draft['status'] in ('draft','submitted') and not valid_author(access,people,draft,ledger):raise ConnectorError('Team or author authority changed. Reject the old plan before preparing a current target.')
        if user['role']=='salesperson' and draft and draft['status']=='submitted':raise ConnectorError('A submitted plan is awaiting review. Withdraw it before changing it.')
        if user['role']=='salesperson' and draft and draft['status']=='draft' and draft['actor']!=user['id']:raise ConnectorError('Another user owns this draft. Its assigned state head must review it.')
        prepared.append((ledger,amount,old,draft))
    for ledger,amount,old,draft in prepared:
        guid=ledger['guid']
        if user['role'] in ('admin','manager','salesperson'):
            approve_amount(connector,db,user,cfg,company,month,ledger,amount,old,note or 'Initial target approved within assigned authority.')
            if draft and draft['status'] in ('draft','submitted'):
                db.execute("UPDATE collection_plan_drafts SET status='superseded',revision=revision+1,review_note=? WHERE company=? AND month=? AND ledger_guid=?",(note,company,month,guid))
                history(connector,db,user,company,month,guid,'superseded',draft,draft_row(db,company,month,guid),note)
        else:
            db.execute('INSERT INTO collection_plan_drafts(company,month,ledger_guid,amount,baseline_revision,revision,status,actor,at,note,review_note,root,reviewer_id,author_role,fresh_only_confirmed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(company,month,ledger_guid) DO UPDATE SET amount=excluded.amount,baseline_revision=excluded.baseline_revision,revision=excluded.revision,status=excluded.status,actor=excluded.actor,at=excluded.at,note=excluded.note,review_note=excluded.review_note,root=excluded.root,reviewer_id=excluded.reviewer_id,author_role=excluded.author_role,fresh_only_confirmed=excluded.fresh_only_confirmed',
                (company,month,guid,amount,old['revision'] if old else 0,(draft['revision'] if draft else 0)+1,'draft',user['id'],now(),note,'',cfg['dealer_group'],reviewer_for(people,user)['id'],user['role'],int(fresh_confirmed)))
            history(connector,db,user,company,month,guid,'draft_saved',draft,draft_row(db,company,month,guid),note)
    check_total(db,company,month)
    return {'message':str(len(prepared))+' target(s) saved.'}


def plan_action(connector,user,data):
    if str(data.get('operation','')).startswith('schedule-'):
        import collection_schedule
        return collection_schedule.mutate(connector,user,data)
    connector.guard(user)
    if user['role'] not in ('admin','manager','salesperson'):raise ConnectorError('An authorised state head or team member is required for collection planning.')
    month=month_value(data.get('month'));op=data.get('operation');note=note_value(data.get('note',''),False)
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the current sync or calculation to finish.')
    try:
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE');cfg,company,access,people=context(connector,db,user);ensure_open(db,company,month)
            if op=='save':
                if set(data)-{'fresh_only_confirmed'}!={'month','operation','note','items'}:raise ConnectorError('Exact planning fields required.')
                return save_items(connector,db,user,cfg,company,access,month,data['items'],note,data.get('fresh_only_confirmed') is True)
            if op=='import':
                if user['role']=='salesperson':raise ConnectorError('Bulk planning is available to admin and State Head only.')
                if set(data)-{'fresh_only_confirmed'}!={'month','operation','note','csv'} or not isinstance(data['csv'],str) or len(data['csv'].encode())>1024*1024:raise ConnectorError('Use a target CSV under 1 MiB.')
                reader=csv.DictReader(io.StringIO(data['csv'].lstrip('\ufeff')),strict=True)
                fields=['Party ID','Party','Target (INR)','Approved revision','Draft revision']
                if reader.fieldnames!=fields:raise ConnectorError('Use the downloaded target template and preserve its five columns.')
                items=[]
                for index,row in enumerate(reader,2):
                    if index>10001 or None in row or any(v is None for v in row.values()):raise ConnectorError('CSV row count/columns are invalid. Nothing saved.')
                    if not row['Target (INR)'].strip():continue
                    value=row['Target (INR)'].strip()
                    if not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2})?',value):raise ConnectorError('Invalid target on CSV row '+str(index)+'. Use digits and at most two decimals, without commas.')
                    try:rev=int(row['Approved revision']);draft=int(row['Draft revision'])
                    except ValueError:raise ConnectorError('Do not change revision columns in the target template.')
                    items.append(dict(ledger_guid=row['Party ID'],target=int(Decimal(value)*100),expected_revision=rev,expected_draft_revision=draft))
                return save_items(connector,db,user,cfg,company,access,month,items,note,data.get('fresh_only_confirmed') is True)
            if op not in ('submit','approve','reject','withdraw') or set(data)!={'month','operation','note','items'}:raise ConnectorError('Unknown planning action or fields.')
            if op in ('approve','reject') and user['role'] not in ('admin','manager'):raise ConnectorError('Only the assigned state head or administrator can approve or reject targets.')
            items=data['items'];prepared=[];seen=set()
            if not isinstance(items,list) or not 1<=len(items)<=10000:raise ConnectorError('Select pending draft plans.')
            for item in items:
                if not isinstance(item,dict) or set(item)!={'ledger_guid','revision'}:raise ConnectorError('Exact draft identity and revision required.')
                guid=item['ledger_guid']
                if not isinstance(guid,str) or guid in seen:raise ConnectorError('Duplicate or invalid draft selection.')
                seen.add(guid);ledger=party(db,company,access,user,guid,allow_inactive=op=='reject' and user['role']=='admin');draft=draft_row(db,company,month,guid);check_revision(draft,item['revision'],'Draft plan')
                if op in ('approve','reject') and (not draft or not may_review(access,user,draft,ledger)):raise ConnectorError('Target review is outside your assigned state/HQ or team.')
                if not draft or op!='reject' and draft['root']!=cfg['dealer_group']:raise ConnectorError('Draft source group changed. Review a new plan.')
                if op in ('submit','withdraw') and draft['actor']!=user['id']:raise ConnectorError('Only the draft author can submit or withdraw it.')
                expected='draft' if op=='submit' else 'submitted'
                if draft['status']!=expected and not (op=='reject' and draft['status']=='draft') and not (op=='approve' and draft['status']=='draft' and draft['actor']==user['id'] and user['role']=='manager'):raise ConnectorError('Draft status changed. Reload before this action.')
                old=target_row(db,company,month,guid)
                if op in ('submit','approve'):
                    from carry_forward import rows as carry_rows
                    if carry_rows(db,company,month,guid) and not draft['fresh_only_confirmed']:raise ConnectorError('Carried obligations changed. Resave a distinct fresh target before approval.')
                    if (old['revision'] if old else 0)!=draft['baseline_revision']:raise ConnectorError('Approved target changed. Create a fresh draft against its current revision.')
                    if not valid_author(access,people,draft,ledger):raise ConnectorError('Draft author, team or state/HQ authority changed. Resave a current plan before approval.')
                prepared.append((ledger,draft,old))
            for ledger,draft,old in prepared:
                guid=ledger['guid'];status={'submit':'submitted','approve':'approved','reject':'rejected','withdraw':'draft'}[op]
                if op=='approve':approve_amount(connector,db,user,cfg,company,month,ledger,draft['amount'],old,note+' | Team plan: '+draft['note'])
                db.execute('UPDATE collection_plan_drafts SET status=?,revision=revision+1,review_note=? WHERE company=? AND month=? AND ledger_guid=?',(status,note,company,month,guid))
                history(connector,db,user,company,month,guid,op,draft,draft_row(db,company,month,guid),note)
            check_total(db,company,month)
            return {'message':str(len(prepared))+' plan(s) '+{'submit':'submitted for approval','approve':'approved and locked','reject':'rejected with reason','withdraw':'returned to draft'}[op]+'.'}
    except csv.Error as error:raise ConnectorError('Malformed CSV. Nothing saved.') from error
    finally:connector.lock.release()


def save_target(connector,user,data):
    """Compatible single-party entry; new clients send complete revisions/reason."""
    allowed={'month','ledger_guid','target','expected_target','expected_revision','expected_draft_revision','reason','fresh_only_confirmed'}
    if set(data)-allowed or not {'month','ledger_guid','target','expected_target'}<=set(data):raise ConnectorError('Exact target fields required.')
    # Legacy clients are accepted only for a first target; approved edits require
    # revision tokens and an explicit reason, so old tabs cannot bypass locking.
    if 'expected_revision' not in data and data['expected_target'] is not None:raise ConnectorError('Approved targets are locked. Reload and enter a revision reason.')
    return plan_action(connector,user,dict(month=data['month'],operation='save',note=data.get('reason',''),fresh_only_confirmed=data.get('fresh_only_confirmed') is True,items=[dict(ledger_guid=data['ledger_guid'],target=data['target'],expected_revision=data.get('expected_revision',0),expected_draft_revision=data.get('expected_draft_revision',0))]))


def decorate(db,cfg,user,result):
    company=cfg.get('verified_guid','');month=result['month'];ids={d['guid'] for d in result['dealers']};admin=user['role']=='admin'
    current=state(db,company,month);closed=None
    if current['closed_id']:
        row=db.execute('SELECT * FROM collection_month_versions WHERE id=?',(current['closed_id'],)).fetchone();closed=dict(row) if row else None
    targets={r['ledger_guid']:dict(r) for r in db.execute('SELECT * FROM collection_targets WHERE company=? AND month=?',(company,month)) if r['ledger_guid'] in ids}
    people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active FROM users')}
    access=Access(db,cfg,people);ledgers={d['guid']:d for d in result['dealers']}
    approval_ids={guid for guid,l in ledgers.items() if may_approve(access,user,l)}
    draft_ids={guid for guid,l in ledgers.items() if may_draft(access,people,user,l)}
    drafts=[]
    for row in db.execute('SELECT * FROM collection_plan_drafts WHERE company=? AND month=?',(company,month)):
        d=dict(row);guid=d['ledger_guid']
        if guid not in ids:continue
        if not (admin or d['actor']==user['id'] or may_review(access,user,d,ledgers[guid])):continue
        d['author_name']=people.get(d['actor'],{}).get('name','Former user')
        d['reviewer_name']=people.get(d['reviewer_id'],{}).get('name','Unavailable state head')
        d['can_review']=may_review(access,user,d,ledgers[guid])
        drafts.append(d)
    result['target_details']=targets
    can_plan=bool(approval_ids or draft_ids) and current['state']=='open'
    result['can_set_targets']=can_plan
    result['planning']=dict(state=current['state'],revision=current['revision'],drafts=drafts if user['role'] in ('admin','manager','salesperson') else [],can_plan=can_plan,can_approve=bool(approval_ids) and current['state']=='open',can_submit=bool(draft_ids) and current['state']=='open',approval_party_ids=sorted(approval_ids),draft_party_ids=sorted(draft_ids),can_close=admin and current['state']=='open',can_reopen=admin and current['state']=='closed',token=close_token(db,company,month) if admin else None)
    if current['state']=='closed' and closed:
        snap=json.loads(closed['snapshot']);visible={k:v for k,v in snap['party_collections'].items() if k in ids}
        result['party_collections']=visible
        result['collection_targets']={k:v for k,v in snap['targets'].items() if k in ids}
        result['target_details']={k:v for k,v in snap['target_details'].items() if k in ids}
        result['dealers']=[dict(d,active=1) for d in snap['dealers'] if d['guid'] in ids]
        result['achievement_ready']=True
        frozen_period=snap.get('receipt_period')
        result['achievement_period']=dict(coverage_from=frozen_period['coverage_from'],coverage_to=frozen_period['coverage_to'],full_month=True) if frozen_period else None
        result['can_set_targets']=False
        result['planning'].update(closed_at=closed['at'],closed_note=closed['note'],frozen=True)
        result['totals'].update(gross_receipts=sum(p['gross_receipts'] for p in visible.values()),returned_amount=sum(p['returned_amount'] for p in visible.values()),receipts=sum(p['net_collections'] for p in visible.values()))
    if user['role'] in ('admin','manager'):
        rows=db.execute('SELECT * FROM collection_plan_history WHERE company=? AND month=? ORDER BY id DESC',(company,month))
        # Apply scope BEFORE the limit; unrelated parties cannot consume it.
        result['planning']['history']=[]
        for row in rows:
            if row['ledger_guid'] not in ids and not (admin and row['ledger_guid'] is None):continue
            result['planning']['history'].append(dict(row))
            if len(result['planning']['history'])==100:break

    import collection_schedule
    collection_schedule.decorate(db,company,user,result,json.loads(closed['snapshot']) if current['state']=='closed' and closed else None)


def month_action(connector,user,data):
    from tally_connector import now
    connector.guard(user,True)
    if set(data)!={'month','operation','note','expected_token'}:raise ConnectorError('Exact month, reason and current state token required.')
    month=month_value(data['month']);op=data['operation'];note=note_value(data['note'])
    if op not in ('close','reopen'):raise ConnectorError('Choose close or reopen.')
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the current operation to finish.')
    try:
        # View uses the existing permission rules and accepted period evidence.
        view=connector.view(user,month)
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE');cfg,company,_,_=context(connector,db,user);current=state(db,company,month)
            if data['expected_token']!=close_token(db,company,month):raise ConnectorError('Month changed since you opened it. Reload before closing or reopening.')
            if op=='close':
                if current['state']!='open':raise ConnectorError('Month is already closed.')
                last=date.fromisoformat(month+'-'+str(calendar.monthrange(int(month[:4]),int(month[5:]))[1]))
                if last>=date.today():raise ConnectorError('Close only a completed calendar month.')
                if not view['achievement_ready'] or not view['month_complete']:raise ConnectorError('Full-month accepted collections are required before closing.')
                if db.execute("SELECT 1 FROM collection_plan_drafts WHERE company=? AND month=? AND status IN ('draft','submitted')",(company,month)).fetchone():raise ConnectorError('Resolve or reject pending draft/submitted plans before closing.')
                if db.execute("SELECT 1 FROM collection_schedule_plans WHERE company=? AND month=? AND status='submitted'",(company,month)).fetchone():raise ConnectorError('Resolve pending dated target changes before closing.')
                vouchers=accepted_vouchers(db,company,month)
                snapshot={k:view[k] for k in ('party_collections','dealers','target_details','receipt_period','collection_source','collection_schedules')}
                if 'b2b_collection' in view:snapshot['b2b_collection']=view['b2b_collection']
                active_ids={d['guid'] for d in view['dealers'] if d['active']}
                snapshot['dealers']=[d for d in snapshot['dealers'] if d['guid'] in active_ids]
                snapshot['party_collections']={k:v for k,v in snapshot['party_collections'].items() if k in active_ids}
                snapshot['target_details']={k:v for k,v in snapshot['target_details'].items() if k in active_ids}
                snapshot['targets']={k:v for k,v in view['collection_targets'].items() if k in active_ids}
                snapshot['fresh_targets']={k:v for k,v in view['collection_fresh_targets'].items() if k in active_ids}
                snapshot['carry_components']={k:v for k,v in view['carry_components'].items() if k in active_ids}
                snapshot['attribution_rule']='Approved target owner recorded at approval; existing legacy targets have unknown original owner. Company actuals count once. Visibility always follows current permissions.'
                closed_id=db.execute('INSERT INTO collection_month_versions(company,month,snapshot,financial_digest,actor,at,note) VALUES(?,?,?,?,?,?,?)',(company,month,json.dumps(snapshot,sort_keys=True),financial_digest(vouchers,True),user['id'],now(),note)).lastrowid
                newstate='closed'
            else:
                if current['state']!='closed':raise ConnectorError('Month is already open.')
                closed_id=current['closed_id'];newstate='open'
            db.execute('INSERT INTO collection_month_states VALUES(?,?,?,?,?) ON CONFLICT(company,month) DO UPDATE SET state=excluded.state,revision=excluded.revision,closed_id=excluded.closed_id',(company,month,newstate,current['revision']+1,closed_id))
            history(connector,db,user,company,month,None,op,current,state(db,company,month),note)
        return {'message':('Month closed. Approved targets and accepted collections are frozen. Future corrections require reopening and recalculation.' if op=='close' else 'Month reopened with an audit reason. Recalculate saved data to review any held financial corrections before closing again.')}
    finally:connector.lock.release()


def financial_digest(vouchers,outside=False):
    if not outside:
        # Preserve exact legacy closed-month digests.
        return digest({k:v for k,v in vouchers.items() if any(r['category'] in ('receipt','reversal') for r in v['rows']) or v.get('b2b_rows')})
    # New snapshots freeze Receipt Register evidence, independent of retired approvals.
    from b2b_collections import receipt_source
    return digest({k:{a:b for a,b in v.items() if a!='b2b_rows'} for k,v in vouchers.items() if any(r['category'] in ('receipt','reversal') for r in v['rows']) or receipt_source(v)})


def closed_calculation(db,company,month,vouchers,pending):
    current=state(db,company,month)
    if current['state']!='closed':return None
    row=db.execute('SELECT financial_digest,snapshot FROM collection_month_versions WHERE id=?',(current['closed_id'],)).fetchone()
    if not row:raise ConnectorError('Closed-month evidence is missing. No financial data applied.')
    automatic=json.loads(row['snapshot']).get('b2b_collection',{}).get('format')=='automatic_outside_v1'
    if pending or row['financial_digest']!=financial_digest(vouchers,automatic):return 'closed_revision'
    return 'ready'
