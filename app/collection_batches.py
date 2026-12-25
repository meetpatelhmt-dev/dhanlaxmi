"""Serial bounded dependent read batches; staging is never financial acceptance."""
import hashlib,json
from datetime import datetime,timezone
from tally_errors import ConnectorError
import actual_refresh as refresh

from raw_staging import COLLECTION_MAX_REQUESTS as TOTAL_LIMIT
SCHEMA='''CREATE TABLE IF NOT EXISTS collection_read_batches(id INTEGER PRIMARY KEY,run INTEGER NOT NULL,company TEXT NOT NULL,root TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,finished TEXT,status TEXT NOT NULL,scope TEXT NOT NULL,scope_digest TEXT NOT NULL,requests INTEGER NOT NULL,payload TEXT NOT NULL,digest TEXT NOT NULL,detail TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS collection_history_batch_run ON collection_read_batches(run);'''

def now():return datetime.now(timezone.utc).isoformat()
def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(blob):return hashlib.sha256(blob.encode()).hexdigest()

class Session:
 def __init__(self,connector,user,cfg,run,main,capture):
  self.connector,self.user,self.cfg,self.run,self.main,self.capture=connector,user,dict(cfg),run,main,capture
  self.readers=[main];self.batch=None
  self.guard_reader(main)
  main.run_history_batch=self.history
 def check(self):
  if self.connector.cancel_event.is_set() or self.connector.stop_event.is_set():raise ConnectorError('Collection read batch stopped; previous month retained.')
  with self.connector.store.db() as db:refresh.validate_scope(self.connector,db,self.cfg,self.user)
 def total(self):return sum(getattr(r,'request_count',0) for r in self.readers)
 def guard_reader(self,reader,reserve=0):
  method=getattr(reader,'make_request',None)
  if not callable(method):return
  reader.request_limit=TOTAL_LIMIT
  def bounded(kind,cfg):
   self.check()
   if self.total()+reserve>=TOTAL_LIMIT:raise ConnectorError(f'Collection coordinator reached its {TOTAL_LIMIT}-request total bound on {kind} (reader {getattr(reader, "request_count", 0)}, reserve {reserve}); no month applied.')
   return method(kind,cfg)
  reader.make_request=bounded
 def history(self,collect,parties,scope,reserve):
  self.check()
  from tally_ledger_reconcile import MAX_HISTORY_PARTIES
  from app_collections import same_source
  if self.batch is not None or not parties or self.total()+reserve>=TOTAL_LIMIT:
   raise ConnectorError('History batch cannot fit its bounded dependent plan; previous month retained.')
  descriptor=dict(actor=self.user['id'],parent_run=self.run,connector_scope=refresh.scope(self.cfg),month=scope['from_date'][:7],report_start=scope['from_date'],report_end=scope['to_date'],history_start=self.cfg['from_date'],parties=sorted(parties),main_limit=TOTAL_LIMIT,history_limit=TOTAL_LIMIT,coordinator_limit=TOTAL_LIMIT,reserved_final_requests=reserve)
  self.batch_scope=encoded(descriptor)
  with self.connector.store.db() as db:
   refresh.validate_scope(self.connector,db,self.cfg,self.user)
   self.batch=db.execute("INSERT INTO collection_read_batches(run,company,root,actor,at,status,scope,scope_digest,requests,payload,digest,detail) VALUES(?,?,?,?,?,'running',?,?,0,'','',?)",(self.run,self.cfg['verified_guid'],self.cfg['dealer_group'],self.user['id'],now(),encoded(descriptor),digest(encoded(descriptor)),'Independent cheque-history batch; monthly activation waits for final validation.')).lastrowid
  child=None
  try:
   result={}
   ordered=sorted(parties)
   for offset in range(0,len(ordered),MAX_HISTORY_PARTIES):
    group=ordered[offset:offset+MAX_HISTORY_PARTIES]
    self.check()
    child=self.connector.reader_factory(dict(self.cfg))
    self.readers.append(child)
    self.guard_reader(child,reserve)
    if isinstance(getattr(self.main,'last_request',None),(int,float)):child.last_request=self.main.last_request
    child.progress=self.main.progress;child.cancelled=self.connector.cancel_event.is_set
    if self.capture:self.capture.attach(child)
    if child.company()!=self.cfg['verified_guid']:raise ConnectorError('Company changed before independent history batch.')
    self.main.progress(f'Cheque history parties {offset+1}–{offset+len(group)} of {len(ordered)}.')
    for key, voucher in collect(child,group).items():
     if key in result and not same_source(result[key],voucher):
      raise ConnectorError('Cheque history batches disagree; previous month retained.')
     result[key]=voucher
    if child.company()!=self.cfg['verified_guid']:raise ConnectorError('Company changed after independent history batch.')
    if isinstance(getattr(child,'last_request',None),(int,float)):self.main.last_request=child.last_request
   self.check();blob=encoded(result)
   if len(blob.encode())>16*1024*1024:raise ConnectorError('History candidate exceeds 16 MiB; previous month retained.')
   with self.connector.store.db() as db:
    refresh.validate_scope(self.connector,db,self.cfg,self.user)
    db.execute("UPDATE collection_read_batches SET status='staged',finished=?,requests=?,payload=?,digest=?,detail=? WHERE id=?",(now(),self.summary()['history_requests'],blob,digest(blob),'History saved as candidate; final monthly reports and controls still required.',self.batch))
   return result
  except Exception as exc:
   with self.connector.store.db() as db:db.execute("UPDATE collection_read_batches SET status=?,finished=?,requests=?,detail=? WHERE id=?",('stopped' if self.connector.cancel_event.is_set() else 'failed',now(),self.summary()['history_requests'],str(exc)[:2000],self.batch))
   raise
  finally:
   if child is not None and isinstance(getattr(child,'last_request',None),(int,float)):self.main.last_request=child.last_request
 def verify(self,db,snapshot):
  """Called under the same activation transaction as the monthly source."""
  refresh.validate_scope(self.connector,db,self.cfg,self.user)
  if not self.batch:return
  row=db.execute('SELECT * FROM collection_read_batches WHERE id=?',(self.batch,)).fetchone()
  wanted=encoded(snapshot['source_evidence']['histories'])
  if not row or row['status']!='staged' or row['run']!=self.run or row['company']!=self.cfg['verified_guid'] or row['root']!=self.cfg['dealer_group'] or row['actor']!=self.user['id'] or row['scope']!=self.batch_scope or digest(row['scope'])!=row['scope_digest'] or row['requests']!=self.summary()['history_requests'] or self.total()>TOTAL_LIMIT or digest(row['payload'])!=row['digest'] or row['payload']!=wanted:
   raise ConnectorError('Staged history changed or failed integrity validation; previous month retained.')
  db.execute("UPDATE collection_read_batches SET status='validated',finished=?,detail=? WHERE id=?",(now(),'Final monthly reports, controls and company/directory checks passed; raw month activation in this transaction.',self.batch))
 def fail(self,error):
  if self.batch is None:return
  with self.connector.store.db() as db:db.execute("UPDATE collection_read_batches SET status=?,finished=?,detail=? WHERE id=? AND status IN ('running','staged')",('stopped' if self.connector.cancel_event.is_set() else 'failed',now(),str(error)[:2000],self.batch))
 # Run-specific checkpoint IDs stay in their audit table, outside financial
 # source payloads, so identical re-exports remain byte-identical.
 def summary(self):return dict(main_requests=getattr(self.main,'request_count',0),history_requests=sum(getattr(r,'request_count',0) for r in self.readers[1:]),total_requests=self.total(),main_limit=TOTAL_LIMIT,history_limit=TOTAL_LIMIT,coordinator_limit=TOTAL_LIMIT)

def history(connector,user,run_id):
 connector.guard(user,True)
 with connector.store.db() as db:
  refresh.authority(db,user);cfg=connector.settings(db)
  if not str(run_id).isdigit() or len(str(run_id))>18:raise ConnectorError('Choose a collection read batch run.')
  row=db.execute('SELECT * FROM collection_read_batches WHERE run=? AND company=? AND root=?',(int(run_id),cfg.get('verified_guid',''),cfg['dealer_group'])).fetchone()
  if not row:raise ConnectorError('No history child batch is saved for this run.')
  out=dict(row)
  if out['payload'] and digest(out['payload'])!=out['digest']:raise ConnectorError('History batch evidence integrity mismatch.')
  if digest(out['scope'])!=out['scope_digest']:raise ConnectorError('History batch scope integrity mismatch.')
  out['scope']=json.loads(out['scope'])
  if out['scope'].get('parent_run')!=out['run'] or out['scope'].get('actor')!=out['actor'] or out['scope'].get('connector_scope',{}).get('verified_guid')!=out['company'] or out['scope'].get('connector_scope',{}).get('dealer_group')!=out['root']:raise ConnectorError('History batch identity integrity mismatch.')
  out['payload']=json.loads(out['payload']) if out['payload'] else None
  return out
