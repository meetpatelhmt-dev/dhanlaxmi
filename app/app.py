"""Phase 1 local review application. Python 3.10+, standard library only."""
from tally_connector import Connector, ConnectorError
import argparse
import gzip
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
ROLES = {'admin', 'manager', 'accounts', 'salesperson'}
SETUP_KEYS = {'tally_version', 'tally_location', 'company', 'financial_years', 'bill_wise', 'salesperson_mapping', 'sales_basis', 'receipt_policy', 'review_notes'}

SESSION_AGE=180*86400
DEVICE_AGE=365*86400

def device_digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

class Problem(Exception):
    def __init__(self, message, status=400):
        self.message, self.status = message, status

def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ':' + hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 260000).hex()

def password_ok(password, encoded):
    return hmac.compare_digest(password_hash(password, encoded.split(':')[0]), encoded)

def text(value, label, maximum=150, required=True):
    if not isinstance(value, str) or len(value.strip()) > maximum or (required and not value.strip()):
        raise Problem('Enter a valid ' + label + '.')
    return value.strip()

def integer(value, label):
    if isinstance(value, bool):
        raise Problem('Invalid ' + label)
    try:
        return int(value)
    except (TypeError, ValueError):
        raise Problem('Invalid ' + label)

def new_password(value):
    if not isinstance(value, str) or len(value) < 12 or len(value) > 128:
        raise Problem('Password must contain 12–128 characters.')
    return value

class Store:
    def __init__(self, directory, *, collections_checkpoint_trial=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.dbfile = self.directory / 'review.sqlite3'
        self.lock = threading.Lock()
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT NOT NULL, username TEXT UNIQUE COLLATE NOCASE NOT NULL, role TEXT NOT NULL, manager_id INTEGER, active INTEGER NOT NULL DEFAULT 1, password TEXT NOT NULL, must_change INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS territories(id INTEGER PRIMARY KEY, name TEXT NOT NULL, state TEXT NOT NULL, hq TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS dealers(id INTEGER PRIMARY KEY, name TEXT NOT NULL, territory_id INTEGER NOT NULL, salesperson_id INTEGER, balance INTEGER NOT NULL, old_dues INTEGER, age_days INTEGER);
            CREATE TABLE IF NOT EXISTS collection(id INTEGER PRIMARY KEY, dealer_id INTEGER, month TEXT, fresh INTEGER, carried INTEGER, receipt INTEGER, missed INTEGER);
            CREATE TABLE IF NOT EXISTS sales(id INTEGER PRIMARY KEY, dealer_id INTEGER, season TEXT, product TEXT, unit TEXT, target REAL, gross REAL, returns REAL);
            CREATE TABLE IF NOT EXISTS meetings(id INTEGER PRIMARY KEY, salesperson_id INTEGER, month TEXT, kind TEXT, target INTEGER, completed INTEGER, outcome TEXT);
            CREATE TABLE IF NOT EXISTS mobile_registration(uid INTEGER PRIMARY KEY,device TEXT NOT NULL,registered INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER, csrf TEXT, expires REAL);
            CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at TEXT, actor INTEGER, action TEXT, detail TEXT);
            CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS attempts(key TEXT PRIMARY KEY, failures INTEGER, until REAL);
            ''')
            db.executescript(__import__('inbox').SCHEMA)
            if not db.execute('SELECT COUNT(*) FROM users').fetchone()[0]:
                self.seed(db)
        self.connector = Connector(self, collections_checkpoint_trial=collections_checkpoint_trial)
        with self.db() as db:
            db.execute('CREATE INDEX IF NOT EXISTS bell_lookup ON tally_ledgers(company,name)')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.dbfile, timeout=15)
        from compact_storage import decoded_row, unpack
        db.row_factory = decoded_row
        db.create_function("sc_unpack", 1, unpack)
        try:
            with db:
                yield db
        finally:
            db.close()

    def seed(self, db):
        credentials = []
        people = [('Company Administrator','admin','admin',None),('West Team Manager','manager.west','manager',None),('Accounts Reviewer','accounts','accounts',None),('West Salesperson','sales.west','salesperson',2),('East Salesperson','sales.east','salesperson',6),('East Team Manager','manager.east','manager',None)]
        for i,(name,username,role,manager) in enumerate(people,1):
            password = secrets.token_urlsafe(15)
            credentials.append(f'{username:<18} {password}')
            db.execute('INSERT INTO users VALUES(?,?,?,?,?,1,?,1)',(i,name,username,role,manager,password_hash(password)))
        db.executemany('INSERT INTO territories VALUES(?,?,?,?)',[(1,'North Gujarat','Gujarat','Himatnagar'),(2,'Central Gujarat','Gujarat','Vadodara'),(3,'East Rajasthan','Rajasthan','Kota')])
        db.executemany('INSERT INTO dealers VALUES(?,?,?,?,?,?,?)',[(1,'Sample Dealer A',1,4,40000000,20000000,242),(2,'Sample Dealer B',1,4,18000000,18000000,548),(3,'Sample Dealer C',2,4,-2500000,0,None),(4,'Sample Dealer D',3,5,35000000,10000000,215),(5,'Sample Dealer E',3,5,12500000,None,None),(6,'Sample Unassigned Dealer',2,None,9000000,0,45)])
        db.executemany('INSERT INTO collection VALUES(?,?,?,?,?,?,?)',[(1,1,'2026-11',15000000,0,6000000,2),(2,2,'2026-11',5000000,2500000,1000000,3),(3,4,'2026-11',10000000,0,7000000,1),(4,5,'2026-11',4000000,0,0,0),(5,1,'2026-10',20000000,0,8000000,2)])
        db.executemany('INSERT INTO sales VALUES(?,?,?,?,?,?,?,?)',[(1,1,'Rabi 2026–27','Sample Maize Hybrid','packet',1000,700,100),(2,2,'Rabi 2026–27','Sample Wheat Variety','kg',2000,1500,100),(3,4,'Rabi 2026–27','Sample Maize Hybrid','packet',800,600,40),(4,5,'Rabi 2026–27','Sample Wheat Variety','kg',1500,900,0)])
        db.executemany('INSERT INTO meetings VALUES(?,?,?,?,?,?,?)',[(1,4,'2026-11','Dealer visit',10,6,'Discussed overdue payments; next follow-up recorded in sample.'),(2,4,'2026-11','Farmer meeting',4,2,'Product demonstration requested.'),(3,5,'2026-11','Dealer visit',8,5,'Seasonal demand reviewed.'),(4,5,'2026-11','Demonstration',3,1,'Follow-up meeting proposed.')])
        initial = {key:'' for key in SETUP_KEYS}
        initial['sales_basis'] = 'Proposed: sales quantity less returns; confirm with owner.'
        db.executemany('INSERT INTO config VALUES(?,?)',[(k,json.dumps(v)) for k,v in initial.items()])
        path = self.directory / 'FIRST_RUN_CREDENTIALS.txt'
        path.write_text('LOCAL SAMPLE REVIEW ONLY\nChange your password on first login. Do not share this file.\n\nUsername           Initial password\n'+'\n'.join(credentials)+'\n',encoding='utf-8')
        try:
            path.chmod(0o600)
        except OSError:
            pass

    @staticmethod
    def audit(db, actor, action, detail):
        db.execute('INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)',(datetime.now(timezone.utc).isoformat(),actor,action,json.dumps(detail,ensure_ascii=False)))

    def login(self, username, password, address, *, mobile=False, device=None):
        username = text(username, 'username', 80).lower()
        if not isinstance(password,str) or len(password)>128:
            raise Problem('Invalid username or password.',401)
        keys = ['ip:'+address, 'user:'+username]
        with self.lock, self.db() as db:
            for key in keys:
                a = db.execute('SELECT * FROM attempts WHERE key=?',(key,)).fetchone()
                if a and a['failures'] >= (30 if key.startswith('ip:') else 8) and a['until'] > time.time():
                    raise Problem('Too many attempts. Try again in 15 minutes.',429)
            user = db.execute('SELECT * FROM users WHERE username=? AND active=1',(username,)).fetchone()
            valid = password_ok(password,user['password'] if user else password_hash('invalid-password-check', '0'*32))
            if not user or not valid:
                for key in keys:
                    old = db.execute('SELECT * FROM attempts WHERE key=?',(key,)).fetchone()
                    failures = old['failures']+1 if old and old['until']>time.time() else 1
                    db.execute('INSERT OR REPLACE INTO attempts VALUES(?,?,?)',(key,failures,time.time()+900))
                db.commit()
                raise Problem('Invalid username or password.',401)
            db.execute('DELETE FROM attempts WHERE key=?',('user:'+username,))
            if user['role']=='salesperson':
                if not mobile or not device:
                    raise Problem('Please use your registered phone.',403)
                digest=device_digest(device)
                row=db.execute('SELECT device FROM mobile_registration WHERE uid=?',(user['id'],)).fetchone()
                if row and not hmac.compare_digest(row[0],digest):
                    raise Problem('Phone already linked. Ask Admin to reset device access.',403)
                if not row:
                    db.execute('INSERT INTO mobile_registration VALUES(?,?,?)',(user['id'],digest,int(time.time())))
                db.execute('DELETE FROM sessions WHERE user_id=?',(user['id'],))
            token,csrf = secrets.token_urlsafe(32),secrets.token_urlsafe(32)
            db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            db.execute('INSERT INTO sessions VALUES(?,?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),user['id'],csrf,time.time()+SESSION_AGE))
            self.audit(db,user['id'],'login',{})
            return token,csrf

    def auth(self, token, *, mobile=False, device=None):
        with self.db() as db:
            row=db.execute('SELECT u.*,s.csrf FROM sessions s JOIN users u ON u.id=s.user_id WHERE token=? AND expires>? AND u.active=1',(hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone()
            if not row:
                raise Problem('Please log in.',401)
            if row['role']=='salesperson':
                reg=db.execute('SELECT device FROM mobile_registration WHERE uid=?',(row['id'],)).fetchone()
                if not mobile or not device or not reg or not hmac.compare_digest(reg[0],device_digest(device)):
                    raise Problem('Sign in on the registered phone.',401)
            return dict(row)

    @staticmethod
    def public_user(row):
        return {key:row[key] for key in ('id','name','username','role','manager_id','active','must_change')}

    def scope(self, db, user):
        if user['role'] in ('admin','accounts'):
            return [r['id'] for r in db.execute('SELECT id FROM dealers')]
        if user['role']=='manager':
            return [r['id'] for r in db.execute('SELECT d.id FROM dealers d JOIN users u ON u.id=d.salesperson_id WHERE u.manager_id=? AND u.active=1',(user['id'],))]
        return [r['id'] for r in db.execute('SELECT id FROM dealers WHERE salesperson_id=?',(user['id'],))]

    def state(self,user, month='2026-11'):
        with self.db() as db:
            public=self.public_user(user)
            if user['must_change']:
                return {'user':public,'csrf':user['csrf'],'must_change':True}
            ids=set(self.scope(db,user))
            dealers=[dict(r) for r in db.execute('SELECT * FROM dealers') if r['id'] in ids]
            people=[dict(r) for r in db.execute('SELECT * FROM users')]
            if user['role']=='manager':
                people=[r for r in people if r['manager_id']==user['id'] or r['id']==user['id']]
            elif user['role']=='salesperson':
                people=[r for r in people if r['id'] in (user['id'],user['manager_id'])]
            visible_territories={r['territory_id'] for r in dealers}
            territories=[dict(r) for r in db.execute('SELECT * FROM territories') if user['role'] in ('admin','accounts') or r['id'] in visible_territories]
            staff_ids={r['salesperson_id'] for r in dealers if r['salesperson_id']}
            # Meetings are scoped to team membership, even if the employee has no dealers.
            staff_ids.update(r['id'] for r in people if r['role']=='salesperson' and r['active'])
            collections=[dict(r) for r in db.execute('SELECT * FROM collection WHERE month=?',(month,)) if r['dealer_id'] in ids]
            sales=[dict(r) for r in db.execute('SELECT * FROM sales') if r['dealer_id'] in ids]
            meetings=[dict(r) for r in db.execute('SELECT * FROM meetings WHERE month=?',(month,)) if r['salesperson_id'] in staff_ids]
            return {'user':public,'csrf':user['csrf'],'sample':True,'month':month,'months':['2026-11','2026-10'],'users':[self.public_user(r) for r in people],'territories':territories,'dealers':dealers,'collections':collections,'sales':sales,'meetings':meetings,'setup':{r['key']:json.loads(r['value']) for r in db.execute('SELECT * FROM config')} if user['role']=='admin' else {},'sync':{'connected':False,'last_success':None,'message':'Not connected — sample data only. Read-only connector planned for Phase 2.'}}

    def workspace_state(self,user):
        with self.db() as db:
            public=self.public_user(user)
            if user['must_change']:return dict(user=public,csrf=user['csrf'],must_change=True)
            people=[dict(r) for r in db.execute('SELECT * FROM users')]
            if user['role']=='manager':people=[r for r in people if r['manager_id']==user['id'] or r['id']==user['id']]
            elif user['role']=='salesperson':people=[r for r in people if r['id'] in (user['id'],user['manager_id'])]
            # One recovery key per active company and user. Never include it in exports or client caches.
            company=self.connector.settings(db).get('verified_guid') or ''
            db.execute('CREATE TABLE IF NOT EXISTS device_draft_keys(company TEXT,uid INTEGER,secret TEXT NOT NULL,PRIMARY KEY(company,uid))')
            scope=(company,user['id'])
            row=db.execute('SELECT secret FROM device_draft_keys WHERE company=? AND uid=?',scope).fetchone()
            if not row:
                db.execute('INSERT OR IGNORE INTO device_draft_keys VALUES(?,?,?)',(*scope,secrets.token_hex(32)))
                row=db.execute('SELECT secret FROM device_draft_keys WHERE company=? AND uid=?',scope).fetchone()
            return dict(user=public,csrf=user['csrf'],office_only=getattr(self,'cloud',False),sample=False,draftKey=row[0],users=[self.public_user(r) for r in people],territories=[],dealers=[],collections=[],sales=[],meetings=[],setup={})

    def mutate(self,user,path,data):
        if path=='/api/performance':
            try:return __import__('scorecard').request(self.connector,user,{},data)
            except ConnectorError as error:raise Problem(str(error))
            except (TypeError,ValueError,KeyError):raise Problem('Invalid performance request.')
        if path=='/api/field-activities':
            try:
                import field_activities
                return field_activities.mutate(self.connector,user,data)
            except ConnectorError as error:raise Problem(str(error))
        if path=='/api/invoice-ageing/preferences':
            try:
                import ageing_integration
                return ageing_integration.save_preferences(self.connector,user,data)
            except ConnectorError as error:raise Problem(str(error))
        if path=='/api/seasonal':
            try:
                import seasonal_sales
                return seasonal_sales.mutate(self.connector,user,data)
            except ConnectorError as error:raise Problem(str(error))
        if path.startswith('/api/tally/'):
            delegated=user['role']=='manager' and path in ('/api/tally/group-access','/api/tally/group-revoke','/api/tally/collection-target','/api/tally/collection-plan','/api/tally/collection-carry','/api/tally/collection-followup')
            team_planning=user['role']=='salesperson' and path in ('/api/tally/collection-target','/api/tally/collection-plan','/api/tally/collection-followup')
            if user['must_change'] or (user['role']!='admin' and not delegated and not team_planning and not (path in ('/api/tally/reconcile','/api/tally/payment-review','/api/tally/payment-review-batch','/api/tally/calculate-saved') and user['role']=='accounts')):
                raise Problem('Connector administration requires company administrator access.',403)
            try:
                return self.connector.dispatch(user,path,data)
            except ConnectorError as error:
                raise Problem(str(error))
        with self.lock,self.db() as db:
            if path=='/api/password':
                current=data.get('current','')
                if not isinstance(current,str) or not password_ok(current,user['password']):
                    raise Problem('Current password is incorrect.')
                password=new_password(data.get('password'))
                if password_ok(password,user['password']):
                    raise Problem('Choose a different password.')
                db.execute('UPDATE users SET password=?,must_change=0 WHERE id=?',(password_hash(password),user['id']))
                db.execute('DELETE FROM sessions WHERE user_id=?',(user['id'],))
                self.audit(db,user['id'],'password_changed',{})
                return {'message':'Password changed. Please log in again.'}
            if user['must_change']:
                raise Problem('Change your initial password first.',403)
            if user['role']!='admin':
                raise Problem('Only the company administrator can change foundation settings.',403)
            if path=='/api/users':
                uid=integer(data.get('id',0),'user ID')
                name=text(data.get('name'),'name')
                username=text(data.get('username'),'username',80).lower()
                if not all(c.isascii() and (c.isalnum() or c in '._-') for c in username):
                    raise Problem('Use letters, numbers, dots, hyphens or underscores for username.')
                role=data.get('role')
                if role not in ROLES:
                    raise Problem('Invalid role.')
                active=1 if data.get('active',True) is True else 0
                manager=integer(data['manager_id'],'manager') if data.get('manager_id') else None
                if role!='salesperson':
                    manager=None
                if manager and not db.execute("SELECT id FROM users WHERE id=? AND role='manager' AND active=1",(manager,)).fetchone():
                    raise Problem('Choose an active manager.')
                old=db.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone() if uid else None
                if uid and not old:
                    raise Problem('User not found.',404)
                if uid==user['id'] and (not active or role!='admin'):
                    raise Problem('You cannot deactivate or demote your own administrator account.')
                if old and old['role']=='manager' and (role!='manager' or not active) and db.execute('SELECT 1 FROM users WHERE manager_id=?',(uid,)).fetchone():
                    raise Problem('Reassign this manager’s team before changing their role/status.')
                if old and old['role']=='salesperson' and (role!='salesperson' or not active) and (db.execute('SELECT 1 FROM dealers WHERE salesperson_id=?',(uid,)).fetchone() or db.execute('SELECT 1 FROM tally_ledgers WHERE salesperson_id=?',(uid,)).fetchone()):
                    raise Problem('Reassign or unassign this salesperson’s dealers first.')
                try:
                    if uid:
                        db.execute('UPDATE users SET name=?,username=?,role=?,manager_id=?,active=? WHERE id=?',(name,username,role,manager,active,uid))
                        db.execute('DELETE FROM sessions WHERE user_id=?',(uid,))
                    else:
                        password=new_password(data.get('password'))
                        uid=db.execute('INSERT INTO users(name,username,role,manager_id,active,password) VALUES(?,?,?,?,?,?)',(name,username,role,manager,active,password_hash(password))).lastrowid
                except sqlite3.IntegrityError:
                    raise Problem('That username already exists.')
                self.audit(db,user['id'],'user_saved',{'id':uid,'role':role,'active':active,'manager_id':manager})
            elif path=='/api/reset-device':
                uid=integer(data.get('id'),'user ID')
                if uid==user['id'] or not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():
                    raise Problem('Select another active account.')
                db.execute('DELETE FROM mobile_registration WHERE uid=?',(uid,))
                db.execute('DELETE FROM sessions WHERE user_id=?',(uid,))
                self.audit(db,user['id'],'device_reset',{'id':uid})
                return {'message':'Access revoked. The next login requires credentials.'}
            elif path=='/api/reset-password':
                uid=integer(data.get('id'),'user ID')
                if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():
                    raise Problem('User not found.',404)
                password=new_password(data.get('password'))
                db.execute('UPDATE users SET password=?,must_change=1 WHERE id=?',(password_hash(password),uid))
                db.execute('DELETE FROM sessions WHERE user_id=?',(uid,))
                self.audit(db,user['id'],'password_reset',{'id':uid})
            elif path=='/api/territories':
                tid=integer(data.get('id',0),'territory ID')
                values=(text(data.get('name'),'territory'),text(data.get('state'),'state'),text(data.get('hq'),'HQ'))
                duplicate=db.execute('SELECT id FROM territories WHERE lower(name)=lower(?) AND lower(state)=lower(?) AND lower(hq)=lower(?) AND id<>?',(*values,tid)).fetchone()
                if duplicate:
                    raise Problem('This territory/HQ already exists.')
                if tid:
                    if not db.execute('SELECT 1 FROM territories WHERE id=?',(tid,)).fetchone():
                        raise Problem('Territory not found.',404)
                    db.execute('UPDATE territories SET name=?,state=?,hq=? WHERE id=?',(*values,tid))
                else:
                    tid=db.execute('INSERT INTO territories(name,state,hq) VALUES(?,?,?)',values).lastrowid
                self.audit(db,user['id'],'territory_saved',{'id':tid})
            elif path=='/api/assign':
                did=integer(data.get('dealer_id'),'dealer')
                tid=integer(data.get('territory_id'),'territory')
                sid=integer(data['salesperson_id'],'salesperson') if data.get('salesperson_id') else None
                if not db.execute('SELECT 1 FROM dealers WHERE id=?',(did,)).fetchone() or not db.execute('SELECT 1 FROM territories WHERE id=?',(tid,)).fetchone():
                    raise Problem('Dealer or territory not found.')
                if sid and not db.execute("SELECT 1 FROM users WHERE id=? AND role='salesperson' AND active=1",(sid,)).fetchone():
                    raise Problem('Choose an active salesperson.')
                old=dict(db.execute('SELECT salesperson_id,territory_id FROM dealers WHERE id=?',(did,)).fetchone())
                db.execute('UPDATE dealers SET salesperson_id=?,territory_id=? WHERE id=?',(sid,tid,did))
                self.audit(db,user['id'],'dealer_assigned',{'dealer_id':did,'before':old,'after':{'salesperson_id':sid,'territory_id':tid}})
            elif path=='/api/setup':
                if set(data)-SETUP_KEYS:
                    raise Problem('Unknown setup field.')
                for key,value in data.items():
                    value=text(value,key,2000,False)
                    db.execute('INSERT OR REPLACE INTO config VALUES(?,?)',(key,json.dumps(value)))
                self.audit(db,user['id'],'setup_updated',{'fields':list(data)})
            else:
                raise Problem('This workflow is planned for a later phase.',404)
            return {'message':'Saved successfully.'}

class OfficeHTTPServer(ThreadingHTTPServer):
    request_queue_size=128
    def get_request(self):
        sock,addr=super().get_request()
        sock.settimeout(90)
        return sock,addr

class Handler(BaseHTTPRequestHandler):
    server_version='InternalReview/1'
    def log_message(self,format,*args):
        # Do not log request bodies or credentials.
        pass

    def send(self,status,payload,headers=None,kind='application/json; charset=utf-8'):
        stream = bool(headers and 'X-App-Result' in headers)
        if not stream:
            raw=payload if isinstance(payload,bytes) else json.dumps(payload,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type',kind)
        if stream:
            self.close_connection=True
            self.send_header('Connection','close')
        else:
            if status != 304:
                self.send_header('Content-Length',str(len(raw)))
        if not headers or 'Cache-Control' not in headers:
            self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','same-origin')
        self.send_header('Permissions-Policy','geolocation=(), microphone=(), camera=(self)')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for key,value in (headers or {}).items():
            for item in (value if isinstance(value,list) else [value]):
                self.send_header(key,item)
        self.end_headers()
        if stream:
            # HTTP/1.0 close-delimited response, bounded encoding buffer.
            buffer=bytearray()
            try:
                for chunk in json.JSONEncoder(ensure_ascii=False,separators=(',',':')).iterencode(payload):
                    buffer.extend(chunk.encode('utf-8'))
                    if len(buffer)>=65536:
                        self.wfile.write(buffer)
                        buffer.clear()
                if buffer:
                    self.wfile.write(buffer)
            except (MemoryError, ConnectionError):
                self.close_connection=True
            return
        try:
            self.wfile.write(raw)
        except ConnectionError:
            # A phone can close the request during navigation or network loss.
            self.close_connection=True

    def device(self):
        cookies=SimpleCookie(self.headers.get('Cookie',''))
        value=cookies['dc_device'].value if 'dc_device' in cookies else ''
        return value if len(value)==43 and value.isascii() and all(ch.isalnum() or ch in '-_' for ch in value) else None

    def mobile(self):
        # Browser classification is a UX restriction, not a hardware identity.
        hint=self.headers.get('Sec-CH-UA-Mobile')
        if hint in ('?0','?1'):return hint=='?1'
        agent=self.headers.get('User-Agent','').lower()
        return 'iphone' in agent or ('android' in agent and 'mobile' in agent)

    def cookies(self,token,device):
        local=urlparse('//'+self.headers.get('Host','')).hostname in ('127.0.0.1','localhost','::1')
        flags='; HttpOnly; SameSite=Strict; Path=/'+('' if local else '; Secure')
        values=['sc_v5copy_session='+token+flags+'; Max-Age='+str(SESSION_AGE)]
        if device:values.append('dc_device='+device+flags+'; Max-Age='+str(DEVICE_AGE))
        return {'Set-Cookie':values}

    def token(self):
        try:
            cookies=SimpleCookie(self.headers.get('Cookie',''))
            return cookies['sc_v5copy_session'].value if 'sc_v5copy_session' in cookies else ''
        except Exception:
            return ''

    _view_slot = threading.BoundedSemaphore(1)

    def saved_view(self,user,domain,params,mode=''):
        with self._view_slot:
            try:
                return self._render_view(user,domain,params,mode)
            except MemoryError:
                import gc
                gc.collect()
                return self.send(503,{'error':'Low server memory. Close unused apps and refresh this view. Check sync status before retrying.'})

    def _render_view(self,user,domain,params,mode):
        import performance_cache
        connector=self.server.store.connector;metadata={}
        compute=performance_cache.known_compute(connector,user,domain,params)
        result=performance_cache.cached_view(connector,user,domain,params,compute,metadata)
        result=performance_cache.project(result,domain,mode)
        result['_result_version']=metadata['result_version']
        return self.send(200,result,{'Server-Timing':'saved;dur='+str(metadata['elapsed_ms']),'X-App-Result':metadata['cache']})

    def do_GET(self):
        if getattr(self.server,'cloud',False) is True and self.headers.get('Host')!='dhanlaxmi.sellerstrustnetwork.com':
            return self.send(403,{'error':'Invalid application address.'})
        try:
            parsed=urlparse(self.path)
            if parsed.path=='/api/health':
                return self.send(200,{'status':'ok','sample':False,'build':'V60-2026-12-24'})
            if parsed.path.startswith('/api/'):
                user=self.server.store.auth(self.token(),mobile=self.mobile(),device=self.device())
                if user['must_change'] and parsed.path not in ('/api/state','/api/workspace-state'):
                    raise Problem('Change your initial password first.',403)
                if parsed.path=='/api/inbox':
                    return self.send(200,__import__('inbox').feed(self.server.store,user,parse_qs(parsed.query)))
                if parsed.path in ('/api/state','/api/workspace-state'):
                    return self.send(200,self.server.store.workspace_state(user))
                if parsed.path in ('/api/tally/collection-carry','/api/tally/collection-followup'):
                    if user['must_change']:raise Problem('Change your initial password first.',403)
                    try:
                        query=parse_qs(parsed.query);connector=self.server.store.connector
                        if parsed.path.endswith('collection-carry'):
                            import carry_forward
                            return self.send(200,carry_forward.preview(connector,user,query.get('month',[''])[0],query.get('to_month',[''])[0],query.get('ledger_guid',[''])[0]))
                        import payment_promises
                        return self.send(200,payment_promises.view(connector,user,query.get('ledger_guid',[''])[0]))
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/performance':
                    if user['must_change']:raise Problem('Change your initial password first.',403)
                    try:return self.send(200,__import__('scorecard').request(self.server.store.connector,user,{k:v[0] for k,v in parse_qs(parsed.query).items()}))
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/field-activities':
                    if user['must_change']:raise Problem('Change your initial password first.',403)
                    try:
                        import field_activities
                        query={k:v[0] for k,v in parse_qs(parsed.query).items()}
                        mode=query.pop('view','')
                        return self.saved_view(user,'field',query,mode)
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/seasonal/investigation':
                    import seasonal_sales
                    query=parse_qs(parsed.query)
                    try:return self.send(200,seasonal_sales.investigate(self.server.store.connector,user,query.get('start',[''])[0],query.get('end',[''])[0],query.get('search',[''])[0]))
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/seasonal':
                    if user['must_change']:raise Problem('Change your initial password first.',403)
                    try:
                        import seasonal_sales
                        query=parse_qs(parsed.query)
                        return self.saved_view(user,'seasonal',dict(start=query.get('start',[''])[0],end=query.get('end',[''])[0]),query.get('view',[''])[0])
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/tally/collection-batch':
                    if user['role']!='admin' or user['must_change']:raise Problem('Administrator access required.',403)
                    try:
                        import collection_batches
                        result=collection_batches.history(self.server.store.connector,user,parse_qs(parsed.query).get('run_id',[''])[0])
                        return self.send(200,result,{'Content-Disposition':'attachment; filename=collection_batch_'+str(result['run'])+'.json'})
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/tally/latest-report':
                    if user['role']!='admin' or user['must_change']:raise Problem('Administrator access required.',403)
                    store=self.server.store
                    with store.db() as db:
                        company=store.connector.settings(db).get('verified_guid')
                        job=db.execute("SELECT id FROM shared_sync_jobs WHERE company=? AND finished IS NOT NULL ORDER BY id DESC LIMIT 1",(company,)).fetchone()
                    if not job:raise Problem('No completed sync found.',404)
                    job_id=int(job[0])
                    file=Path(store.directory).parent/('V5_sync_'+str(job_id)+'.json')
                    if not file.is_file() or file.is_symlink():raise Problem('Saved report unavailable. Run CHECK_SAVED.bat for an offline review.',404)
                    try:
                        report_file=file.open('rb')
                    except OSError:
                        raise Problem('Sync report unavailable. Try after sync completes.',404)
                    with report_file as source:
                        # Generated JSON starts with job and company. Reject stale files from other installations.
                        import re as header_re,shutil
                        header=source.read(1024).decode('utf8',errors='ignore')
                        match=header_re.match(r'\s*\{\s*"id"\s*:\s*(\d+)\s*,\s*"company"\s*:\s*"([^"]+)"',header)
                        if not match or int(match[1])!=job_id or match[2]!=company:raise Problem('Report identity mismatch.',409)
                        source.seek(0)
                        self.send_response(200)
                        self.send_header('Content-Type','application/json')
                        self.send_header('Content-Disposition','attachment; filename='+file.name)
                        self.send_header('Cache-Control','no-store')
                        self.send_header('Content-Length',str(os.fstat(source.fileno()).st_size))
                        self.end_headers()
                        shutil.copyfileobj(source,self.wfile,65536)
                    return
                if parsed.path=='/api/tally/money-evidence':
                    if user['role']!='admin' or user['must_change']:raise Problem('Administrator access required.',403)
                    try:
                        import money_diagnostics
                        result=money_diagnostics.failure(self.server.store.connector,user,parse_qs(parsed.query).get('run_id',[''])[0])
                        return self.send(200,result,{'Content-Disposition':'attachment; filename=collection_failure_'+str(result['run'])+'.json'})
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/tally/inventory-evidence':
                    if user['role']!='admin' or user['must_change']:raise Problem('Administrator access required.',403)
                    try:
                        import seasonal_sales
                        result=seasonal_sales.failure(self.server.store.connector,user,parse_qs(parsed.query).get('run_id',[''])[0])
                        return self.send(200,result,{'Content-Disposition':'attachment; filename=inventory_failure_'+str(result['run'])+'.json'})
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/tally/invoice-ageing-evidence':
                    try:
                        import ageing_integration
                        run=parse_qs(parsed.query).get('run_id',[''])[0]
                        result=ageing_integration.failure(self.server.store.connector,user,run)
                        return self.send(200,result,{'Content-Disposition':'attachment; filename=invoice_ageing_failure_'+str(result['run'])+'.json'})
                    except (ConnectorError,ValueError) as error:raise Problem(str(error))
                if parsed.path=='/api/tally/refresh-history':
                    try:
                        import actual_refresh
                        query=parse_qs(parsed.query);stage=query.get('stage',[''])[0]
                        if stage:
                            if not stage.isdigit() or len(stage)>18:raise ConnectorError('Choose a saved refresh stage.')
                            return self.send(200,actual_refresh.history(self.server.store.connector,user,int(stage)),{'Content-Disposition':'attachment; filename=refresh_stage_'+stage+'.json'})
                        return self.send(200,actual_refresh.history(self.server.store.connector,user))
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/invoice-ageing/preferences':
                    try:
                        import ageing_integration
                        return self.send(200,ageing_integration.preferences(self.server.store.connector,user))
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/tally/ageing-queue':
                    if user['role']!='admin':raise Problem('Administrator required.',403)
                    try:return self.send(200,__import__('ageing_queue').report(self.server.store.connector,user))
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/tally/invoice-ageing':
                    if user['must_change']:raise Problem('Change your initial password first.',403)
                    try:
                        import ageing_integration
                        query={k:v[0] for k,v in parse_qs(parsed.query).items()}
                        return self.saved_view(user,'ageing',query)
                    except (ConnectorError,ValueError) as error:raise Problem(str(error))
                if parsed.path=='/api/tally/ageing':
                    if user['must_change']:raise Problem('Change your initial password first.',403)
                    try:
                        import bill_ageing
                        query=parse_qs(parsed.query)
                        cuts=[int(v) for v in query.get('cuts',['30,60,120,180'])[0].split(',')]
                        return self.send(200,bill_ageing.view(self.server.store.connector,user,query.get('fy',[''])[0],query.get('as_of',[''])[0],query.get('basis',['bill'])[0],cuts))
                    except (ConnectorError,ValueError) as error:raise Problem(str(error))
                if parsed.path=='/api/tally/status':
                    if user['must_change']:
                        raise Problem('Change your initial password first.',403)
                    try:
                        return self.send(200,self.server.store.connector.status(user, compact=parsed.query=='progress=1'))
                    except ConnectorError as error:
                        raise Problem(str(error))
                if parsed.path=='/api/tally':
                    if user['must_change']:
                        raise Problem('Change your initial password first.',403)
                    try:
                        query=parse_qs(parsed.query)
                        return self.saved_view(user,'collections',dict(month=query.get('month',[datetime.now().strftime('%Y-%m')])[0]),query.get('view',[''])[0])
                    except ConnectorError as error:
                        raise Problem(str(error))
                if parsed.path=='/api/performance/version':
                    try:
                        import performance_cache
                        query={k:v[0] for k,v in parse_qs(parsed.query).items()};domain=query.pop('domain','')
                        return self.send(200,dict(result_version=performance_cache.view_version(self.server.store.connector,user,domain,query)))
                    except ConnectorError as error:raise Problem(str(error))
                if parsed.path=='/api/performance/status':
                    if user['role']!='admin' or user['must_change']:raise Problem('Administrator access required.',403)
                    return self.send(200,dict(saved_views=getattr(self.server.store.connector,'performance_stats',{}),preparing=bool(getattr(self.server.store.connector,'performance_warming',False))))
                if parsed.path=='/api/audit':
                    if user['role']!='admin' or user['must_change']:
                        raise Problem('Administrator access required.',403)
                    with self.server.store.db() as db:
                        rows=[dict(r) for r in db.execute('SELECT a.*,u.name actor_name FROM audit a LEFT JOIN users u ON u.id=a.actor ORDER BY a.id DESC LIMIT 100')]
                    return self.send(200,{'events':rows})
                raise Problem('Not found.',404)
            # Serve only the working application assets; retired demo routes stay unavailable.
            files={'/icon.png':'icon.png','/icon512.png':'icon512.png','/field.png':'field.png','/access.png':'access.png','/mobile.js':'mobile.js','/mobile.css':'mobile.css','/app.webmanifest':'app.webmanifest','/sw.js':'sw.js','/pending.js':'pending.js','/scorecard.js':'scorecard.js','/':'index.html','/app.js':'app.js','/b2b.js':'b2b.js','/phase4.js':'phase4.js','/ageing.js':'ageing.js','/seasonal.js':'seasonal.js','/field_activities.js':'field_activities.js','/collection_groups.js':'collection_groups.js','/style.css':'style.css'}
            if parsed.path not in files:
                raise Problem('Not found.',404)
            types={'.webmanifest':'application/manifest+json','.png':'image/png','.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8','.json':'application/json; charset=utf-8'}
            path=ROOT/'static'/files[parsed.path]
            # Public application assets only. Never store account or API data.
            raw=path.read_bytes()
            headers={'Cache-Control':'public, no-cache','Vary':'Accept-Encoding'}
            for item in self.headers.get('Accept-Encoding','').lower().split(','):
                encoding,_,params=item.strip().partition(';')
                if encoding.strip() != 'gzip':
                    continue
                try:
                    quality=float(params.strip().removeprefix('q=')) if params else 1
                except ValueError:
                    quality=0
                if 0 < quality <= 1 and path.suffix!='.png':
                    raw=gzip.compress(raw,compresslevel=4,mtime=0)
                    headers['Content-Encoding']='gzip'
                break
            tag='"'+hashlib.sha256(raw).hexdigest()+'"'
            headers['ETag']=tag
            if tag in self.headers.get('If-None-Match','').replace('W/','').replace(' ','').split(','):
                return self.send(304,b'',headers,types[path.suffix])
            self.send(200,raw,headers,types[path.suffix])
        except Problem as error:
            self.send(error.status,{'error':error.message})

    def do_POST(self):
        if getattr(self.server,'cloud',False) is True and self.headers.get('Host')!='dhanlaxmi.sellerstrustnetwork.com':
            return self.send(403,{'error':'Invalid application address.'})
        try:
            # Reject cross-origin browser requests. A same-origin JSON request or local test client is allowed.
            origin=self.headers.get('Origin')
            host=self.headers.get('Host')
            if origin and urlparse(origin).netloc!=host:
                raise Problem('Cross-origin request refused.',403)
            if self.headers.get('Sec-Fetch-Site')=='cross-site':
                raise Problem('Cross-origin request refused.',403)
            if self.headers.get('Content-Type','').split(';')[0]!='application/json':
                raise Problem('JSON request required.',415)
            length=integer(self.headers.get('Content-Length',0),'request size')
            request_limit=900000 if urlparse(self.path).path in ('/api/field-activities','/api/performance') else 2*1024*1024 if urlparse(self.path).path=='/api/tally/collection-plan' else 256*1024 if urlparse(self.path).path=='/api/seasonal' else 32768
            if urlparse(self.path).path=='/api/office-link':
                import office_link
                if not office_link.ACTIVE or not hmac.compare_digest(self.headers.get('X-Office-Key',''),office_link.ACTIVE.secret):
                    raise Problem('Office pairing required.',403)
                request_limit=24*1024*1024
            if length<0 or length>request_limit:
                raise Problem('Request too large.',413)
            try:
                data=json.loads(self.rfile.read(length))
            except (ValueError,UnicodeError):
                raise Problem('Invalid JSON.')
            if not isinstance(data,dict):
                raise Problem('JSON object required.')
            path=urlparse(self.path).path
            if path=='/api/login':
                device=self.device() or secrets.token_urlsafe(32)
                token,csrf=self.server.store.login(data.get('username'),data.get('password'),self.client_address[0],mobile=self.mobile(),device=device)
                return self.send(200,{'csrf':csrf},self.cookies(token,device))
            user=self.server.store.auth(self.token(),mobile=self.mobile(),device=self.device())
            if user['must_change'] and path not in ('/api/password','/api/logout'):
                raise Problem('Change your initial password first.',403)
            if not hmac.compare_digest(self.headers.get('X-CSRF-Token',''),user['csrf']):
                raise Problem('Refresh the page and try again.',403)
            if path=='/api/office-link':
                try:return self.send(200,office_link.ACTIVE.call(user,self.headers.get('X-Office-Key',''),data))
                except ConnectorError as err:raise Problem(str(err),403)
            if getattr(self.server,'cloud',False):
                allowed={'collection-target','collection-plan','collection-followup','collection-carry','group-access','group-revoke','reconcile','payment-review','payment-review-batch','calculate-saved','collection-month','b2b-decision'}
                if (path.startswith('/api/tally/') and path.removeprefix('/api/tally/') not in allowed) or (path=='/api/seasonal' and data.get('operation')=='read'):
                    raise Problem('Use the office connector.',403)
            if path=='/api/session-check':
                with self.server.store.db() as db:
                    now=time.time()
                    row=db.execute('SELECT expires FROM sessions WHERE token=? AND expires>?',(device_digest(self.token()),now)).fetchone()
                    if not row:raise Problem('Please log in.',401)
                    renew=row[0]<now+SESSION_AGE-86400
                    if renew:db.execute('UPDATE sessions SET expires=? WHERE token=?',(now+SESSION_AGE,device_digest(self.token())))
                return self.send(200,{'active':True},self.cookies(self.token(),self.device()) if renew else None)
            if path=='/api/logout':
                with self.server.store.db() as db:
                    db.execute('DELETE FROM sessions WHERE token=?',(hashlib.sha256(self.token().encode()).hexdigest(),))
                return self.send(200,{'message':'Logged out.'},{'Set-Cookie':'sc_v5copy_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'})
            if path=='/api/inbox':
                return self.send(200,__import__('inbox').feed(self.server.store,user,{},data))
            result=self.server.store.mutate(user,path,data)
            self.send(200,result)
            if path.startswith(('/api/tally/','/api/seasonal','/api/field-activities')):
                __import__('performance_cache').schedule_warm(self.server.store.connector)
        except Problem as error:
            self.send(error.status,{'error':error.message})
        except Exception:
            self.send(500,{'error':'Unable to save. Please retry or contact the administrator.'})

def make_server(host,port,data,*,collections_checkpoint_trial=False):
    store=Store(data, collections_checkpoint_trial=collections_checkpoint_trial)
    server=OfficeHTTPServer((host,port),Handler)
    server.store=store
    store.connector.start()
    original_close = server.server_close
    def close():
        store.connector.stop_event.set()
        store.connector.cancel_event.set()
        original_close()
    server.server_close = close
    return server

if __name__=='__main__':
    if (ROOT.parent/'CURRENT_INSTALLATION.json').exists() or (ROOT.parent/'release.json').exists():
        raise SystemExit('Start this managed installation using its top-level START_WINDOWS.bat.')
    parser=argparse.ArgumentParser()
    parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--port',type=int,default=8840)
    parser.add_argument('--data-dir',default=str(ROOT/'data'))
    args=parser.parse_args()
    server=make_server(args.host,args.port,args.data_dir)
    print(f'Local: http://{args.host}:{server.server_port}',flush=True)
    print(f'Initial review credentials: {Path(args.data_dir).resolve()/"FIRST_RUN_CREDENTIALS.txt"}',flush=True)
    print('Phase 2 LOCAL REVIEW — Tally connector disabled until configured. Press Ctrl+C to stop.',flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
