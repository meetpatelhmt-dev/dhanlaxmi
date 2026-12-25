"""Bounded failure evidence only; no classification, native query or Tally write."""
import hashlib,json
from tally_errors import ConnectorError

LIMIT=32*1024*1024
KINDS={'MoneyCensus','MoneyEntryCensus','MoneyVoucherEntryCensus','MoneyReport','HistoryCensus','HistoryEntryCensus','HistoryVoucherEntryCensus','HistoryReport'}
SCHEMA='''CREATE TABLE IF NOT EXISTS money_failures(run INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,detail TEXT NOT NULL,payload TEXT NOT NULL,digest TEXT NOT NULL);'''

def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)

class Capture:
 def __init__(self,cfg):
  self.scope={k:cfg[k] for k in ('verified_guid','company','port','dealer_group','from_date','to_date')}
  self.scope.update(start=cfg.get('_receipt_from'),end=cfg.get('_receipt_to'))
  self.exports=[];self.size=0;self.truncated=False
 def attach(self,reader):
  self.reader=reader
  if not hasattr(self,'readers'):self.readers=[]
  self.readers.append(reader)
  fetch=getattr(reader,'fetch',None)
  if not callable(fetch):return
  def wrapped(kind,scope=None):
   reply=fetch(kind) if scope is None else fetch(kind,scope)
   if kind in KINDS:
    effective=dict(self.scope,**{k:v for k,v in (scope or {}).items() if k in ('from_date','to_date','dealer_group','company','verified_guid')})
    blob=encoded(dict(kind=kind,scope=effective,reply=reply));size=len(blob.encode())
    if self.size+size>LIMIT:
     self.truncated=True
     raise ConnectorError('Collection diagnostic capture reached 32 MiB; source not applied. Earlier captured responses retained; no larger retry.')
    self.exports.append(json.loads(blob));self.size+=size
   return reply
  reader.fetch=wrapped
 def save(self,db,run,user,error,at):
  transport=next((getattr(r,'oversized_response',None) for r in reversed(getattr(self,'readers',[])) if isinstance(getattr(r,'oversized_response',None),dict)),None)
  payload=encoded(dict(transport_failure=transport if isinstance(transport,dict) else None,format='SC-MONEY-FAILURE-1',scope=self.scope,exports=self.exports,capture_bytes=self.size,truncated=self.truncated,representation='Decoded JSON responses copied before parser validation; not original HTTP bytes.'))
  db.execute('INSERT INTO money_failures VALUES(?,?,?,?,?,?,?,?)',(run,self.scope['verified_guid'],self.scope['dealer_group'],user['id'],at,str(error)[:3000],payload,hashlib.sha256(payload.encode()).hexdigest()))

def failure(connector,user,run_id):
 connector.guard(user,True)
 if not str(run_id).isdigit() or len(str(run_id))>18:raise ConnectorError('Choose a collection failure run.')
 with connector.store.db() as db:
  __import__('actual_refresh').authority(db,user)
  cfg=connector.settings(db)
  row=db.execute('SELECT * FROM money_failures WHERE run=? AND company=? AND root=?',(int(run_id),cfg.get('verified_guid',''),cfg['dealer_group'])).fetchone()
  if not row:raise ConnectorError('No collection failure evidence is saved for this run. Earlier failures cannot be recovered retrospectively.')
  if hashlib.sha256(row['payload'].encode()).hexdigest()!=row['digest']:raise ConnectorError('Collection failure evidence integrity mismatch.')
  return dict(run=row['run'],detail=row['detail'],saved_at=row['at'],digest=row['digest'],evidence=json.loads(row['payload']))
