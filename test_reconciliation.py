from pathlib import Path
import sys, json, sqlite3
sys.path.insert(0,str(Path(__file__).resolve().parent/'app'))
import reconciliation_audit as audit
import voucher_master_dependencies as proof
import tally_reports
from tally_errors import ConnectorError
cfg = dict(verified_guid='co',company='Company',dealer_group='Root',to_date='2026-12-15')
data=dict(meta={'company':'co'},end={'complete':'SCVM3'})
for tag in proof.LIMITS:
    data[tag]=[dict(guid='co-1',name='A',revision='1')]
    data[tag+'ids']=[dict(identity='co-1')]
assert proof.parse(data,cfg,2)['ledgers']['A']==['co-1',1]
headers,body=proof.request(cfg,tally_reports)
assert headers['tallyrequest']=='Export' and b'SCVM3' in body
data['ledgersids'][0]['identity']='co-2'
try:
    proof.parse(data,cfg,2)
except ConnectorError:
    pass
else:
    raise AssertionError('Mismatched census accepted')
db=sqlite3.connect(':memory:')
db.row_factory=sqlite3.Row
db.executescript("""CREATE TABLE collection_sources(run_id,scope,payload,calculation_status,company,month);
CREATE TABLE dashboard_payment_exclusions(company,root,month,source_run,voucher,amount,reason);
INSERT INTO dashboard_payment_exclusions VALUES('co','Root','2026-12',1,'v',300,'unclassified_outgoing');""")
v=dict(narration='NEFT 123456 seed purchase',entry_evidence=[],number='4',date='2026-12-10',cash_bank_net=300)
db.execute("INSERT INTO collection_sources VALUES(1,?,?,'review','co','2026-12')",(json.dumps(cfg),json.dumps(dict(source_evidence=dict(monthly={'v':v})))))
db.execute('PRAGMA query_only=ON')
result=audit.payments(db,cfg)
assert result['total_paise']==300 and '123456' not in str(result)
rows=[dict(guid='g',issues=['unknown_bill_dates'],unknown=100,current_balance_date='2026-12-15',current_balance=100,reconstructed_outstanding=100,coverage_start='2026-04-01')]
assert audit.ageing(rows,'2026-04-01','2026-12-15')['dealers'][0]['dated_balance_difference_paise']==0
print('Reconciliation tests passed')
