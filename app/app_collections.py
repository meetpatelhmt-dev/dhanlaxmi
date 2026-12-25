"""Application collection policy. Pure calculations; never contacts Tally."""
import copy
import json
import re
from collections import defaultdict
from datetime import datetime
import tally_reversals as old
FAMILIES={'receipt','payment','journal','contra'}

def receipt_reference(v):
    """Extract the structured cheque/date prefix; keep trailing booking notes.

    Notes must be separated from a complete valid date by whitespace. They
    supply no matching evidence. Party/bank/amount/chronology remain mandatory.
    """
    text=v.get('narration','').strip()
    m=re.fullmatch(r'CLG/[^/\r\n]+/([0-9]{1,20})/[^/\r\n]+/(\d{1,2}\.\d{1,2}\.\d{4})(?:[ \t]+[^\r\n]*)?',text,re.I)
    if not m:return None
    try:dt=datetime.strptime(m[2],'%d.%m.%Y').date().isoformat()
    except ValueError:return None
    return (m[1].lstrip('0') or '0'),dt


def reference(v,returned=False):
    if returned:
        m=re.fullmatch(r'\s*REJECT\s*:\s*([0-9]{1,20})\s*:\s*(\S[\s\S]*)',v.get('narration',''),re.I)
        return (m[1].lstrip('0') or '0') if m else None
    result=receipt_reference(v)
    return result[0] if result else None


def leg(v,direction):
    xs=v.get('entry_evidence',[])
    if v.get('inactive') or len(xs)!=2:return None
    ps=[x for x in xs if x['dealer'] and not x['cash_bank']];bs=[x for x in xs if x['cash_bank'] and not x['dealer']]
    if len(ps)!=1 or len(bs)!=1:return None
    p,b=ps[0],bs[0];amount=direction*p['amount']
    if amount<=0 or b['amount']!=-p['amount'] or p['ledger_guid']==b['ledger_guid']:return None
    return p['ledger_guid'],b['ledger_guid'],amount


def pair_history(vouchers):
    """Unique chronological presentments only; never choose by amount/nearest date."""
    groups=defaultdict(lambda:defaultdict(lambda:{'receipts':[],'returns':[]}))
    for key,v in vouchers.items():
        if v.get('family') not in FAMILIES:continue
        direction=1 if leg(v,1) else -1 if leg(v,-1) else 0
        if not direction:continue
        legs=leg(v,direction);ref=reference(v,direction==-1)
        dt=v['date']
        if direction==1 and legs and ref:
            stamped=receipt_reference(v)[1]
            dt=max(dt,stamped)
        if legs and ref:groups[(*legs,ref)][dt]['receipts' if direction==1 else 'returns'].append(key)
    matches={}
    for days in groups.values():
        available=[];ambiguous=False
        for dt,events in sorted(days.items()):
            available+=events['receipts']
            returns=events['returns']
            if ambiguous:continue
            if len(returns)==1 and len(available)==1:matches[returns[0]]=available.pop()
            elif returns and (len(returns)>1 or len(available)>1):ambiguous=True
    return matches


def normalize_history(v,current):
    v=copy.deepcopy(v)
    v['family']=current['family'] if current else 'receipt' if v['kind']=='Receipt' else 'payment' if v['kind']=='Payment' else 'journal' if v['kind']=='Journal' else 'contra' if v['kind']=='Contra' else 'noncash'
    return v


def same_source(a,b):
    fields=('guid','date','kind','number','alter_id','source_flags','source_amount','narration')
    return all(a[k]==b[k] for k in fields) and sorted(a['entry_evidence'],key=lambda x:json.dumps(x,sort_keys=True))==sorted(b['entry_evidence'],key=lambda x:json.dumps(x,sort_keys=True))


def calculate(evidence,cfg):
    monthly=copy.deepcopy(evidence['monthly']);histories=copy.deepcopy(evidence['histories'])
    for v in monthly.values():
        incoming=v['cash_bank_net']<0 and v['dealer_net']==-v['cash_bank_net'] and all(r['amount']>=0 for r in v['rows'])
        outgoing=v['cash_bank_net']>0 and v['dealer_net']==-v['cash_bank_net'] and all(r['amount']<=0 for r in v['rows'])
        has_bank=any(x['cash_bank'] for x in v['entry_evidence'])
        for r in v['rows']:
            r['category']='receipt' if incoming and r['amount']>0 else 'refund' if outgoing and r['amount']<0 else 'noncash_adjustment' if not has_bank else 'adjustment'
    approvals=cfg.get('_payment_approvals',{});items=[];approved=0
    returns=[v for v in monthly.values() if v['rows'] and v['cash_bank_net']>0]
    for v in returns:
        item=old.review_item(v,cfg)
        if approvals.get(item['fingerprint'])=='production_purchase' and not re.match(r'^\s*REJECT\s*:\s*\d+\s*:',v.get('narration',''),re.I):approved+=1;items.append(item)
    combined={**monthly,**histories};links=pair_history(combined)
    accepted={k:v for k,v in monthly.items() if v['family']=='receipt' and not (v['rows'] and v['cash_bank_net']>0) or v['rows'] and v['cash_bank_net']<=0}
    returned=0;cross_month=0;pending=0;return_count=0
    from financial_checks import outgoing
    adjustments=0
    from collections import Counter
    decision_keys=Counter((v.get('number'),v.get('date'),v['cash_bank_net']) for v in returns)
    explicit_returns=[]
    vendor_count = 0
    vendor_paise = 0
    approved_fps={x['fingerprint'] for x in items}
    for v in returns:
        item=old.review_item(v,cfg)
        if item['fingerprint'] in approved_fps:continue
        receipt_id=links.get(v['guid'])
        if receipt_id is None:
            purpose=outgoing(cfg['verified_guid'],v,'unclassified_outgoing')
            if decision_keys[(v.get('number'),v.get('date'),v['cash_bank_net'])]!=1:purpose=None
            if purpose=='bank_adjustment':
                adjustments+=1
                continue
            if purpose=='cheque_return' and leg(v,-1) and len(v['rows'])==1 and v['rows'][0]['amount']==-v['cash_bank_net'] and v['rows'][0]['ledger_guid']==leg(v,-1)[0]:
                result=copy.deepcopy(v)
                result['reversal_evidence']='owner_confirmed_return_without_receipt_link'
                result['rows'][0]['category']='reversal'
                accepted[v['guid']]=result
                returned+=v['cash_bank_net']
                return_count+=1
                explicit_returns.append(v['number'])
                continue
            if purpose == 'vendor_payment':
                vendor_count += 1
                vendor_paise += v['cash_bank_net']
                continue
            items.append(item)
            pending += 1
            continue
        original=combined[receipt_id];amount=leg(v,-1)[2]
        # Preserve source history as link evidence, never add an earlier receipt
        # to this month's financial feed or silently restate its prior month.
        result=copy.deepcopy(v);result['reversal_of']=receipt_id;result['original_receipt']=copy.deepcopy(original)
        result['reversal_evidence']='unique_chronological_party_bank_amount_cheque_history_v1'
        for r in result['rows']:
            r['category']='reversal';r['receipt_reference']=dict(guid=receipt_id,date=original['date'],number=original['number'])
        accepted[v['guid']]=result;returned+=amount;return_count+=1
        if original['date'][:7]!=cfg['from_date'][:7]:cross_month+=amount
    gross=sum(r['amount'] for v in monthly.values() for r in v['rows'] if r['category']=='receipt')
    source_receipts=[v for v in monthly.values() if v['family']=='receipt'];outside=[v for v in source_receipts if not v['rows']]
    summary=dict(voucher_count=len(source_receipts),entry_count=sum(len(v['entry_evidence']) for v in source_receipts),
        voucher_amount=sum(max(0,-v['cash_bank_net']) for v in source_receipts),gross_dealer_receipts=gross,
        dealer_receipts=gross-returned,reversal_count=return_count,reversal_amount=returned,cross_month_return_amount=cross_month,
        outside_scope_vouchers=len(outside),outside_scope_amount=sum(max(0,-v['cash_bank_net']) for v in outside),
        review_lines=sum(r['category']=='adjustment' for v in accepted.values() for r in v['rows']),
        vendor_count=vendor_count,vendor_paise=vendor_paise,bank_adjustments=adjustments,confirmed_unlinked_returns=explicit_returns,
        approved_production_payments=approved,pending_payment_reviews=pending,_payment_review_items=items,
        money_voucher_count=len(monthly),money_entry_count=evidence['money_entry_count'],history_party_count=evidence['history_party_count'],
        coverage_from=cfg['from_date'],coverage_to=cfg['to_date'])
    return accepted,summary

# Raw export acceptance and application calculations have separate saved states.
SCHEMA='''
CREATE TABLE IF NOT EXISTS collection_sources(run_id INTEGER PRIMARY KEY,company TEXT NOT NULL,month TEXT NOT NULL,payload TEXT NOT NULL,scope TEXT NOT NULL,synced_at TEXT NOT NULL,calculation_status TEXT NOT NULL,calculated_at TEXT,detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collection_publications(
    version INTEGER PRIMARY KEY REFERENCES collection_actual_versions(id),
    source_run INTEGER NOT NULL REFERENCES collection_sources(run_id),
    source_sha256 TEXT NOT NULL,
    scope_sha256 TEXT NOT NULL,
    actual_sha256 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS collection_source_month ON collection_sources(company,month,run_id);
CREATE TABLE IF NOT EXISTS collection_targets(company TEXT,month TEXT,ledger_guid TEXT,target INTEGER NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL,PRIMARY KEY(company,month,ledger_guid));
'''


def save_source(connector,db,run,company,cfg,snapshot,at):
    scope={k:cfg[k] for k in ('verified_guid','dealer_group','company','from_date','to_date')}
    scope.update(from_date=snapshot['coverage_from'],to_date=snapshot['coverage_to'])
    db.execute('INSERT INTO collection_sources VALUES(?,?,?,?,?,?,?,NULL,?)',
        (run,company,snapshot['coverage_from'][:7],json.dumps(snapshot,sort_keys=True),json.dumps(scope,sort_keys=True),at,'pending','Tally data synced. App collection calculation pending.'))
    # Valid dealer balances and directory are independent of collection exceptions.
    masters={k:v for k,v in snapshot.items() if k not in ('source_evidence','coverage_from','coverage_to')}
    masters.update(mode='dealers',vouchers={})
    connector.apply(db,run,company,cfg,masters)
    connector.store.audit(db,None,'collection_source_synced',dict(company=company,month=snapshot['coverage_from'][:7],run=run))


def record_publication(db, source, scope, company, month):
    import actual_refresh as refresh
    from tally_errors import ConnectorError
    head = db.execute(
        "SELECT v.* FROM collection_actual_heads h JOIN collection_actual_versions v "
        "ON h.version=v.id WHERE h.company=? AND h.month=? AND v.company=h.company "
        "AND v.month=h.month AND v.root=? AND v.run_id=?",
        (company, month, scope['dealer_group'], source['run_id']),
    ).fetchone()
    if head is None:
        raise ConnectorError('Accepted collection version does not match its source.')
    proof = (head['id'], source['run_id'], refresh.digest(source['payload']),
             refresh.digest(source['scope']), refresh.digest(head['payload']))
    db.execute("INSERT INTO collection_publications VALUES(?,?,?,?,?) "
               "ON CONFLICT(version) DO NOTHING", proof)
    existing = db.execute("SELECT version,source_run,source_sha256,scope_sha256,actual_sha256 "
                          "FROM collection_publications WHERE version=?", (head['id'],)).fetchone()
    if tuple(existing) != proof:
        raise ConnectorError('Accepted collection publication evidence changed.')


def calculate_in_transaction(connector, db, user, month, expected_run=None):
    """Calculate on the caller's transaction so its checkpoint rolls back with actuals."""
    from tally_errors import ConnectorError
    from tally_connector import now, money_text
    from tally_payment_review import stage
    if not db.in_transaction:
        raise ConnectorError('Collection publication requires an open transaction.')
    if user['role'] not in ('admin', 'accounts'):
        raise ConnectorError('Collection calculation requires accounts or administrator authority.')
    __import__('actual_refresh').authority(db,user,False)
    cfg=connector.settings(db);company=cfg.get('verified_guid','')
    row=db.execute('SELECT * FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(company,month)).fetchone()
    if row is None:raise ConnectorError('Sync this month once before calculating from saved data.')
    if expected_run is not None and row['run_id'] != expected_run:
        raise ConnectorError('A newer collection source superseded this run.')
    scope=json.loads(row['scope'])
    if scope['dealer_group']!=cfg['dealer_group'] or not cfg['from_date']<=scope['from_date']<=scope['to_date']<=cfg['to_date']:
        raise ConnectorError('Saved source is outside current group/coverage. Sync the selected month again.')
    snapshot=json.loads(row['payload'])
    from tally_payment_review import effective_decisions
    _,preview=calculate(snapshot['source_evidence'],scope)
    effective=effective_decisions(db,company,month,preview['_payment_review_items'])
    scope['_payment_approvals']={fp:r['decision'] for fp,r in effective.items()}
    vouchers,summary=calculate(snapshot['source_evidence'],scope)
    for fp,decision in effective.items():
        if decision.get('reused_from'):
            connector.store.audit(db,user['id'],'payment_review_scope_reused',dict(company=company,month=month,voucher=decision['voucher_guid'],decision_id=decision['id'],old_fingerprint=decision['reused_from'],current_fingerprint=fp,proof_run=decision['proof_run'],source_run=row['run_id']))
    items=summary.pop('_payment_review_items',[])
    stage(db,row['run_id'],company,month,items,now())
    b2b, b2b_review=__import__('b2b_collections').evaluate(db,scope,snapshot['source_evidence'])
    for key,entry in b2b.items():
        if key in vouchers:vouchers[key]['b2b_rows']=[entry]
    summary.update(b2b_seed_receipts=sum(r['amount'] for r in b2b.values()),pending_b2b_reviews=len(b2b_review))
    pending=summary['pending_payment_reviews']+len(b2b_review)
    from collection_planning import closed_calculation
    closed=closed_calculation(db,company,month,vouchers,pending)
    import actual_refresh as refresh
    newer=refresh.newer_movement(db,company,cfg['dealer_group'],row['run_id'],vouchers)
    if closed:
        state=closed
        detail=('Closed month retained. Source corrections or unresolved payments are held for administrator reopening and recalculation.' if closed=='closed_revision' else 'Closed month unchanged. Accepted collections and approved targets remain frozen.')
    elif newer:
        state='needs_refresh';detail='Newer accepted voucher evidence exists in another refreshed period. Previous versions retained; refresh this month before recalculating.'
    elif pending:
        # The dashboard has its own publication boundary. Ambiguous debits never
        # become production approvals or confirmed reversals by default.
        state='review'
        db.execute('''CREATE TABLE IF NOT EXISTS dashboard_payment_exclusions(
            company TEXT,root TEXT,month TEXT,source_run INTEGER,voucher TEXT,
            fingerprint TEXT,amount INTEGER,reason TEXT,
            PRIMARY KEY(company,root,month,source_run,voucher))''')
        key=(company,cfg['dealer_group'],month,row['run_id'])
        db.execute('DELETE FROM dashboard_payment_exclusions WHERE company=? AND root=? AND month=? AND source_run=?',key)
        exclusions=[]
        for item in items:
            if item['fingerprint'] in scope['_payment_approvals'] and scope['_payment_approvals'][item['fingerprint']]=='production_purchase':
                continue
            v=item['evidence']['voucher']
            reason='unlinked_bank_return' if reference(v,True) else 'unclassified_outgoing'
            exclusions.append((*key,item['voucher_guid'],item['fingerprint'],v['cash_bank_net'],reason))
        db.executemany('INSERT INTO dashboard_payment_exclusions VALUES(?,?,?,?,?,?,?,?)',exclusions)
        vendors=summary['vendor_count']
        detail=f'Daily figures through {scope["to_date"]}. {vendors} vendor payments excluded automatically. {len(exclusions)} other payments excluded pending evidence. Explicitly matched returns deducted.'
    else:
        state='ready'
        # Recalculation never rolls newer directory/balances back to the
        # historical source snapshot. Only selected-month actuals change.
        snapshot.pop('source_evidence',None);snapshot.pop('groups',None);snapshot.pop('group_root',None)
        snapshot['ledgers']={r['guid']:dict(r) for r in db.execute('SELECT * FROM tally_ledgers WHERE company=? AND active=1',(company,))}
        c=db.execute('SELECT balance_date FROM tally_companies WHERE guid=?',(company,)).fetchone()
        snapshot.update(vouchers=vouchers,receipt_summary=summary,receipt_feed='party-ledger-v3',balance_to=c['balance_date'])
        connector.apply(db,row['run_id'],company,cfg,snapshot)
        detail='Tally data synced. App collections calculated: gross INR '+money_text(summary['gross_dealer_receipts'])+'; cheque returns INR '+money_text(summary['reversal_amount'])+'; net INR '+money_text(summary['dealer_receipts'])+'. Production/purchase approvals preserved: '+str(summary['approved_production_payments'])+'.'
    if state=='ready':
        if summary['vendor_count']:
            detail += f" Vendor payments excluded automatically: {summary['vendor_count']}."
        if summary.get('confirmed_unlinked_returns'):detail+=' Owner-confirmed returns without original receipt links: '+', '.join(map(str,summary['confirmed_unlinked_returns']))+'.'
        if summary.get('bank_adjustments'):detail+=' Bank adjustment excluded.'
        record_publication(db, row, scope, company, month)
        overview=__import__('b2b_collections').automatic(vouchers,month)
        detail+=' Outside-dealer incoming receipts INR '+money_text(overview['outside_network_receipts'])+'; Receipt Register incoming total INR '+money_text(overview['source_receipt_total'])+' (gross, before returns). Outside receipts are shown automatically, separate from dealer achievement.'
    db.execute('UPDATE collection_sources SET calculation_status=?,calculated_at=?,detail=? WHERE run_id=?',(state,now(),detail,row['run_id']))
    db.execute("UPDATE actual_refresh_stages SET status=?,finished=?,detail=? WHERE company=? AND module='collections' AND run_id=?",(state,now(),detail,company,row['run_id']))
    db.execute('UPDATE tally_runs SET status=?,detail=? WHERE id=?',('success' if state=='ready' else 'synced',detail,row['run_id']))
    connector.store.audit(db,user['id'],'app_collections_calculated',dict(company=company,month=month,source_run=row['run_id'],status=state,pending=pending))
    if state=='review' and pending and not b2b_review and len(exclusions)==pending and scope['from_date']==month+'-01':
        return dict(message=detail,calculation_status='provisional',
                    coverage=dict(excluded_payments=pending,vendor_payments=vendors,source_run=row['run_id'],
                                  excluded_paise=sum(r[-2] for r in exclusions),
                                  unlinked_bank_returns=sum(r[-1]=='unlinked_bank_return' for r in exclusions)))
    return dict(message=detail, calculation_status=state)


def calculate_saved(connector,user,data,locked=False):
    from tally_errors import ConnectorError
    from tally_payment_review import authorize
    authorize(connector,user)
    if getattr(connector,'startup_backup',False):raise ConnectorError('Wait for the local backup check to finish.')
    month=data.get('month')
    if set(data)!={'month'} or not isinstance(month,str) or not re.fullmatch(r'\d{4}-\d{2}',month):raise ConnectorError('Choose a valid saved month.')
    if not locked and not connector.lock.acquire(False):raise ConnectorError('Wait for the current sync or calculation to finish.')
    try:
        with connector.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            return calculate_in_transaction(connector, db, user, month)
    finally:
        if not locked:connector.lock.release()


def save_target(connector,user,data):
    from collection_planning import save_target as save
    return save(connector,user,data)


def daily_projection(db, cfg, result):
    # Keep the formal accounting view and the target closing path independent.
    source = result.get('collection_source')
    if not source or source['calculation_status'] != 'review' or result['planning']['state'] != 'open':
        return None
    row = db.execute('SELECT scope,payload FROM collection_sources WHERE company=? AND run_id=? AND month=?',
                     (cfg['verified_guid'],source['run_id'],result['month'])).fetchone()
    if not row:
        return None
    scope = json.loads(row['scope'])
    if (scope.get('verified_guid') != cfg['verified_guid'] or scope['dealer_group'] != cfg['dealer_group']
            or scope['from_date'] != result['month']+'-01' or scope['to_date'][:7] != result['month']
            or not cfg['from_date'] <= scope['from_date'] <= scope['to_date'] <= cfg['to_date']):
        return None
    snapshot = json.loads(row['payload'])
    if (snapshot.get('coverage_from'),snapshot.get('coverage_to')) != (scope['from_date'],scope['to_date']):
        return None
    evidence = snapshot['source_evidence']
    from tally_payment_review import effective_decisions
    from actual_refresh import newer_movement
    _, preview = calculate(evidence,scope)
    decisions = effective_decisions(db,cfg['verified_guid'],result['month'],preview['_payment_review_items'])
    scope['_payment_approvals'] = {key:item['decision'] for key,item in decisions.items()}
    del _, preview
    vouchers, summary = calculate(evidence,scope)
    if newer_movement(db,cfg['verified_guid'],cfg['dealer_group'],source['run_id'],vouchers):
        return None
    parties = daily_totals(result['dealers'],vouchers)
    from unplanned import split
    split(db,cfg['verified_guid'],parties,(dict(e,date=v['date']) for v in vouchers.values()
          if not v.get('inactive') and not any(v.get('source_flags',{}).values()) for e in v['rows']))
    projection = dict(parties=parties,through=scope['to_date'])
    if 'bank_hold' in result:
        from bank_hold import report as pending_bank
        projection['bank_hold']=pending_bank(vouchers,result['month'])
    if 'b2b_collection' in result:
        from b2b_collections import automatic
        report = automatic(vouchers,result['month'])
        report.update(status='daily',closed=False,coverage_from=scope['from_date'],coverage_to=scope['to_date'],
                      dealer_net=sum(p['net_collections'] for p in parties.values()))
        projection['outside'] = report
    return projection


def daily_totals(dealers,vouchers):
    totals = {d['guid']:dict(gross_receipts=0,returned_amount=0,net_collections=0,closing_balance=d['balance'])
              for d in dealers if d['active']}
    for voucher in vouchers.values():
        if voucher.get('inactive') or any(voucher.get('source_flags',{}).values()):
            continue
        for entry in voucher['rows']:
            party = totals.get(entry['ledger_guid'])
            if party is None:
                continue
            amount = entry['amount']
            if entry['category']=='receipt' and amount>0:
                party['gross_receipts'] += amount
            elif entry['category']=='reversal' and amount<0:
                party['returned_amount'] -= amount
            else:
                continue
            party['net_collections'] += amount
    return totals
