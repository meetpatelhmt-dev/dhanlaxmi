"""Bounded private saved-view results. Never a Tally reader or accounting source.

Revision triggers invalidate dependencies transactionally. Every hit rechecks the
current actor. Single-flight preparation and a final revision check prevent an
obsolete preparation from becoming the current result.
"""
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import hashlib
import json
import logging
import sqlite3
import threading
import time
from tally_errors import ConnectorError

ENGINE='SC23-MEMORY'
MAX_ENTRY=8*1024*1024
MAX_BYTES=32*1024*1024
MAX_ENTRIES=64
COMMON={'users','tally_settings','tally_companies','tally_ledgers','tally_groups','tally_hierarchies','tally_access_users','tally_group_grants'}
DEPENDENCIES={
 'collections':{'ageing_queue_jobs','ageing_queue_items','ageing_queue_attempts','b2b_receipt_decisions','b2b_receipt_history','collection_read_batches','money_failures','collection_actual_versions','collection_actual_heads','collection_identity_latest','actual_refresh_stages','tally_vouchers','tally_periods','tally_receipt_members','tally_receipt_checks','tally_runs','tally_changes','tally_reconciliation','tally_payment_review_items','tally_payment_review_decisions','collection_sources','collection_targets','collection_plan_drafts','collection_plan_history','collection_schedule_plans','collection_month_states','collection_month_versions','collection_carry_allocations','collection_carry_decisions','collection_promises','collection_followups','collection_escalation_reviews','collection_escalation_settings','bill_ageing_sources','season_failures','shared_sync_jobs','raw_export_captures'},
 'seasonal':{'season_product_state','season_product_history','season_mapping_versions','season_mapping_history','season_sources','season_products','season_mappings','season_reviews','season_targets'},
 'ageing':{'debtor_ageing_sources','debtor_ageing_preferences','ageing_incremental_checks'},
 'field':{'field_activities','field_history','field_requests','field_targets'},
}
_GATE=threading.Lock()
_FLIGHTS={}
_LOG=logging.getLogger(__name__)

def encoded(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def local_day():return datetime.now(timezone(timedelta(hours=5,minutes=30))).date().isoformat()

def initialize(db):
 db.executescript('''CREATE TABLE IF NOT EXISTS performance_versions(scope TEXT PRIMARY KEY,revision INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS performance_results(cache_key TEXT PRIMARY KEY,domain TEXT NOT NULL,user_id INTEGER NOT NULL,role TEXT NOT NULL,params TEXT NOT NULL,revision TEXT NOT NULL,payload TEXT NOT NULL,size INTEGER NOT NULL,saved_at TEXT NOT NULL);
 CREATE INDEX IF NOT EXISTS performance_result_age ON performance_results(saved_at);''')
 for scope in ('common',*DEPENDENCIES):db.execute('INSERT OR IGNORE INTO performance_versions VALUES(?,0)',(scope,))
 tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
 for table in sorted(COMMON|set().union(*DEPENDENCIES.values())):
  if table not in tables:continue
  scopes=['common'] if table in COMMON else [name for name,names in DEPENDENCIES.items() if table in names]
  updates=''.join("UPDATE performance_versions SET revision=revision+1 WHERE scope='"+scope+"';" for scope in scopes)
  columns=[r[1] for r in db.execute('PRAGMA table_info("'+table+'")')]
  changed=' OR '.join('OLD."'+name+'" IS NOT NEW."'+name+'"' for name in columns)
  for event in ('INSERT','UPDATE','DELETE'):
   when=' WHEN '+changed if event=='UPDATE' else ''
   db.execute('CREATE TRIGGER IF NOT EXISTS performance_v1_'+table+'_'+event.lower()+' AFTER '+event+' ON "'+table+'"'+when+' BEGIN '+updates+' END')

def actor(db,user):
 row=db.execute('SELECT id,role,active,must_change FROM users WHERE id=?',(user['id'],)).fetchone()
 if not row or not row['active'] or row['must_change'] or row['role']!=user['role']:
  raise ConnectorError('Current authorised user required. Sign in again.')

def revision(db,connector,domain):
 scopes=('common',domain,'collections') if domain=='ageing' else ('common',domain)
 versions=dict(db.execute('SELECT scope,revision FROM performance_versions WHERE scope IN ('+','.join('?' for _ in scopes)+')',scopes))
 reader=connector.reader_factory
 flags=[bool(getattr(reader,name,False)) for name in ('receipt_only','receipts_enabled','report_sync')]
 return encoded([ENGINE,'v59-'+domain,local_day(),versions,flags])

def identity(user,domain,params):
 if domain not in DEPENDENCIES:raise ConnectorError('Unknown saved-view calculation.')
 raw=encoded([ENGINE,domain,user['id'],user['role'],params])
 return hashlib.sha256(raw.encode()).hexdigest()

@contextmanager
def flight(key):
 with _GATE:
  item=_FLIGHTS.setdefault(key,[threading.Lock(),0]);item[1]+=1
 try:
  with item[0]:yield
 finally:
  with _GATE:
   item[1]-=1
   if not item[1]:_FLIGHTS.pop(key,None)

def snapshot(connector,user,domain,key):
 with connector.store.db() as db:
  db.execute('BEGIN');actor(db,user);token=revision(db,connector,domain)
  row=db.execute('SELECT revision,payload FROM performance_results WHERE cache_key=?',(key,)).fetchone()
  if row and row['revision']==token:
   try:return token,json.loads(row['payload'])
   except (TypeError,ValueError):pass # Derived bytes are replaceable; raw evidence is untouched.
  return token,None

def store_result(connector,user,domain,params,key,token,payload):
 """A short optional write must never hold the app behind a long cache lock."""
 if len(payload.encode())>MAX_ENTRY:return False
 db=sqlite3.connect(connector.store.dbfile,timeout=.05);db.row_factory=sqlite3.Row
 try:
  with db:
   db.execute('BEGIN IMMEDIATE');actor(db,user)
   if revision(db,connector,domain)!=token:return False
   db.execute('INSERT OR REPLACE INTO performance_results VALUES(?,?,?,?,?,?,?,?,?)',(key,domain,user['id'],user['role'],encoded(params),token,payload,len(payload.encode()),datetime.now(timezone.utc).isoformat()))
   count,total=db.execute('SELECT COUNT(*),COALESCE(SUM(size),0) FROM performance_results').fetchone()
   if count>MAX_ENTRIES or total>MAX_BYTES:
    for row in db.execute('SELECT cache_key,size FROM performance_results ORDER BY saved_at,cache_key').fetchall():
     if count<=MAX_ENTRIES and total<=MAX_BYTES:break
     db.execute('DELETE FROM performance_results WHERE cache_key=?',(row['cache_key'],));count-=1;total-=row['size']
  return True
 finally:db.close()

def clock_fields(connector,result,domain):
 # Financial/permission dependencies are revisioned. The elapsed-time warning
 # alone can change without a write; refresh it without recalculating accounts.
 if domain=='collections' and result.get('company'):
  stamp=result['company'].get('last_success')
  if stamp:
   with connector.store.db() as db:interval=connector.settings(db).get('interval_minutes',0)
   result['stale']=bool(result.get('stale') or (datetime.now(timezone.utc)-datetime.fromisoformat(stamp)).total_seconds()>max(3600,interval*120))
 return result

def record_stats(connector,domain,kind,elapsed):
 with _GATE:
  stats=getattr(connector,'performance_stats',None)
  if stats is None:stats={};connector.performance_stats=stats
  row=stats.setdefault(domain,dict(hit=0,prepared=0,bypass=0));row[kind]+=1;row['last_ms']=round(elapsed,3)

def live_job(connector,domain):
 if domain in ('collections','ageing') and (getattr(connector,'ageing_queue_active',None) or getattr(connector,'raw_processing_active',None)):return True
 return domain=='collections' and (getattr(connector,'current_run',None) is not None or bool(getattr(connector,'shared_sync_active',None)))


def access_revision(db):
 row=db.execute("SELECT revision FROM performance_versions WHERE scope='common'").fetchone()
 return (row[0] if row else None,local_day())


def live_saved_view(connector,user,domain,params,compute,metadata,started,key):
 # Known saved-view callbacks each read one SQLite transaction. A live source
 # update may follow that snapshot; it must not force repeated cache promotion.
 # Scope/authority changes still invalidate the response and get one local reread.
 for attempt in range(2):
  with connector.store.db() as db:
   db.execute('BEGIN');actor(db,user);scope=access_revision(db);token=revision(db,connector,domain)
  value=clock_fields(connector,compute(),domain)
  with connector.store.db() as db:
   db.execute('BEGIN');actor(db,user);current_scope=access_revision(db)
  if current_scope==scope:break
 else:raise ConnectorError('Saved access or company scope changed while preparing this live view. Refresh the saved view.')
 elapsed=(time.perf_counter()-started)*1000;record_stats(connector,domain,'bypass',elapsed)
 if metadata is not None:metadata.update(cache='bypass',elapsed_ms=round(elapsed,3),result_version=hashlib.sha256((key+token).encode()).hexdigest())
 return value


def cached_view(connector,user,domain,params,compute,metadata=None):
 # Avoid materializing a second full JSON tree from performance_results.
 return live_saved_view(connector,user,domain,params,compute,metadata,
                        time.perf_counter(),identity(user,domain,params))

def group_net(nodes, dealers, parties):
 # Work only with authorised nodes. Never mutate cached accounting views.
 rows=[dict(n,receipts=0) for n in nodes]
 by_id={n['id']:n for n in rows}
 by_name={n['name']:n for n in rows}
 for d in dealers:
  if not d['active']:continue
  amount=parties.get(d['guid'],{}).get('net_collections',0)
  node=by_name.get(d['parent'])
  seen=set()
  while node and node['id'] not in seen:
   seen.add(node['id'])
   node['receipts']+=amount
   node=by_id.get(node['parent'])
 return rows

def project(result,domain,mode):
 """Shrink transport only; complete authorised evidence remains on the full API."""
 if mode not in ('summary','dashboard'):return result
 if domain=='collections':
  daily=result.get('daily_projection')
  if daily:
   result=dict(result,party_collections=daily['parties'],daily_through=daily['through'],
               achievement_ready=not result.get('carry_issues'))
   result.pop('daily_projection',None)
   if 'bank_hold' in daily:result['bank_hold']=daily['bank_hold']
   if 'outside' in daily:result['b2b_collection']=daily['outside']
   result['planning']=dict(result['planning'],can_close=False)
  tree=result.get('hierarchy')
  if mode=='summary' and tree and 'party_collections' in result and result.get('planning',{}).get('state')!='closed':
   result=dict(result,hierarchy=dict(tree,nodes=group_net(tree['nodes'],result['dealers'],result['party_collections'])))
  if mode=='dashboard':
   active=[d for d in result['dealers'] if d['active']];targets=result.get('collection_targets',{});parties=result.get('party_collections',{});planned=[d for d in active if targets.get(d['guid'],0)>0]
   return dict(company={'last_success':(result.get('company') or {}).get('last_success')},**({'bank_hold':{'total':result['bank_hold']['total']}} if result.get('bank_hold') else {}),**({'b2b_collection':{k:v for k,v in result['b2b_collection'].items() if k in ('format','automatic','dealer_net','outside_network_receipts','outside_count','source_receipt_total','source_receipt_count','closed','status','legacy_closed_unrecorded','legacy_approved_b2b_receipts','coverage_from','coverage_to')}} if 'b2b_collection' in result else {}),daily_through=result.get('daily_through'),month=result['month'],achievement_period=result.get('achievement_period'),achievement_ready=result.get('achievement_ready',False),planning=dict(state=result.get('planning',{}).get('state','open')),collection_source=result.get('collection_source'),dashboard=dict(**{k:sum(parties.get(d['guid'],{}).get(k,0) for d in active) for k in ('planned','unplanned','timing_review','review_count')},gross=sum(parties.get(d['guid'],{}).get('gross_receipts',0) for d in active),returns=sum(parties.get(d['guid'],{}).get('returned_amount',0) for d in active),target=sum(targets[d['guid']] for d in planned),actual=sum(parties.get(d['guid'],{}).get('net_collections',0) for d in active),planned_actual=sum(parties.get(d['guid'],{}).get('planned',parties.get(d['guid'],{}).get('net_collections',0) if targets.get(d['guid'],0)>0 else 0) for d in active)))
  return {k:v for k,v in result.items() if k not in {'entries','changes','runs','reconciliation','receipt_summary','payment_reviews'}}
 if domain=='seasonal':
  return {**{k:v for k,v in result.items() if k not in {'issues','unmapped','mappings','setup_suggestions','rows','diagnostics','diagnostic_summary','mapping_history','mapping_versions','transfer_checks','excluded_bulk','unallocated_groups'}},'rows':[{k:v for k,v in row.items() if k!='dealers'} for row in result['rows']]}
 if domain=='field' and mode=='dashboard':return {k:result[k] for k in ('month','summary') if k in result}
 return result

def view_version(connector,user,domain,params):
 key=identity(user,domain,params)
 with connector.store.db() as db:
  db.execute('BEGIN');actor(db,user);token=revision(db,connector,domain)
 return hashlib.sha256((key+token).encode()).hexdigest()

def known_compute(connector,user,domain,params):
 if domain=='collections':return lambda:connector.view(user,params['month'])
 if domain=='seasonal':
  import seasonal_sales
  return lambda:seasonal_sales.view(connector,user,params.get('start',''),params.get('end',''))
 if domain=='ageing':
  import ageing_integration
  return lambda:ageing_integration.view(connector,user,params)
 if domain=='field':
  import field_activities
  return lambda:field_activities.view(connector,user,params)
 raise ConnectorError('Unknown saved-view preparation.')

def schedule_warm(connector):
 # Heavy views are prepared on demand, never alongside post-sync work.
 return None
