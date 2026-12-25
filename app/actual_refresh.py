"""App-only refresh staging, accepted financial versions and recoverable evidence.

No native requests. Existing qualified readers supply complete bounded candidates.
Planning tables, classifications and frozen months are never restored or deleted.
"""
from compact_storage import pack
import hashlib,json
from datetime import datetime,timezone,date
from tally_errors import ConnectorError

SCHEMA='''
CREATE TABLE IF NOT EXISTS actual_refresh_stages(id INTEGER PRIMARY KEY,module TEXT NOT NULL,company TEXT NOT NULL,root TEXT NOT NULL,scope TEXT NOT NULL,start TEXT NOT NULL,end TEXT NOT NULL,run_id INTEGER,actor INTEGER,at TEXT NOT NULL,finished TEXT,status TEXT NOT NULL,digest TEXT NOT NULL,payload TEXT NOT NULL,before_payload TEXT NOT NULL,before_digest TEXT NOT NULL,detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS actual_refresh_lookup ON actual_refresh_stages(company,root,id);
CREATE TABLE IF NOT EXISTS collection_actual_versions(id INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,month TEXT NOT NULL,run_id INTEGER NOT NULL,at TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collection_actual_heads(company TEXT NOT NULL,month TEXT NOT NULL,version INTEGER NOT NULL,PRIMARY KEY(company,month));
CREATE TABLE IF NOT EXISTS collection_identity_latest(company TEXT NOT NULL,root TEXT NOT NULL,voucher TEXT NOT NULL,month TEXT NOT NULL,version INTEGER NOT NULL,run_id INTEGER NOT NULL,PRIMARY KEY(company,root,voucher));
CREATE TABLE IF NOT EXISTS season_identity_latest(company TEXT NOT NULL,root TEXT NOT NULL,voucher TEXT NOT NULL,source_id INTEGER NOT NULL,date TEXT NOT NULL,PRIMARY KEY(company,root,voucher));
CREATE TABLE IF NOT EXISTS season_identity_indexed(source_id INTEGER PRIMARY KEY);
'''
KEYS=('verified_guid','company','port','dealer_group','from_date','to_date')

def now():return datetime.now(timezone.utc).isoformat()
def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(value):return hashlib.sha256(value.encode()).hexdigest()
def authority(db,user,admin=True):
 if not user:raise ConnectorError('Current Admin authority required for source activation.')
 row=db.execute('SELECT active,role,must_change FROM users WHERE id=?',(user['id'],)).fetchone()
 if not row or not row['active'] or row['must_change'] or row['role']!=user['role'] or admin and row['role']!='admin':raise ConnectorError('Current Admin authority required for source activation.')

def scope(cfg):return {k:cfg.get(k) for k in KEYS}
def validate_scope(connector,db,cfg,user):
 authority(db,user)
 if scope(connector.settings(db))!=scope(cfg):raise ConnectorError('Refresh configuration changed. Last accepted source retained.')
 if connector.cancel_event.is_set():raise ConnectorError('Refresh stopped before activation. Last accepted source retained.')

def before(db,module,cfg,start,end):
 company=cfg['verified_guid'];root=cfg['dealer_group']
 if module=='directory':
  return {t:[dict(r) for r in db.execute('SELECT * FROM '+t+' WHERE '+('guid' if t=='tally_companies' else 'company')+'=?',(company,))] for t in ('tally_companies','tally_groups','tally_ledgers')}
 if module=='collections':
  return dict(directory=before(db,'directory',cfg,start,end),actual=accepted(db,company,start[:7],filter_moved=False),sources=[dict(r) for r in db.execute('SELECT run_id,calculation_status FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 5',(company,start[:7]))])
 table='season_sources' if module=='inventory' else 'debtor_ageing_sources'
 return dict(source_ids=[r['id'] for r in db.execute('SELECT id FROM '+table+' WHERE company=? AND root=? AND start<=? AND end>=?',(company,root,end,start))])

def prepare(connector,user,module,cfg,start,end,payload,run_id=None):
 if module not in ('directory','collections','inventory','ageing'):raise ConnectorError('Unknown refresh module.')
 try:
  if date.fromisoformat(start).isoformat()!=start or date.fromisoformat(end).isoformat()!=end or start>end:raise ValueError()
  blob=encoded(payload)
 except (ValueError,TypeError):raise ConnectorError('Invalid refresh candidate; previous source retained.')
 if not cfg['from_date']<=start<=end<=cfg['to_date']:raise ConnectorError('Refresh coverage is outside the authorised configuration.')
 if not isinstance(payload,dict) or len(blob.encode())>32*1024*1024:raise ConnectorError('Refresh candidate exceeds its supported payload contract.')
 with connector.store.db() as db:
  db.execute('BEGIN IMMEDIATE');validate_scope(connector,db,cfg,user)
  previous=encoded(before(db,module,cfg,start,end))
  return db.execute("INSERT INTO actual_refresh_stages(module,company,root,scope,start,end,run_id,actor,at,status,digest,payload,before_payload,before_digest,detail) VALUES(?,?,?,?,?,?,?,?,?,'staged',?,?,?,?,'Validated reader candidate; activation pending')",
    (module,cfg['verified_guid'],cfg['dealer_group'],encoded(scope(cfg)),start,end,run_id,user['id'],now(),digest(blob),pack(blob),pack(previous),digest(previous))).lastrowid

def candidate(connector,db,user,cfg,stage):
 validate_scope(connector,db,cfg,user)
 row=db.execute('SELECT * FROM actual_refresh_stages WHERE id=?',(stage,)).fetchone()
 if not row or row['status']!='staged' or row['company']!=cfg['verified_guid'] or row['root']!=cfg['dealer_group'] or row['scope']!=encoded(scope(cfg)) or digest(row['payload'])!=row['digest']:raise ConnectorError('Refresh stage changed or failed integrity validation. Previous source retained.')
 return json.loads(row['payload'])

def finish(db,stage,status,detail):
 db.execute('UPDATE actual_refresh_stages SET status=?,finished=?,detail=? WHERE id=?',(status,now(),detail,stage))

def fail(connector,stage,error):
 if stage is None:return
 with connector.store.db() as db:
  db.execute("UPDATE actual_refresh_stages SET status='failed',finished=?,detail=? WHERE id=? AND status='staged'",(now(),str(error)[:1500],stage))

def index_inventory(db):
 rows=db.execute('SELECT s.id,s.company,s.root,s.payload FROM season_sources s LEFT JOIN season_identity_indexed i ON s.id=i.source_id WHERE i.source_id IS NULL ORDER BY s.id')
 for row in rows:
  payload=json.loads(row['payload'])
  for guid,v in payload.get('vouchers',{}).items():
   db.execute('INSERT INTO season_identity_latest VALUES(?,?,?,?,?) ON CONFLICT(company,root,voucher) DO UPDATE SET source_id=excluded.source_id,date=excluded.date WHERE excluded.source_id>source_id',(row['company'],row['root'],guid,row['id'],v['date']))
  db.execute('INSERT OR IGNORE INTO season_identity_indexed VALUES(?)',(row['id'],))

def bootstrap_actuals(db,cfg):
 """Add history from already accepted legacy periods before a global GUID can move."""
 company=cfg.get('verified_guid','')
 for p in db.execute('SELECT * FROM tally_periods WHERE company=?',(company,)).fetchall():
  if db.execute('SELECT 1 FROM collection_actual_heads WHERE company=? AND month=?',(company,p['month'])).fetchone():continue
  members={r[0] for r in db.execute('SELECT voucher_guid FROM tally_receipt_members WHERE company=? AND month=?',(company,p['month']))} if p['feed'] in ('party-ledger-v3','receipts-reversals-v2','receipts-only-v1') else None
  vs={r['guid']:json.loads(r['payload']) for r in db.execute('SELECT * FROM tally_vouchers WHERE company=? AND active=1 AND date>=? AND date<=?',(company,p['coverage_from'],p['coverage_to'])) if (members is None or r['guid'] in members) and r['date'][:7]==p['month']}
  source=db.execute("SELECT run_id,scope FROM collection_sources WHERE company=? AND month=? AND calculation_status='ready' ORDER BY run_id DESC LIMIT 1",(company,p['month'])).fetchone()
  root=json.loads(source['scope'])['dealer_group'] if source else cfg.get('dealer_group','Sundry Debtors')
  _publish(db,company,root,p['month'],source['run_id'] if source else 0,vs)

def _publish(db,company,root,month,run,vs):
 row=db.execute('SELECT v.* FROM collection_actual_heads h JOIN collection_actual_versions v ON v.id=h.version WHERE h.company=? AND h.month=?',(company,month)).fetchone()
 blob=encoded(vs)
 if row and row['payload']==blob and row['run_id']==run:return row['id']
 from compact_storage import decoded_row,pack
 # Only new outputs on databases with transparent, versioned decoding.
 stored=pack(blob) if db.row_factory is decoded_row and len(blob.encode('utf8'))<=128*1024*1024 else blob
 version=db.execute('INSERT INTO collection_actual_versions(company,root,month,run_id,at,payload) VALUES(?,?,?,?,?,?)',(company,root,month,run,now(),stored)).lastrowid
 db.execute('INSERT OR REPLACE INTO collection_actual_heads VALUES(?,?,?)',(company,month,version))
 for key in vs:
  old=db.execute('SELECT month,run_id FROM collection_identity_latest WHERE company=? AND root=? AND voucher=?',(company,root,key)).fetchone()
  if old and old['month']!=month:
   from collection_planning import state
   status='closed_revision' if state(db,company,old['month'])['state']=='closed' else 'needs_refresh'
   db.execute('UPDATE collection_sources SET calculation_status=?,detail=? WHERE company=? AND month=? AND run_id=(SELECT MAX(run_id) FROM collection_sources WHERE company=? AND month=?)',(status,'A newer accepted source moved a voucher to '+month+'. Refresh the affected period; any closed snapshot remains frozen.',company,old['month'],company,old['month']))
  db.execute('INSERT INTO collection_identity_latest VALUES(?,?,?,?,?,?) ON CONFLICT(company,root,voucher) DO UPDATE SET month=excluded.month,version=excluded.version,run_id=excluded.run_id WHERE excluded.run_id>=run_id',(company,root,key,month,version,run))
 return version

def newer_movement(db,company,root,run,vs):
 for key in vs:
  row=db.execute('SELECT run_id,month FROM collection_identity_latest WHERE company=? AND root=? AND voucher=?',(company,root,key)).fetchone()
  if row and row['run_id']>run:return True
 return False

def publish(db,company,root,month,run,vs):
 if newer_movement(db,company,root,run,vs):raise ConnectorError('A newer accepted voucher version exists. Refresh this month before recalculating.')
 return _publish(db,company,root,month,run,vs)

def accepted(db,company,month,filter_moved=True):
 row=db.execute('SELECT v.* FROM collection_actual_heads h JOIN collection_actual_versions v ON v.id=h.version WHERE h.company=? AND h.month=?',(company,month)).fetchone()
 if not row:return None
 vs=json.loads(row['payload'])
 if filter_moved:
  owners={r['voucher']:r['version'] for r in db.execute('SELECT voucher,version FROM collection_identity_latest WHERE company=? AND root=?',(company,row['root']))}
  vs={k:v for k,v in vs.items() if owners.get(k,row['id'])==row['id']}
 return vs

def ageing_blockers(db,cfg,sources,cut):
 out={};ids=list(sources)
 for i in range(0,len(ids),400):
  batch=ids[i:i+400];slots=','.join('?' for _ in batch)
  rows=db.execute('SELECT party,MAX(id) id FROM debtor_ageing_sources WHERE company=? AND root=? AND party IN ('+slots+') AND start<=? GROUP BY party',(cfg.get('verified_guid',''),cfg['dealer_group'],*batch,cut))
  for row in rows:
   selected=sources[row['party']]
   if row['id']>selected['id']:
    newer=db.execute('SELECT start,end FROM debtor_ageing_sources WHERE id=?',(row['id'],)).fetchone()
    if newer['end']>=selected['start']:out[row['party']]=dict(newer)
 return out

def history(connector,user,stage=None):
 with connector.store.db() as db:
  db.execute('BEGIN');authority(db,user);cfg=connector.settings(db)
  if stage is not None:
   row=db.execute('SELECT * FROM actual_refresh_stages WHERE id=? AND company=? AND root=?',(stage,cfg.get('verified_guid',''),cfg['dealer_group'])).fetchone()
   if not row:raise ConnectorError('Refresh evidence is outside this company/group.')
   result=dict(row)
   if digest(result['payload'])!=result['digest'] or digest(result['before_payload'])!=result['before_digest']:raise ConnectorError('Saved refresh evidence failed integrity validation.')
   result['payload']=json.loads(result['payload']);result['before_payload']=json.loads(result['before_payload']);result['scope']=json.loads(result['scope']);return result
  rows=db.execute('SELECT id,module,start,end,status,at,finished,detail FROM actual_refresh_stages WHERE company=? AND root=? ORDER BY id DESC LIMIT 100',(cfg.get('verified_guid',''),cfg['dealer_group']))
  return dict(stages=[dict(r) for r in rows],message='Per-module refresh history. Accepted sources remain versioned; failed stages retain previous active data. Downloads are recovery evidence, never a Tally write or automatic rollback.')
