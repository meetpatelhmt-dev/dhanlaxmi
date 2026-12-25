"""Saved per-party invoice evidence. No collection/approval writes, no implicit FIFO."""
from compact_storage import pack
import calendar
import hashlib
import json
import threading
from datetime import date, datetime, timezone, timedelta
from tally_errors import ConnectorError
from tally_access import Access
from debtor_ageing import calculate, bounds, day
import ageing_export_transport as transport
from native_ageing_source import decode
import ageing_columns as columns
import invoice_residuals

SCHEMA='''CREATE TABLE IF NOT EXISTS debtor_ageing_preferences(company TEXT NOT NULL,user_id INTEGER NOT NULL,revision INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(company,user_id));
CREATE TABLE IF NOT EXISTS debtor_ageing_sources(
 id INTEGER PRIMARY KEY, company TEXT NOT NULL, root TEXT NOT NULL, party TEXT NOT NULL,
 start TEXT NOT NULL, end TEXT NOT NULL, saved_at TEXT NOT NULL, actor INTEGER NOT NULL,
 digest TEXT NOT NULL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS debtor_ageing_lookup ON debtor_ageing_sources(company,root,party,end,id);
CREATE TABLE IF NOT EXISTS debtor_ageing_failures(run INTEGER PRIMARY KEY,company TEXT NOT NULL,root TEXT NOT NULL,actor INTEGER NOT NULL,detail TEXT NOT NULL,payload TEXT NOT NULL);'''

def encoded(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)
def digest(value):return hashlib.sha256(encoded(value).encode()).hexdigest()
def today():return datetime.now(timezone(timedelta(hours=5,minutes=30))).date().isoformat()
def months(start,end):
 s=day(start);stop=day(end);out=[]
 if s.day!=1 or not s<=stop or (stop-s).days>366:raise ConnectorError('Ageing: choose a month-start and at most 367 days of authorised coverage.')
 while s<=stop:
  e=min(stop,s.replace(day=calendar.monthrange(s.year,s.month)[1]));out.append((s.isoformat(),e.isoformat()));s=e+timedelta(days=1)
 return out

# Validated cohort from the 27 November shadow. This is a copy-test build.
PILOT_COMPANY='1ce5c26c-322d-475d-a0e6-3c5346324003'
PILOT_LEDGER_SUFFIXES=frozenset((
 '00000111', '00000112', '00000180', '000001dd', '00000203', '00000258', '00000259', '00000280',
 '00000283', '00000299', '000002a6', '000002a7', '000002a8', '000002ab', '00000317', '00000329',
 '0000032a', '00000347', '00000349', '0000035e', '0000035f', '0000037e', '00000392', '000003a9',
 '00000402', '00000404', '00000422', '00000446', '00000460', '0000046c', '00000487', '000004ac',
 '000004ad', '000004b5', '000004b6', '000004ba', '000004bb', '0000050c', '00000636', '00000648',
 '00000649', '0000064c', '00000665', '00000666', '00000673', '00000681', '00000686', '000006a2',
 '000006c0', '000006c1', '000006cb', '000006d4', '00000855', '0000099a', '000009a7', '000009cd',
 '00000a60', '00000aa8', '00000ab3', '00000b00', '000013d8', '00001409', '00001d20', '00001d47',
 '00001d4f', '00001d53', '00001d60', '00001dd4', '00001e45', '00001e46', '0000292e', '00002933',
 '00002935', '00002936', '0000293f', '00002940', '00002958', '00002976', '0000297e', '00002a1e',
 '00002a29', '00002a2d', '00002a3d', '00002a3f', '00002a4e', '00002a4f', '00002a53', '00002ab6',
 '00002ad4', '00002ada', '00002aec', '00002aed', '00002aee', '00002b2b', '000038d6', '000038d7',
 '000038db', '000038e0', '000038e1', '000038e4', '000038f3', '000038f4', '0000390e', '0000391b',
 '0000391c', '00003932', '00003957', '00003bd0', '00003cad', '00003d4b', '00003d6a', '00003d6b',
 '00004db5', '00004dd4', '00004e13', '00004f6d', '00005095', '000050f7', '000051e0', '000064ca',
 '000064da', '000064db', '000064de', '000068ab', '000068ad', '000068ae', '000068b9', '000068e6',
 '0000690d', '00006a23', '00006a4d', '00006a7e', '00006a7f', '00006a9e', '00006bdc', '00006caa',
))


def approved_party(company,party):
 return company==PILOT_COMPANY and party.startswith(PILOT_COMPANY+'-') and party[len(PILOT_COMPANY)+1:] in PILOT_LEDGER_SUFFIXES


def distinct_bill_origins(periods):
 # Some ledgers reuse a numeric ID. Separate only when each exact reference
 # has a distinct dated origin, with no settlement preceding its own origin.
 identities={}
 origins={}
 first={}
 for period in periods:
  for event in period['events']:
   for part in event['allocations']:
    if part['kind']=='On Account':
     continue
    bid=part['id']
    key=(bid,part['name'],part['date'])
    identities.setdefault(bid,set()).add(key)
    stamp=(event['date'],int(event['master_id']))
    first[key]=min(stamp,first.get(key,stamp))
    if part['kind'] in ('New Ref','Advance'):
     origins.setdefault(key,set()).add(stamp)
 distinct=set()
 for bid,keys in identities.items():
  if len(keys)<2 or len({key[1] for key in keys})!=len(keys):
   continue
  if all(key[1].strip() and key[2] and origins.get(key)=={first[key]} for key in keys):
   distinct.add(bid)
 return distinct


def normalize(company,party,periods,*,legacy=False,receipt_map=None,credit_info=None):
 """Aggregate opening stays undated. Only explicit old references reduce it.
 Missing opening composition is never reconstructed from subsequent allocations.
 Ambiguous debit/cheque reversals are undated review debits, never new invoices.
 """
 linked_adjustments=not legacy
 if not periods:raise ConnectorError('Ageing: no source periods.')
 start=periods[0]['start'];end=periods[-1]['end'];opening=periods[0]['opening'];events=[];controls={};all_events=[];seen=set();refs={}
 distinct=distinct_bill_origins(periods) if not legacy else set()
 previous=None
 for p in periods:
  if p['party_id']!=party or previous and (day(p['start'])!=day(previous['end'])+timedelta(days=1) or p['opening']!=(previous['closing'] if previous['closing'] is not None else previous['calculated_closing'])):raise ConnectorError('Ageing: adjacent period/party mismatch.')
  previous=p
  if p['closing'] is not None:controls[p['end']]=p['closing']
  for e in p['events']:
   if e['guid'] in seen:raise ConnectorError('Ageing: duplicate voucher across months.')
   seen.add(e['guid']);all_events.append(e)
   if not str(e['master_id']).isdigit():raise ConnectorError('Ageing: invalid source MasterID.')
   for a in e['allocations']:
    if a['kind']=='On Account':continue
    identity=(a['name'],a['date'])
    if a['id'] in distinct:continue
    if a['id'] in refs and refs[a['id']]!=identity:raise ConnectorError('Ageing: bill identity changed across periods. Conflict in '+p['start'][:7]+' on voucher '+str(e['guid'])+'. Conflicting allocations held.')
    refs[a['id']]=identity
 opening_items=[]
 if opening:opening_items=[dict(id='opening',kind='debit' if opening>0 else 'credit',amount=abs(opening),bill_date=None,reference='Undated opening balance')]
 reference_debits={};credit_ids={};sequences={};notes=[];opening_left=abs(opening);origins=set()
 def emit(e,kind,amount,**kw):
  if not amount:return None
  seq=sequences.get(e['date'],0);sequences[e['date']]=seq+1
  key=e['guid']+':'+str(e['line_index'])+':'+str(seq)
  events.append(dict(id=key,voucher_id=e['guid'],line_id=str(e['line_index'])+':edge:'+str(seq),revision=e['revision'],date=e['date'],sequence=seq,kind=kind,amount=amount,**kw));return key
 if distinct:notes.append('Repeated bill IDs separated by independently dated origin references.')
 # MasterID supplies deterministic source order, never XML arrival order.
 positions=[(e['date'],int(e['master_id'])) for e in all_events]
 if len(set(positions))!=len(positions):raise ConnectorError('Ageing: ambiguous same-date source order.')
 for e in sorted(all_events,key=lambda x:(x['date'],int(x['master_id']))):
  # Tally can split one bill origin into a principal and rounding component in
  # the same selected ledger leg. Net only the exact same proven identity/type
  # inside this voucher. Original raw rows remain untouched in source evidence.
  grouped={};allocations=[]
  for original in e['allocations']:
   a=dict(original)
   key=(a['id'],a['name'],a['date'],a['kind'])
   if a['kind'] in ('New Ref','Advance') and key in grouped:
    grouped[key]['amount']+=a['amount']
   else:
    allocations.append(a)
    if a['kind'] in ('New Ref','Advance'):grouped[key]=a
  if len(allocations)!=len(e['allocations']):notes.append('Same-voucher bill-origin components netted by exact bill identity; original allocation rows retained.')
  for a in allocations:
   amount=a['amount'];bid=a['id']
   if bid in distinct:bid=(bid,a['name'],a['date'])
   old=a['date'] is not None and a['date']<start
   if not amount:continue
   if a['kind']=='On Account':notes.append('On-account amount retained without a bill date or automatic allocation to invoices.')
   if a['kind'] in ('New Ref','Advance'):
    if bid in origins:raise ConnectorError('Ageing: repeated bill origin requires review.')
    origins.add(bid)
   if amount>0:
    if a['kind']=='New Ref' and bid not in reference_debits and bid not in credit_ids and e['invoice']:
     key=emit(e,'debit',amount,bill_date=a['date'],reference=a['name'])
     reference_debits[bid]=[[key,amount]]
    elif linked_adjustments and a['kind']=='Agst Ref' and bid in reference_debits and bid not in credit_ids:
     # Retain the posting date and voucher identity of the debit adjustment.
     # The source reference supplies its bill date and the only eligible credits.
     key=emit(e,'debit',amount,bill_date=a['date'],reference=a['name'])
     reference_debits[bid].append([key,amount])
    elif a['kind']=='Agst Ref' and (bid in credit_ids or old and opening<0 and opening_left):
     # A sale consumes an explicitly referenced advance; record the whole sale
     # obligation and its linked nonmonetary allocation exactly once.
     key=emit(e,'debit',amount,bill_date=e['date'] if e['invoice'] else None,reference=e['number']);left=amount
     # Only credits carrying this exact explicit reference are eligible. Each
     # source credit keeps its identity; consuming it cannot reuse its money.
     available=credit_ids.get(bid,[]) if bid in credit_ids else [['opening',opening_left]]
     for entry in available:
      used=min(left,entry[1])
      if used:
       emit(e,'allocation',used,credit_id=entry[0],allocations=[dict(bill_id=key,amount=used)])
       entry[1]-=used;left-=used
       if entry[0]=='opening':opening_left-=used
     if left:notes.append('Debit exceeds the available explicitly referenced credit; residual retained without an inferred settlement.')
     if not e['invoice']:notes.append('Undated debit: original receipt/reversal or obligation identity requires review.')
    else:
     emit(e,'debit',amount,bill_date=None,reference=a['name']);notes.append('Undated debit: original receipt/reversal or obligation identity requires review.')
   else:
    amount=-amount;used=0;links=[]
    if a['kind']=='Agst Ref':
     if bid in reference_debits:
      for entry in reference_debits[bid]:
       applied=min(amount-used,entry[1])
       if applied:
        links.append(dict(bill_id=entry[0],amount=applied))
        entry[1]-=applied;used+=applied
       if used==amount:break
     elif old and opening>0 and opening_left:
      used=min(amount,opening_left);opening_left-=used
      links.append(dict(bill_id='opening',amount=used))
    key=emit(e,'credit',amount,allocations=links)
    if credit_info is not None:
     credit_info[key]=dict(voucher_type=e.get('voucher_type'),number=e.get('number'),date=e['date'],kind=a['kind'],reference=a.get('name'),reference_date=a.get('date'))
    if receipt_map is not None:
     from ageing_policy import credit_kind
     category=credit_kind(e,a)
     if category:
      receipt_map[key]=dict(number=str(e.get('number') or e['guid']),category=category)
    if amount>used and a['kind']!='On Account':credit_ids.setdefault(bid,[]).append([key,amount-used])
    if links and amount>used and a['kind']=='Agst Ref':notes.append('Settlement exceeds the referenced debit residual; excess retained as unapplied credit for that reference, without allocation to other bills.')
    if not links and a['kind']=='Agst Ref':notes.append('Unresolved settlement reference retained as unapplied credit.')
 evidence=dict(schema='SC-LEDGER-AGE-1',company=company,party=party,currency='INR',source_version=digest(periods),coverage_start=start,coverage_end=end,complete=all(p['closing'] is not None for p in periods),opening_balance=opening,opening_items=opening_items,events=events,controls=controls)
 calculate(evidence,end) # Full conservation validation before persistence.
 missing=[p['end'] for p in periods if p['closing'] is None]
 if missing:notes.append('Tally returned an empty closing Amount at '+', '.join(missing)+'. Reconstructed balances are provisional; empty is not a confirmed zero.')
 return dict(evidence=evidence,report_dates=[p['end'] for p in periods],notes=sorted(set(notes)),qualification=dict(period_reconciled=not missing,opening_composition=False,live_reversals=False,company_completeness=False))

def authority(db,user,admin=False):
 actor=db.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone()
 if not actor or not actor['active'] or actor['must_change'] or actor['role']!=user['role'] or admin and actor['role']!='admin':raise ConnectorError('Current authorised user required for ageing.')
 return dict(actor)

def context(db,cfg,user):
 authority(db,user);people={r['id']:dict(r) for r in db.execute('SELECT * FROM users')};access=Access(db,cfg,people)
 return [dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=? AND dealer=1 AND active=1',(cfg.get('verified_guid',''),)) if access.visible(user,dict(r))]

def guard_pilot_source(db,cfg,party,periods,evidence,company_marker=None,scoped_removals=()):
 # Preserve the last accepted source if source continuity cannot be established.
 # A blank on a first read stays reviewable. A blank after an explicit control
 # cannot replace the accepted source.
 previous=db.execute(
  'SELECT end,digest,payload FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? '
  'AND start=? AND end<=? ORDER BY id DESC LIMIT 1',
  (cfg['verified_guid'],cfg['dealer_group'],party['guid'],evidence['coverage_start'],evidence['coverage_end'])
 ).fetchone()
 if not previous:return
 prior=json.loads(previous['payload'])
 if digest(prior)!=previous['digest']:
  raise ConnectorError('Previous ageing evidence failed integrity verification; no source applied.')
 prior_evidence=prior['evidence'];prior_end=previous['end']
 controls=evidence['controls']
 if prior_end in prior_evidence['controls'] and evidence['coverage_end'] not in controls:
  raise ConnectorError('New closing control is blank; previous ageing source retained.')
 current={event['guid']:event for period in periods for event in period['events']}
 dates={period['end'] for period in periods}
 if (prior_evidence['controls'].keys() & dates) - controls.keys():
  raise ConnectorError('An explicit ageing control became blank; previous source retained.')
 prior_vouchers={event['voucher_id']:event['revision'] for event in prior_evidence['events']}
 prior_vouchers={k:v for k,v in prior_vouchers.items() if k not in scoped_removals}
 missing=prior_vouchers.keys()-current.keys()
 if missing:
  from company_changes import confirmed_ledger_moves
  saved_dates={event['voucher_id']:event['date'] for event in prior_evidence['events']}
  if confirmed_ledger_moves(db,cfg,company_marker,party,periods,missing,prior_vouchers,saved_dates):
   prior_vouchers={guid:rev for guid,rev in prior_vouchers.items() if guid not in missing}
 if prior_vouchers.keys()-current.keys():
  raise ConnectorError('A previously saved voucher is missing; deletion or restore needs review. Previous source retained.')
 if any(str(revision).isdigit() and int(current[guid]['revision'])<int(revision)
        for guid,revision in prior_vouchers.items()):
  raise ConnectorError('A voucher revision regressed; restore needs review. Previous source retained.')


def save(connector,db,user,cfg,party,periods,raw,*,verify_continuity=False,company_marker=None,scoped_removals=()):
 authority(db,user,True)
 payload=normalize(cfg['verified_guid'],party['guid'],periods);payload['raw']=raw
 blob=encoded(payload)
 if len(blob.encode())>16*1024*1024:raise ConnectorError('Ageing saved evidence exceeds 16 MiB; no source applied.')
 evidence=payload['evidence'];sha=digest(payload)
 if verify_continuity or approved_party(cfg['verified_guid'],party['guid']):guard_pilot_source(db,cfg,party,periods,evidence,company_marker,scoped_removals)
 latest=db.execute('SELECT digest FROM debtor_ageing_sources WHERE company=? AND root=? AND party=? AND start=? AND end=? ORDER BY id DESC LIMIT 1',(cfg['verified_guid'],cfg['dealer_group'],party['guid'],evidence['coverage_start'],evidence['coverage_end'])).fetchone()
 if latest and latest['digest']==sha:return sha
 db.execute('INSERT INTO debtor_ageing_sources(company,root,party,start,end,saved_at,actor,digest,payload) VALUES(?,?,?,?,?,?,?,?,?)',(cfg['verified_guid'],cfg['dealer_group'],party['guid'],evidence['coverage_start'],evidence['coverage_end'],datetime.now(timezone.utc).isoformat(),user['id'],sha,pack(blob)))
 return sha

def latest_visible_sources(db,cfg,parties,cut):
 """Batch only visible party IDs; preserve newest covering and fallback selection."""
 result={};covering=set();ids=[p['guid'] for p in parties]
 for offset in range(0,len(ids),400):
  batch=ids[offset:offset+400];slots=','.join('?' for _ in batch)
  prefix=(cfg.get('verified_guid',''),cfg['dealer_group'])
  query='SELECT s.id,s.party,s.start,s.end,s.digest,s.saved_at FROM debtor_ageing_sources s JOIN (SELECT party,MAX(id) AS id FROM debtor_ageing_sources WHERE company=? AND root=? AND party IN ('+slots+') AND start<=? AND end>=? GROUP BY party) newest ON s.id=newest.id'
  for row in db.execute(query,(*prefix,*batch,cut,cut)):
   result[row['party']]=row;covering.add(row['party'])
  missing=[party for party in batch if party not in covering]
  if missing:
   slots=','.join('?' for _ in missing)
   query='SELECT s.id,s.party,s.start,s.end,s.digest,s.saved_at FROM debtor_ageing_sources s JOIN (SELECT party,MAX(id) AS id FROM debtor_ageing_sources WHERE company=? AND root=? AND party IN ('+slots+') GROUP BY party) newest ON s.id=newest.id'
   for row in db.execute(query,(*prefix,*missing)):result[row['party']]=row
 return result,covering

def view(connector,user,query,*,audit_only=False):
 lo,hi=bounds(integer(query.get('min_days','0')),integer(query['max_days']) if query.get('max_days','')!='' else None)
 cut=query.get('as_of') or today();day(cut)
 selected_ranges=columns.from_limits(query['day_limits']) if 'day_limits' in query else columns.ranges(query.get('ranges'))
 explicit_start=query.get('report_start')
 if explicit_start:day(explicit_start)
 if explicit_start and explicit_start>cut:raise ConnectorError('Opening baseline must be on or before the report date.')
 if cut>today():raise ConnectorError('Ageing as-at date cannot be in the future.')
 with connector.store.db() as db:
  db.execute('BEGIN');cfg=connector.settings(db);dealers=context(db,cfg,user);rows=[]
  from bank_hold import held
  dealers=[d for d in dealers if not held(cfg.get('verified_guid'),d['guid'])]
  baseline=explicit_start or (cfg.get('from_date') if cfg.get('from_date','') and cfg['from_date']<=cut else str(day(cut).year-(cut[5:7]<'04'))+'-04-01')
  if 'day_limits' in query:
   selected_ranges=columns.from_limits(columns.capped_limits(query['day_limits'],cut,baseline))
  balance_row=db.execute('SELECT balance_date FROM tally_companies WHERE guid=?',(cfg.get('verified_guid',''),)).fetchone()
  directory_date=balance_row['balance_date'] if balance_row else None
  sources,covering=latest_visible_sources(db,cfg,dealers,cut)
  verified=__import__('ageing_carry').projections(db,cfg,cut) if cfg.get('verified_guid') else {}
  pending=set()
  horizon=None
  if db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_identity_head'").fetchone():
   key=__import__('company_changes').scope_key(cfg)
   head=db.execute('SELECT horizon FROM sync_identity_head WHERE scope=?',(key,)).fetchone()
   horizon=head[0] if head else None
   pending={r[0] for r in db.execute("SELECT target FROM company_change_work WHERE scope=? AND module='ageing'",(key,))}
   if horizon and horizon<cut:
    verified=__import__('ageing_carry').projections(db,cfg,horizon)
  blockers=__import__('actual_refresh').ageing_blockers(db,cfg,sources,cut)
  for party in dealers:
   source=sources.get(party['guid'])
   row=dict(guid=party['guid'],name=party['name'],parent=party['parent'],current_balance=party['balance'],as_of=cut,status='not_synced',range_amount=None,opening_balance=None,opening_status='unavailable',opening_date=baseline,total_outstanding=None,reconstructed_outstanding=None,range_amounts=[None]*len(selected_ranges),supported_range_amounts=None,outside_ranges=None,review_difference=None,column_reconciled=None)
   covers=party['guid'] in covering
   if source:
    # Read one compressed source at a time in the same read transaction.
    payload=json.loads(db.execute('SELECT payload FROM debtor_ageing_sources WHERE id=?',(source['id'],)).fetchone()[0])
    ev=payload['evidence']
    raw=payload.pop('raw',None)
    verified_close=verified.get((source['id'],source['digest']))
    financial_cut=horizon if horizon and horizon<cut and party['guid'] not in pending else cut
    if (source['id'],source['digest']) in verified and verified_close is None and source['end']<financial_cut:
     financial_cut=source['end']
     covers=True
    if verified_close is not None and source['end']<financial_cut:
     ev=dict(ev,coverage_end=financial_cut,controls=dict(ev['controls'],**{financial_cut:verified_close}))
     covers=True
    row.update(coverage_start=source['start'],coverage_end=ev['coverage_end'],saved_at=source['saved_at'],available_dates=sorted(set(ev['controls'])|set(payload.get('report_dates',[]))))
    baseline_amount,baseline_status=columns.opening(ev,baseline)
    row.update(opening_balance=baseline_amount,opening_status=baseline_status)
    # Engine supports exact dated controls, not invented intramonth controls.
    if financial_cut!=cut and source['end']==financial_cut:
     covers=True
    if party['guid'] in pending:
     row.update(status='refresh_required')
    elif party['guid'] in blockers:
     row.update(status='refresh_required',refresh_overlap=blockers[party['guid']])
    elif covers and (financial_cut in ev['controls'] or financial_cut in payload.get('report_dates',[])):
     r=invoice_residuals.buckets(ev,source,financial_cut,cut,lo,hi)
     import ageing_policy as policy
     if (r.get('difference')==0 and baseline==source['start'] and
         (directory_date!=cut or party['balance']==r['outstanding'])):
      early=policy.early_gap(ev,payload.get('report_dates',[]),financial_cut)
      row['pre_activity_gap']=early
      if r['bills'] and (r['unapplied_credit'] or any(b['id']!='opening' and not b['bill_date'] for b in r['bills'])) and (ev['complete'] or early):
       try:
        info={};pairs=[]
        receipts=policy.eligible(db,cfg,party,source,payload['evidence'],raw,info,pairs,result=r,projection_date=cut)
        if audit_only and receipts is not None:
         for credit in r['credit_sources']:
          credit['origin']=info.get(credit['id'],{})
          credit['eligible_credit_type']=receipts.get(credit['id'],{}).get('category')
       except (ConnectorError,ValueError,KeyError,TypeError):
        receipts=None
       if receipts is None:
        row['allocation_policy']=dict(reason='source_details_unavailable',applied=0,links=[])
       else:
        row['allocation_policy']=policy.allocate(r,ev,receipts,pairs)
        if info.get('adjustments'):row['allocation_policy']['adjustments']=info['adjustments']
        if info.get('sales_return_cancellation'):
         row['allocation_policy']['sales_return_cancellation']=info['sales_return_cancellation']
        if info.get('self_referenced_invoices'):
         row['allocation_policy']['self_referenced_invoices']=info['self_referenced_invoices']
        if info.get('payment_only_debit'):
         r['payment_only_debit']=info['payment_only_debit']
        if audit_only and 'bounce_review' in info:
          review=info['bounce_review']
          if row['allocation_policy']['confirmed_bounces']:review['status']='Matched and net balance preserved'
          row['allocation_policy']['bounce_review']=review
     row.update(r);row.update(as_of=cut,financial_as_of=financial_cut);row.update(guid=party['guid'],name=party['name'],parent=party['parent'],source_id=source['id'],saved_at=source['saved_at'],coverage_start=source['start'],coverage_end=ev['coverage_end'],notes=payload['notes'],qualification=payload['qualification'])
     row.update(columns.project(ev,r,selected_ranges,baseline))
     thresholds=columns.from_limits([30,60,90,120,150,180]) if audit_only else selected_ranges
     basis=row
     if row.get('pre_activity_gap') or row.get('allocation_policy',{}).get('applied') or row.get('allocation_policy',{}).get('confirmed_bounces'):
      basis=dict(row,issues=[x for x in row['issues'] if x!='app_allocated_credit' and not (row.get('pre_activity_gap') and x=='incomplete_coverage')])
      if row.get('allocation_policy',{}).get('applied'):
       row['notes']=[n for n in row['notes'] if not n.startswith('On-account amount retained')]+['App-only allocation. Original bill references in Tally remain unchanged.']
     row.update(columns.collection_limits(basis,thresholds,baseline))
     if user['role']=='admin':row['source_digest']=source['digest']
    else:row['status']='no_control_for_date' if covers else 'outside_coverage'
   row['current_balance_date']=directory_date
   row['control_source']='invoice_ledger' if row.get('total_outstanding') is not None else None
   if row.get('outstanding') is None and directory_date==cut:
    row.update(total_outstanding=party['balance'],control_source='dated_dealer_balance')
   row['evidence_message']='Original invoice/settlement ledger evidence is not saved for this party/date. Opening and ageing cannot be derived from debit/credit balances.' if row['status']=='not_synced' else 'Refresh the invoice evidence for this date.' if row['status'] in ('outside_coverage','no_control_for_date','refresh_required') else ''
   from financial_checks import cutoff
   carried = bool(source and (source['id'],source['digest']) in verified and horizon==cut)
   cutoff(row,cut,carried)
   if (directory_date==cut and row.get('reconstructed_outstanding') is not None
       and row.get('current_balance') is not None and row['reconstructed_outstanding']!=row['current_balance']):
    row.update(collection_basis='review',old_debt_bounds=[],status='review',supported_range_amounts=None)
    if 'directory_balance_difference' not in row['issues']:row['issues'].append('directory_balance_difference')
   if 'bills' in row:
    from reconciliation_audit import matched_empty
    row['open_bill_count'] = len(row['bills'])
    row['empty_matched'] = matched_empty(row,baseline,cut)
   if not audit_only:
    row.pop('credit_sources',None)
   if audit_only:
    if source and row.get('issues'):
     row['missing_controls'] = sorted(set(payload.get('report_dates', [])) - set(ev['controls']))
     from reconciliation_audit import gap_evidence
     row['gap_evidence']=gap_evidence(ev,row['missing_controls'],cut)
     row['undated_opening_paise'] = sum(b['remaining'] for b in row.get('bills', [])
                                         if b['id']=='opening' and not b['bill_date'])
    for field in ('bills','notes','qualification','available_dates'):
     row.pop(field,None)
   rows.append(row)
  return dict(as_of=cut,report_start=baseline,ranges=selected_ranges,min_days=lo,max_days=hi,parties=rows,can_sync=user['role']=='admin',company=cfg.get('company'),message='Saved original-invoice residuals · inclusive day ranges. Columns are provisional where review is flagged. Opening is a baseline reference, not added again. Outside-range amounts, undated balances, unapplied credits and control differences remain separate. Company-wide completeness and live cheque-reversal ageing remain unqualified.')

def preference_selection(data):
 limits=columns.day_limits(data['day_limits']) if data.get('day_limits') is not None else None
 selected=columns.from_limits(limits) if limits is not None else columns.ranges(data.get('ranges'))
 cut=data.get('as_of');baseline=data.get('report_start')
 day(cut);day(baseline)
 if cut>today() or baseline>cut:raise ConnectorError('Choose a report date up to today and an opening baseline on or before it.')
 if limits is not None:
  limits=columns.capped_limits(limits,cut,baseline)
  selected=columns.from_limits(limits)
 mode=data.get('mode','all')
 if mode not in ('all','matching','review'):raise ConnectorError('Choose a supported ageing display mode.')
 return dict(ranges=selected,day_limits=limits,as_of=cut,report_start=baseline,mode=mode)

def preferences(connector,user):
 with connector.store.db() as db:
  db.execute('BEGIN');authority(db,user);cfg=connector.settings(db);company=cfg.get('verified_guid','')
  row=db.execute('SELECT * FROM debtor_ageing_preferences WHERE company=? AND user_id=?',(company,user['id'])).fetchone()
  if row:return dict(selection=json.loads(row['payload']),revision=row['revision'])
  cut=today();baseline=cfg.get('from_date') or str(day(cut).year-(cut[5:7]<'04'))+'-04-01'
  return dict(selection=dict(ranges=columns.ranges(),as_of=cut,report_start=min(baseline,cut),mode='all'),revision=0)

def save_preferences(connector,user,data):
 selection=preference_selection(data);expected=integer(data.get('revision',0))
 if expected<0:raise ConnectorError('Invalid ageing settings revision.')
 with connector.store.db() as db:
  db.execute('BEGIN IMMEDIATE');authority(db,user);cfg=connector.settings(db);company=cfg.get('verified_guid','')
  old=db.execute('SELECT revision FROM debtor_ageing_preferences WHERE company=? AND user_id=?',(company,user['id'])).fetchone()
  if expected!=(old['revision'] if old else 0):raise ConnectorError('Ageing settings changed in another window. Reload before saving.')
  db.execute('INSERT OR REPLACE INTO debtor_ageing_preferences VALUES(?,?,?,?)',(company,user['id'],expected+1,encoded(selection)))
 return dict(selection=selection,revision=expected+1,message='Ageing layout saved for your account. No Tally read.')


def integer(value):
 if isinstance(value,str) and value.isdigit():return int(value)
 if type(value) is int:return value
 raise ConnectorError('Ageing days must be whole nonnegative numbers.')

def start(connector,user,data,asynchronous=True,_warm=True,_incremental=False,_force_full=False,_company_index=None,_reuse_verified_months=False):
 connector.guard(user,True)
 if _company_index and not __import__('ageing_company_index').NATIVE_QUALIFIED and not __import__('raw_staging').offline():
  raise ConnectorError('Shared company export is paused pending native qualification. Use the verified incremental queue; previous evidence retained.')
 if not connector.lock.acquire(False):raise ConnectorError('Another Tally operation is running.')
 try:
  with connector.store.db() as db:
   authority(db,user,True);cfg=connector.ready(db);parties=context(db,cfg,user)
   start_date=data.get('start',cfg['from_date']);end=data.get('end',cfg['to_date']);slices=months(start_date,end)
   if start_date<cfg['from_date'] or end>min(today(),cfg['to_date']):raise ConnectorError('Ageing period outside authorised coverage.')
   ids=data.get('parties');byid={p['guid']:p for p in parties}
   if not isinstance(ids,list) or not ids or any(not isinstance(i,str) or i not in byid for i in ids) or len(ids)!=len(set(ids)):raise ConnectorError('Select active saved debtors for ageing sync.')
   selected=[byid[i] for i in ids]
   bundle=__import__('ageing_company_index').load(connector,cfg,_company_index,slices) if _company_index else None
   if bundle and not _incremental:raise ConnectorError('Shared index requires the incremental reader.')
   if _reuse_verified_months and (not _incremental or bundle):raise ConnectorError('Verified month reuse requires the dealer-scoped incremental reader.')
   budget=2+len(ids)*(len(slices)*(6 if _incremental else 4)+(2 if _incremental else 0)+(2 if bundle else 0))
   if budget>100:raise ConnectorError('Ageing batch exceeds 100 requests. Select fewer debtors; no request sent.')
   run=db.execute("INSERT INTO tally_runs(at,company,status,detail) VALUES(?,?,'running',?)",(datetime.now(timezone.utc).isoformat(),cfg['verified_guid'],'Queued invoice ageing export')).lastrowid
  connector.current_run=run;connector.cancel_event.clear()
 except Exception:connector.lock.release();raise
 def work():
  captured=[];capture_size=0;refresh_stage=None;request_count=2;proofs={};journal=None
  try:
   plan=dict(data=dict(start=start_date,end=end,parties=ids),incremental=_incremental,force_full=_force_full)
   if _company_index:plan['company_index']=_company_index
   if _reuse_verified_months:
    plan['reuse_verified_months']=True
    active=__import__('raw_staging').ACTIVE.get()
    if not __import__('raw_staging').offline() or active.plan.get('voucher_merge'):
     plan['voucher_merge']=True
   journal=__import__('raw_staging').begin(connector,user,'ageing',cfg,plan,run)
   company_marker=None
   def check():
    if connector.cancel_event.is_set():raise ConnectorError('Ageing stopped; previous saved sources retained.')
   def company():
    nonlocal company_marker
    check()
    # Shared-mode read() brackets every party with an Export-only Company
    # GUID/name/books/counter control. Avoid duplicating that identity request.
    if bundle:return
    if _reuse_verified_months:
     from comparison_control import CompanyControlError,probe
     found=probe(None,cfg)
     if company_marker is not None and found!=company_marker:
      raise CompanyControlError('Tally company changed during invoice ageing. Previous source retained.')
     company_marker=found
     return
    if connector.reader_factory(cfg).company()!=cfg['verified_guid']:raise ConnectorError('Ageing company identity changed.')
   company();staged=[]
   for party in selected:
    def fetch(kind,s,e,payload=None):
     nonlocal capture_size,request_count
     check()
     if request_count>=budget:raise ConnectorError('Ageing finite request budget exhausted; no source applied.')
     payload=payload if payload is not None else transport.request(cfg['company'],party['name'],kind,s,e)
     request_count+=1;reply=__import__('raw_staging').exchange('ageing-xml',cfg['port'],{'Content-Type':'text/xml; charset=utf-8','Connection':'close'},payload,transport.LIMIT,lambda:transport.fetch(cfg['port'],payload))
     # The raw export journal already holds the exact bytes for replay.
     reply=transport.ageing_xml_bytes(reply)
     item=dict(party=party['guid'],start=s,end=e,kind=kind,request=payload.decode(),response=reply.decode('utf-8-sig'))
     capture_size+=len(payload)+len(reply)
     if capture_size>32*1024*1024:raise ConnectorError('Ageing diagnostic capture limit reached; no source applied.')
     captured.append(item);return reply,item
    def full_period(s,e):
     with connector.store.db() as db:db.execute('UPDATE tally_runs SET detail=? WHERE id=?',(f"Invoice ageing: {party['name']} · {s} to {e}",run))
     replies=[];raw=[]
     for kind in ('ledger','vouchers','vouchers','ledger'):
      reply,item=fetch(kind,s,e);replies.append(reply);raw.append(item)
     a=decode(replies[0],replies[1],replies[3],party['guid'],party['name'],s,e);b=decode(replies[0],replies[2],replies[3],party['guid'],party['name'],s,e)
     if a!=b:raise ConnectorError('Ageing repeated exports differ; previous source retained.')
     a.update(start=s,end=e);return a,raw
    if _reuse_verified_months and not _force_full and plan.get('voucher_merge'):
     periods,raw,proof=__import__('voucher_ageing').read(connector,cfg,party,slices,fetch,check,company_marker)
     proofs[party['guid']]=proof
    elif _incremental:
     periods,raw,proof=__import__('ageing_incremental').read(connector,cfg,party,slices,fetch,full_period,check,_force_full,bundle,reuse_verified_months=_reuse_verified_months)
     proofs[party['guid']]=proof
    else:
     periods=[];raw=[]
     for s,e in slices:
      period,items=full_period(s,e);periods.append(period);raw.extend(items)
    staged.append((party,periods,raw))
   company();check();journal.seal()
   for party,periods,raw in staged:normalize(cfg['verified_guid'],party['guid'],periods)
   import actual_refresh as refresh
   refresh_stage=refresh.prepare(connector,user,'ageing',cfg,start_date,end,dict(parties=[dict(party=p,periods=ps,raw=raw) for p,ps,raw in staged],incremental=proofs),run)
   with connector.store.db() as db:
    db.execute('BEGIN IMMEDIATE');accepted=refresh.candidate(connector,db,user,cfg,refresh_stage);staged=[(r['party'],r['periods'],r['raw']) for r in accepted['parties']];proofs=accepted['incremental'];authority(db,user,True)
    if connector.settings(db)!=cfg:raise ConnectorError('Ageing configuration changed; no sources applied.')
    current={p['guid']:p for p in context(db,cfg,user)}
    for p,periods,raw in staged:
     if p!=current.get(p['guid']):raise ConnectorError('Ageing dealer directory changed; no sources applied.')
     if p['guid'] in proofs:__import__('ageing_incremental').validate_baseline(db,cfg,p,proofs[p['guid']])
     sha=save(connector,db,user,cfg,p,periods,raw,verify_continuity=_reuse_verified_months,company_marker=company_marker,scoped_removals=proofs.get(p['guid'],{}).get('scoped_removals',()))
     if p['guid'] in proofs:__import__('ageing_incremental').commit(db,cfg,p,proofs[p['guid']],sha)
    detail=f'Invoice ageing saved for {len(staged)} debtors through {end}. Review empty closing controls, unknown openings, credits and reversal links; company-wide completeness remains unqualified.'
    if proofs:detail+=' Incremental check: '+str(sum(p['reused_periods'] for p in proofs.values()))+' saved month(s) reused; '+str(sum(p['refreshed_periods'] for p in proofs.values()))+' month(s) refreshed.'
    if any('changed_details' in p for p in proofs.values()):detail+=' Changed voucher details read: '+str(sum(p.get('changed_details',0) for p in proofs.values()))+'.'
    if any(p.get('rebuilt_unverified_baseline') for p in proofs.values()):detail+=' Unverified prior voucher allocations rebuilt for this dealer; previous evidence preserved.'
    if any(not p['supported'] for p in proofs.values()):detail+=' Compact index unavailable; complete reader retained for the affected party.'
    refresh.finish(db,refresh_stage,'ready',detail)
    db.execute("UPDATE tally_runs SET status='success',finished=?,detail=? WHERE id=?",(datetime.now(timezone.utc).isoformat(),detail,run))
    connector.store.audit(db,user['id'],'invoice_ageing_saved',dict(run=run,parties=ids,start=start_date,end=end))
    journal.accept(db,{'message':detail})
   result = {'message':detail}
   if company_marker and _reuse_verified_months:
    result['verified_revision'] = [company_marker['vouchers'],company_marker['masters']]
   return result
  except Exception as exc:
   if journal:journal.fail(exc)
   __import__('actual_refresh').fail(connector,refresh_stage,exc)
   detail='Invoice ageing failed: '+type(exc).__name__+': '+str(exc)[:1500]
   with connector.store.db() as db:
    db.execute('INSERT INTO debtor_ageing_failures VALUES(?,?,?,?,?,?)',(run,cfg['verified_guid'],cfg['dealer_group'],user['id'],detail,encoded(captured)))
    db.execute("UPDATE tally_runs SET status=?,finished=?,detail=? WHERE id=?",('stopped' if connector.cancel_event.is_set() else 'failed',datetime.now(timezone.utc).isoformat(),detail,run))
   if not asynchronous:raise ConnectorError(detail) from exc
  finally:
   if journal:journal.close()
   connector.current_run=None;connector.lock.release()
   if _warm:__import__('performance_cache').schedule_warm(connector)
 if asynchronous:
  threading.Thread(target=work,daemon=True,name='invoice-ageing-export').start();return dict(message='Invoice ageing sync started. Existing collections and approvals are unchanged.',run_id=run)
 return work()


def failure(connector,user,run):
 with connector.store.db() as db:
  authority(db,user,True);cfg=connector.settings(db)
  row=db.execute('SELECT * FROM debtor_ageing_failures WHERE run=? AND company=? AND root=?',(integer(run),cfg.get('verified_guid',''),cfg['dealer_group'])).fetchone()
  if not row:raise ConnectorError('No saved ageing failure evidence for this run/company.')
  return dict(run=row['run'],detail=row['detail'],exports=json.loads(row['payload']))
