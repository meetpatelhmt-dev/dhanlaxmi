"""One Admin job coordinating existing qualified, bounded Export readers.

Saved sources remain module-specific evidence; no inferred universal raw ledger,
no unqualified change cursor, no automatic retries. Latest mode refreshes the FY;
advanced explicit-period mode retains saved gap filling.
"""
import calendar,json,threading,time
from datetime import date,timedelta,datetime,timezone
from tally_errors import ConnectorError
import ageing_integration as age
import seasonal_sales as sales
import seasonal_tally as stock
import saved_inventory
import sync_diagnostics

SCHEMA='''CREATE TABLE IF NOT EXISTS shared_sync_jobs(id INTEGER PRIMARY KEY,company TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,finished TEXT,status TEXT NOT NULL,detail TEXT NOT NULL,plan TEXT NOT NULL,completed TEXT NOT NULL);'''
def now():return datetime.now(timezone.utc).isoformat()

def latest(db,cfg):
    r=db.execute('SELECT * FROM shared_sync_jobs WHERE company=? ORDER BY id DESC LIMIT 1',(cfg.get('verified_guid',''),)).fetchone()
    if not r:return None
    out=dict(r);out['plan']=json.loads(out['plan']);out['completed']=json.loads(out['completed']);return out

def ranges(a,b):
    a=age.day(a);stop=age.day(b);out=[]
    while a<=stop:
        e=min(stop,a.replace(day=calendar.monthrange(a.year,a.month)[1]));out.append((a.isoformat(),e.isoformat()));a=e+timedelta(days=1)
    return out

def latest_plan(cfg,cut):
    """Capture one India day; never invent an earlier company opening baseline."""
    end=age.day(cut);origin=age.day(cfg['from_date']);age.day(cfg['to_date'])
    fy=date(end.year-(end.month<4),4,1)
    if origin>fy:
        raise ConnectorError('Sync latest needs a verified financial-year opening baseline on or before '+fy.isoformat()+'. Existing settings and data retained; review advanced setup.')
    if origin<fy:
        raise ConnectorError('The saved company opening belongs to an earlier financial year. Review the split-company/opening baseline before Sync latest; no dates changed or reads started.')
    if cfg['to_date']>cut:
        raise ConnectorError('Saved coverage ends after the current India date. Review the computer date and configuration first.')
    stock.timeline(origin.isoformat(),cut)
    return dict(mode='latest',start=origin.isoformat(),end=cut,financial_year_start=fy.isoformat(),collections=True,inventory=True,refresh=True,parties=[],ageing_policy='changed_and_missing_dealers')

def prepare_results(connector,user,plan):
    """Local source audit, using the same latest-source/blocker rules as the report.

    A finite all-party manifest is safe; issuing thousands of unqualified ledger
    exports is not. Existing selected-party qualification remains advanced-only.
    """
    report=age.view(connector,user,dict(as_of=plan['end'],report_start=plan['start']),audit_only=True)
    rows=report['parties'];supported=sum(not r.get('issues') and r.get('column_reconciled') is True and r.get('unknown')==0 and r.get('coverage_start','9999')<=plan['start'] for r in rows)
    with connector.store.db() as db:
        cfg=connector.settings(db)
        stock_report=sales.calculate(db,cfg,user,plan['start'],plan['end'])
        balance=db.execute('SELECT balance_date FROM tally_companies WHERE guid=?',(cfg['verified_guid'],)).fetchone()
    trace = sync_diagnostics.ACTIVE.get()
    if trace is not None:
        import reconciliation_audit
        from financial_checks import products
        trace.product_audit = products(stock_report)
        trace.ageing_audit = reconciliation_audit.ageing(rows,plan['start'],plan['end'])
    # Even matched residual totals are not source qualification of the entire
    # directory, opening composition or native reversal links.
    empty_count = sum(bool(row.get('empty_matched')) for row in rows)
    coverage=dict(no_open_items_matched=empty_count,active_review=len(rows)-supported-empty_count,
                  as_of=plan['end'],party_count=len(rows),reconciled_columns=supported,
                  unavailable_or_review=len(rows)-supported,company_completeness=False,
                  statuses={k:sum(r['status']==k for r in rows) for k in sorted({r['status'] for r in rows})},
                  directory_balance_date=balance['balance_date'] if balance else None,
                  inventory_covered=stock_report['source_id'] is not None,
                  inventory_review_count=stock_report['issue_count'],inventory_unmapped_count=stock_report['unmapped_count'])
    return dict(message='Saved results prepared. Invoice-ageing columns reconciled for '+str(supported)+' of '+str(len(rows))+' active debtors at '+plan['end']+f'. {empty_count} matched zero balances with historical gaps. {coverage["active_review"]} dealers need active review.',calculation_status='coverage' if supported<len(rows) or not coverage['inventory_covered'] else 'ready',coverage=coverage)

class Cancellation:
    def __init__(self,original,stop):self.original,self.stop=original,stop
    def clear(self):self.original.clear()
    def set(self):self.original.set()
    def is_set(self):return self.original.is_set() or self.stop.is_set()

def start(connector,user,data,asynchronous=True):
    connector.guard(user,True)
    if not connector.lock.acquire(False):
        if getattr(connector,'startup_backup',False):raise ConnectorError('The local backup check is running. Wait for the startup window to report completion, then click Sync Latest Data.')
        raise ConnectorError('A Tally operation is running.')
    try:
        connector.guard(user,True)
        with connector.store.db() as db:
            age.authority(db,user,True);cfg=connector.ready(db)
            is_latest=data.get('mode')=='latest'
            if is_latest:
                if set(data)!={'mode'}:raise ConnectorError('Sync latest chooses its own dates and stages; use advanced sync for explicit options.')
                if time.monotonic()<connector.cooldown_until:raise ConnectorError('Review the previous failure and wait for cooldown before Sync latest. No read started.')
                plan=latest_plan(cfg,age.today());data=dict(plan)
                cfg=dict(cfg,to_date=plan['end'])
            elif data.get('mode') is not None:raise ConnectorError('Unknown sync mode.')
            a=data.get('start');b=data.get('end');stock.timeline(a,b)
            if not cfg.get('json7_verified') or not cfg['from_date']<=a<=b<=min(cfg['to_date'],age.today()):raise ConnectorError('Choose dates inside verified authorised coverage, up to today.')
            flags={k:data.get(k,k in ('collections','inventory')) for k in ('collections','inventory','refresh')}
            if any(type(v) is not bool for v in flags.values()):raise ConnectorError('Invalid sync options.')
            ids=data.get('parties',[])
            if not isinstance(ids,list) or any(not isinstance(i,str) for i in ids) or len(set(ids))!=len(ids):raise ConnectorError('Choose distinct saved debtors for optional ageing.')
            parties={p['guid'] for p in age.context(db,cfg,user)}
            if any(i not in parties for i in ids):raise ConnectorError('Ageing party outside active company directory.')
            if ids and len(age.months(cfg['from_date'],b))*len(ids)*4+2>100:raise ConnectorError('Selected ageing batch exceeds 100 requests; choose fewer debtors.')
            if flags['collections'] and not getattr(connector.reader_factory,'receipts_enabled',True):raise ConnectorError('Collection reader is paused; deselect Collections. No read started.')
            if not flags['collections'] and not flags['inventory'] and not ids:raise ConnectorError('Select data to sync.')
            plan=dict(start=a,end=b,parties=ids,**flags,**({'mode':'latest','financial_year_start':a,'ageing_policy':'changed_and_missing_dealers'} if is_latest else {}))
            db.execute('BEGIN IMMEDIATE')
            age.authority(db,user,True)
            if is_latest:
                previous=connector.settings(db)
                if any(previous.get(k)!=cfg.get(k) for k in ('verified_guid','company','port','dealer_group','from_date')):raise ConnectorError('Configuration changed before sync could start.')
                # This Admin action authorises advancing the read horizon only.
                # The last accepted balance date stays in tally_companies.
                cfg=dict(previous,to_date=b)
                db.execute('UPDATE tally_settings SET value=? WHERE id=1',(json.dumps(cfg),))
                connector.store.audit(db,user['id'],'sync_latest_horizon',dict(previous_end=previous['to_date'],requested_end=b,opening=a))
            job=db.execute("INSERT INTO shared_sync_jobs(company,actor,at,status,detail,plan,completed) VALUES(?,?,?,'running',?,?,?)",(cfg['verified_guid'],user['id'],now(),'Preparing shared data sync',json.dumps(plan),'[]')).lastrowid
        state=dict(id=job,owner=None,stop=threading.Event());connector.shared_sync_active=state
    finally:connector.lock.release()
    def work():
        state['owner']=threading.get_ident();original=connector.cancel_event;connector.cancel_event=Cancellation(original,state['stop']);completed=[];needs_review=False;active_label='Preparing shared data sync'
        trace = sync_diagnostics.Trace() if is_latest else None
        trace_token = sync_diagnostics.ACTIVE.set(trace)
        def check():
            if state['stop'].is_set() or connector.stop_event.is_set():raise ConnectorError('Shared sync stopped. Completed stages remain saved; no further stage started.')
            with connector.store.db() as db:
                age.authority(db,user,True);current=connector.settings(db)
                if any(current.get(k)!=cfg.get(k) for k in ('verified_guid','company','port','dealer_group','from_date','to_date')):raise ConnectorError('Company or coverage changed. Shared sync stopped.')
        def progress(message):
            with connector.store.db() as db:
                if message == active_label or (message.startswith('ageing ') and len(completed)%20):
                    db.execute('UPDATE shared_sync_jobs SET detail=? WHERE id=?',(message,job))
                else:
                    db.execute('UPDATE shared_sync_jobs SET detail=?,completed=? WHERE id=?',(message,json.dumps(completed),job))
        def stage(label,call,export=True):
            check()
            if export and time.monotonic()<connector.cooldown_until:raise ConnectorError('A previous read failed. Wait for cooldown and review its exact error before starting another Tally read. Saved screens remain available.')
            nonlocal active_label,needs_review
            active_label=label
            display=label
            if label.startswith('ageing '):
                plan=next((i for i in range(len(completed)-1,-1,-1) if completed[i]['stage']=='Ageing work plan'),None)
                if plan is not None:
                    count=sum(x['stage'].startswith('ageing ') for x in completed[plan:])+1
                    total=completed[plan]['message'].split()[0]
                    display=f'Ageing dealer {count}/{total} queued for this pass'
            started=time.monotonic();progress(display)
            with sync_diagnostics.stage(label):
                try:
                    result=call()
                except Exception as failure:
                    completed.append(dict(stage=label,elapsed_seconds=round(time.monotonic()-started,3),
                        message='Attempt interrupted ('+type(failure).__name__+'). No success recorded for this attempt.',
                        calculation_status='interrupted',finished=now()))
                    raise
            completed.append(dict(stage=label,elapsed_seconds=round(time.monotonic()-started,3),message=result.get('message','Saved'),calculation_status=result.get('calculation_status'),finished=now(),**{k:result[k] for k in ('coverage','read_path') if k in result}));progress(display+' — complete');check()
            if result.get('calculation_status') in ('review','error','needs_refresh'):
                needs_review=True
            return result
        try:
            check()
            if is_latest:
                if hasattr(connector.store,'dbfile'):
                    trace.bytes_before=__import__('pathlib').Path(connector.store.dbfile).stat().st_size
                trace.before = sync_diagnostics.saved_state(connector, cfg)
                __import__('company_changes').process(connector,user,cfg,stage,check)
                import gc, sync_review
                gc.collect()
                stage('Receipt classification audit',lambda:sync_review.audit(connector,cfg,check),export=False)
            else:
                with connector.store.db() as db:
                    company=db.execute('SELECT * FROM tally_companies WHERE guid=?',(cfg['verified_guid'],)).fetchone()
                    directory_ready=bool(company and company['balance_date']==cfg['to_date'] and cfg.get('json7_masters_ready'))
                if flags['refresh'] or not directory_ready:
                    stage('Dealer directory and balances',lambda:connector.sync(user,mode='dealers',asynchronous=False))
                else:completed.append(dict(stage='Dealer directory',message='Reused saved directory; no Tally request'))
                if flags['collections']:
                    for s,e in ranges(a,b):
                        month=s[:7];first=max(cfg['from_date'],month+'-01');last=min(cfg['to_date'],month+'-'+str(calendar.monthrange(int(month[:4]),int(month[5:]))[1]))
                        with connector.store.db() as db:
                            row=db.execute('SELECT scope,calculation_status FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(cfg['verified_guid'],month)).fetchone()
                            scope=json.loads(row['scope']) if row else {}
                            reuse=bool(row and scope.get('dealer_group')==cfg['dealer_group'] and scope.get('from_date','9999')<=first and scope.get('to_date','')>=last)
                        if reuse and not flags['refresh']:
                            completed.append(dict(stage='Collections '+month,message='Reused saved source; no Tally request. Calculation: '+row['calculation_status']))
                            if row['calculation_status']!='ready':
                                from app_collections import calculate_saved
                                result=stage('Calculate saved collections '+month,lambda m=month:calculate_saved(connector,user,dict(month=m)),export=False)
                                if result.get('calculation_status')!='ready':needs_review=True
                        else:
                            trial = {'checkpoint_trial': True} if is_latest and getattr(connector,'collections_checkpoint_trial',False) is True else {}
                            result=stage('Collections '+month,lambda m=month:connector.sync(user,month=m,asynchronous=False,**trial))
                            if result.get('calculation_status') not in (None,'ready'):needs_review=True
                if flags['inventory']:
                    check()
                    with connector.store.db() as db:missing=ranges(a,b) if flags['refresh'] else saved_inventory.missing(db,cfg,a,b)
                    if not missing:completed.append(dict(stage='Inventory',message='Reused saved inventory; no Tally request'))
                    for s,e in missing:
                        options={'verify_saved': True} if is_latest else {}
                        stage('Inventory '+s+' to '+e,lambda s=s,e=e:sales.start_read(connector,user,dict(start=s,end=e),False,**options))
                if ids:
                    pending=[]
                    with connector.store.db() as db:
                        for pid in ids:
                            row=db.execute('SELECT payload FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? AND start<=? AND end>=? ORDER BY id DESC LIMIT 1',(cfg['verified_guid'],cfg['dealer_group'],pid,cfg['from_date'],b)).fetchone()
                            p=json.loads(row['payload']) if row else {};ev=p.get('evidence',{})
                            if flags['refresh'] or not row or b not in set(ev.get('controls',{}))|set(p.get('report_dates',[])):pending.append(pid)
                            else:completed.append(dict(stage='Invoice ageing '+pid,message='Reused saved evidence; no Tally request'))
                    if pending:stage('Selected invoice ageing',lambda:age.start(connector,user,dict(start=cfg['from_date'],end=b,parties=pending),False))
            if is_latest:
                result=stage('Prepare saved results and qualify ageing coverage',lambda:prepare_results(connector,user,plan),export=False)
                needs_review=needs_review or result['calculation_status'] in ('review','error','needs_refresh')
            check();detail=('Shared sync complete; collection calculation needs review. ' if needs_review else 'Shared sync complete. ')+ 'Screens calculate from saved data; coverage and unresolved evidence remain visible.'
            if is_latest:
                retries=sum(item.get('calculation_status')=='retry' for item in completed)
                detail=f'Dashboard refreshed through {b}. {retries} automatic retries queued. See ageing coverage and excluded payments in diagnostics.'
                if needs_review:
                    detail+=' Some stages require further verification.'
            # Keep stage review explicit while allowing independent inventory evidence to save.
            status='review' if needs_review or (is_latest and retries) else 'success'
            with connector.store.db() as db:
                db.execute("UPDATE shared_sync_jobs SET status=?,finished=?,detail=?,completed=? WHERE id=?",(status,now(),detail,json.dumps(completed),job))
                if is_latest and status=='success':
                    __import__('inbox').publish(db,cfg,job)
                connector.store.audit(db,user['id'],'shared_sync_complete',dict(job=job,plan=plan,completed=completed))
            if is_latest:
                write_copy_report(connector,job,trace,cfg)
            return dict(message=detail,job_id=job)
        except __import__('company_changes').PendingChanges as exc:
            detail = str(exc)
            with connector.store.db() as db:
                db.execute("UPDATE shared_sync_jobs SET status='review',finished=?,detail=?,completed=? WHERE id=?",(now(),detail,json.dumps(completed),job))
            write_copy_report(connector,job,trace,cfg)
            return dict(message=detail,job_id=job)
        except Exception as exc:
            detail=active_label+': '+(str(exc) if isinstance(exc,ConnectorError) else type(exc).__name__+': '+str(exc)[:1000])
            with connector.store.db() as db:db.execute('UPDATE shared_sync_jobs SET status=?,finished=?,detail=?,completed=? WHERE id=?',('stopped' if state['stop'].is_set() or connector.stop_event.is_set() else 'failed',now(),detail,json.dumps(completed),job))
            if is_latest:write_copy_report(connector,job,trace,cfg)
            if not asynchronous:raise ConnectorError(detail) from exc
        finally:
            sync_diagnostics.ACTIVE.reset(trace_token)
            connector.cancel_event=original;connector.shared_sync_active=None
            __import__('performance_cache').schedule_warm(connector)
    if not asynchronous:return work()
    threading.Thread(target=work,daemon=True,name='shared-data-sync').start();return dict(message='Shared data sync started. Progress lists saved reuse and new reads.',job_id=job)

def write_copy_report(connector,job,trace,cfg):
    from pathlib import Path
    with connector.store.db() as db:
        row=dict(db.execute('SELECT * FROM shared_sync_jobs WHERE id=?',(job,)).fetchone())
    row['completed']=json.loads(row['completed'])
    row['plan']=json.loads(row['plan'])
    from collections import Counter
    seconds=Counter()
    ageing_counts=Counter()
    for item in row['completed']:
        label=item['stage']
        group=label.split(' ',1)[0]
        seconds[group]+=item.get('elapsed_seconds',0)
        if label.startswith('ageing ') and item.get('calculation_status')!='interrupted':
            if item.get('calculation_status')=='retry':
                ageing_counts['automatic_retry']+=1
            elif item.get('calculation_status') in ('review','error','needs_refresh'):
                ageing_counts['review']+=1
            elif item['message'].startswith('Dealer is outside'):
                ageing_counts['inactive']+=1
            else:
                ageing_counts['refreshed']+=1
    row['review_tasks'] = [item['stage'] for item in row['completed'] if item.get('calculation_status') in ('review','error','needs_refresh')]
    row['automatic_exceptions'] = [item for item in row['completed'] if item.get('calculation_status') in ('retry','coverage','provisional','history')]
    row['update']='V57 selective sync - automatic backups off'
    row['stage_seconds']={k:round(v,3) for k,v in seconds.items()}
    row['ageing_outcomes']=dict(ageing_counts)
    if trace is not None:
        row['diagnostics'] = trace.report(sync_diagnostics.saved_state(connector, cfg))
    if row['status'] in ('success','review'):
        import reconciliation_audit
        try:
            with connector.store.db() as db:
                db.execute('BEGIN')
                row['payment_audit'] = reconciliation_audit.payments(db,cfg)
        except Exception as error:
            row['payment_audit'] = dict(error=type(error).__name__,detail=str(error)[:150])
    if trace is not None:
        row['product_audit'] = getattr(trace,'product_audit',None)
        row['ageing_audit'] = getattr(trace,'ageing_audit',None)
    try:
        with connector.store.db() as db:
            db.execute('BEGIN')
            if cfg:
                row['october_10007']=__import__('october_audit').compare(db,cfg)
        row['automatic_backup']=False
        row['database_bytes_after']=Path(connector.store.dbfile).stat().st_size
        row['database_bytes_before']=getattr(trace,'bytes_before',None)
        if row['database_bytes_before'] is not None:
            row['database_growth_bytes']=row['database_bytes_after']-row['database_bytes_before']
    except Exception as exc:
        row['local_audit_warning']=type(exc).__name__
    path=Path(connector.store.directory).parent/('V5_sync_'+str(job)+'.json')
    temporary = path.with_suffix('.json.tmp')
    try:
        with temporary.open('w', encoding='utf-8') as output:
            json.dump(row, output, indent=2, ensure_ascii=False)
        temporary.replace(path)
    except OSError:
        # A report-file error must not overwrite the saved outcome of the sync.
        import logging
        logging.getLogger(__name__).exception('Could not write sync report for job %s', job)

def stop(connector,user,data):
    connector.guard(user)
    if user['role']!='admin':raise ConnectorError('Admin required.')
    with connector.store.db() as db:age.authority(db,user,True)
    active=getattr(connector,'shared_sync_active',None)
    if not active or type(data.get('job_id')) is not int or data['job_id']!=active['id']:raise ConnectorError('This shared sync is no longer running.')
    active['stop'].set();connector.cancel_event.set();return dict(message='Stop requested. Completed sources stay saved; remaining stages will not run.')
