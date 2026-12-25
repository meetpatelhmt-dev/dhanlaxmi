"""Local checks only. No connector, writes or sync requests."""
import json, shutil, subprocess
from decimal import Decimal

def events():
    script=r"""
    foreach($log in 'Application','System'){
      $ids=if($log -eq 'Application'){1000,1001,1002}else{2004}
      try {
        Get-WinEvent -FilterHashtable @{LogName=$log;Id=$ids;StartTime=(Get-Date).AddDays(-1)} -MaxEvents 500 -ErrorAction Stop |
          ForEach-Object {
            if($_.Message -match '\b(chrome|pythonw?|tallyprime)\.exe\b'){
              $_.TimeCreated.ToString('o')+' '+$_.Id+' '+$Matches[0]
            }elseif($log -eq 'System' -and $_.ProviderName -like '*Resource-Exhaustion*'){
              $_.TimeCreated.ToString('o')+' 2004 memory'
            }
          }
      }catch{if($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*'){Write-Output ($log+' unavailable')}}
    }
    """
    return subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],
        timeout=10,stderr=subprocess.DEVNULL).decode('ascii','replace').splitlines()

def sync_report(root,job):
    p=root/('V5_sync_%s.json'%job['id'])
    if not p.is_file():return dict(error='Matching local sync file unavailable')
    if p.stat().st_size>32*1024**2:return dict(error='Sync report above 32 MiB offline limit')
    row=json.loads(p.read_text(encoding='utf-8-sig'))
    if any(row.get(k)!=job[k] for k in ('id','company','status','at')):
        return dict(error='Sync file and database job differ')
    d=row.get('diagnostics') or {}
    return dict(update=row.get('update'),stage_seconds=row.get('stage_seconds'),ageing=row.get('ageing_outcomes'),
        review_tasks=len(row.get('review_tasks') or []),exceptions=len(row.get('automatic_exceptions') or []),
        performance=d.get('performance'),request_counts=d.get('request_counts'),
        request_failures=d.get('request_failures'),connection_retries=d.get('connection_retries'),
        checkpoint_changes=d.get('collection_checkpoint_changes'))

def evidence(db,cfg,root):
    data={}
    def check(k,f):
        try:data[k]=f()
        except Exception as exc:data[k]=dict(error=type(exc).__name__)
    company=cfg['verified_guid']
    check('jobs',lambda:[dict(r) for r in db.execute('SELECT id,company,at,finished,status,detail FROM shared_sync_jobs WHERE company=? ORDER BY id DESC LIMIT 5',(company,))])
    check('live',lambda:sync_report(root,data['jobs'][0]))
    def permissions():
        from tally_access import Access
        people={r['id']:dict(r) for r in db.execute('SELECT id,role,manager_id,active FROM users')}
        a=Access(db,cfg,people)
        return [k for k,g in a.grants.items() if g['active'] and not a.effective(k)]
    check('ineffective_active_grants',permissions)
    def queue():
        from company_changes import scope_key
        return dict(db.execute('SELECT module,count(*) FROM company_change_work WHERE scope=? GROUP BY module',(scope_key(cfg),)))
    check('queue',queue)
    def pending():
        from company_changes import scope_key
        return [dict(r) for r in db.execute('''SELECT w.module,w.target,l.name,l.parent
            FROM company_change_work w LEFT JOIN tally_ledgers l
            ON w.module='ageing' AND l.company=? AND l.guid=w.target
            WHERE w.scope=? ORDER BY w.module,w.target''',(company,scope_key(cfg)))]
    check('pending_tasks',pending)
    def collection_coverage():
        return [dict(month=r['month'],run=r['run_id'],status=r['calculation_status'],
            through=json.loads(r['scope']).get('to_date')) for r in db.execute(
            '''SELECT month,run_id,calculation_status,scope FROM collection_sources s
            WHERE company=? AND run_id=(SELECT max(run_id) FROM collection_sources
            WHERE company=s.company AND month=s.month) ORDER BY month''',(company,))]
    check('collection_coverage',collection_coverage)
    check('checkpoints',lambda:dict(db.execute('SELECT month,source_run FROM collection_sync_checkpoints WHERE company=? AND root=?',(company,cfg['dealer_group']))))
    check('disk_free_mb',lambda:shutil.disk_usage(root).free//1048576)
    def storage():
        result={}
        for path in [root/'app_backups',root/'test_data_compact']:
            if path.is_dir():
                result[path.name]={x.name:x.stat().st_size for x in path.iterdir() if x.is_file() and x.stat().st_size>=1048576}
        return result
    check('large_files_bytes',storage)
    check('sqlite_reusable_bytes',lambda:db.execute('PRAGMA freelist_count').fetchone()[0]*db.execute('PRAGMA page_size').fetchone()[0])
    return data

def summarize(r,e,last):
    flags=[]
    def mark(key,value):
        if value:flags.append(dict(check=key,value=value))
    for key,v in list(r.items())+list(e.items()):
        if isinstance(v,dict):mark(key+'.incomplete',v.get('error'))
    jobs=e.get('jobs')
    if isinstance(jobs,list) and jobs:
        if jobs[0]['status']!='success':mark('latest_job',jobs[0]['status'])
        mark('job_changed_during_review',last!=jobs[0]['id'])
    else:mark('missing_job',True)
    for key in ('queue','ineffective_active_grants'):mark(key,e.get(key))
    for key in ('review_tasks','exceptions','request_failures','connection_retries'):
        mark(key,e['live'].get(key))
    checkpoints=e.get('checkpoints',{})
    if 'error' not in checkpoints:
        month=r['start'][:7]
        while month<=r['end'][:7]:
            if not checkpoints.get(month):
                covered=e.get('collection_coverage',[])
                ready=isinstance(covered,list) and any(x['month']==month and x['status']=='ready' for x in covered)
                mark('saved_ready_live_checkpoint_pending' if ready else 'checkpoint_missing_or_unaccepted',month)
            y,m=map(int,month.split('-'))
            month='%04d-%02d'%(y+m//12,m%12+1)
    for group in r.get('confirmed_vouchers',[]) if isinstance(r.get('confirmed_vouchers'),list) else []:
        if sorted(group.get('expected_numbers',[]))!=sorted(str(x['number']) for x in group.get('matches',[])) or group['status']!='ready':
            mark('confirmed_vouchers_check',group['month'])
    mark('unresolved_outgoing',r['payment_audit'].get('unresolved_count'))
    if isinstance(r.get('payments'),list):
        unresolved=[v for v in r['payments'] if v.get('proposed') not in ('vendor_payment','bank_adjustment','cheque_return')]
        mark('all_months_unresolved_payments',dict(count=len(unresolved),
            vouchers=[dict(number=v['number'],date=v['date'],amount_paise=v['amount_paise'],reason=v['proposed']) for v in unresolved]) if unresolved else None)
    for name,group in r['hq_december'].get('groups',{}).items():
        for basis in ('accepted_paise','current_open_month_paise'):
            v=group.get(basis)
            if v:mark(name+'.'+basis+'.arithmetic',v['gross_receipts']-v['returned_amount']-v['net_collections'])
        mark(name+'.reference_minus_net_paise_check_dates',group.get('reference_minus_net_paise'))
    for month,v in r['full_months'].items():
        if isinstance(v,dict):mark(month+'.unexplained_paise',(v.get('current') or {}).get('unexplained_paise'))
    p=r['products']
    for key,section in [('saved',p),('preview',p.get('unsaved_preview',{}))]:
        for field in ('error','unmapped','unallocated','issue_counts','dealer_hq_differences'):
            mark(key+'.'+field,section.get(field))
        for item in section.get('products',[]):
            if Decimal(item['net_difference']):mark(key+'.net_difference',item['name'])
            if Decimal(item['net'])<0:mark(key+'.negative_net_review',item['name'])
    a=r['ageing']
    for key in ('coverage_review_count','bounded_count','issue_counts','uncertainty_by_threshold'):
        mark('ageing.'+key,a.get(key))
    try:e['local_events_24h_up_to_500_per_log']=events()
    except Exception:e['local_events_24h_up_to_500_per_log']=['unavailable']
    mark('local_events_check_time_correlation',e['local_events_24h_up_to_500_per_log'])
    return dict(through=r['end'],review=flags,evidence=e,
        note='Flags may overlap. Preview is unsaved. Event matches do not prove cause or measure other users.')

