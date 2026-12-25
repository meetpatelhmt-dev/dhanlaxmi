"""One manual session. No inbound office port, no automatic retry."""
import base64,hashlib,hmac,json,queue,secrets,threading,time
from tally_errors import ConnectorError
import shared_sync

ACTIVE=None
def encode(b):return base64.b64encode(b).decode('ascii')
def digest(b):return hashlib.sha256(b).hexdigest()

def report(cfg,kind,headers,body,limit,local):
    if ACTIVE is None:return local()
    scope={k:v for k,v in cfg.items() if isinstance(v,(str,int,bool,list,dict,float,type(None))) and k not in ('password','secret')}
    return ACTIVE.exchange(dict(type='report',kind=kind,scope=scope,sha=digest(body)),limit)

def control(cfg,headers,body,local):
    if ACTIVE is None:return local()
    import office_control_transport as native
    native.assert_export(cfg,headers,body)
    return ACTIVE.exchange(dict(type='control',headers=headers,body=encode(body)),native.LIMIT)

def ageing(payload,limit,local):
    if ACTIVE is None:return local()
    return ACTIVE.exchange(dict(type='ageing',body=encode(payload)),limit)

class Link:
    def __init__(self,store,secret):
        if len(secret)<40:raise ValueError('Pairing key required')
        self.store=store
        self.secret=secret
        self.lock=threading.RLock()
        self.session=None
        self.tasks=queue.Queue()
        self.pending={}
        self.last=0
        self.job=None
    def exchange(self,task,limit):
        with self.lock:
            if not self.session or time.monotonic()-self.last>120:
                raise ConnectorError('Office connector disconnected. Start again manually.')
            key=secrets.token_hex(16)
            response=queue.Queue(1)
            self.pending[key]=(response,limit)
            self.tasks.put(dict(task,key=key))
        try:
            result=response.get(timeout=120)
            if result is None:raise ConnectorError('Office export stopped. Check the connector.')
            return result
        except queue.Empty:
            raise ConnectorError('Office connection timed out. Check status before retrying.')
        finally:
            with self.lock:self.pending.pop(key,None)
    def call(self,user,token,data):
        c=self.store.connector
        if user['role']!='admin' or user['must_change'] or not hmac.compare_digest(token,self.secret):
            raise ConnectorError('Office Admin pairing required.')
        action=data.get('action')
        with self.lock:
            with self.store.db() as db:
                cfg=c.ready(db)
                if not cfg.get('json7_verified'):raise ConnectorError('Verified company required.')
                job=shared_sync.latest(db,cfg)
                last=db.execute("SELECT finished FROM shared_sync_jobs WHERE company=? AND status='success' ORDER BY id DESC LIMIT 1",(cfg['verified_guid'],)).fetchone()
            running=bool(job and job['status']=='running')
            if action=='check':
                if time.monotonic()<getattr(c,'cooldown_until',0):raise ConnectorError('Wait for cooldown.')
                shared_sync.latest_plan(cfg,shared_sync.age.today())
                return dict(company=cfg['company'],guid=cfg['verified_guid'],group=cfg['dealer_group'],last=last[0] if last else '',running=running)
            if action=='start':
                if running or self.pending or data.get('guid')!=cfg['verified_guid']:
                    raise ConnectorError('Company changed or sync in progress.')
                self.session=secrets.token_urlsafe(32)
                self.owner=user['id']
                self.tasks=queue.Queue()
                self.last=time.monotonic()
                try:self.job=shared_sync.start(c,user,dict(mode='latest'))['job_id']
                except Exception:
                    self.session=None
                    raise
                return dict(session=self.session,job=self.job)
            if not self.session or self.session!=data.get('session') or self.owner!=user['id'] or not job or job['id']!=self.job:
                raise ConnectorError('Office session expired.')
            self.last=time.monotonic()
            if action=='reply':
                key=data.get('key')
                if key not in self.pending:raise ConnectorError('Expired export.')
                q,limit=self.pending[key]
                raw=base64.b64decode(data['body'],validate=True) if data.get('body') else None
                if raw and len(raw)>limit:raise ConnectorError('Export exceeds limit.')
                self.pending.pop(key)
                q.put_nowait(raw)
                return dict(accepted=True)
            if action!='next':raise ConnectorError('Unknown office action.')
            state=dict(status=job['status'],detail=job['detail'],stages=len(job['completed']))
            if not running:
                self.session=None
                return state
            tasks=self.tasks
        try:state['task']=tasks.get(timeout=1)
        except queue.Empty:pass
        return state
