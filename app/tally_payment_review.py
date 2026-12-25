"""App-only, evidence-bound payment decisions. No Tally transport or financial writes."""
import json
import re
import sqlite3
from tally_errors import ConnectorError

SCHEMA='''
CREATE TABLE IF NOT EXISTS tally_payment_review_items(company TEXT,month TEXT,voucher_guid TEXT,fingerprint TEXT NOT NULL,evidence TEXT NOT NULL,run_id INTEGER NOT NULL,at TEXT NOT NULL,PRIMARY KEY(company,month,voucher_guid));
CREATE TABLE IF NOT EXISTS tally_payment_review_decisions(id INTEGER PRIMARY KEY,company TEXT NOT NULL,month TEXT NOT NULL,voucher_guid TEXT NOT NULL,fingerprint TEXT NOT NULL,decision TEXT NOT NULL,note TEXT NOT NULL,actor INTEGER NOT NULL,at TEXT NOT NULL);
'''


def decisions(db,company,month):
    out={}
    for r in db.execute('SELECT * FROM tally_payment_review_decisions WHERE company=? AND month=? ORDER BY id',(company,month)):
        out[r['fingerprint']]=dict(r)
    return out


def effective_decisions(db,company,month,items):
    """Reuse a decision across a coverage extension only with exact saved proof.

    Never infer from voucher number, party or amount. Latest explicit decision
    per GUID wins, including withdrawals and changed-evidence decisions.
    """
    history=decisions(db,company,month)
    latest={}
    for decision in sorted(history.values(),key=lambda d:d['id']):latest[decision['voucher_guid']]=decision
    resolved={};pending={}
    for item in items:
        prior=latest.get(item['voucher_guid'])
        if not prior:continue
        if prior['fingerprint']==item['fingerprint']:
            resolved[item['fingerprint']]=dict(prior);continue
        if prior['decision']!='production_purchase':continue
        current=item['evidence']
        if current.get('company')!=company or current.get('coverage_from','')[:7]!=month:continue
        pending[item['voucher_guid']]=(item,prior)
    if not pending:return resolved
    # A legacy fingerprint already commits to the COMPLETE original voucher.
    # Recompute it using the current full voucher and a retained old scope.
    # An exact SHA256 match proves equality without reading large old payloads.
    from tally_reversals import review_item
    for row in db.execute('SELECT run_id,scope FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 64',(company,month)):
        try:scope=json.loads(row['scope'])
        except (ValueError,TypeError):continue
        if scope.get('verified_guid')!=company:continue
        for guid,(item,prior) in list(pending.items()):
            current=item['evidence']
            if not (scope.get('dealer_group')==current['root']
                    and scope.get('from_date')==current['coverage_from']
                    and isinstance(scope.get('to_date'),str)
                    and scope['from_date']<=current['voucher']['date']<=scope['to_date']<=current['coverage_to']):continue
            candidate=review_item(current['voucher'],scope)
            if candidate['fingerprint']!=prior['fingerprint']:continue
            resolved[item['fingerprint']]=dict(prior,reused_from=prior['fingerprint'],proof_run=row['run_id'])
            del pending[guid]
        if not pending:break
    return resolved


def stage(db,run,company,month,items,at):
    db.execute('DELETE FROM tally_payment_review_items WHERE company=? AND month=?',(company,month))
    db.executemany('INSERT INTO tally_payment_review_items VALUES(?,?,?,?,?,?,?)',
        [(company,month,r['voucher_guid'],r['fingerprint'],json.dumps(r['evidence'],sort_keys=True),run,at) for r in items])


def view(db,company,month):
    staged=[dict(r) for r in db.execute('SELECT * FROM tally_payment_review_items WHERE company=? AND month=? ORDER BY voucher_guid',(company,month))]
    latest=effective_decisions(db,company,month,[dict(voucher_guid=r['voucher_guid'],fingerprint=r['fingerprint'],evidence=json.loads(r['evidence'])) for r in staged]);result=[]
    people={r['id']:r['name'] for r in db.execute('SELECT id,name FROM users')}
    for r in staged:
        d=latest.get(r['fingerprint']);e=json.loads(r['evidence']);v=e['voucher']
        cheque_return=bool(re.match(r'^\s*REJECT\s*:\s*\d+\s*:',v.get('narration',''),re.I))
        result.append(dict(voucher_guid=r['voucher_guid'],fingerprint=r['fingerprint'],voucher=v,exception_type='cheque_return_unresolved' if cheque_return else 'payment_purpose',
            coverage_from=e['coverage_from'],coverage_to=e['coverage_to'],
            debit_total=-sum(x['amount'] for x in v['entry_evidence'] if x['amount']<0),
            credit_total=sum(x['amount'] for x in v['entry_evidence'] if x['amount']>0),
            dealer_debits=-sum(x['amount'] for x in v['entry_evidence'] if x['dealer'] and x['amount']<0),
            decision=d['decision'] if d and not cheque_return else None,note=d['note'] if d else '',
            actor=people.get(d['actor'],'Former user') if d else None,at=d['at'] if d else None,
            approval_basis='Unchanged voucher verified against saved source '+str(d['proof_run']) if d and d.get('reused_from') else 'Exact evidence decision' if d else 'Review required'))
    return result


def authorize(connector,user):
    connector.guard(user)
    if user['role'] not in ('admin','accounts'):raise ConnectorError('Accounts or administrator required for payment review.')


def decide(connector,user,data):
    authorize(connector,user)
    if set(data)!={'month','voucher_guid','fingerprint','decision','note'}:raise ConnectorError('Exact payment review fields required.')
    return write_decisions(connector,user,data['month'],[dict(voucher_guid=data['voucher_guid'],fingerprint=data['fingerprint'])],data['decision'],data['note'])


def decide_batch(connector,user,data):
    authorize(connector,user)
    if set(data)!={'month','items','decision','note'}:raise ConnectorError('Exact batch review fields required.')
    return write_decisions(connector,user,data['month'],data['items'],data['decision'],data['note'])


def write_decisions(connector,user,month,items,decision,note):
    if not isinstance(month,str) or not re.fullmatch(r'\d{4}-\d{2}',month):raise ConnectorError('Choose a valid staged month.')
    if not isinstance(items,list) or not 1<=len(items)<=500:raise ConnectorError('Select between 1 and 500 staged payments.')
    if decision not in ('production_purchase','withdraw'):raise ConnectorError('Choose a supported review action.')
    if not isinstance(note,str) or len(note)>1000:raise ConnectorError('Enter the production/purchase reason or withdrawal reason (up to 1000 characters).')
    guids=set();fingerprints=set()
    for item in items:
        if not isinstance(item,dict) or set(item)!={'voucher_guid','fingerprint'}:raise ConnectorError('Exact voucher identity and evidence required for every selected payment.')
        guid=item['voucher_guid'];fp=item['fingerprint']
        if not isinstance(guid,str) or not guid or not isinstance(fp,str) or not re.fullmatch(r'[a-f0-9]{64}',fp):raise ConnectorError('Choose exact staged voucher identities and fingerprints.')
        if guid in guids or fp in fingerprints:raise ConnectorError('Duplicate payment selection; nothing recorded.')
        guids.add(guid);fingerprints.add(fp)
    if not connector.lock.acquire(False):raise ConnectorError('Wait for the current Tally operation to finish before reviewing.')
    try:
        from tally_connector import now
        import secrets
        with connector.store.db() as db:
            cfg=connector.ready(db);company=cfg['verified_guid'];latest=decisions(db,company,month)
            from collection_planning import ensure_open
            ensure_open(db,company,month)
            # Validate the ENTIRE selection before writing any decision. A stale
            # item or invalid scope rejects the batch without partial approvals.
            for item in items:
                row=db.execute('SELECT * FROM tally_payment_review_items WHERE company=? AND month=? AND voucher_guid=?',(company,month,item['voucher_guid'])).fetchone()
                if row is None or row['fingerprint']!=item['fingerprint']:raise ConnectorError('Selected payment evidence is no longer current; reload the review list. Nothing recorded.')
                e=json.loads(row['evidence'])
                if decision=='production_purchase' and re.match(r'^\s*REJECT\s*:\s*\d+\s*:',e['voucher'].get('narration',''),re.I):
                    raise ConnectorError('Cheque-return evidence cannot be classified as production. Its original receipt must be reconciled.')
                if e['company']!=company or e['root']!=cfg['dealer_group'] or not cfg['from_date']<=e['coverage_from']<=e['coverage_to']<=cfg['to_date']:
                    raise ConnectorError('Company/group/coverage changed; read this month again before reviewing. Nothing recorded.')
                old=latest.get(item['fingerprint'])
                if old and old['decision']==decision:raise ConnectorError('A selected payment already has that decision; reload the selection. Nothing recorded.')
            at=now();batch=secrets.token_hex(12)
            for item in items:
                guid=item['voucher_guid'];fp=item['fingerprint']
                db.execute('INSERT INTO tally_payment_review_decisions(company,month,voucher_guid,fingerprint,decision,note,actor,at) VALUES(?,?,?,?,?,?,?,?)',
                    (company,month,guid,fp,decision,note.strip(),user['id'],at))
                connector.store.audit(db,user['id'],'tally_payment_review_decision',dict(company=company,month=month,voucher_guid=guid,fingerprint=fp,decision=decision,note=note.strip(),batch=batch))
            db.execute("UPDATE collection_sources SET calculation_status='pending',detail='App payment review changed. Recalculate saved data to refresh collections.' WHERE company=? AND month=? AND run_id=(SELECT MAX(run_id) FROM collection_sources WHERE company=? AND month=?)",(company,month,company,month))
            if len(items)>1:connector.store.audit(db,user['id'],'tally_payment_review_batch',dict(company=company,month=month,count=len(items),decision=decision,batch=batch))
            cached=db.execute('SELECT 1 FROM collection_sources WHERE company=? AND month=?',(company,month)).fetchone()
        refresh='Recalculate saved data in the app to refresh collections without reading Tally again. Sync Tally when source transactions change.' if cached else 'Read this month again to save source data with this build before calculating collections.'
        return {'message':'Payment review recorded in the app for '+str(len(items))+' voucher(s). '+refresh,'reviewed':len(items)}
    except sqlite3.Error as error:
        raise ConnectorError('Payment review could not be saved; no decisions recorded.') from error
    finally:connector.lock.release()
