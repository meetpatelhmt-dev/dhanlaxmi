import json, sqlite3, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent/'app'))
import invoice_residuals as local, ageing_integration as age, company_changes as sync
import company_identity, ageing_incremental, compact_storage
cfg=dict(verified_guid='c',company='C',port=9000,dealer_group='root',from_date='2026-04-01',to_date='2026-12-16')
key=sync.scope_key(cfg)
db=sqlite3.connect(':memory:')
db.row_factory=compact_storage.decoded_row
db.executescript(age.SCHEMA+sync.SCHEMA+company_identity.SCHEMA+ageing_incremental.SCHEMA+"""
CREATE TABLE tally_ledgers(company,guid,name,active,dealer,balance);
CREATE TABLE tally_companies(guid,balance_date);
INSERT INTO tally_companies VALUES('c','2026-12-16');
INSERT INTO tally_ledgers VALUES('c','p','Dealer',1,1,100);
""")
periods=[dict(events=[])]
ev=dict(schema='SC-LEDGER-AGE-1',company='c',party='p',currency='INR',source_version=age.digest(periods),
        coverage_start=cfg['from_date'],coverage_end='2026-12-15',complete=False,opening_balance=100,
        opening_items=[dict(id='b',kind='debit',amount=100,bill_date='2026-03-31')],events=[],controls={})
payload=dict(evidence=ev)
digest=age.digest(payload)
db.execute("INSERT INTO debtor_ageing_sources VALUES(1,'c','root','p','2026-04-01','2026-12-15','now',1,?,?)",(digest,age.encoded(payload)))
proof=dict(company_marker=dict(masters=1),periods=periods,party_name='Dealer')
db.execute("""INSERT INTO ageing_incremental_checks(company,root,party,source_id,source_digest,at,full_verified_at,supported,payload,digest)
 VALUES('c','root','p',1,?,'now','now',1,?,?)""",(digest,age.encoded(proof),age.digest(proof)))
def run():
    db.execute("INSERT OR IGNORE INTO company_change_work VALUES(?,'ageing','p')",(key,))
    return local.reconcile_pending(db,cfg,key,dict(masters=1,vouchers=2),lambda:None)
assert run()=={'provisional_reuse':1}
assert db.execute('SELECT closing FROM ageing_carry').fetchone()[0] is None
source=dict(end='2026-12-15',digest=digest)
with patch.object(local,'calculate',side_effect=AssertionError('Financial replay')):
    for date,expected in [('2026-12-15',0),('2026-12-16',100)]:
        r=local.buckets(ev,source,source['end'],date,260,None)
        assert r['gross_range_amount']==expected and r['status']=='review'
db.execute('UPDATE tally_ledgers SET balance=200')
assert run()=={'balance_recheck':1}
db.execute('UPDATE tally_ledgers SET balance=100')
row=dict(guid='v',masterid=1,alterid=2,flags={},ledger_names=['Dealer'],date='20261216')
db.execute('INSERT INTO sync_identity_rows VALUES(?,?,?)',(key,'v',json.dumps(row)))
db.execute("INSERT INTO sync_identity_members VALUES(?,'Dealer','v')",(key,))
assert run()=={'voucher_changes':1}
print('Local ageing tests passed')
