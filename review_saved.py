"""Offline evidence review for the local operator. No server or Tally transport."""
import json
import sys
import re
from pathlib import Path
from contextlib import closing
from datetime import datetime
from collections import Counter

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT/'app'))
from local_backup import read_only
from compact_storage import decoded_row
from receipt_stream import Document
import financial_checks as checks
import seasonal_sales
import ageing_integration as age
import reconciliation_audit
import period_review


def receipts(db, cfg):
    args = (cfg['verified_guid'],cfg['dealer_group'],cfg['from_date'],cfg['to_date'])
    names = dict(db.execute('SELECT guid,name FROM tally_ledgers WHERE company=?',(args[0],)))
    versions = {}
    rows = db.execute("""SELECT r.guid,r.run,r.day,r.number,r.paise,l.ledger,l.paise,
        EXISTS(SELECT 1 FROM collection_sync_checkpoints h WHERE h.company=r.company
               AND h.root=r.root AND h.source_run=r.run)
        FROM sc16_receipts r LEFT JOIN sc16_lines l
        ON l.run=r.run AND l.guid=r.guid AND l.dealer=1
        WHERE r.company=? AND r.root=? AND r.day BETWEEN ? AND ?
        ORDER BY r.run,l.position""",args)
    for guid,run,date,num,amount,ledger,value,current in rows:
        pair = versions.setdefault(guid, {})
        if run != pair.get('first',{}).get('run',run) and not current:
            continue
        record = pair.setdefault('first' if 'first' not in pair or pair['first']['run']==run else 'current',
                                 dict(run=run,date=date,number=num,bank_paise=amount,dealers={}))
        if record['run'] != run:
            raise ValueError('Multiple active checkpoints for receipt')
        if ledger:
            legs=record['dealers']
            legs[ledger]=legs.get(ledger,0)+value
    changes=[]
    totals=Counter()
    for guid,pair in versions.items():
        if 'current' not in pair:
            continue
        first,last=pair['first'],pair['current']
        if all(first[k]==last[k] for k in ('date','dealers','bank_paise')):
            continue
        for item,sign in [(first,-1),(last,1)]:
            totals[item['date'][:7]] += sign*sum(item['dealers'].values())
            item['dealer_names']=[names.get(k,'Unavailable') for k in item['dealers']]
        changes.append(dict(guid=guid,**pair))
    return dict(changed_pairs=changes,paired_dealer_delta_paise=totals,
                basis='Earliest and checkpoint receipts in saved index, paired GUIDs only')


def return_candidates(db, cfg, voucher):
    from app_collections import leg
    pair = leg(voucher,-1)
    if not pair:
        return []
    party,bank,amount = pair
    rows = db.execute("""SELECT DISTINCT r.number,r.day
        FROM sc16_receipts r JOIN collection_sync_checkpoints h
          ON h.source_run=r.run AND h.company=r.company AND h.root=r.root
        JOIN sc16_lines p ON p.run=r.run AND p.guid=r.guid
        JOIN sc16_lines b ON b.run=r.run AND b.guid=r.guid
        WHERE r.company=? AND r.root=? AND r.day<=? AND r.paise=?
          AND p.ledger=? AND p.paise=? AND p.dealer=1
          AND b.ledger=? AND b.paise=? AND b.dealer=0
        ORDER BY r.day DESC""",(cfg['verified_guid'],cfg['dealer_group'],voucher['date'],
                               amount,party,amount,bank,-amount))
    return [dict(number=number,date=day) for number,day in rows]


def payments(db,cfg):
    results=[]
    for row in db.execute("""SELECT s.rowid AS id,s.run_id,s.month,s.scope FROM collection_sources s
        WHERE company=? AND month BETWEEN ? AND ? AND calculation_status='review'
        AND run_id=(SELECT max(run_id) FROM collection_sources WHERE company=s.company AND month=s.month)""",
        (cfg['verified_guid'],cfg['from_date'][:7],cfg['to_date'][:7])):
        scope=json.loads(row['scope'])
        if scope.get('dealer_group')!=cfg['dealer_group'] or scope.get('verified_guid')!=cfg['verified_guid']:
            continue
        pending=dict(db.execute('SELECT voucher,reason FROM dashboard_payment_exclusions WHERE source_run=? AND company=? AND root=?',
                                (row['run_id'],cfg['verified_guid'],cfg['dealer_group'])))
        if not pending:
            continue
        with db.blobopen('collection_sources','payload',row['id'],readonly=True) as blob:
            for guid,v in Document(blob).monthly_entries():
                if guid not in pending:
                    continue
                reason=pending.pop(guid)
                lines=v['entry_evidence']
                candidates = return_candidates(db,cfg,v) if reason=='unlinked_bank_return' else []
                results.append(dict(same_party_bank_amount_candidates=candidates,run=row['run_id'], number=v['number'], date=v['date'],
                    family=v['family'], amount_paise=v['cash_bank_net'],inactive=v.get('inactive'),
                    flags=v.get('source_flags'),old=reason,proposed=checks.outgoing(cfg['verified_guid'],v,reason),
                    warning_terms=re.findall('reject|dishonou?r|bounc|return|insufficient|revers|refund',v.get('narration') or '',re.I),
                    lines=[dict(dealer=x['dealer'],bank=x['cash_bank'],paise=x['amount'],
                                party=x['ledger_name'] if x['dealer'] else None) for x in lines]))
        if pending:
            raise ValueError('Missing excluded payment details')
    return results


def review(db):
    db.row_factory=decoded_row
    db.execute('PRAGMA query_only=ON')
    db.execute('BEGIN')
    cfg=json.loads(db.execute('SELECT value FROM tally_settings WHERE id=1').fetchone()[0])
    latest=db.execute("SELECT plan,status FROM shared_sync_jobs WHERE company=? ORDER BY id DESC LIMIT 1",
                      (cfg['verified_guid'],)).fetchone()
    if latest:
        plan=json.loads(latest[0])
        if plan.get('mode')=='latest' and plan['start']==cfg['from_date']:
            cfg['to_date']=plan['end']
    admin=dict(db.execute("SELECT * FROM users WHERE active=1 AND role='admin' AND must_change=0 LIMIT 1").fetchone())
    result=dict(start=cfg['from_date'],end=cfg['to_date'],
        review_cutoff_basis='Requested cutoff of latest job. Individual modules can have older verified sources; see consolidated evidence.',
        latest_job_status=latest[1] if latest else None)
    from whole_review import evidence, summarize
    evidence_before=evidence(db,cfg,ROOT.parent)
    def negative_dealers(report,totals):
        from decimal import Decimal
        negative={x['product']:x['name'] for x in totals['products'] if Decimal(x['net'])<0}
        return [dict(product=negative[row['product']],**dealer) for row in report['rows'] if row['product'] in negative
                for dealer in row['dealers'] if Decimal(dealer['net'])<0]
    def products():
        report=seasonal_sales.calculate(db,cfg,admin,cfg['from_date'],cfg['to_date'])
        result=dict(checks.products(report),suggestions=report['setup_suggestions'])
        result['july_27_kalyani_100g']=report.get('july_pack',[])
        result['negative_dealers']=negative_dealers(report,result)
        result['skipped_weight']=report.get('skipped_weight',{})
        result['packet_only_lines']=report.get('packet_only_lines',0)
        result['transfer_counts']=report['transfer_counts']
        result['transfer_checks']=report['transfer_checks']
        proposals=[s for s in report['setup_suggestions'] if (s['mode']=='packet' or s.get('single_bag')) and s['ready']]
        if proposals and report['source_id']:
            try:
                del report
                simulated=seasonal_sales.calculate(db,cfg,admin,cfg['from_date'],cfg['to_date'],preview_packets=proposals)
                result['unsaved_preview']=dict(checks.products(simulated),suggested_items=len(proposals),
                    unallocated_groups=simulated.get('unallocated_groups',[]),
                    ipt_review=[dict(number=v['number'],date=v['date'],reason=v['message'],ledgers=v['ledgers'],items=v['items'],narration=v['narration']) for v in simulated.get('issues',[]) if 'IPT' in v['message']],
                    basis='Illustrative totals including existing mappings. Negative product IDs are temporary. No mappings changed.')
                result['unsaved_preview']['negative_dealers']=negative_dealers(simulated,result['unsaved_preview'])
            except Exception as error:
                result['unsaved_preview']=dict(error=str(error))
        return result
    def ageing():
        from types import SimpleNamespace
        from contextlib import nullcontext
        # age.view opens its own read transaction.
        db.rollback()
        connector=SimpleNamespace(store=SimpleNamespace(db=lambda:nullcontext(db)),settings=lambda db:cfg)
        rows=age.view(connector,admin,dict(as_of=cfg['to_date'],report_start=cfg['from_date']),audit_only=True)['parties']
        report=reconciliation_audit.ageing(rows,cfg['from_date'],cfg['to_date'])
        ranked=[]
        for dealer in report['dealers']:
            if dealer.get('collection_basis')!='bounded':continue
            threshold=next((b for b in dealer['old_debt_bounds'] if b['over']==120),None)
            ranked.append(dict(name=dealer['name'],group=dealer['group'],
                spread_120_paise=threshold['maximum']-threshold['minimum'] if threshold else None,
                credit_paise=dealer.get('credit_paise'),undated_paise=dealer.get('other_undated_paise'),
                reason=(dealer.get('allocation_policy') or {}).get('reason'),issues=dealer['issues']))
        report['priority_review']=sorted(ranked,key=lambda r:r['spread_120_paise'] or 0,reverse=True)
        report['operational_thresholds']={}
        for days in (60,90,120,150,180):
            # The standard audit has no bill detail. Aggregate only available thresholds.
            values=[b for row in rows for b in row.get('old_debt_bounds',[]) if b['over']==days]
            if values:
                report['operational_thresholds'][days]=dict(covered=len(values),excluded=len(rows)-len(values),
                    minimum_paise=sum(x['minimum'] for x in values),maximum_paise=sum(x['maximum'] for x in values))
        report['issue_combinations']=Counter(' + '.join(sorted(d['issues'])) for d in report['dealers'])
        return report
    def decisions():
        from financial_checks import COMPANY,DECISIONS,confirmed_decision
        if cfg['verified_guid']!=COMPANY:return []
        results=[]
        for month in sorted({v[1][:7] for v in DECISIONS}):
            source=db.execute('SELECT rowid AS rid,scope,calculation_status FROM collection_sources WHERE company=? AND month=? ORDER BY run_id DESC LIMIT 1',(COMPANY,month)).fetchone()
            if not source or json.loads(source['scope'])['dealer_group']!=cfg['dealer_group']:
                results.append(dict(month=month,status='scope or source missing'));continue
            matches=[]
            with db.blobopen('collection_sources','payload',source['rid'],readonly=True) as blob:
                for guid,v in Document(blob).monthly_entries():
                    decision=confirmed_decision(COMPANY,v)
                    if decision:matches.append(dict(number=v['number'],purpose=decision,paise=v['cash_bank_net']))
            results.append(dict(month=month,status=source['calculation_status'],matches=matches,
                expected_numbers=[v[0] for v in DECISIONS if v[1][:7]==month]))
        return results
    from hq_review import compare
    for key,fn in [('storage_audit',lambda:__import__('storage_audit').compare(db,ROOT.parent,cfg['verified_guid'])),('october_10007',lambda:__import__('october_audit').compare(db,cfg)),('confirmed_vouchers',decisions),('hq_december',lambda:compare(db,cfg)),('payment_audit',lambda:reconciliation_audit.payments(db,cfg)),('payments',lambda:payments(db,cfg)),('receipts',lambda:receipts(db,cfg)),
                   ('full_months',lambda:period_review.compare(db,cfg)),('products',products),('ageing',ageing)]:
        print('Checking',key,flush=True)
        try:
            result[key]=fn()
        except Exception as error:
            result[key]=dict(error=str(error))
            print(key,'incomplete:',error)
    try:
        last=db.execute('SELECT max(id) FROM shared_sync_jobs WHERE company=?',(cfg['verified_guid'],)).fetchone()[0]
        result=dict(consolidated=summarize(result,evidence_before,last),**result)
    except Exception as error:
        result['consolidated']=dict(error=str(error),evidence=evidence_before)
    return result


if __name__=='__main__':
    with closing(read_only(ROOT.parent/'test_data_compact'/'review.sqlite3')) as db:
        report=review(db)
    output=ROOT / datetime.now().strftime('Offline_review_%Y%m%d_%H%M%S.json')
    with output.open('x',encoding='utf8') as file:
        json.dump(report,file,ensure_ascii=False,indent=2)
    print('Private review saved:',output)
    print('October review:',json.dumps(report.get('october_10007'),ensure_ascii=True)[:1600])
    if sys.platform=='win32':
        import subprocess
        subprocess.Popen(['explorer.exe','/select,',str(output)])
