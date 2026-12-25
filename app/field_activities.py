"""App-only monthly field targets, submissions and audited approval history.

Uses the saved HQ directory and current access grants. Never reads/writes Tally
and never changes collection or seasonal-sales financial data.
"""
import hashlib
import json
import re
import sqlite3
from datetime import date,datetime,timezone,timedelta
from tally_access import Access
from tally_errors import ConnectorError

KINDS={'dealer_visit':'Dealer visit','farmer_meeting':'Farmer meeting','demonstration':'Demonstration'}
STATUSES={'draft','submitted','approved','returned','rejected','withdrawn'}
SCHEMA='''
CREATE TABLE IF NOT EXISTS field_targets(id INTEGER PRIMARY KEY,company TEXT NOT NULL,month TEXT NOT NULL,person INTEGER NOT NULL,hq TEXT NOT NULL,hq_name TEXT NOT NULL,person_name TEXT NOT NULL,kind TEXT NOT NULL,target INTEGER NOT NULL,revision INTEGER NOT NULL,UNIQUE(company,month,person,hq,kind));
CREATE TABLE IF NOT EXISTS field_activities(id INTEGER PRIMARY KEY,company TEXT NOT NULL,person INTEGER NOT NULL,hq TEXT NOT NULL,hq_name TEXT NOT NULL,person_name TEXT NOT NULL,kind TEXT NOT NULL,date TEXT NOT NULL,event_time TEXT NOT NULL,location TEXT NOT NULL,participants INTEGER NOT NULL,dealer_guid TEXT,outcome TEXT NOT NULL,next_action TEXT NOT NULL,next_date TEXT NOT NULL,status TEXT NOT NULL,revision INTEGER NOT NULL,created_by INTEGER NOT NULL,submitted_by INTEGER,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,event_key TEXT NOT NULL,UNIQUE(company,event_key));
CREATE INDEX IF NOT EXISTS field_activity_month ON field_activities(company,date,id);
CREATE TABLE IF NOT EXISTS field_history(entity TEXT NOT NULL,entity_id INTEGER NOT NULL,revision INTEGER NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,action TEXT NOT NULL,reason TEXT NOT NULL,snapshot TEXT NOT NULL,UNIQUE(entity,entity_id,revision));
CREATE TABLE IF NOT EXISTS field_requests(company TEXT NOT NULL,actor INTEGER NOT NULL,token TEXT NOT NULL,digest TEXT NOT NULL,activity INTEGER NOT NULL,PRIMARY KEY(company,actor,token));
'''

def now():return datetime.now(timezone.utc).isoformat()
def today():return datetime.now(timezone(timedelta(hours=5,minutes=30))).date()
def month(value):
    if not isinstance(value,str) or not re.fullmatch(r'(?:19|20)\d{2}-(?:0[1-9]|1[0-2])',value):raise ConnectorError('Choose a valid activity month.')
    return value
def whole(value,label,low=0,high=100000):
    if type(value) is not int or not low<=value<=high:raise ConnectorError('Enter a valid whole number for '+label+'.')
    return value
def text(value,label,limit=150,required=True):
    if not isinstance(value,str) or len(value)>limit or (required and not value.strip()):raise ConnectorError('Enter '+label+'.')
    return value.strip()
def iso(value,label):
    if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):raise ConnectorError('Choose a valid '+label+'.')
    try:return date.fromisoformat(value)
    except ValueError:raise ConnectorError('Choose a valid '+label+'.')
def norm(value):return ' '.join(value.casefold().split())
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()

class Scope:
    def __init__(self,db,connector,user):
        self.user=user;self.uid=user['id'];self.role=user['role'];self.cfg=connector.settings(db);self.company=self.cfg.get('verified_guid','')
        self.people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active,must_change FROM users')}
        actor=self.people.get(self.uid)
        if not actor or not actor['active'] or actor['must_change'] or actor['role']!=self.role:raise ConnectorError('Sign in again to refresh field activity authority.')
        self.access=Access(db,self.cfg,self.people);self.wide=self.role in ('admin','accounts')
        parents={g['parent'] for g in self.access.groups.values()}
        self.hqs={self.access.ids[g['name']]:dict(id=self.access.ids[g['name']],name=g['name'],path=list(self.access.paths[g['name']])) for g in self.access.groups.values() if g['name'] in self.access.paths and g['name'] not in parents and g['name']!=self.access.root}
        self.dealers={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=? AND active=1',(self.company,))}
        self.staff={k:p for k,p in self.people.items() if p['role']=='salesperson'}
        self.hq_cache={}
        if self.role=='manager':
            if self.uid in self.access.managed:self.manager_hqs=set(self.hqs)&self.access.manageable(user)
            else:self.manager_hqs={self.access.ids.get(d['parent']) for d in self.dealers.values() if self.access.visible(user,d)}&self.hqs.keys()
        else:self.manager_hqs=set()

    def person_hqs(self,uid):
        if uid not in self.hq_cache:
            if uid in self.access.managed:allowed={h for h in self.hqs if self.access.covering(uid,h)}
            else:allowed={self.access.ids.get(d['parent']) for d in self.dealers.values() if d['salesperson_id']==uid}&self.hqs.keys()
            self.hq_cache[uid]=set(allowed)
        return self.hq_cache[uid]

    def visible(self,row):
        if self.wide:return True
        if self.role=='salesperson':return row['person']==self.uid and row['hq'] in self.person_hqs(self.uid)
        p=self.staff.get(row['person'])
        return bool(p and p['manager_id']==self.uid and row['hq'] in self.manager_hqs)

    def can_manage(self,row):return self.role=='admin' or self.role=='manager' and self.visible(row)

    def choices(self,uid):
        p=self.staff.get(uid)
        if not p or not p['active']:return set()
        if self.role=='salesperson' and uid!=self.uid:return set()
        if self.role=='manager' and p['manager_id']!=self.uid:return set()
        if self.role not in ('admin','manager','salesperson'):return set()
        allowed=self.person_hqs(uid)
        return allowed&self.manager_hqs if self.role=='manager' else allowed

    def assignee(self,uid,hq):
        whole(uid,'salesperson',1,2147483647)
        if not isinstance(hq,str) or hq not in self.choices(uid):raise ConnectorError('Choose an active team salesperson and an authorised HQ. Assign saved HQ access first if none is available.')
        return self.staff[uid],self.hqs[hq]

    def dealer_allowed(self,uid,hq,guid):
        d=self.dealers.get(guid);p=self.people.get(uid)
        return bool(d and p and self.access.ids.get(d['parent'])==hq and self.access.visible(p,d))

def history(db,scope,entity,key):
    table='field_targets' if entity=='target' else 'field_activities'
    r=db.execute('SELECT * FROM '+table+' WHERE company=? AND id=?',(scope.company,key)).fetchone()
    if not r or not scope.visible(r):raise ConnectorError('Record is outside your current field activity access.')
    if entity=='target' and scope.role not in ('admin','manager'):raise ConnectorError('Target history is available to admin and State Head only.')
    events=[]
    for row in db.execute('SELECT * FROM field_history WHERE entity=? AND entity_id=? ORDER BY revision DESC',(entity,key)):
        if scope.role not in ('admin','manager'):continue
        e=dict(row);snapshot=json.loads(e.pop('snapshot'))
        if not scope.visible(snapshot):continue
        e['snapshot']=snapshot;e['actor_name']=scope.people.get(e['actor'],{}).get('name','Former user');events.append(e)
    return dict(record=dict(r),history=events[:200],history_total=len(events))

def decorate(scope,row):
    r=dict(row);r['person_name']=scope.people.get(r['person'],{}).get('name',r['person_name']);r['hq_name']=scope.hqs.get(r['hq'],{}).get('name',r['hq_name'])
    r['can_edit']=bool(r['status'] in ('draft','returned') and ((scope.role=='salesperson' and r['person']==scope.uid) or scope.can_manage(r)) and r['hq'] in scope.choices(r['person']))
    r['can_withdraw']=r['status'] in ('draft','submitted','returned') and (scope.role=='salesperson' and r['person']==scope.uid or scope.can_manage(r))
    r['can_approve']=scope.can_manage(r) and r['status']=='submitted' and r['submitted_by']!=scope.uid
    r['can_return']=scope.can_manage(r) and r['status'] in ('submitted','approved','rejected','withdrawn')
    r['can_reject']=scope.can_manage(r) and r['status'] in ('submitted','approved')
    d=scope.dealers.get(r['dealer_guid']);r['dealer_name']=d['name'] if d and (scope.wide or scope.access.visible(scope.user,d)) else 'Dealer outside current access' if r['dealer_guid'] else ''
    return r

def view(connector,user,query):
    connector.guard(user)
    with connector.store.db() as db:
        db.execute('BEGIN');scope=Scope(db,connector,user)
        entity='activity' if query.get('activity_id') else 'target' if query.get('target_id') else None
        if entity:
            raw=query.get(entity+'_id')
            if not isinstance(raw,str) or not raw.isdigit():raise ConnectorError('Invalid record ID.')
            result=history(db,scope,entity,int(raw))
            if entity=='activity':
                result['record']=decorate(scope,result['record'])
                photo=db.execute('SELECT photo,latitude,longitude FROM score_photo WHERE company=? AND activity=?',(scope.company,int(raw))).fetchone()
                if photo:result['record'].update(dict(photo))
            return result
        m=month(query.get('month') or today().strftime('%Y-%m'));kind=query.get('kind','');person=query.get('person','');hq=query.get('hq','');status=query.get('status','')
        if kind and kind not in KINDS or status and status not in STATUSES:raise ConnectorError('Choose an available activity type/status.')
        if person and (not isinstance(person,str) or not person.isdigit()):raise ConnectorError('Invalid salesperson filter.')
        raw_offset=query.get('offset','0')
        if not isinstance(raw_offset,str) or not raw_offset.isdigit() or int(raw_offset)>1000000:raise ConnectorError('Invalid activity page.')
        offset=int(raw_offset)
        def selected(r):return scope.visible(r) and (not kind or kind==r['kind']) and (not person or int(person)==r['person']) and (not hq or hq==r['hq'])
        targets=[dict(r) for r in db.execute('SELECT * FROM field_targets WHERE company=? AND month=?',(scope.company,m)) if selected(r)]
        activities=[dict(r) for r in db.execute('SELECT * FROM field_activities WHERE company=? AND date>=? AND date<=? ORDER BY date DESC,event_time DESC,id DESC',(scope.company,m+'-01',m+'-31')) if selected(r)]
        rows={}
        for t in targets:
            k=(t['person'],t['hq'],t['kind']);rows[k]=dict(person=t['person'],hq=t['hq'],kind=t['kind'],person_name=scope.people.get(t['person'],{}).get('name',t['person_name']),hq_name=scope.hqs.get(t['hq'],{}).get('name',t['hq_name']),target=t['target'],target_id=t['id'],revision=t['revision'],approved=0,submitted=0,draft=0,returned=0,rejected=0,withdrawn=0)
        for a in activities:
            k=(a['person'],a['hq'],a['kind'])
            r=rows.setdefault(k,dict(person=a['person'],hq=a['hq'],kind=a['kind'],person_name=scope.people.get(a['person'],{}).get('name',a['person_name']),hq_name=scope.hqs.get(a['hq'],{}).get('name',a['hq_name']),target=None,target_id=None,revision=0,approved=0,submitted=0,draft=0,returned=0,rejected=0,withdrawn=0))
            r[a['status']]+=1
        for r in rows.values():
            r['remaining']=max(0,r['target']-r['approved']) if r['target'] is not None else None
            r['achievement']=round(100*r['approved']/r['target'],2) if r['target'] else None
            r['can_target']=scope.can_manage(r) and r['hq'] in scope.choices(r['person'])
        people=[dict(id=p['id'],name=p['name'],active=bool(p['active']),manager_id=p['manager_id'],hqs=sorted(scope.choices(k))) for k,p in scope.staff.items() if scope.wide or scope.role=='salesperson' and k==scope.uid or scope.role=='manager' and p['manager_id']==scope.uid]
        options_hqs=set().union(*(set(p['hqs']) for p in people))
        if scope.wide:options_hqs|=scope.hqs.keys()
        elif scope.role=='manager':options_hqs|=scope.manager_hqs
        hqs=[scope.hqs[h] for h in sorted(options_hqs)]
        dealers=[]
        if scope.role in ('admin','manager','salesperson'):
            for guid,d in scope.dealers.items():
                hid=scope.access.ids.get(d['parent'])
                eligible=[p['id'] for p in people if hid in p['hqs'] and scope.dealer_allowed(p['id'],hid,guid)]
                if eligible:dealers.append(dict(guid=guid,name=d['name'],hq=hid,people=eligible))
        filtered=[a for a in activities if not status or a['status']==status]
        can_record=any(p['active'] and p['hqs'] for p in people) and scope.role in ('admin','manager','salesperson')
        return dict(month=m,today=today().isoformat(),kinds=KINDS,people=people,hqs=hqs,dealers=dealers,can_record=can_record,can_target=scope.role in ('admin','manager','salesperson'),
            rows=sorted(rows.values(),key=lambda r:(r['person_name'].casefold(),r['hq_name'].casefold(),r['kind'])),activities=[decorate(scope,a) for a in filtered[offset:offset+100]],activity_total=len(filtered),offset=offset,
            summary=dict(target=sum(t['target'] for t in targets),approved=sum(a['status']=='approved' for a in activities),submitted=sum(a['status']=='submitted' for a in activities),remaining=sum(r['remaining'] or 0 for r in rows.values())),
            message='App records only. One approved event counts once; attendance is separate. Each person/HQ/activity target is measured separately. No Tally connection is used.')

def record_change(db,connector,user,entity,key,action,reason):
    table='field_targets' if entity=='target' else 'field_activities'
    r=dict(db.execute('SELECT * FROM '+table+' WHERE id=?',(key,)).fetchone())
    db.execute('INSERT INTO field_history VALUES(?,?,?,?,?,?,?,?)',(entity,key,r['revision'],user['id'],now(),action,reason,json.dumps(r,ensure_ascii=False,sort_keys=True)))
    connector.store.audit(db,user['id'],'field_'+action,dict(company=r['company'],entity=entity,id=key,revision=r['revision'],reason=reason))
    return dict(message='Saved. Submitted farmer meetings with photos count immediately in Performance.',id=key,revision=r['revision'])

def mutate(connector,user,data):
    connector.guard(user)
    with connector.store.lock,connector.store.db() as db:
        db.execute('BEGIN IMMEDIATE');scope=Scope(db,connector,user);op=data.get('operation')
        if scope.role=='accounts':raise ConnectorError('Accounts has read-only field activity access.')
        if not scope.company:raise ConnectorError('Configure the company and saved HQ directory first. No live connection is needed once saved.')
        if op=='target':
            if scope.role not in ('admin','manager') and not (scope.role=='salesperson' and data.get('kind')=='farmer_meeting' and data.get('month','')>=today().isoformat()[:7]):raise ConnectorError('State Head or administrator approves team activity targets.')
            m=month(data.get('month'));uid=data.get('person');hid=data.get('hq');p,h=scope.assignee(uid,hid)
            kind=data.get('kind');n=whole(data.get('target'),'target');reason=text(data.get('reason',''),'a target revision reason',1000,required=False)
            if not isinstance(kind,str) or kind not in KINDS:raise ConnectorError('Choose an activity type.')
            old=db.execute('SELECT * FROM field_targets WHERE company=? AND month=? AND person=? AND hq=? AND kind=?',(scope.company,m,uid,hid,kind)).fetchone();revision=whole(data.get('revision'),'target revision',0,2147483647)
            if scope.role=='salesperson' and old:raise ConnectorError('The State Head can revise an existing target.')
            if revision!=(old['revision'] if old else 0):raise ConnectorError('Target changed. Refresh before revising.')
            if old:
                key=old['id'];db.execute('UPDATE field_targets SET target=?,revision=revision+1 WHERE id=?',(n,key))
            else:key=db.execute('INSERT INTO field_targets(company,month,person,hq,hq_name,person_name,kind,target,revision) VALUES(?,?,?,?,?,?,?,?,1)',(scope.company,m,uid,hid,h['name'],p['name'],kind,n)).lastrowid
            return record_change(db,connector,user,'target',key,'target_saved',reason)
        if op=='save':
            key=whole(data.get('id',0),'activity ID',0,2147483647);old=db.execute('SELECT * FROM field_activities WHERE company=? AND id=?',(scope.company,key)).fetchone() if key else None
            if key and (not old or not scope.visible(old)):raise ConnectorError('Activity is outside your current team/HQ access.')
            if old and old['status'] not in ('draft','returned'):raise ConnectorError('Only draft or returned activities can be edited. Approved records need a reviewer correction first.')
            uid=data.get('person');hid=data.get('hq');p,h=scope.assignee(uid,hid)
            if old and scope.role=='salesperson' and old['person']!=uid:raise ConnectorError('Staff cannot transfer an activity to another person.')
            kind=data.get('kind');status=data.get('status')
            if not isinstance(kind,str) or kind not in KINDS or not isinstance(status,str) or status not in ('draft','submitted'):raise ConnectorError('Choose an activity type and draft/submitted status.')
            day=iso(data.get('date'),'activity date')
            if not 1900<=day.year<=2099:raise ConnectorError('Activity year must be between 1900 and 2099.')
            if day>today():raise ConnectorError('Completed field activities cannot have future dates. Plan future work through targets.')
            at=text(data.get('event_time'),'event time',5)
            if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',at):raise ConnectorError('Use a valid 24-hour event time.')
            farmer=kind=='farmer_meeting'
            place=text(data.get('location',''),'place',200,status=='submitted');attendance=whole(data.get('participants',0),'attendance',1 if status=='submitted' and not farmer else 0)
            outcome=text(data.get('outcome',''),'an outcome',2000,status=='submitted');next_action=text(data.get('next_action',''),'a next action (or no further action)',1000,status=='submitted' and not farmer)
            next_date=text(data.get('next_date',''),'next action date',10,False)
            if next_date and iso(next_date,'next action date')<day:raise ConnectorError('Next action date cannot be before the activity.')
            dealer=data.get('dealer_guid') or None
            if dealer is not None and (not isinstance(dealer,str) or len(dealer)>150):raise ConnectorError('Choose a valid saved dealer.')
            if dealer and not scope.dealer_allowed(uid,hid,dealer):raise ConnectorError('Dealer is outside this salesperson/HQ access.')
            if status=='submitted' and kind=='dealer_visit' and not dealer:raise ConnectorError('Choose the visited dealer from the authorised HQ.')
            reason=text(data.get('reason',''),'a correction/on-behalf reason',1000,required=False)
            revision=whole(data.get('revision',0),'activity revision',0,2147483647)
            if revision!=(old['revision'] if old else 0):raise ConnectorError('Activity changed. Refresh before saving.')
            record=dict(person=uid,hq=hid,hq_name=h['name'],person_name=p['name'],kind=kind,date=day.isoformat(),event_time=at,location=place,participants=attendance,dealer_guid=dealer,outcome=outcome,next_action=next_action,next_date=next_date,status=status)
            # One lead record per event, including joint staff attendance. Notes
            # or participant edits cannot create a second copy of the same event.
            token=data.get('token')
            event_key=('draft:'+str(key) if key else 'draft:'+digest([scope.uid,token])) if status=='draft' else digest([hid,kind,day.isoformat(),at,norm(place),dealer])
            request_digest=digest(dict(record,reason=reason))
            if not key:
                if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',token):raise ConnectorError('Refresh the activity form for a valid submission key.')
                previous=db.execute('SELECT * FROM field_requests WHERE company=? AND actor=? AND token=?',(scope.company,scope.uid,token)).fetchone()
                if previous:
                    if previous['digest']!=request_digest:raise ConnectorError('Submission key already used for different contents. Reopen the form.')
                    saved=db.execute('SELECT * FROM field_activities WHERE id=?',(previous['activity'],)).fetchone()
                    if not scope.visible(saved):raise ConnectorError('Saved activity is outside your current access.')
                    return dict(message='This activity was already saved. No duplicate was created.',id=saved['id'],revision=saved['revision'])
            elif old['person']!=uid and scope.role=='salesperson':raise ConnectorError('Staff cannot change the lead salesperson.')
            values=dict(record,company=scope.company,revision=revision+1,created_by=old['created_by'] if old else scope.uid,submitted_by=scope.uid if status=='submitted' else None,created_at=old['created_at'] if old else now(),updated_at=now(),event_key=event_key)
            try:
                if key:
                    db.execute('UPDATE field_activities SET '+','.join(k+'=?' for k in values)+' WHERE id=?',(*values.values(),key))
                else:
                    key=db.execute('INSERT INTO field_activities('+','.join(values)+') VALUES('+','.join('?' for _ in values)+')',tuple(values.values())).lastrowid
                    db.execute('INSERT INTO field_requests VALUES(?,?,?,?,?)',(scope.company,scope.uid,token,request_digest,key))
            except sqlite3.IntegrityError:raise ConnectorError('This event is already recorded. Open its existing record; one lead event counts once.')
            if farmer and status=='submitted':
                __import__('scorecard').save_photo(db,scope.company,key,data)
            return record_change(db,connector,user,'activity',key,'activity_'+status,reason)
        if op in ('approve','return','reject','withdraw'):
            key=whole(data.get('id'),'activity ID',1,2147483647);old=db.execute('SELECT * FROM field_activities WHERE company=? AND id=?',(scope.company,key)).fetchone()
            if not old or not scope.visible(old):raise ConnectorError('Activity is outside your current team/HQ access.')
            if whole(data.get('revision'),'activity revision',1,2147483647)!=old['revision']:raise ConnectorError('Activity changed. Refresh before reviewing.')
            reason=text(data.get('reason',''),'a review/withdrawal reason',1000,required=False);state=old['status']
            if op=='withdraw':
                if not (scope.role=='salesperson' and old['person']==scope.uid or scope.can_manage(old)) or state not in ('draft','submitted','returned'):raise ConnectorError('Only an unapproved activity can be withdrawn by its owner or team reviewer.')
                destination='withdrawn'
            else:
                if not scope.can_manage(old):raise ConnectorError('Current State Head or administrator review required.')
                if op=='approve':
                    if state!='submitted':raise ConnectorError('Only submitted activities can be approved.')
                    if old['submitted_by']==scope.uid:raise ConnectorError('You cannot approve your own submission. Another authorised reviewer must review it.')
                    destination='approved'
                elif op=='return':
                    if state not in ('submitted','approved','rejected','withdrawn'):raise ConnectorError('This activity is not available for return/correction.')
                    destination='returned'
                else:
                    if state not in ('submitted','approved'):raise ConnectorError('Only submitted or approved activities can be rejected.')
                    destination='rejected'
            db.execute('UPDATE field_activities SET status=?,revision=revision+1,updated_at=? WHERE id=?',(destination,now(),key))
            return record_change(db,connector,user,'activity',key,'activity_'+destination,reason)
        raise ConnectorError('Unknown field activity action.')
