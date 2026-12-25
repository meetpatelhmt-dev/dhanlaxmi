from check_groups import compare,json,sqlite3
import performance_cache as pc, app_collections as ac, tally_payment_review, actual_refresh, compact_storage
db=sqlite3.connect(':memory:')
db.row_factory=compact_storage.decoded_row
db.executescript(ac.SCHEMA+tally_payment_review.SCHEMA+actual_refresh.SCHEMA+"""
CREATE TABLE tally_settings(id,value);
CREATE TABLE tally_groups(company,name,parent,active);
CREATE TABLE tally_ledgers(company,guid,name,parent,balance,active,dealer);
CREATE TABLE sync_identity_rows(scope,guid,payload);
INSERT INTO tally_groups VALUES ('c','HQ','Surendranagar',1),('c','Surendranagar','Root',1),('c','Ballari','Root',1);
INSERT INTO tally_ledgers VALUES ('c','a','A','HQ',0,1,1),('c','b','B','Ballari',1,1,1);
""")
cfg=dict(verified_guid='c',dealer_group='Root',company='C',port=9000,from_date='2026-12-01',to_date='2026-12-15')
db.execute('INSERT INTO tally_settings VALUES(1,?)',(json.dumps(cfg),))
vs={}
for k,g,n in [('1','a',90500000),('2','a',30000000),('3','b',20000000)]:
    row=dict(ledger_guid=g,amount=n,cash_bank=False,dealer=True,ledger_name=g.upper())
    vs[k]=dict(guid=k,date='2026-12-10',number=k,kind='Receipt',family='receipt',rows=[row],cash_bank_net=-n,dealer_net=n,entry_evidence=[row,dict(ledger_guid='bank',cash_bank=True,amount=-n,dealer=False)])
snap=dict(coverage_from=cfg['from_date'],coverage_to=cfg['to_date'],source_evidence=dict(monthly=vs,histories={},money_entry_count=6,history_party_count=0))
db.execute("INSERT INTO collection_sources VALUES(2,'c','2026-12',?,?,'now','review',NULL,'')",(json.dumps(snap),json.dumps(cfg)))
old=ac.calculate(snap['source_evidence'],cfg)[0]['1']
actual_refresh.publish(db,'c','Root','2026-12',1,{'1':old})
db.execute('PRAGMA query_only=ON')
out={}
compare(db,out)
assert [out['groups'][g]['delta'] for g in ('Surendranagar','Ballari')]==[30000000,20000000],out
ds=[dict(r) for r in db.execute('SELECT * FROM tally_ledgers')]
nodes=[dict(name=n,id=i,parent=p,receipts=a) for n,i,p,a in [('Root',1,None,90500000),('Surendranagar',2,1,90500000),('HQ',3,2,90500000),('Ballari',4,1,0)]]
result=dict(month='2026-12',planning=dict(state='open'),dealers=ds,hierarchy=dict(nodes=nodes),collection_source=dict(run_id=2,calculation_status='review'))
result['daily_projection']=ac.daily_projection(db,cfg,result)
view=pc.project(result,'collections','summary')
assert [r['receipts'] for r in view['hierarchy']['nodes']]==[140500000,120500000,120500000,20000000]
assert nodes[-1]['receipts']==0
assert pc.project(result,'collections','dashboard')['dashboard']['actual']==140500000
print('PASS')
