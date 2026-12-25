"""Finite, resumable Admin queue over the unchanged selected-party Export reader."""
import http.client
import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from tally_errors import ConnectorError
import ageing_integration as age

MAX_PARTIES = 5000
MAX_REQUESTS = 250000
SLICE_SECONDS = 1200
MAX_CONSECUTIVE_FAILURES = 3
SCHEMA = '''
CREATE TABLE IF NOT EXISTS ageing_queue_jobs(
 id INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,actor INTEGER NOT NULL,
 at TEXT NOT NULL,finished TEXT,status TEXT NOT NULL,detail TEXT NOT NULL,
 start TEXT NOT NULL,end TEXT NOT NULL,config_digest TEXT NOT NULL,directory_digest TEXT NOT NULL,
 per_party_requests INTEGER NOT NULL,reserved_requests INTEGER NOT NULL DEFAULT 0,current_party TEXT);
CREATE TABLE IF NOT EXISTS ageing_queue_items(
 job INTEGER NOT NULL,party TEXT NOT NULL,name TEXT NOT NULL,position INTEGER NOT NULL,
 status TEXT NOT NULL,attempt INTEGER,source_id INTEGER,source_digest TEXT,detail TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(job,party));
CREATE TABLE IF NOT EXISTS ageing_queue_attempts(
 id INTEGER PRIMARY KEY,job INTEGER NOT NULL,party TEXT NOT NULL,actor INTEGER NOT NULL,
 at TEXT NOT NULL,finished TEXT,status TEXT NOT NULL,run INTEGER,detail TEXT NOT NULL DEFAULT '');
'''


def now():return datetime.now(timezone.utc).isoformat()


def initialize(db):
    db.executescript(SCHEMA)
    if 'read_mode' not in {r[1] for r in db.execute('PRAGMA table_info(ageing_queue_jobs)')}:
        db.execute("ALTER TABLE ageing_queue_jobs ADD COLUMN read_mode TEXT NOT NULL DEFAULT 'full'")
        # The shared cache initializer rebuilds this derived trigger with the
        # new column after additive migration; no financial rows are removed.
        db.execute('DROP TRIGGER IF EXISTS performance_v1_ageing_queue_jobs_update')
    db.execute("UPDATE ageing_queue_jobs SET status='interrupted',finished=?,current_party=NULL,detail='Application stopped. Accepted parties retained; resume explicitly.' WHERE status='running'",(now(),))
    db.execute("UPDATE ageing_queue_items SET status='pending',detail='Interrupted attempt; no automatic replay.' WHERE status='running'")
    db.execute("UPDATE ageing_queue_attempts SET status='interrupted',finished=?,detail='Application stopped; source acceptance must be checked on explicit resume.' WHERE status='running'",(now(),))


def scope(db,connector,user):
    age.authority(db,user,True)
    cfg=connector.ready(db)
    parties=sorted(age.context(db,cfg,user),key=lambda p:p['guid'])
    return cfg,parties,age.digest(parties)


def latest(db,cfg):
    row=db.execute('SELECT * FROM ageing_queue_jobs WHERE company=? AND root=? ORDER BY id DESC LIMIT 1',
                   (cfg.get('verified_guid',''),cfg.get('dealer_group',''))).fetchone()
    if not row:return None
    out=dict(row)
    shared=__import__('ageing_company_index').NATIVE_QUALIFIED
    out['active_reader']=('company_incremental' if shared else 'incremental') if row['read_mode']=='company_incremental' else row['read_mode']
    out['reader_message']='Shared company export paused pending native qualification; existing incremental reader active.' if row['read_mode']=='company_incremental' and not shared else ''
    counts={r['status']:r['n'] for r in db.execute('SELECT status,count(*) AS n FROM ageing_queue_items WHERE job=? GROUP BY status',(row['id'],))}
    out.update(counts=counts,total=sum(counts.values()),saved=counts.get('saved',0),failed=counts.get('failed',0),
               pending=counts.get('pending',0)+counts.get('running',0),company_completeness=False)
    out['failures']=[dict(r) for r in db.execute('''SELECT i.party,i.name,i.detail,CASE WHEN f.run IS NOT NULL THEN a.run END AS run FROM ageing_queue_items i
       LEFT JOIN ageing_queue_attempts a ON a.id=i.attempt
       LEFT JOIN debtor_ageing_failures f ON f.run=a.run AND f.company=? AND f.root=?
       WHERE i.job=? AND i.status='failed' ORDER BY i.position LIMIT 20''',(row['company'],row['root'],row['id']))]
    return out


def report(connector,user):
    connector.guard(user)
    with connector.store.db() as db:
        age.authority(db,user,True)
        return dict(job=latest(db,connector.settings(db)))


class Cancellation:
    def __init__(self,original,stop,app_stop):self.original,self.stop,self.app_stop=original,stop,app_stop
    def clear(self):self.original.clear()
    def set(self):self.original.set()
    def is_set(self):return self.original.is_set() or self.stop.is_set() or self.app_stop.is_set()


def database_busy(exc):
    seen=set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc,sqlite3.OperationalError):
            code=getattr(exc,'sqlite_errorcode',None)
            if code is not None and code & 255 in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):return True
            if code is None and str(exc) in ('database is locked','database table is locked'):return True
        exc=exc.__cause__ or exc.__context__
    return False


def system_failure(exc):
    from comparison_control import CompanyControlError
    seen=set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc,(OSError,TimeoutError,http.client.HTTPException,CompanyControlError)):return True
        if any(text in str(exc).lower() for text in ('company identity changed','refresh configuration changed','tally http status','company change index changed','shared company/ledger index disagreement')):return True
        exc=exc.__cause__ or exc.__context__
    return False


def run(connector,user,data,asynchronous=True,*,reuse_verified_months=False):
    operation=data.get('operation','start')
    if operation=='stop':return stop(connector,user,data)
    if operation not in ('start','company_start','verify_full','resume','retry_failed'):raise ConnectorError('Unknown ageing queue action.')
    expected={'operation'} if operation in ('start','company_start','verify_full') else {'operation','job_id'}
    if set(data)!=expected:raise ConnectorError('Ageing queue chooses the company, dates and active dealers from saved settings.')
    connector.guard(user,True)
    if not connector.lock.acquire(False):raise ConnectorError('Another Tally operation is running.')
    try:
        connector.guard(user,True)
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            cfg,parties,directory_digest=scope(db,connector,user)
            if not cfg.get('json7_verified'):raise ConnectorError('Verify the current company/directory before importing ageing.')
            config_digest=age.digest(cfg)
            if operation in ('start','company_start','verify_full'):
                start=cfg['from_date'];end=min(cfg['to_date'],age.today())
                months=age.months(start,end)
                read_mode='company_incremental' if operation=='company_start' and __import__('ageing_company_index').NATIVE_QUALIFIED else 'verification' if operation=='verify_full' else 'incremental'
                if operation=='start' and reuse_verified_months:read_mode='verified_month_reuse'
                per_party=len(months)*6+4+(2 if read_mode=='company_incremental' else 0)
                if not parties:raise ConnectorError('No active saved dealers to import.')
                if len(parties)>MAX_PARTIES or per_party>100 or len(parties)*per_party>MAX_REQUESTS:
                    raise ConnectorError('Ageing queue exceeds its finite dealer/request bounds; no read started.')
                job=db.execute('''INSERT INTO ageing_queue_jobs(company,root,actor,at,status,detail,start,end,config_digest,directory_digest,per_party_requests)
                    VALUES(?,?,?,?,'running',?,?,?,?,?,?)''',
                    (cfg['verified_guid'],cfg['dealer_group'],user['id'],now(),'Preparing all-dealer invoice history',start,end,config_digest,directory_digest,per_party)).lastrowid
                db.executemany("INSERT INTO ageing_queue_items(job,party,name,position,status) VALUES(?,?,?,?,'pending')",
                               [(job,p['guid'],p['name'],i) for i,p in enumerate(parties)])
                db.execute('UPDATE ageing_queue_jobs SET read_mode=? WHERE id=?',(read_mode,job))
            else:
                if type(data.get('job_id')) is not int:raise ConnectorError('Choose the saved ageing import job.')
                job=data['job_id']
                row=db.execute('SELECT * FROM ageing_queue_jobs WHERE id=? AND company=? AND root=?',
                               (job,cfg['verified_guid'],cfg['dealer_group'])).fetchone()
                if not row or row['status']=='running':raise ConnectorError('This saved ageing import cannot be resumed now.')
                if row['config_digest']!=config_digest or row['directory_digest']!=directory_digest:
                    raise ConnectorError('Company/settings/dealer directory changed. Start a new ageing import; earlier evidence is retained.')
                start,end=row['start'],row['end'];per_party=row['per_party_requests'];read_mode=row['read_mode']
                if read_mode not in ('full','incremental','company_incremental','verification','verified_month_reuse'):raise ConnectorError('Unknown saved ageing reader mode; no read started.')
                if operation=='retry_failed':
                    db.execute("UPDATE ageing_queue_items SET status='pending' WHERE job=? AND status='failed'",(job,))
                # A successful source can change while this queue is paused.
                # Never silently count a different/missing source as this job's completion.
                for item in db.execute("SELECT party,source_id,source_digest FROM ageing_queue_items WHERE job=? AND status='saved'",(job,)).fetchall():
                    source=db.execute('SELECT id,digest,payload FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? AND start<=? ORDER BY id DESC LIMIT 1',
                                      (cfg['verified_guid'],cfg['dealer_group'],item['party'],end)).fetchone()
                    if not source or source['id']!=item['source_id'] or source['digest']!=item['source_digest'] or age.digest(json.loads(source['payload']))!=source['digest']:
                        raise ConnectorError('A completed party source changed. Start a fresh ageing import; no old source was restored.')
                if not db.execute("SELECT count(*) FROM ageing_queue_items WHERE job=? AND status='pending'",(job,)).fetchone()[0]:
                    raise ConnectorError('No pending parties. Failed sources require an explicit Retry failed action after review.')
                next_item=db.execute("SELECT a.run FROM ageing_queue_items i LEFT JOIN ageing_queue_attempts a ON a.id=i.attempt WHERE i.job=? AND i.status='pending' ORDER BY i.position LIMIT 1",(job,)).fetchone()
                offline_next=__import__('raw_staging').available(db,next_item['run']) if next_item and next_item['run'] else None
                if row['reserved_requests']+(0 if offline_next else per_party)>MAX_REQUESTS:raise ConnectorError('This job reached its total request budget. Prior evidence retained.')
                db.execute("UPDATE ageing_queue_jobs SET actor=?,status='running',finished=NULL,current_party=NULL,detail='Resuming pending invoice histories' WHERE id=?",(user['id'],job))
            common_revision=db.execute("SELECT revision FROM performance_versions WHERE scope='common'").fetchone()[0]
            connector.store.audit(db,user['id'],'ageing_queue_'+operation,dict(job=job,start=start,end=end,parties=len(parties)))
        state=dict(id=job,owner=None,stop=threading.Event())
        connector.ageing_queue_active=state
    finally:connector.lock.release()

    def work():
        state['owner']=threading.get_ident()
        original=connector.cancel_event
        connector.cancel_event=Cancellation(original,state['stop'],connector.stop_event)
        original.clear()
        began=time.monotonic();consecutive_failures=0;attempt=None;active_party=None
        status='failed';detail='Ageing queue did not finish.';company_ids=None;company_attempted=False

        def check():
            if connector.cancel_event.is_set():raise ConnectorError('Ageing import stopped; accepted parties retained.')
            with connector.store.db() as db:
                age.authority(db,user,True)
                current=connector.settings(db)
                revision=db.execute("SELECT revision FROM performance_versions WHERE scope='common'").fetchone()[0]
                if age.digest(current)!=config_digest or revision!=common_revision:
                    raise ConnectorError('Company/settings/dealer directory changed during ageing import; no next party started.')

        def reserve_index(amount):
            check()
            if time.monotonic()-began>=SLICE_SECONDS:raise __import__('ageing_company_index').Unsupported('Shared index work window limit reached; ledger reader retained on Resume.')
            with connector.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                budget=db.execute('SELECT reserved_requests FROM ageing_queue_jobs WHERE id=?',(job,)).fetchone()[0]
                if budget+amount+per_party>MAX_REQUESTS:raise __import__('ageing_company_index').Unsupported('Company index budget unavailable; ledger reader retained.')
                db.execute('UPDATE ageing_queue_jobs SET reserved_requests=reserved_requests+?,detail=? WHERE id=?',(amount,'Preparing shared voucher change index; completed parties retained',job))

        def index_check():
            check()
            if time.monotonic()-began>=SLICE_SECONDS:raise __import__('ageing_company_index').Unsupported('Shared index work window limit reached; ledger reader retained on Resume.')

        try:
            while True:
                check()
                with connector.store.db() as db:
                    item=db.execute("SELECT * FROM ageing_queue_items WHERE job=? AND status='pending' ORDER BY position LIMIT 1",(job,)).fetchone()
                    if not item:
                        failed=db.execute("SELECT count(*) FROM ageing_queue_items WHERE job=? AND status='failed'",(job,)).fetchone()[0]
                        status='review' if failed else 'complete'
                        detail='All dealer batches processed. '+str(failed)+' failed source(s) require review. Unknown opening dates, credits and reversal links remain qualified separately.'
                        if read_mode=='company_incremental' and not __import__('ageing_company_index').NATIVE_QUALIFIED:detail+=' Verified per-party incremental reader used; shared company export remains paused.'
                        break
                    budget=db.execute('SELECT reserved_requests FROM ageing_queue_jobs WHERE id=?',(job,)).fetchone()[0]
                    prior=db.execute('SELECT run FROM ageing_queue_attempts WHERE id=?',(item['attempt'],)).fetchone() if item['attempt'] else None
                    stored=__import__('raw_staging').available(db,prior['run']) if prior else None
                    reserve=0 if stored else per_party
                if read_mode=='company_incremental' and __import__('ageing_company_index').NATIVE_QUALIFIED and not stored and not company_attempted:
                    company_attempted=True
                    with connector.store.db() as db:disabled=db.execute('SELECT disabled FROM ageing_company_index_jobs WHERE job=?',(job,)).fetchone()
                    try:
                        if not disabled:company_ids=__import__('ageing_company_index').prepare(connector,user,cfg,job,age.months(start,end),index_check,reserve_index)
                    except __import__('ageing_company_index').Unsupported as error:
                        with connector.store.db() as db:
                            db.execute('INSERT OR REPLACE INTO ageing_company_index_jobs(job,disabled,detail) VALUES(?,1,?)',(job,str(error)[:1800]))
                            db.execute('UPDATE ageing_queue_jobs SET detail=? WHERE id=?',('Shared index unavailable; existing verified ledger reader retained: '+str(error)[:700],job))
                            connector.store.audit(db,user['id'],'ageing_company_index_fallback',dict(job=job,reason=str(error)[:1000]))
                    with connector.store.db() as db:budget=db.execute('SELECT reserved_requests FROM ageing_queue_jobs WHERE id=?',(job,)).fetchone()[0]
                if time.monotonic()-began>=SLICE_SECONDS:
                    status='paused';detail='Paused between dealers after the work window. Resume continues pending parties at the same cut-off.';break
                if budget+reserve>MAX_REQUESTS:
                    status='budget';detail='Total request budget reached. Accepted parties retained; no next request sent.';break
                active_party=item['party'];attempt=None
                with connector.store.db() as db:
                    db.execute('BEGIN IMMEDIATE');age.authority(db,user,True)
                    before_run=db.execute('SELECT coalesce(max(id),0) FROM tally_runs').fetchone()[0]
                    attempt=db.execute("INSERT INTO ageing_queue_attempts(job,party,actor,at,status) VALUES(?,?,?,?,'running')",(job,active_party,user['id'],now())).lastrowid
                    db.execute("UPDATE ageing_queue_items SET status='running',attempt=?,detail='Reading original invoice history' WHERE job=? AND party=?",(attempt,job,active_party))
                    db.execute('UPDATE ageing_queue_jobs SET reserved_requests=reserved_requests+?,current_party=?,detail=? WHERE id=?',
                               (reserve,active_party,('Processing saved exports for ' if stored else 'Reading ')+item['name']+' through '+end,job))
                try:
                    options=dict(_warm=False)
                    if read_mode in ('incremental','company_incremental','verification','verified_month_reuse'):options['_incremental']=True
                    if read_mode=='verified_month_reuse':options['_reuse_verified_months']=True
                    if company_ids and not stored:options['_company_index']=company_ids
                    if read_mode=='verification':options['_force_full']=True
                    if stored:__import__('raw_staging').process(connector,user,dict(capture_id=stored),False)
                    else:age.start(connector,user,dict(start=start,end=end,parties=[active_party]),False,**options)
                    check()
                    with connector.store.db() as db:
                        db.execute('BEGIN IMMEDIATE');age.authority(db,user,True)
                        source=db.execute('SELECT id,digest,payload FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? AND start=? AND end=? ORDER BY id DESC LIMIT 1',
                                          (cfg['verified_guid'],cfg['dealer_group'],active_party,start,end)).fetchone()
                        if not source or age.digest(json.loads(source['payload']))!=source['digest']:
                            raise ConnectorError('Reader returned without a verified accepted source; party remains unaccepted by the queue.')
                        child=db.execute("SELECT id FROM tally_runs WHERE id>? AND company=? AND detail LIKE 'Invoice ageing%' ORDER BY id DESC LIMIT 1",(before_run,cfg['verified_guid'])).fetchone()
                        db.execute("UPDATE ageing_queue_items SET status='saved',source_id=?,source_digest=?,detail='Validated evidence saved; age/date review labels still apply' WHERE job=? AND party=?",(source['id'],source['digest'],job,active_party))
                        db.execute("UPDATE ageing_queue_attempts SET status='saved',finished=?,run=?,detail='Accepted source verified' WHERE id=?",(now(),child['id'] if child else None,attempt))
                    consecutive_failures=0
                except Exception as error:
                    stopped=connector.cancel_event.is_set();busy=database_busy(error)
                    text=(str(error) if isinstance(error,ConnectorError) else type(error).__name__+': '+str(error))[:2200]
                    with connector.store.db() as db:
                        child=db.execute("SELECT id FROM tally_runs WHERE id>? AND company=? AND detail LIKE 'Invoice ageing%' ORDER BY id DESC LIMIT 1",(before_run,cfg['verified_guid'])).fetchone()
                        db.execute('UPDATE ageing_queue_items SET status=?,detail=? WHERE job=? AND party=?',('pending' if stopped or busy else 'failed',text,job,active_party))
                        db.execute('UPDATE ageing_queue_attempts SET status=?,finished=?,run=?,detail=? WHERE id=?',('stopped' if stopped else 'interrupted' if busy else 'failed',now(),child['id'] if child else None,text,attempt))
                    if stopped:
                        status='stopped';detail='Stopped. Completed sources retained; unfinished party stays pending.';break
                    if busy:
                        status='blocked';detail='Database busy. Queue paused without another Tally request; saved parties, raw evidence and reserved budget retained. After competing database work ends, Resume continues this pending party; complete saved captures are processed locally when available.';break
                    check()  # revocation/configuration changes stop the entire queue
                    consecutive_failures+=1
                    if system_failure(error) or consecutive_failures>=MAX_CONSECUTIVE_FAILURES:
                        status='blocked';detail='Stopped on a connection/company failure or three consecutive rejected sources. Completed parties retained. For OS10061, open Tally and the verified company and check its configured HTTP port before Resume. Resume continues other pending parties; Retry failed revisits failed parties explicitly.';break
        except Exception as error:
            status='stopped' if connector.cancel_event.is_set() else 'paused' if 'index work window reached' in str(error) else 'failed'
            detail=(str(error) if isinstance(error,ConnectorError) else type(error).__name__+': '+str(error))[:2200]
        finally:
            try:
                with connector.store.db() as db:
                    if active_party is not None:
                        db.execute("UPDATE ageing_queue_items SET status='pending',detail='Interrupted before checkpoint' WHERE job=? AND party=? AND status='running'",(job,active_party))
                    if attempt is not None:
                        db.execute("UPDATE ageing_queue_attempts SET status='interrupted',finished=? WHERE id=? AND status='running'",(now(),attempt))
                    db.execute('UPDATE ageing_queue_jobs SET status=?,finished=?,current_party=NULL,detail=? WHERE id=?',(status,now(),detail,job))
                    connector.store.audit(db,user['id'],'ageing_queue_dispatch',dict(job=job,status=status,detail=detail))
            finally:
                connector.cancel_event=original;connector.ageing_queue_active=None
                __import__('performance_cache').schedule_warm(connector)
        return dict(message=detail,job_id=job,calculation_status='review',queue_status=status)

    if not asynchronous:return work()
    try:threading.Thread(target=work,daemon=True,name='all-dealer-ageing').start()
    except Exception:
        connector.ageing_queue_active=None
        with connector.store.db() as db:db.execute("UPDATE ageing_queue_jobs SET status='failed',detail='Worker could not start; no reads sent',finished=? WHERE id=?",(now(),job))
        raise
    return dict(message='All-dealer ageing import started. Party progress and safe resume are available.',job_id=job)


def stop(connector,user,data):
    connector.guard(user)
    with connector.store.db() as db:age.authority(db,user,True)
    active=getattr(connector,'ageing_queue_active',None)
    if not active or type(data.get('job_id')) is not int or data['job_id']!=active['id']:
        raise ConnectorError('This ageing import is not running.')
    active['stop'].set();connector.cancel_event.set()
    return dict(message='Stop requested at the next request boundary. Accepted parties stay saved.')
