"""Automatic outside-dealer receipt dashboard; legacy decisions are preserved."""
import hashlib,json,re
from tally_errors import ConnectorError
import actual_refresh as refresh

SCHEMA='''CREATE TABLE IF NOT EXISTS b2b_receipt_decisions(company TEXT NOT NULL,root TEXT NOT NULL,voucher TEXT NOT NULL,ledger TEXT NOT NULL,name TEXT NOT NULL,month TEXT NOT NULL,fingerprint TEXT NOT NULL,revision INTEGER NOT NULL,decision TEXT NOT NULL,source_run INTEGER NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,evidence TEXT NOT NULL,PRIMARY KEY(company,root,voucher));
CREATE TABLE IF NOT EXISTS b2b_receipt_history(id INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,voucher TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,before_payload TEXT NOT NULL,after_payload TEXT NOT NULL);'''

def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def fingerprint(cfg,v):
 fields=('guid','date','kind','number','family','alter_id','inactive','source_flags','source_amount','narration','cash_bank_net','dealer_net')
 payload=dict(company=cfg['verified_guid'],root=cfg['dealer_group'],voucher={k:v.get(k) for k in fields},entries=sorted(v.get('entry_evidence',[]),key=lambda x:encoded(x)))
 return hashlib.sha256(encoded(payload).encode()).hexdigest()

def candidate(cfg,v):
 """Only the qualified two-leg outside-party Receipt shape in this release."""
 if v.get('family')!='receipt' or v.get('inactive') or any(v.get('source_flags',{}).values()) or v.get('rows'):return None
 es=v.get('entry_evidence',[])
 if len(es)!=2:return None
 bank=[e for e in es if e.get('cash_bank') and not e.get('dealer')];party=[e for e in es if not e.get('cash_bank') and not e.get('dealer')]
 if len(bank)!=1 or len(party)!=1:return None
 b,p=bank[0],party[0]
 if not p.get('ledger_guid') or not p.get('ledger_name') or p['ledger_guid']==b.get('ledger_guid') or not b.get('ledger_guid'):return None
 if type(p.get('amount')) is not int or not 0<p['amount']<=9_000_000_000_000_000 or b.get('amount')!=-p['amount'] or v.get('cash_bank_net')!=b['amount'] or v.get('dealer_net')!=0:return None
 return dict(voucher=v['guid'],ledger=p['ledger_guid'],name=p['ledger_name'],date=v['date'],number=v['number'],amount=p['amount'],bank=b['ledger_name'],narration=v.get('narration',''),fingerprint=fingerprint(cfg,v))

def decisions(db,cfg):return {r['voucher']:dict(r) for r in db.execute('SELECT * FROM b2b_receipt_decisions WHERE company=? AND root=?',(cfg['verified_guid'],cfg['dealer_group']))}

def source(db,cfg,month):
 row=db.execute('SELECT * FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(cfg['verified_guid'],month)).fetchone()
 if not row:return None,None
 sc=json.loads(row['scope'])
 if sc.get('dealer_group')!=cfg['dealer_group'] or sc.get('verified_guid')!=cfg['verified_guid'] or not cfg['from_date']<=sc['from_date']<=sc['to_date']<=cfg['to_date']:return None,None
 payload=json.loads(row['payload'])
 if 'source_evidence' not in payload:return None,None
 return dict(row),payload['source_evidence']

def _legacy_evaluate(db,cfg,evidence):
 approved=decisions(db,cfg);included={};review=[];raw=evidence['monthly']
 current_dealers={r['guid'] for r in db.execute('SELECT guid FROM tally_ledgers WHERE company=? AND dealer=1 AND active=1',(cfg['verified_guid'],))}
 for key,v in raw.items():
  choice=approved.get(key);item=candidate(cfg,v)
  if not choice or choice['decision']!='seed_receipt':continue
  if v.get('inactive') or any(v.get('source_flags',{}).values()):continue # qualified cancellation removes the old receipt
  if v.get('rows') and any(r['ledger_guid']==choice['ledger'] for r in v['rows']):continue # now a dealer: never count twice
  if not item or item['fingerprint']!=choice['fingerprint'] or item['ledger']!=choice['ledger'] or item['ledger'] in current_dealers:
   review.append(dict(voucher=key,message='Approved B2B receipt evidence or dealer scope changed; review the current source.',previous=json.loads(choice['evidence']),revision=choice['revision']));continue
  included[key]=dict(ledger_guid=item['ledger'],name=item['name'],amount=item['amount'],category='b2b_seed_receipt',fingerprint=item['fingerprint'])
 # These are dual-role parties: ordinary supplier payouts stay excluded.
 # A structured bounced-cheque debit is not silently ignored or guessed from
 # amount. Preserve accepted data until its original B2B receipt is qualified.
 approved_parties={d['ledger'] for d in approved.values() if d['decision']=='seed_receipt'}
 for key,v in raw.items():
  if not v.get('inactive') and v.get('cash_bank_net',0)>0 and re.match(r'^\s*REJECT\s*:\s*\d+\s*:',v.get('narration',''),re.I) and any(e.get('ledger_guid') in approved_parties and not e.get('dealer') and e.get('amount',0)<0 for e in v.get('entry_evidence',[])):
   review.append(dict(voucher=key,message='B2B cheque-return evidence needs its original receipt qualified; previous accepted month retained.'))
 return included,review

FORMAT='automatic_outside_v1'

def evaluate(db,cfg,evidence):
 # Only reproduce legacy closed financial digests. No open-month B2B queue.
 from collection_planning import state
 current=state(db,cfg['verified_guid'],cfg['from_date'][:7])
 if current['state']=='closed':
  row=db.execute('SELECT snapshot FROM collection_month_versions WHERE id=?',(current['closed_id'],)).fetchone()
  saved=json.loads(row['snapshot']).get('b2b_collection',{}) if row else {}
  if saved.get('format')!=FORMAT:return _legacy_evaluate(db,cfg,evidence)
 return {},[]

def receipt_source(v):
 return v.get('family')=='receipt' and not v.get('inactive') and not any(v.get('source_flags',{}).values())

def outside_receipt(v):
 return receipt_source(v) and not v.get('rows') and type(v.get('cash_bank_net')) is int and v['cash_bank_net']<0

def automatic(vouchers,month):
 rows=[];receipt_total=0;receipt_count=0
 for key,v in vouchers.items():
  if v.get('date','')[:7]!=month or not receipt_source(v):continue
  amount=max(0,-v.get('cash_bank_net',0));receipt_total+=amount;receipt_count+=1
  if not outside_receipt(v):continue
  parties=[dict(guid=e['ledger_guid'],name=e['ledger_name'],amount=e['amount']) for e in v['entry_evidence'] if not e['cash_bank']]
  banks=[e['ledger_name'] for e in v['entry_evidence'] if e['cash_bank']]
  rows.append(dict(voucher=key,date=v['date'],number=v['number'],name='; '.join(p['name'] for p in parties),parties=parties,bank='; '.join(banks),narration=v.get('narration',''),amount=amount))
 rows.sort(key=lambda r:(r['date'],r['number'],r['voucher']))
 return dict(format=FORMAT,automatic=True,rows=rows,outside_network_receipts=sum(r['amount'] for r in rows),outside_count=len(rows),source_receipt_total=receipt_total,source_receipt_count=receipt_count)

def accepted_vouchers(db,cfg,month):
 head=db.execute('SELECT v.root FROM collection_actual_heads h JOIN collection_actual_versions v ON v.id=h.version WHERE h.company=? AND h.month=?',(cfg['verified_guid'],month)).fetchone()
 if not head or head['root']!=cfg['dealer_group']:return None
 return refresh.accepted(db,cfg['verified_guid'],month)

def decorate(db,cfg,user,result):
 if user['role'] not in ('admin','accounts'):return
 try:refresh.authority(db,user,False)
 except ConnectorError:return
 company=cfg.get('verified_guid');month=result['month']
 if not company:return
 from collection_planning import state
 current=state(db,company,month);closed=current['state']=='closed'
 vouchers=accepted_vouchers(db,cfg,month);report=automatic(vouchers or {},month)
 from bank_hold import COMPANY,report as pending_bank
 if company==COMPANY and user['role']=='admin':
  result['bank_hold']=pending_bank(vouchers,month)
 if vouchers is None:report.update(outside_network_receipts=None,source_receipt_total=None,outside_count=None,source_receipt_count=None)
 report.update(company=company,root=cfg['dealer_group'],month=month,dealer_net=result['totals']['receipts'],closed=closed,legacy_closed_unrecorded=False,can_approve=False,status='not_synced' if vouchers is None else (result.get('collection_source') or {}).get('calculation_status','accepted'))
 period=result.get('receipt_period') or {};report.update(coverage_from=period.get('coverage_from'),coverage_to=period.get('coverage_to'))
 if closed:
  row=db.execute('SELECT snapshot FROM collection_month_versions WHERE id=?',(current['closed_id'],)).fetchone()
  saved=json.loads(row['snapshot']).get('b2b_collection') if row else None
  if saved and saved.get('format')==FORMAT and saved.get('root')==cfg['dealer_group']:
   report.update({k:saved[k] for k in ('rows','outside_network_receipts','outside_count','source_receipt_total','source_receipt_count','coverage_from','coverage_to') if k in saved})
  else:
   report.update(rows=[],outside_network_receipts=None,source_receipt_total=None,outside_count=None,source_receipt_count=None,legacy_closed_unrecorded=True)
   if saved and saved.get('root')==cfg['dealer_group']:report['legacy_approved_b2b_receipts']=saved.get('b2b_receipts')
  report['status']='closed'
 result['b2b_collection']=report

def action(connector,user,data):
 connector.guard(user,True)
 raise ConnectorError('Outside-dealer receipts are automatic. Individual B2B approval is no longer required; historical decisions are retained.')
