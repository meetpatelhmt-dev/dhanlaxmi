"""Native7 read-only connector orchestration and application-only persistence."""
import calendar
import json
import re
import threading
import actual_refresh as refresh
import time
from datetime import date,datetime,timezone
from decimal import Decimal,InvalidOperation
from tally_errors import ConnectorError
from tally_native7 import Reader,BUILD

CONNECTOR_BUILD=BUILD
DISPLAY_BUILD='NATIVE7-INVENTORY-13-2026-12-05'
COOLDOWN_SECONDS=30
DEFAULT=dict(port=9000,company='',from_date='',to_date='',dealer_group='Sundry Debtors',interval_minutes=0,setup_confirmed=False,version='',location='',bill_wise='',receipt_policy='',financial_years='')

def now():
    return datetime.now(timezone.utc).isoformat()

def iso(value):
    try:return date.fromisoformat(value).isoformat()
    except (ValueError,TypeError):raise ConnectorError('Use valid YYYY-MM-DD dates.')

def money_text(value):
    return ('-' if value<0 else '')+str(abs(value)//100)+'.'+str(abs(value)%100).zfill(2)

def amount(value):
    value=(value or '').strip().replace(',','')
    suffix=re.search(r'\s*(Dr|Cr)$',value,re.I)
    if suffix:value=value[:suffix.start()].strip()
    try:
        n=Decimal(value)
        if not n.is_finite() or abs(n)>Decimal('90000000000000') or n*100!=(n*100).to_integral_value():raise ValueError()
        result=int(n*100)
        return (-abs(result) if suffix.group(1).lower()=='dr' else abs(result)) if suffix else result
    except (InvalidOperation,ValueError):raise ConnectorError('Invalid or unsupported monetary amount; snapshot was not applied.')

def val(node,tag):
    return (node.findtext(tag) or '').strip()

def objname(node):
    return node.get('NAME') or val(node,'NAME')

def required(node,tag):
    value=val(node,tag)
    if not value:raise ConnectorError('Missing '+tag+'; no data was replaced.')
    return value

def normalize(data, cfg):
    for kind in ('Group','Ledger','VoucherType','Voucher'):
        if any(n.tag != kind.upper() for n in data[kind]):
            raise ConnectorError('Unsupported export collection structure; no data was replaced.')
    groups = {objname(n):val(n,'PARENT') for n in data['Group'].findall('GROUP')}
    types = {objname(n):val(n,'PARENT') for n in data['VoucherType'].findall('VOUCHERTYPE')}
    def under(name, roots, tree):
        seen = set()
        while name and name not in seen:
            if name in roots:
                return True
            seen.add(name)
            name = tree.get(name,'')
        return False
    if cfg['dealer_group'] not in groups:
        raise ConnectorError('Selected dealer group not found in Tally export.')
    ledgers, by_name = {}, {}
    for node in data['Ledger'].findall('LEDGER'):
        name, guid = objname(node), required(node,'GUID')
        if not name or guid in ledgers or name in by_name:
            raise ConnectorError('Ambiguous ledger identities; no data was applied.')
        parent = val(node,'PARENT')
        ledgers[guid] = dict(guid=guid,name=name,parent=parent,balance=-amount(required(node,'CLOSINGBALANCE')),
                             dealer=under(parent,{cfg['dealer_group']},groups),
                             cash=under(parent,{'Cash-in-Hand','Bank Accounts','Bank OD A/c'},groups))
        by_name[name] = ledgers[guid]
    vouchers = {}
    for node in data['Voucher'].findall('VOUCHER'):
        guid = required(node,'GUID')
        if guid in vouchers:
            raise ConnectorError('Duplicate voucher identity in export.')
        dt = required(node,'DATE')
        dt = iso(dt[:4]+'-'+dt[4:6]+'-'+dt[6:8]) if len(dt)==8 else iso(dt)
        if not cfg['from_date'] <= dt <= cfg['to_date']:
            raise ConnectorError('Voucher outside requested coverage; snapshot refused.')
        kind = required(node,'VOUCHERTYPENAME')
        receipt = under(kind,{'Receipt'},types)
        refund = under(kind,{'Payment'},types)
        inactive = any(val(node,k).lower()=='yes' for k in ('ISCANCELLED','ISOPTIONAL','ISPOSTDATED','ISDELETED'))
        entries = node.findall('ALLLEDGERENTRIES.LIST') or node.findall('LEDGERENTRIES.LIST')
        parsed = []
        for e in entries:
            ledger = by_name.get(required(e,'LEDGERNAME'))
            if ledger is None:
                raise ConnectorError('Voucher refers to missing ledger. Retry complete export.')
            parsed.append((ledger, amount(required(e,'AMOUNT')),e))
        if not inactive and (not parsed or sum(a for l,a,e in parsed) != 0):
            raise ConnectorError('Missing/unbalanced voucher entries. Snapshot refused.')
        cash = sum(a for l,a,e in parsed if l['cash'])
        dealer_net = sum(a for l,a,e in parsed if l['dealer'])
        # Discounts/TDS and mixed vouchers remain review-only: cannot overstate cash collections.
        proven = (receipt and cash < 0 and dealer_net == -cash) or (refund and cash > 0 and dealer_net == -cash)
        rows = []
        for ledger,a,e in parsed:
            if not ledger['dealer']:
                continue
            category = 'excluded' if inactive else ('receipt' if receipt and proven and a>0 else 'refund' if refund and proven and a<0 else 'adjustment')
            refs = [dict(type=val(b,'BILLTYPE'),name=val(b,'NAME'),amount=amount(required(b,'AMOUNT'))) for b in e.findall('BILLALLOCATIONS.LIST')]
            rows.append(dict(ledger_guid=ledger['guid'],amount=a,category=category,bills=refs))
        vouchers[guid] = dict(guid=guid,date=dt,kind=kind,number=val(node,'VOUCHERNUMBER'),
                              alter_id=val(node,'ALTERID'),inactive=inactive,rows=rows)
    return dict(ledgers=ledgers,vouchers=vouchers)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS tally_receipt_members(company TEXT, month TEXT, voucher_guid TEXT, PRIMARY KEY(company,month,voucher_guid));
CREATE TABLE IF NOT EXISTS tally_receipt_checks(company TEXT, month TEXT, summary TEXT NOT NULL, PRIMARY KEY(company,month));
CREATE TABLE IF NOT EXISTS tally_periods(company TEXT, month TEXT, coverage_from TEXT, coverage_to TEXT, last_success TEXT, PRIMARY KEY(company,month));
CREATE TABLE IF NOT EXISTS tally_settings(id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tally_companies(guid TEXT PRIMARY KEY, name TEXT NOT NULL, last_success TEXT, coverage_from TEXT, coverage_to TEXT);
CREATE TABLE IF NOT EXISTS tally_ledgers(company TEXT, guid TEXT, name TEXT, parent TEXT, balance INTEGER, dealer INTEGER, active INTEGER, salesperson_id INTEGER, PRIMARY KEY(company,guid));
CREATE TABLE IF NOT EXISTS tally_groups(company TEXT, guid TEXT, name TEXT, parent TEXT, masterid TEXT, alterid TEXT, active INTEGER, PRIMARY KEY(company,guid));
CREATE TABLE IF NOT EXISTS tally_hierarchies(company TEXT PRIMARY KEY, root TEXT NOT NULL, last_success TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tally_vouchers(company TEXT, guid TEXT, date TEXT, payload TEXT, active INTEGER, PRIMARY KEY(company,guid));
CREATE TABLE IF NOT EXISTS tally_runs(id INTEGER PRIMARY KEY, at TEXT, finished TEXT, company TEXT, status TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS tally_changes(id INTEGER PRIMARY KEY, run INTEGER, company TEXT, kind TEXT, identity TEXT, before_value TEXT, after_value TEXT);
CREATE TABLE IF NOT EXISTS tally_reconciliation(id INTEGER PRIMARY KEY, company TEXT, month TEXT, expected_debit INTEGER, expected_credit INTEGER, expected_receipts INTEGER, expected_refunds INTEGER, actual TEXT, matched INTEGER, note TEXT, at TEXT, actor INTEGER);
'''

class Connector:
    def __init__(self, store, reader_factory=Reader, *, isolated_collection_probe=None, isolated_collection_reader=None, collections_checkpoint_trial=False):
        self.store, self.reader_factory = store, reader_factory
        self.isolated_collection_probe = isolated_collection_probe
        self.isolated_collection_reader = isolated_collection_reader
        self.collections_checkpoint_trial = collections_checkpoint_trial
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.cancel_event = threading.Event()
        self.current_run = None
        self.cooldown_until = 0.0
        self.next_due = time.monotonic() + 60
        with store.db() as db:
            if self.isolated_collection_probe is not None or self.collections_checkpoint_trial:
                db.execute(__import__('collection_checkpoint').SCHEMA)
            from tally_access import SCHEMA as ACCESS_SCHEMA
            from tally_payment_review import SCHEMA as REVIEW_SCHEMA
            from app_collections import SCHEMA as COLLECTION_SCHEMA
            db.executescript(SCHEMA+ACCESS_SCHEMA+REVIEW_SCHEMA+COLLECTION_SCHEMA+__import__('money_diagnostics').SCHEMA+__import__('collection_batches').SCHEMA+__import__('b2b_collections').SCHEMA)
            from collection_planning import migrate
            migrate(db)
            import carry_forward,payment_promises
            carry_forward.migrate(db);payment_promises.migrate(db)
            import bill_ageing,ageing_integration
            db.executescript(bill_ageing.SCHEMA+ageing_integration.SCHEMA+__import__('ageing_incremental').SCHEMA+__import__('ageing_company_index').SCHEMA)
            db.execute("UPDATE ageing_company_indexes SET status='interrupted',detail='Interrupted metadata capture; preserved, never used for financial activation' WHERE status='capturing'")
            __import__('raw_staging').initialize(db)
            import seasonal_sales,shared_sync
            db.executescript(seasonal_sales.SCHEMA+shared_sync.SCHEMA)
            __import__('ageing_queue').initialize(db)
            db.execute("UPDATE shared_sync_jobs SET status='interrupted',finished=?,detail='Application stopped. Completed stages retained. Sync latest resumes queued work.' WHERE status='running'",(now(),))
            import field_activities
            db.executescript(field_activities.SCHEMA+__import__('scorecard').SCHEMA)
            period_columns={r['name'] for r in db.execute('PRAGMA table_info(tally_periods)')}
            if 'feed' not in period_columns:db.execute('ALTER TABLE tally_periods ADD COLUMN feed TEXT')
            columns={r['name'] for r in db.execute('PRAGMA table_info(tally_companies)')}
            if 'balance_date' not in columns:
                db.execute('ALTER TABLE tally_companies ADD COLUMN balance_date TEXT')
            db.execute("UPDATE collection_read_batches SET status='interrupted',finished=?,detail='App stopped before complete monthly activation; candidate retained without automatic resume.' WHERE status IN ('running','staged')",(now(),))
            db.execute("UPDATE tally_runs SET status='interrupted',finished=?,detail='Application stopped during sync; last snapshot retained.' WHERE status='running'",(now(),))

            db.executescript(refresh.SCHEMA)
            db.execute("UPDATE actual_refresh_stages SET status='interrupted',finished=?,detail='Application stopped before activation; previous accepted sources retained.' WHERE status='staged'",(now(),))
            refresh.bootstrap_actuals(db,self.settings(db));refresh.index_inventory(db)
            import performance_cache
            performance_cache.initialize(db)

    def settings(self, db):
        row = db.execute('SELECT value FROM tally_settings WHERE id=1').fetchone()
        return json.loads(row[0]) if row else dict(DEFAULT)

    def guard(self,user, admin=False):
        processing=getattr(self,'raw_processing_active',None)
        if admin and processing and processing['owner']!=threading.get_ident():raise ConnectorError('Saved exports are processing. Wait or stop that job first.')
        queue=getattr(self,'ageing_queue_active',None)
        if admin and queue and queue['owner']!=threading.get_ident():raise ConnectorError('All-dealer ageing is running. Wait or stop that import first.')
        active=getattr(self,"shared_sync_active",None)
        if admin and active and active["owner"]!=threading.get_ident():raise ConnectorError("Shared data sync is running. Wait or stop that job first.")
        if user['must_change'] or (admin and user['role']!='admin'):
            raise ConnectorError('Company administrator with a changed password required.')

    def save(self,user,data):
        self.guard(user,True)
        if not self.lock.acquire(False):
            raise ConnectorError('Sync in progress; wait before changing configuration.')
        try:
            if set(data)-set(DEFAULT):
                raise ConnectorError('Unknown connector setting.')
            cfg = dict(DEFAULT,**data)
            if type(cfg['port']) is not int or not 1024 <= cfg['port'] <= 65535:
                raise ConnectorError('Use a valid local Tally port (1024–65535).')
            if type(cfg['interval_minutes']) is not int or cfg['interval_minutes'] not in (0,15,30,60,120):
                raise ConnectorError('Schedule must be off, 15, 30, 60 or 120 minutes.')
            for key in set(DEFAULT)-{'port','interval_minutes','setup_confirmed'}:
                if not isinstance(cfg[key],str) or len(cfg[key])>2000 or any(ord(c)<32 and c not in '\n\t' for c in cfg[key]):
                    raise ConnectorError('Invalid connector field: '+key)
                cfg[key]=cfg[key].strip()
            iso(cfg['from_date']);iso(cfg['to_date'])
            if cfg['from_date']>cfg['to_date'] or cfg['to_date']>__import__('tally_reports').india_day().isoformat():
                raise ConnectorError('Coverage must be ordered and end no later than today.')
            if not cfg['company'] or not cfg['dealer_group']:
                raise ConnectorError('Exact company name and dealer group are required.')
            if type(cfg['setup_confirmed']) is not bool:
                raise ConnectorError('Invalid confirmation.')
            if cfg['setup_confirmed'] and any(not cfg[k] for k in ('version','location','bill_wise','receipt_policy','financial_years')):
                raise ConnectorError('Confirm release, location, year coverage, bill-wise and receipt policy first.')
            # Saving invalidates identity verification and disables schedule until a successful manual sync.
            with self.store.db() as db:
                db.execute('INSERT OR REPLACE INTO tally_settings VALUES(1,?)',(json.dumps(cfg),))
                self.store.audit(db,user['id'],'tally_configuration_saved',{'company':cfg['company'],'confirmed':cfg['setup_confirmed']})
            self.next_due = time.monotonic()+60
            return {'message':'Configuration saved. Verify company before syncing. Nothing sent to Tally.'}
        finally:
            self.lock.release()

    def ready(self, db, verified=True):
        cfg = self.settings(db)
        if not cfg.get('setup_confirmed'):
            raise ConnectorError('Confirm required Tally setup details before any connection.')
        if verified and not cfg.get('verified_guid'):
            raise ConnectorError('Verify selected company identity first.')
        return cfg

    def verify(self,user):
        self.guard(user,True)
        if not self.lock.acquire(False):
            raise ConnectorError('Another Tally operation is running.')
        try:
            with self.store.db() as db:
                cfg=self.ready(db,False)
            guid=self.reader_factory(cfg).company()
            cfg['verified_guid']=guid
            cfg['json7_verified']=True
            cfg.pop('json7_masters_ready',None)
            with self.store.db() as db:
                db.execute('INSERT OR REPLACE INTO tally_settings VALUES(1,?)',(json.dumps(cfg),))
                self.store.audit(db,user['id'],'tally_company_verified',{'company':cfg['company'],'guid':guid})
            return {'message':'Company identity verified: '+cfg['company']+'. Read dealer balances next; preview is also available.'}
        finally:
            self.lock.release()

    def job_scope(self,db,mode,month):
        cfg=self.ready(db)
        if not cfg.get('json7_verified'):
            raise ConnectorError('Verify company using Native7 first. Old XML verification is preserved but cannot start this reader.')
        if getattr(self.reader_factory,'preview_only',False) and mode!='preview':
            raise ConnectorError('Full dealer and receipt sync are paused after Tally freezes. Use only the 10-dealer report preview; saved data is retained.')
        if mode not in ('preview','dealers','receipts'):
            raise ConnectorError('Unknown read stage.')
        if mode=='receipts':
            if not getattr(self.reader_factory,'receipts_enabled',True):
                raise ConnectorError('Receipt sync is paused in this dealer-only update. Saved receipts are retained; no Tally request sent.')
            if not getattr(self.reader_factory,'receipt_only',False) and getattr(self.reader_factory,'report_sync',False) and cfg.get('report_dealer_build')!=CONNECTOR_BUILD:
                raise ConnectorError('Read the complete dealer directory with this report build before reading receipts. Old preview/readiness flags cannot unlock a month.')
            if not getattr(self.reader_factory,'receipt_only',False) and not cfg.get('json7_masters_ready'):
                raise ConnectorError('Read dealer balances successfully before importing monthly receipts.')
            month=month or cfg['to_date'][:7]
            if not isinstance(month,str) or not re.fullmatch(r'\d{4}-\d{2}',month):
                raise ConnectorError('Choose one receipt month.')
            first=iso(month+'-01')
            last=month+'-'+str(calendar.monthrange(int(month[:4]),int(month[5:]))[1])
            cfg['_receipt_from']=max(cfg['from_date'],first)
            cfg['_receipt_to']=min(cfg['to_date'],last)
            if cfg['_receipt_from']>cfg['_receipt_to']:
                raise ConnectorError('Selected receipt month is outside configured date coverage.')
        return cfg

    def sync(self,user=None,mode='receipts',month=None,asynchronous=False, *, checkpoint_trial=False):
        if not user:raise ConnectorError('Current Admin required before starting a source refresh.')
        self.guard(user,True)
        if checkpoint_trial and (not self.collections_checkpoint_trial or mode != 'receipts'):
            raise ConnectorError('Collections checkpoint trial is unavailable.')
        if time.monotonic()<self.cooldown_until and not __import__('raw_staging').offline():
            raise ConnectorError('Connector paused after a failed read. Wait '+str(max(1,int(self.cooldown_until-time.monotonic())))+' seconds; no automatic retry occurs.')
        if not self.lock.acquire(False):raise ConnectorError('A read job is already running.')
        try:
            with self.store.db() as db:
                refresh.authority(db,user)
                cfg=self.job_scope(db,mode,month)
                guid=cfg['verified_guid']
                checkpoint = None
                collection_probe = self.isolated_collection_probe
                collection_reader = self.isolated_collection_reader
                if checkpoint_trial:
                    from collections_admin_trial import probe, read
                    import raw_staging
                    collection_probe = probe
                    replay = raw_staging.ACTIVE.get()
                    verify_unchanged = not raw_staging.offline() or replay.plan.get('verify_unchanged_month') is True
                    collection_reader = read(self.store, verify_unchanged=verify_unchanged)
                if mode == 'receipts' and collection_probe is not None:
                    import collection_checkpoint
                    checkpoint = collection_checkpoint
                    checkpoint_month = cfg['_receipt_from'][:7]
                    predecessor = checkpoint.read(db, cfg, checkpoint_month)
                if mode=='receipts':
                    from tally_payment_review import decisions
                    cfg['_payment_approvals']={fp:r['decision'] for fp,r in decisions(db,guid,month).items()}
                run=db.execute("INSERT INTO tally_runs(at,company,status,detail) VALUES(?,?,'running',?)",(now(),guid,'Queued native JSON '+mode+' read')).lastrowid
            self.current_run=run;self.cancel_event.clear()
        except Exception:
            self.lock.release();raise
        def progress(message):
            with self.store.db() as db:
                db.execute("UPDATE tally_runs SET detail=? WHERE id=? AND status='running'",(message,run))
        def work():
            refresh_stage=None;journal=None
            capture=__import__('money_diagnostics').Capture(cfg) if mode=='receipts' else None
            batch_session=None
            try:
                plan = dict(mode=mode, month=month)
                if checkpoint_trial:
                    plan['checkpoint_trial'] = True
                    if verify_unchanged:
                        plan['verify_unchanged_month'] = True
                        if not raw_staging.offline() or raw_staging.ACTIVE.get().plan.get('voucher_merge'):
                            plan['voucher_merge'] = True
                journal=__import__('raw_staging').begin(self,user,'collections' if mode=='receipts' else 'directory',cfg,plan,run)
                reader=self.reader_factory(cfg)
                if capture:
                    capture.attach(reader)
                    batch_session=__import__('collection_batches').Session(self,user,cfg,run,reader,capture)
                reader.progress=progress;reader.cancelled=self.cancel_event.is_set
                if checkpoint is not None:
                    snapshot, boundary = checkpoint.revalidate(
                        reader, cfg, predecessor, collection_probe, collection_reader)
                else:
                    snapshot=reader.preview(guid) if mode=='preview' else reader.masters(guid) if mode=='dealers' else reader.snapshot(guid)
                if self.cancel_event.is_set():raise ConnectorError('Stopped at a request boundary; new snapshot was not applied.')
                journal.seal()
                if batch_session and 'source_evidence' in snapshot:snapshot['source_evidence']['read_batches']=batch_session.summary()
                if checkpoint is not None and checkpoint_trial:
                    snapshot['collection_source_boundary']=boundary
                if mode!='preview':
                    refresh_stage=refresh.prepare(self,user,'collections' if mode=='receipts' else 'directory',cfg,snapshot.get('coverage_from',cfg['from_date']),snapshot.get('coverage_to',cfg['to_date']),snapshot,run)
                if 'source_evidence' in snapshot:
                    from app_collections import save_source, calculate_in_transaction
                    with self.store.db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        snapshot = refresh.candidate(self, db, user, cfg, refresh_stage)
                        if batch_session:
                            batch_session.verify(db, snapshot)
                        save_source(self, db, run, guid, cfg, snapshot,
                                    __import__('raw_staging').source_stamp())
                        db.execute('SAVEPOINT collection_calculation')
                        try:
                            result = calculate_in_transaction(
                                self, db, user, snapshot['coverage_from'][:7], expected_run=run)
                        except Exception as calculation_error:
                            db.execute('ROLLBACK TO collection_calculation')
                            detail = ('Tally data synced and saved. App calculation could not complete. '
                                      'Previous accepted collections retained; recalculate saved data in the app. '
                                      'Calculation error: ' + type(calculation_error).__name__ + ': '
                                      + str(calculation_error)[:500])
                            db.execute("UPDATE collection_sources SET calculation_status='error',detail=? "
                                       "WHERE run_id=?", (detail, run))
                            result = dict(message=detail, calculation_status='error')
                        finally:
                            db.execute('RELEASE collection_calculation')
                        if checkpoint_trial:
                            result['read_path'] = reader.collection_read_path
                        refresh.validate_scope(self, db, cfg, user)
                        if checkpoint is not None and result['calculation_status'] == 'ready':
                            checkpoint.publish(db, cfg, checkpoint_month, run, predecessor, boundary)
                        refresh.finish(db, refresh_stage, result['calculation_status'], result['message'])
                        db.execute('UPDATE tally_runs SET status=?,finished=?,detail=? WHERE id=?',
                                   ('success' if result['calculation_status'] == 'ready' else 'synced',
                                    now(), result['message'], run))
                        journal.accept(db, result)
                    return result
                with self.store.db() as db:
                    if mode=='preview':
                        detail=snapshot['message']
                        db.execute("UPDATE tally_runs SET status='preview',finished=?,detail=? WHERE id=?",(now(),detail,run))
                        self.store.audit(db,user['id'] if user else None,'tally_report_preview',{'run':run,'count':snapshot['count'],'elapsed_seconds':snapshot['elapsed_seconds'],'financial_snapshot_applied':False})
                        journal.accept(db,{'message':detail})
                        return {'message':detail}
                    db.execute('BEGIN IMMEDIATE');snapshot=refresh.candidate(self,db,user,cfg,refresh_stage)
                    if 'payment_review_items' in snapshot:
                        from tally_payment_review import stage
                        stage(db,run,guid,snapshot['coverage_from'][:7],snapshot['payment_review_items'],now())
                        pending=snapshot['receipt_summary'].get('pending_payment_reviews',0)
                        if pending:
                            detail='Payment review required: '+str(pending)+' voucher(s). Open Payment purpose review below. Previous financial snapshot retained; no dealer balances, collections or permissions applied.'
                            db.execute("UPDATE tally_runs SET status='review',finished=?,detail=? WHERE id=?",(now(),detail,run))
                            refresh.finish(db,refresh_stage,'review',detail)
                            self.store.audit(db,user['id'] if user else None,'tally_payment_review_staged',dict(company=guid,month=month,count=pending,financial_snapshot_applied=False))
                            journal.accept(db,{'message':detail,'calculation_status':'review'})
                            return {'message':detail,'calculation_status':'review'}
                    self.apply(db,run,guid,cfg,snapshot)
                    if mode in ('dealers','receipts'):
                        settings=self.settings(db);settings['json7_masters_ready']=True
                        if getattr(self.reader_factory,'report_sync',False):settings['report_dealer_build']=CONNECTOR_BUILD
                        db.execute('UPDATE tally_settings SET value=? WHERE id=1',(json.dumps(settings),))
                    detail=('Dealer balances imported: '+str(sum(bool(l['dealer']) for l in snapshot['ledgers'].values()))+' dealers. Receipts not requested; compare balances with Tally.' if mode=='dealers' else 'Selected-month Receipt/Payment reports imported. Advances included by accounting date; refunds/adjustments separate. Compare with Tally; bank clearance is not certified.')
                    if snapshot.get('receipt_feed') in ('receipts-only-v1','receipts-reversals-v2','party-ledger-v3'):
                        summary=snapshot['receipt_summary'];value=summary['dealer_receipts']
                        detail='Collection read: '+str(summary['voucher_count'])+' vouchers; dealer receipts INR '+money_text(value)+'. Outside-dealer vouchers: '+str(summary['outside_scope_vouchers'])+'. Review lines: '+str(summary['review_lines'])+'. Coverage '+snapshot['coverage_from']+' to '+snapshot['coverage_to']+'. Confirmed reversals: '+str(summary.get('reversal_count',0))+'. Gross dealer receipts INR '+money_text(summary.get('gross_dealer_receipts',value))+'. Reversed INR '+money_text(summary.get('reversal_amount',0))+'. Credit notes/sales returns are not collections.'
                        detail+=' Reviewed production/purchase payments excluded: '+str(summary.get('approved_production_payments',0))+'.'
                    if 'groups' in snapshot:
                        subgroups=sum(g['name']!=snapshot['group_root'] for g in snapshot['groups'].values())
                        detail+=' Verified hierarchy: '+str(subgroups)+' subgroups under '+snapshot['group_root']+'.'
                    db.execute("UPDATE tally_runs SET status='success',finished=?,detail=? WHERE id=?",(now(),detail,run))
                    refresh.finish(db,refresh_stage,'ready',detail)
                    self.store.audit(db,user['id'] if user else None,'tally_native7_'+mode+'_success',{'run':run,'company':guid})
                    journal.accept(db,{'message':detail})
                return {'message':detail}
            except Exception as error:
                if journal:journal.fail(error)
                refresh.fail(self,refresh_stage,error)
                if batch_session:batch_session.fail(error)
                detail=str(error) if isinstance(error,ConnectorError) else 'Native JSON reader failed safely; no snapshot applied.'
                self.cooldown_until=time.monotonic()+COOLDOWN_SECONDS
                with self.store.db() as db:
                    status='stopped' if self.cancel_event.is_set() else 'failed'
                    if capture:capture.save(db,run,user,detail,now())
                    db.execute('UPDATE tally_runs SET status=?,finished=?,detail=? WHERE id=?',(status,now(),detail,run))
                if not asynchronous:
                    if isinstance(error,ConnectorError):raise
                    raise ConnectorError(detail) from error
                return {'message':detail}
            finally:
                if journal:journal.close()
                self.current_run=None;self.lock.release()
                __import__('performance_cache').schedule_warm(self)
        if asynchronous:
            threading.Thread(target=work,daemon=True,name='tally-native7-read').start()
            return {'message':'Native7 read started. Progress appears below; no repeated clicking is needed.','run_id':run}
        return work()

    def cancel(self,user,data):
        self.guard(user)
        if user['role']!='admin':raise ConnectorError('Admin required.')
        if type(data.get('run_id')) is not int or data['run_id']!=self.current_run:
            raise ConnectorError('That read job is no longer running.')
        active=getattr(self,'shared_sync_active',None)
        if active:active['stop'].set()
        queue=getattr(self,'ageing_queue_active',None)
        if queue:queue['stop'].set()
        self.cancel_event.set()
        return {'message':'Stop requested. No further requests will be sent after the current response. Tally controls completion of any request already running.'}

    def status(self,user,compact=False):
        self.guard(user)
        with self.store.db() as db:
            cfg=self.settings(db)
            if compact and user['role']=='admin':
                company = cfg.get('verified_guid','')
                job = db.execute('SELECT id,status,detail FROM shared_sync_jobs WHERE company=? ORDER BY id DESC LIMIT 1', (company,)).fetchone()
                if job and job['status']=='running':
                    return {'shared_sync':dict(job)}
            shared=__import__('shared_sync').latest(db,cfg) if user['role']=='admin' else None
            queue=__import__('ageing_queue').latest(db,cfg) if user['role']=='admin' else None
            raw_stages=__import__('raw_staging').listing(db,cfg) if user['role']=='admin' else None
            row=db.execute('SELECT * FROM tally_runs WHERE company=? ORDER BY id DESC LIMIT 1',(cfg.get('verified_guid',''),)).fetchone()
        visible=dict(row) if row else None
        if visible and user['role'] not in ('admin','accounts'):
            visible={'status':visible['status'],'detail':'Company export '+visible['status']+'. Only your assigned data is available.'}
        return {'build':DISPLAY_BUILD,'connector_protocol':CONNECTOR_BUILD,'last_run':visible,'shared_sync':shared,'ageing_queue':queue,'raw_staging':raw_stages,'automatic_sync':False,
                'receipts_enabled':getattr(self.reader_factory,'receipts_enabled',True)}

    def apply(self,db,run,guid,cfg,snapshot):
        if snapshot.get('mode','receipts')=='receipts':
            from collection_planning import ensure_open
            ensure_open(db,guid,snapshot.get('coverage_from',cfg['from_date'])[:7])
            refresh.bootstrap_actuals(db,cfg)
        def change(kind,key,before,after):
            if before != after:
                db.execute('INSERT INTO tally_changes(run,company,kind,identity,before_value,after_value) VALUES(?,?,?,?,?,?)',
                           (run,guid,kind,key,json.dumps(before,sort_keys=True),json.dumps(after,sort_keys=True)))
        if 'groups' in snapshot:
            from tally_hierarchy import hierarchy
            hierarchy(snapshot['groups'],snapshot['ledgers'],snapshot['group_root'],ConnectorError)
            previous={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_groups WHERE company=?',(guid,))}
            for key,g in snapshot['groups'].items():
                old=previous.get(key)
                before={k:old[k] for k in ('name','parent','masterid','alterid','active')} if old else None
                after={k:g[k] for k in ('name','parent','masterid','alterid')};after['active']=1
                change('group',key,before,after)
                db.execute('INSERT INTO tally_groups VALUES(?,?,?,?,?,?,1) ON CONFLICT(company,guid) DO UPDATE SET name=excluded.name,parent=excluded.parent,masterid=excluded.masterid,alterid=excluded.alterid,active=1',
                    (guid,key,g['name'],g['parent'],g['masterid'],g['alterid']))
            for key,old in previous.items():
                if key not in snapshot['groups'] and old['active']:
                    change('group_removed',key,old,None)
                    db.execute('UPDATE tally_groups SET active=0 WHERE company=? AND guid=?',(guid,key))
            db.execute('INSERT INTO tally_hierarchies VALUES(?,?,?) ON CONFLICT(company) DO UPDATE SET root=excluded.root,last_success=excluded.last_success',
                (guid,snapshot['group_root'],__import__('raw_staging').source_stamp()))
        if snapshot.get('mode')=='dealers':
            db.execute("CREATE TABLE IF NOT EXISTS directory_age_revisions(company TEXT,party TEXT,revision TEXT, PRIMARY KEY(company,party))")
            db.execute('DELETE FROM directory_age_revisions WHERE company=?',(guid,))
            db.executemany('INSERT INTO directory_age_revisions VALUES(?,?,?)',
                [(guid,k,r['alterid']) for k,r in snapshot.get('ledger_signature',{}).items() if r.get('alterid')])
        old_ledgers={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=?',(guid,))}
        for key,l in snapshot['ledgers'].items():
            old=old_ledgers.get(key)
            before={k:old[k] for k in ('name','parent','balance','dealer','active')} if old else None
            after={k:l[k] for k in ('name','parent','balance','dealer')};after['dealer']=int(after['dealer']);after['active']=1
            change('ledger',key,before,after)
            db.execute('INSERT INTO tally_ledgers VALUES(?,?,?,?,?,?,1,?) ON CONFLICT(company,guid) DO UPDATE SET name=excluded.name,parent=excluded.parent,balance=excluded.balance,dealer=excluded.dealer,active=1',
                       (guid,key,l['name'],l['parent'],l['balance'],int(l['dealer']),None))
        for key,old in old_ledgers.items():
            if key not in snapshot['ledgers'] and old['active']:
                change('ledger_removed',key,old,None)
                db.execute('UPDATE tally_ledgers SET active=0 WHERE company=? AND guid=?',(guid,key))
        mode=snapshot.get('mode','receipts')
        start=snapshot.get('coverage_from',cfg['from_date'])
        end=snapshot.get('coverage_to',cfg['to_date'])
        if mode=='receipts':
            refresh.publish(db,guid,cfg['dealer_group'],start[:7],run,snapshot['vouchers'])
            prior_members={r[0] for r in db.execute('SELECT voucher_guid FROM tally_receipt_members WHERE company=? AND month=?',(guid,start[:7]))}
            existing={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_vouchers WHERE company=?',(guid,))}
            for key,v in snapshot['vouchers'].items():
                old=existing.get(key)
                change('voucher',key,json.loads(old['payload']) if old and old['active'] else None,v)
                db.execute('INSERT INTO tally_vouchers VALUES(?,?,?,?,1) ON CONFLICT(company,guid) DO UPDATE SET date=excluded.date,payload=excluded.payload,active=1',
                           (guid,key,v['date'],json.dumps(v,sort_keys=True)))
            for key,old in existing.items():
                if start<=old['date']<=end and old['active'] and key not in snapshot['vouchers']:
                    if snapshot.get('receipt_feed') in ('receipts-only-v1','receipts-reversals-v2','party-ledger-v3'):
                        old_payload=json.loads(old['payload'])
                        if key not in prior_members and old_payload.get('family')!='receipt' and old_payload.get('kind','').casefold()!='receipt':continue
                    change('voucher_removed_or_outside_native_scope',key,json.loads(old['payload']),None)
                    db.execute('UPDATE tally_vouchers SET active=0 WHERE company=? AND guid=?',(guid,key))
            db.execute('INSERT INTO tally_periods(company,month,coverage_from,coverage_to,last_success,feed) VALUES(?,?,?,?,?,?) ON CONFLICT(company,month) DO UPDATE SET coverage_from=excluded.coverage_from,coverage_to=excluded.coverage_to,last_success=excluded.last_success,feed=excluded.feed',
                       (guid,start[:7],start,end,__import__('raw_staging').source_stamp(),snapshot.get('receipt_feed')))
            if snapshot.get('receipt_feed') in ('receipts-only-v1','receipts-reversals-v2','party-ledger-v3'):
                db.execute('DELETE FROM tally_receipt_members WHERE company=? AND month=?',(guid,start[:7]))
                db.executemany('INSERT INTO tally_receipt_members VALUES(?,?,?)',[(guid,start[:7],key) for key in snapshot['vouchers']])
                db.execute('INSERT INTO tally_receipt_checks VALUES(?,?,?) ON CONFLICT(company,month) DO UPDATE SET summary=excluded.summary',
                    (guid,start[:7],json.dumps(snapshot['receipt_summary'],sort_keys=True)))
        old_company=db.execute('SELECT * FROM tally_companies WHERE guid=?',(guid,)).fetchone()
        coverage_from=start if mode=='receipts' else old_company['coverage_from'] if old_company else None
        coverage_to=end if mode=='receipts' else old_company['coverage_to'] if old_company else None
        db.execute('INSERT INTO tally_companies(guid,name,last_success,coverage_from,coverage_to,balance_date) VALUES(?,?,?,?,?,?) ON CONFLICT(guid) DO UPDATE SET name=excluded.name,last_success=excluded.last_success,coverage_from=excluded.coverage_from,coverage_to=excluded.coverage_to,balance_date=excluded.balance_date',
                   (guid,cfg['company'],__import__('raw_staging').source_stamp(),coverage_from,coverage_to,snapshot.get('balance_to',cfg['to_date'])))

    def view(self,user,month):
        self.guard(user)
        if not re.fullmatch(r'\d{4}-\d{2}',month):
            raise ConnectorError('Choose a valid month.')
        iso(month+'-01')
        with self.store.db() as db:
            db.execute('BEGIN')  # Keep evidence, balances and totals on one read snapshot.
            cfg=self.settings(db)
            guid=cfg.get('verified_guid','')
            company=db.execute('SELECT * FROM tally_companies WHERE guid=?',(guid,)).fetchone()
            all_ledgers=[dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=? AND dealer=1',(guid,))]
            people={r['id']:dict(r) for r in db.execute('SELECT id,name,role,manager_id,active FROM users')}
            from tally_access import Access
            access=Access(db,cfg,people)
            from bank_hold import held
            dealers=[l for l in all_ledgers if not held(guid,l['guid']) and access.visible(user,l)]
            ids={l['guid'] for l in dealers}
            rows=[]
            period=db.execute('SELECT * FROM tally_periods WHERE company=? AND month=?',(guid,month)).fetchone()
            # Old accepted snapshots remain readable before a native rescan.
            if not period and company and not company['balance_date'] and company['coverage_from'] and company['coverage_to']:
                period=dict(coverage_from=company['coverage_from'],coverage_to=company['coverage_to'],last_success=company['last_success'])
            membership=None
            if period and dict(period).get('feed') in ('receipts-only-v1','receipts-reversals-v2','party-ledger-v3'):
                membership={r[0] for r in db.execute('SELECT voucher_guid FROM tally_receipt_members WHERE company=? AND month=?',(guid,month))}
            accepted=refresh.accepted(db,guid,month)
            if period:
                financial_rows=[dict(guid=k,payload=json.dumps(v)) for k,v in accepted.items()] if accepted is not None else db.execute('SELECT * FROM tally_vouchers WHERE company=? AND active=1 AND date>=? AND date<=?',(guid,period['coverage_from'],period['coverage_to']))
                for r in financial_rows:
                    if membership is not None and r['guid'] not in membership:continue
                    v=json.loads(r['payload'])
                    if v['date'][:7] != month:continue
                    for entry in v['rows']:
                        if entry['ledger_guid'] in ids:rows.append(dict(entry,date=v['date'],voucher_guid=v['guid'],number=v['number'],kind=v['kind']))
            totals=dict(debit=sum(max(l['balance'],0) for l in dealers if l['active']),credit=sum(max(-l['balance'],0) for l in dealers if l['active']),
                        receipts=sum(r['amount'] for r in rows if r['category'] in ('receipt','reversal')),refunds=-sum(r['amount'] for r in rows if r['category']=='refund'),
                        adjustments=sum(r['amount'] for r in rows if r['category']=='adjustment'))
            totals['gross_receipts']=sum(r['amount'] for r in rows if r['category']=='receipt')
            totals['returned_amount']=-sum(r['amount'] for r in rows if r['category']=='reversal')
            party_totals={l['guid']:dict(gross_receipts=0,returned_amount=0,net_collections=0,closing_balance=l['balance']) for l in dealers}
            for r in rows:
                p=party_totals[r['ledger_guid']]
                if r['category']=='receipt':p['gross_receipts']+=r['amount'];p['net_collections']+=r['amount']
                if r['category']=='reversal':p['returned_amount']-=r['amount'];p['net_collections']+=r['amount']
            last=db.execute('SELECT * FROM tally_runs WHERE company=? ORDER BY id DESC LIMIT 1',(guid,)).fetchone()
            success=company['last_success'] if company else None
            stale=not success or (datetime.now(timezone.utc)-datetime.fromisoformat(success)).total_seconds()>max(3600,cfg.get('interval_minutes',0)*120)
            stale = stale or bool(last and last['status'] in ('failed','interrupted','review'))
            end=month+'-'+str(calendar.monthrange(int(month[:4]),int(month[5:]))[1])
            complete=bool(period and period['coverage_from']<=month+'-01' and period['coverage_to']>=end)
            result=dict(build=CONNECTOR_BUILD,company=dict(company) if company else None,month=month,dealers=dealers,entries=rows,totals=totals,
                        stale=stale,last_run=dict(last) if last else None,month_complete=complete,receipt_period=dict(period) if period else None,automatic_sync=False,
                        message=CONNECTOR_BUILD+' · Read-only scoped reports. Full dealer balances and selected-month Receipt/Payment evidence; advances included by accounting date, refunds and adjustments separate. No bank-clearance or target certification. Live totals require comparison with Tally.')
            result['party_collections']=party_totals
            result['current_party_balances']={l['guid']:dict(balance=l['balance'],active=bool(l['active'])) for l in dealers}
            result['current_balance_date']=company['balance_date'] if company else None
            import bill_ageing
            result['party_ageing']=bill_ageing.priority(db,cfg,dealers,company)
            source=db.execute('SELECT run_id,synced_at,calculation_status,calculated_at,detail,scope FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(guid,month)).fetchone()
            source=dict(source) if source else None
            if source:
                source_scope=json.loads(source.pop('scope'))
                if source_scope['dealer_group']!=cfg['dealer_group'] or not cfg['from_date']<=source_scope['from_date']<=source_scope['to_date']<=cfg['to_date']:
                    source['calculation_status']='needs_sync';source['detail']='Configuration changed. Sync this month again.'
                if user['role'] not in ('admin','accounts'):source['detail']='Saved collection calculation: '+source['calculation_status']
            result['collection_source']=source
            result['achievement_period']=dict(coverage_from=period['coverage_from'],coverage_to=period['coverage_to'],full_month=complete) if period else None
            result['achievement_ready']=bool(source and source['calculation_status']=='ready' and period and period['coverage_from']==month+'-01' and period['coverage_to']>=period['coverage_from'] and source_scope['from_date']==period['coverage_from'] and source_scope['to_date']==period['coverage_to'] and dict(period).get('feed')=='party-ledger-v3')
            targets={r['ledger_guid']:r['target'] for r in db.execute('SELECT ledger_guid,target FROM collection_targets WHERE company=? AND month=?',(guid,month))}
            result['collection_targets']={key:value for key,value in targets.items() if key in ids}
            result['can_set_targets']=user['role'] in ('admin','manager')

            result['receipt_policy']='ledger-reconciled' if period and dict(period).get('feed')=='party-ledger-v3' else 'reversal-adjusted' if period and dict(period).get('feed')=='receipts-reversals-v2' else 'receipts-only' if period and dict(period).get('feed')=='receipts-only-v1' else 'legacy' if period else 'not-synced'
            from tally_payment_review import view as review_view
            staged_reviews=review_view(db,guid,month)
            pending_review=any(r['decision']!='production_purchase' for r in staged_reviews)
            if pending_review:result['stale']=True
            if user['role'] in ('admin','accounts'):
                from tally_payment_review import view as review_view
                result['payment_reviews']=staged_reviews
                check=db.execute('SELECT summary FROM tally_receipt_checks WHERE company=? AND month=?',(guid,month)).fetchone()
                if check and result['receipt_policy'] in ('receipts-only','reversal-adjusted','ledger-reconciled'):result['receipt_summary']=json.loads(check['summary'])
            result['group_access']=access.summary(user)
            result['receipts_enabled']=getattr(self.reader_factory,'receipts_enabled',True)
            result['hierarchy']=None
            tree=db.execute('SELECT * FROM tally_hierarchies WHERE company=?',(guid,)).fetchone()
            if tree and tree['root']==cfg['dealer_group']:
                from tally_hierarchy import visible_tree
                groups={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_groups WHERE company=? AND active=1',(guid,))}
                try:
                    permitted_names=[name for name,key in access.ids.items() if access.covering(user['id'],key)]
                    nodes=visible_tree(groups,dealers,tree['root'],user['role'] in ('admin','accounts'),permitted_names)
                    by_name={n['name']:n for n in nodes}
                    for n in nodes:n['receipts']=0
                    dealer_by_id={l['guid']:l for l in dealers if l['active']}
                    for entry in rows:
                        ledger=dealer_by_id.get(entry['ledger_guid'])
                        if ledger and entry['category'] in ('receipt','reversal'):
                            for name in access.paths.get(ledger['parent'],()):
                                if name in by_name:by_name[name]['receipts']+=entry['amount']
                    result['hierarchy']=dict(root=tree['root'],last_success=tree['last_success'],nodes=nodes)
                except ConnectorError:
                    # Retain the last dealer snapshot even if old data lacks paths.
                    result['hierarchy_message']='Saved group paths need a complete dealer read.'
            if getattr(self.reader_factory,'receipt_only',False):
                result['message']=DISPLAY_BUILD+' · Export-only Tally data sync. The app saves ledger evidence and calculates party collections, cheque returns and target achievement. Production approvals stay in the app. Credit notes, sales returns and outside-dealer security deposits are excluded. Bank clearance is not certified.'
                if result['receipt_policy'] in ('legacy','receipts-only'):result['message']+=' This saved month has not been checked for reversals. Read the selected month to refresh it; previous figures remain provisional.'
            if pending_review:result['message']+=' Payment purpose review is pending. Displayed financial figures are the previous accepted snapshot.'
            if source:result['message']+=' '+source['detail']
            if not result['receipts_enabled']:
                result['message']=CONNECTOR_BUILD+' · Dealer balances use independent before/after counts and repeated-row checks. Compare totals with Tally. Receipt sync is paused; any displayed receipts are from previously saved data.'
            if user['role']=='admin':
                result['settings']=cfg
                try:
                    from pathlib import Path as BackupPath
                    storage=BackupPath(self.store.directory).parent/'app_backups'/'storage.json'
                    if storage.is_file():
                        info=json.loads(storage.read_text(encoding='utf8'))
                        result['backup_check']={k:info[k] for k in ('date','error','backup','database_bytes','free_after_bytes') if k in info}
                except (OSError,ValueError,TypeError,AttributeError):pass
                result['raw_staging']=__import__('raw_staging').listing(db,cfg)
                batch_row=db.execute('SELECT run FROM collection_read_batches WHERE company=? AND root=? ORDER BY id DESC LIMIT 1',(guid,cfg['dealer_group'])).fetchone()
                result['collection_batch_run']=batch_row['run'] if batch_row else None
                money_failure=db.execute('SELECT run FROM money_failures WHERE company=? AND root=? ORDER BY run DESC LIMIT 1',(guid,cfg['dealer_group'])).fetchone()
                result['money_failure_run']=money_failure['run'] if money_failure else None
                captured=db.execute('SELECT run FROM season_failures WHERE company=? AND root=? ORDER BY run DESC LIMIT 1',(guid,cfg['dealer_group'])).fetchone()
                result['inventory_failure_run']=captured['run'] if captured else None
                result['shared_sync']=__import__('shared_sync').latest(db,cfg)
                result['ageing_queue']=__import__('ageing_queue').latest(db,cfg)
                result['assignable_users']=[p for p in people.values() if p['role']=='salesperson' and p['active']]
            if user['role'] in ('admin','accounts'):
                result['runs']=[dict(r) for r in db.execute('SELECT * FROM tally_runs WHERE company=? ORDER BY id DESC LIMIT 15',(guid,))]
                result['changes']=[dict(r) for r in db.execute('SELECT * FROM tally_changes WHERE company=? ORDER BY id DESC LIMIT 100',(guid,))]
                result['reconciliation']=[dict(r) for r in db.execute('SELECT * FROM tally_reconciliation WHERE company=? ORDER BY id DESC LIMIT 20',(guid,))]
            elif result['last_run']:
                result['last_run']={'status':result['last_run']['status'],'detail':'Company export '+result['last_run']['status']+'. Only your assigned data is shown.'}
            from collection_planning import decorate
            decorate(db,cfg,user,result)
            import carry_forward,payment_promises
            carry_forward.decorate(db,cfg,user,result);carry_forward.review_summary(db,cfg,user,result);payment_promises.decorate(db,cfg,user,result)
            __import__('b2b_collections').decorate(db,cfg,user,result)
            from app_collections import daily_projection
            if result['planning']['state']!='closed' or any('planned' not in p for p in result['party_collections'].values()):
                from unplanned import split
                split(db,guid,result['party_collections'],result['entries'])
            result['daily_projection'] = daily_projection(db,cfg,result)
            return result

    def assign(self,user,data):
        self.guard(user,True)
        sid=data.get('salesperson_id') or None
        if not self.lock.acquire(False):raise ConnectorError('Wait for the current operation to finish.')
        try:
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                cfg=self.ready(db)
                if sid is not None and (type(sid) is not int or not db.execute("SELECT 1 FROM users WHERE id=? AND role='salesperson' AND active=1",(sid,)).fetchone()):
                    raise ConnectorError('Choose an active salesperson.')
                old=db.execute('SELECT * FROM tally_ledgers WHERE company=? AND guid=? AND dealer=1',(cfg['verified_guid'],data.get('ledger_guid'))).fetchone()
                if not old:
                    raise ConnectorError('Dealer not found in selected company.')
                db.execute('UPDATE tally_ledgers SET salesperson_id=? WHERE company=? AND guid=?',(sid,cfg['verified_guid'],old['guid']))
                self.store.audit(db,user['id'],'tally_dealer_assigned',{'company':cfg['verified_guid'],'ledger':old['guid'],'before':old['salesperson_id'],'after':sid})
        finally:self.lock.release()
        return {'message':'App assignment saved. No change sent to Tally.'}

    def reconcile(self,user,data):
        self.guard(user)
        if user['role'] not in ('admin','accounts'):
            raise ConnectorError('Accounts or administrator required.')
        month=data.get('month','')
        # Serialize against sync/configuration so attestation refers to one immutable snapshot.
        if not self.lock.acquire(False):
            raise ConnectorError('Wait for the Tally operation to finish.')
        try:
            view=self.view(user,month)
            if not view['company']:
                raise ConnectorError('Read dealer balances first.')
            if not view.get('receipt_period'):
                raise ConnectorError('Read the selected receipt month before recording a combined balance/receipt comparison.')
            expected={k:data.get('expected_'+k) for k in ('debit','credit','receipts','refunds')}
            if any(type(v) is not int or (v<0 and k!='receipts') for k,v in expected.items()):
                raise ConnectorError('Enter integer paise totals; net collections may be negative, other totals must be non-negative.')
            note=data.get('note','')
            if not isinstance(note,str) or len(note)>2000:
                raise ConnectorError('Enter the compared Tally reports, period and review note.')
            actual=view['totals']
            ledger_guid=data.get('ledger_guid')
            if ledger_guid:
                dealer=next((l for l in view['dealers'] if l['guid']==ledger_guid and l['active']),None)
                if not dealer:
                    raise ConnectorError('Select an active exported dealer.')
                entries=[r for r in view['entries'] if r['ledger_guid']==ledger_guid]
                actual=dict(debit=max(dealer['balance'],0),credit=max(-dealer['balance'],0),
                            receipts=sum(r['amount'] for r in entries if r['category'] in ('receipt','reversal')),
                            refunds=-sum(r['amount'] for r in entries if r['category']=='refund'))
            matched=all(actual[k]==v for k,v in expected.items())
            with self.store.db() as db:
                db.execute('INSERT INTO tally_reconciliation(company,month,expected_debit,expected_credit,expected_receipts,expected_refunds,actual,matched,note,at,actor) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           (view['company']['guid'],month,*expected.values(),json.dumps(dict(ledger_guid=ledger_guid,totals=actual,last_success=view['company']['last_success'],balance_date=view['company'].get('balance_date'),receipt_period=view['receipt_period'],month_complete=view['month_complete'])),int(matched),note.strip(),now(),user['id']))
                self.store.audit(db,user['id'],'tally_reconciliation_recorded',{'month':month,'matched':matched})
            return {'message':'Comparison saved: '+('totals match.' if matched else 'difference needs accounts review.')}
        finally:
            self.lock.release()

    def dispatch(self,user,path,data):
        from tally_access import save_grant
        from tally_payment_review import decide,decide_batch
        from app_collections import calculate_saved,save_target
        from collection_planning import plan_action,month_action
        import carry_forward,payment_promises
        routes={'/api/tally/process-saved-exports':lambda:__import__('raw_staging').process(self,user,data),'/api/tally/ageing-queue':lambda:__import__('ageing_queue').run(self,user,data),'/api/tally/b2b-decision':lambda:__import__('b2b_collections').action(self,user,data),'/api/tally/shared-sync':lambda:__import__('shared_sync').start(self,user,data),'/api/tally/shared-stop':lambda:__import__('shared_sync').stop(self,user,data),'/api/tally/invoice-ageing':lambda:__import__('ageing_integration').start(self,user,data),'/api/tally/ageing':lambda:__import__('bill_ageing').start(self,user,data),'/api/tally/collection-carry':lambda:carry_forward.action(self,user,data),'/api/tally/collection-followup':lambda:payment_promises.action(self,user,data),'/api/tally/collection-plan':lambda:plan_action(self,user,data),'/api/tally/collection-month':lambda:month_action(self,user,data),'/api/tally/calculate-saved':lambda:calculate_saved(self,user,data),'/api/tally/collection-target':lambda:save_target(self,user,data),'/api/tally/payment-review-batch':lambda:decide_batch(self,user,data),'/api/tally/payment-review':lambda:decide(self,user,data),'/api/tally/group-access':lambda:save_grant(self,user,data),'/api/tally/group-revoke':lambda:save_grant(self,user,data,True),'/api/tally/config':lambda:self.save(user,data),'/api/tally/verify':lambda:self.verify(user),
                '/api/tally/sync':lambda:self.sync(user,month=data.get('month'),asynchronous=True),'/api/tally/dealers':lambda:self.sync(user,mode='dealers',asynchronous=True),'/api/tally/preview':lambda:self.sync(user,mode='preview',asynchronous=True),'/api/tally/cancel':lambda:self.cancel(user,data),'/api/tally/assign':lambda:self.assign(user,data),'/api/tally/reconcile':lambda:self.reconcile(user,data)}
        if path not in routes:
            raise ConnectorError('Unknown connector operation.')
        return routes[path]()

    def tick(self):
        # Native7 staged acceptance: existing schedule preferences are retained
        # but cannot cause any automatic live requests in this rebuild.
        return

    def start(self):
        return
