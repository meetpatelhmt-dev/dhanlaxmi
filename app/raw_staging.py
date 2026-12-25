"""Durable raw exports, explicit sealing and fail-closed offline processing.

The journal is an input store, never an accepted financial source. Every complete
response commits before its parser runs. Local replay has no network fallback.
"""
from compact_storage import pack
from contextvars import ContextVar
from datetime import datetime,timezone
import hashlib
import json
import secrets
import threading
from tally_errors import ConnectorError

ACTIVE=ContextVar('raw_export_session',default=None)
PROTOCOL='SC-RAW-STAGING-1'
MAX_BYTES=64*1024*1024  # raw UTF-16 bytes; existing decoded/source caps remain
COLLECTION_MAX_REQUESTS=640
COLLECTION_MAX_BYTES=128*1024*1024
MAX_REQUESTS=160       # existing combined collection-coordinator maximum
SCHEMA='''CREATE TABLE IF NOT EXISTS raw_export_captures(
 id INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,module TEXT NOT NULL,
 run INTEGER NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,finished TEXT,status TEXT NOT NULL,
 complete INTEGER NOT NULL DEFAULT 0,scope TEXT NOT NULL,plan TEXT NOT NULL,
 base_digest TEXT NOT NULL,seal_digest TEXT,requests INTEGER NOT NULL DEFAULT 0,
 bytes INTEGER NOT NULL DEFAULT 0,detail TEXT NOT NULL DEFAULT '',result TEXT,tokens TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS raw_export_lookup ON raw_export_captures(company,root,id);
CREATE TABLE IF NOT EXISTS raw_export_responses(
 capture INTEGER NOT NULL,seq INTEGER NOT NULL,kind TEXT NOT NULL,request BLOB NOT NULL,
 request_digest TEXT NOT NULL,response BLOB,response_digest TEXT,status TEXT NOT NULL,
 PRIMARY KEY(capture,seq));'''

def encoded(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def sha(v):return hashlib.sha256(v if isinstance(v,bytes) else encoded(v).encode()).hexdigest()
def stamp():return datetime.now(timezone.utc).isoformat()
def offline():return isinstance(ACTIVE.get(),Replay)
def source_stamp():return ACTIVE.get().at if offline() else stamp()
def clock():
    active=ACTIVE.get()
    return datetime.fromisoformat(active.at) if active else datetime.now(timezone.utc)

def initialize(db):
    db.executescript(SCHEMA)
    if 'tokens' not in {r[1] for r in db.execute('PRAGMA table_info(raw_export_captures)')}:db.execute("ALTER TABLE raw_export_captures ADD COLUMN tokens TEXT NOT NULL DEFAULT '[]'")
    db.execute("UPDATE raw_export_captures SET status=CASE WHEN complete=1 THEN 'captured' ELSE 'interrupted' END,detail='Application stopped. Saved exports retained; process a complete capture explicitly.' WHERE status IN ('capturing','processing')")

def refs(db,cfg,module,plan):
    # Common revisions cover company/directory/current permissions. Financial
    # references are module-bound; unrelated party ageing cannot block recovery.
    revision=db.execute("SELECT revision FROM performance_versions WHERE scope='common'").fetchone()
    result={'common':revision[0] if revision else None}
    company=cfg['verified_guid'];root=cfg['dealer_group']
    if module=='ageing':
        result['sources']=[tuple(db.execute('SELECT id,digest FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',(company,root,p)).fetchone() or ()) for p in plan['data']['parties']]
        if plan.get('reuse_verified_months'):
            result['ageing_checks']=[tuple(db.execute('SELECT id,digest FROM ageing_incremental_checks WHERE company=? AND root=? AND party=? ORDER BY id DESC LIMIT 1',(company,root,p)).fetchone() or ()) for p in plan['data']['parties']]
        if plan.get('company_index'):
            result['company_indexes']=[tuple(db.execute("SELECT id,digest,status FROM ageing_company_indexes WHERE id=? AND company=? AND root=?",(i,company,root)).fetchone() or ()) for i in plan['company_index']]
    elif module=='inventory':result['sources']=[tuple(r) for r in db.execute('SELECT id,digest FROM season_sources WHERE company=? AND root=? ORDER BY id',(company,root))]
    elif module=='collections':
        result['heads']=[tuple(r) for r in db.execute('SELECT month,version FROM collection_actual_heads WHERE company=? ORDER BY month',(company,))]
        result['sources']=[tuple(r) for r in db.execute('SELECT run_id,calculation_status FROM collection_sources WHERE company=? ORDER BY run_id',(company,))]
    elif module!='directory':raise ConnectorError('Unknown raw capture module.')
    return sha(result)

def scope(cfg):return {k:cfg.get(k) for k in ('verified_guid','company','port','dealer_group','from_date','to_date')}
def seal_digest(capture,metadata):
    return sha(dict(protocol=PROTOCOL,context={k:capture[k] for k in ('company','root','module','run','actor','at','scope','plan','base_digest','requests','bytes','tokens')},responses=metadata))
def nonce(size):
    active=ACTIVE.get()
    return active.nonce(size) if active else secrets.token_hex(size)
def record_key(kind,port,headers,body):
    if not isinstance(body,bytes):raise ConnectorError('Raw export requires exact request bytes.')
    return sha(dict(kind=kind,port=port,headers={str(k).lower():str(v) for k,v in headers.items()},body_sha256=sha(body)))

class Session:
    def __init__(self,connector,user,module,cfg,plan,run):
        self.connector=connector;self.cfg=cfg;self.plan=plan;self.module=module;self.phase='capture';self.token=None;self.at=stamp()
        with connector.store.db() as db:
            __import__('actual_refresh').validate_scope(connector,db,cfg,user)
            self.id=db.execute("INSERT INTO raw_export_captures(company,root,module,run,actor,at,status,scope,plan,base_digest) VALUES(?,?,?,?,?,?,'capturing',?,?,?)",(cfg['verified_guid'],cfg['dealer_group'],module,run,user['id'],self.at,encoded(scope(cfg)),encoded(plan),refs(db,cfg,module,plan))).lastrowid
        self.request_limit=COLLECTION_MAX_REQUESTS if module=='collections' else MAX_REQUESTS
        self.byte_limit=COLLECTION_MAX_BYTES if module=='collections' else MAX_BYTES
        self.token=ACTIVE.set(self)

    def nonce(self,size):
        if size!=4 or self.phase!='capture':raise ConnectorError('Unsupported saved report token request.')
        value=secrets.token_hex(size)
        if getattr(self,'directory_key',None):
            position = len(self.directory_tokens)
            cached = self.directory_previous
            if cached and position < len(cached[0]):
                value = cached[0][position]
            self.directory_tokens.append(value)
        with self.connector.store.db() as db:
            values=json.loads(db.execute('SELECT tokens FROM raw_export_captures WHERE id=?',(self.id,)).fetchone()[0])
            if len(values)>=self.request_limit:raise ConnectorError('Saved report token limit reached.')
            values.append(value);db.execute('UPDATE raw_export_captures SET tokens=? WHERE id=?',(encoded(values),self.id))
        return value

    def exchange(self,kind,port,headers,body,limit,call):
        if self.phase!='capture':raise ConnectorError('Local processing cannot request Tally data.')
        key=record_key(kind,port,headers,body)
        with self.connector.store.db() as db:
            db.execute('PRAGMA synchronous=FULL');db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT requests,bytes FROM raw_export_captures WHERE id=?',(self.id,)).fetchone()
            seq=row['requests']
            if seq>=self.request_limit or row['bytes']+len(body)>self.byte_limit:raise ConnectorError('Raw export journal reached its finite limit; previous data retained.')
            db.execute("INSERT INTO raw_export_responses(capture,seq,kind,request,request_digest,status) VALUES(?,?,?,?,?,'pending')",(self.id,seq,kind,pack(body),key))
            db.execute('UPDATE raw_export_captures SET requests=requests+1,bytes=bytes+? WHERE id=?',(len(body),self.id))
        directory = getattr(self,'directory_key',None)
        reply = None
        if directory:
            position = len(self.directory_responses)
            cached = self.directory_previous
            if cached and position < len(cached[1]) and cached[1][position][0] == key:
                reply = cached[1][position][1]
                self.directory_trace.directory_hits += 1
        if reply is None:
            reply = call()
        if directory:
            self.directory_responses.append((key,reply))
        if not isinstance(reply,bytes) or len(reply)>limit:raise ConnectorError('Raw response exceeds its transport contract; no source applied.')
        with self.connector.store.db() as db:
            db.execute('PRAGMA synchronous=FULL');db.execute('BEGIN IMMEDIATE')
            size=db.execute('SELECT bytes FROM raw_export_captures WHERE id=?',(self.id,)).fetchone()[0]
            if size+len(reply)>self.byte_limit:raise ConnectorError('Raw export journal reached its finite byte limit; source not applied.')
            db.execute("UPDATE raw_export_responses SET response=?,response_digest=?,status='saved' WHERE capture=? AND seq=?",(pack(reply),sha(reply),self.id,seq))
            db.execute('UPDATE raw_export_captures SET bytes=bytes+? WHERE id=?',(len(reply),self.id))
        return reply

    def seal(self):
        with self.connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows=db.execute('SELECT seq,request_digest,response_digest,status FROM raw_export_responses WHERE capture=? ORDER BY seq',(self.id,)).fetchall()
            if not rows:
                # Non-native test/custom readers cannot claim a replayable input.
                db.execute("UPDATE raw_export_captures SET status='unavailable',detail='Reader supplied no raw transport responses.' WHERE id=?",(self.id,));self.phase='processing';return
            if any(r['status']!='saved' for r in rows):raise ConnectorError('Raw export capture is incomplete; financial data retained.')
            self.phase='processing'
            capture=db.execute('SELECT * FROM raw_export_captures WHERE id=?',(self.id,)).fetchone()
            db.execute("UPDATE raw_export_captures SET complete=1,seal_digest=?,status='processing',detail='Raw exports saved. Validating and calculating locally.' WHERE id=?",(seal_digest(capture,[tuple(r) for r in rows]),self.id))

    def accept(self,db,result):
        if self.phase!='processing':raise ConnectorError('Raw exports must be sealed before financial activation.')
        db.execute("UPDATE raw_export_captures SET status=CASE WHEN complete=1 THEN 'processed' ELSE 'unavailable' END,finished=?,detail=?,result=? WHERE id=?",(stamp(),str(result.get('message','Saved data processed'))[:2200],encoded(result),self.id))

    def finish(self,result):
        with self.connector.store.db() as db:
            db.execute("UPDATE raw_export_captures SET detail=?,result=? WHERE id=? AND status='processed'",(str(result.get('message','Processed'))[:2200],encoded(result),self.id))

    def fail(self,error):
        with self.connector.store.db() as db:db.execute("UPDATE raw_export_captures SET status='failed',finished=?,detail=? WHERE id=? AND status NOT IN ('processed','unavailable')",(stamp(),str(error)[:2200],self.id))

    def close(self):
        if self.token is not None:ACTIVE.reset(self.token);self.token=None

class Replay(Session):
    def __init__(self,connector,row):
        self.connector=connector;self.row=row;self.id=row['id'];self.phase='capture';self.position=0;self.token=None;self.at=row['at']
        self.cfg=json.loads(row['scope']);self.plan=json.loads(row['plan']);self.module=row['module'];self.tokens=json.loads(row['tokens']);self.token_position=0
        with connector.store.db() as db:self.rows=[dict(r) for r in db.execute('SELECT * FROM raw_export_responses WHERE capture=? ORDER BY seq',(self.id,))]
        metadata=[(r['seq'],r['request_digest'],r['response_digest'],r['status']) for r in self.rows]
        if seal_digest(row,metadata)!=row['seal_digest'] or len(self.rows)!=row['requests'] or any(r['status']!='saved' or r['seq']!=i or sha(bytes(r['response']))!=r['response_digest'] for i,r in enumerate(self.rows)):
            raise ConnectorError('Saved raw capture integrity failed. No Tally request was sent.')

    def bind(self,connector,user,module,cfg,plan):
        if connector is not self.connector or module!=self.module or scope(cfg)!=self.cfg or plan!=self.plan:raise ConnectorError('Saved capture scope or processing plan changed; no live fallback.')
        with connector.store.db() as db:
            __import__('actual_refresh').validate_scope(connector,db,cfg,user)
            if refs(db,cfg,module,plan)!=self.row['base_digest']:raise ConnectorError('Newer data or permissions supersede this capture. Previous accepted data retained.')
        return self

    def nonce(self,size):
        if size!=4 or self.phase!='capture' or self.token_position>=len(self.tokens):raise ConnectorError('Stored capture lacks a report token. No Tally fallback is permitted.')
        value=self.tokens[self.token_position];self.token_position+=1;return value

    def exchange(self,kind,port,headers,body,limit,call):
        if self.phase!='capture' or self.position>=len(self.rows):raise ConnectorError('Stored capture lacks a required response. No Tally fallback is permitted.')
        row=self.rows[self.position]
        if row['request_digest']!=record_key(kind,port,headers,body) or bytes(row['request'])!=body:raise ConnectorError('Stored export request does not match the processing plan. No Tally fallback is permitted.')
        reply=bytes(row['response'])
        if len(reply)>limit:raise ConnectorError('Stored response exceeds the current transport limit.')
        self.position+=1;return reply

    def seal(self):
        if self.position!=len(self.rows) or self.token_position!=len(self.tokens):raise ConnectorError('Saved capture contains unconsumed responses/tokens; no source applied.')
        self.phase='processing'

def begin(connector,user,module,cfg,plan,run):
    active=ACTIVE.get()
    if isinstance(active,Replay):return active.bind(connector,user,module,cfg,plan)
    if active is not None:raise ConnectorError('Nested raw export capture is not permitted.')
    return Session(connector,user,module,cfg,plan,run)

def exchange(kind,port,headers,body,limit,call):
    active=ACTIVE.get()
    return active.exchange(kind,port,headers,body,limit,call) if active else call()

def listing(db,cfg):
    captures=[dict(r) for r in db.execute('SELECT id,module,at,status,complete,requests,bytes,detail,scope FROM raw_export_captures WHERE company=? AND root=? ORDER BY id DESC LIMIT 10',(cfg.get('verified_guid',''),cfg['dealer_group']))]
    return dict(captures=captures,processing=any(r['status']=='processing' for r in captures))

def available(db,run):
    row=db.execute("SELECT id FROM raw_export_captures WHERE run=? AND complete=1 AND status IN ('failed','captured') ORDER BY id DESC LIMIT 1",(run,)).fetchone()
    return row['id'] if row else None

def process(connector,user,data,asynchronous=True):
    if set(data)!={'capture_id'} or type(data['capture_id']) is not int or not 0<data['capture_id']<2**63:raise ConnectorError('Choose one saved export capture.')
    connector.guard(user,True)
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the current operation to finish.')
    try:
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE');cfg=connector.ready(db);__import__('actual_refresh').authority(db,user)
            row=db.execute('SELECT * FROM raw_export_captures WHERE id=? AND company=? AND root=?',(data['capture_id'],cfg['verified_guid'],cfg['dealer_group'])).fetchone()
            if not row or not row['complete']:raise ConnectorError('A complete saved capture is required. Partial captures remain preserved for review.')
            row=dict(row)
            if row['status']=='processed':return dict(message='These exports are already processed. Reports and saved recalculation use app storage; no Tally request.',capture_id=row['id'])
            if row['status']=='processing':raise ConnectorError('This saved capture is already processing.')
            if scope(cfg)!=json.loads(row['scope']):raise ConnectorError('Company or coverage changed; this capture cannot replace current data.')
            replay=Replay(connector,row)
            if refs(db,cfg,row['module'],replay.plan)!=row['base_digest']:raise ConnectorError('Newer data or permissions supersede this capture; no source replaced.')
            db.execute("UPDATE raw_export_captures SET status='processing',detail='Processing saved exports locally; Tally is not contacted.' WHERE id=?",(row['id'],))
        state={'owner':None};connector.raw_processing_active=state
    finally:connector.lock.release()
    def work():
        state['owner']=threading.get_ident();token=ACTIVE.set(replay)
        try:
            plan=replay.plan
            if replay.module=='ageing':result=__import__('ageing_integration').start(connector,user,plan['data'],False,_warm=False,_incremental=plan['incremental'],_force_full=plan['force_full'],_company_index=plan.get('company_index'),**({'_reuse_verified_months':True} if plan.get('reuse_verified_months') else {}))
            elif replay.module=='inventory':result=__import__('seasonal_sales').start_read(connector,user,plan['data'],False)
            else:
                trial = {'checkpoint_trial': True} if plan.get('checkpoint_trial') is True else {}
                result=connector.sync(user,mode=plan['mode'],month=plan['month'],asynchronous=False,**trial)
            replay.finish(result);return result
        except Exception as error:
            replay.fail(error)
            if not asynchronous:raise
            return dict(message=str(error))
        finally:
            ACTIVE.reset(token);connector.raw_processing_active=None
    if not asynchronous:return work()
    try:threading.Thread(target=work,daemon=True,name='saved-export-processing').start()
    except Exception as error:connector.raw_processing_active=None;replay.fail(error);raise
    return dict(message='Processing saved exports locally. No Tally request.',capture_id=row['id'])
