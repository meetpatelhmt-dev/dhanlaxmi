import unittest,sys,sqlite3,json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import seasonal_sales as sales
from financial_checks import products

class Preview(unittest.TestCase):
 def test_read_only_preview(self):
    db=sqlite3.connect(':memory:')
    self.addCleanup(db.close)
    db.row_factory=sqlite3.Row
    db.executescript(sales.SCHEMA+"""
    CREATE TABLE users(id,active,role,must_change);
    INSERT INTO users VALUES(1,1,'admin',0);
    PRAGMA query_only=ON;
    """)
    dealers={'p':dict(name='Dealer')}
    ctx=(None,dealers,dealers,{'h':dict(name='HQ',complete=True,can_target=True)},{'p':'h'})
    v=dict(guid='a',number='1',date='2026-12-12',fingerprint='abc',party='Dealer',family='sale',
           deleted=False,cancelled=False,optional=False,postdated=False,narration='',
           ledgers=[dict(name='Dealer',amount='500')],
           items=[dict(name='Maize Hybrid 32D55 4kg',unit='pkt',printed='10 pkt',qty='10',actual='10')])
    source=dict(id=1,saved='now',payload=json.dumps(dict(vouchers={'a':v})))
    args=(db,dict(verified_guid='company'),dict(role='admin',id=1),'2026-04-01','2026-12-17')
    with patch.object(sales,'context',return_value=ctx),patch.object(sales,'latest',return_value=source):
        base=sales.calculate(*args)
        self.assertEqual(base['unmapped_count'],1)
        preview=products(sales.calculate(*args,preview_packets=base['setup_suggestions']))
        self.assertEqual(float(preview['products'][0]['net']),10)
        self.assertEqual(preview['dealer_hq_differences'],[])
        self.assertEqual(sales.calculate(*args)['unmapped_count'],1)
        self.assertEqual(db.execute('SELECT count(*) FROM season_products').fetchone()[0],0)
        v['items']=[dict(name='Wheat Res. 46D46 20kgs',unit='Bag',printed='100 Bag',qty='100',actual='100'),
                    dict(name='Gram Seeds',unit='kgs',printed='400 kgs',qty='400',actual='400'),
                    dict(name='Cotton Seeds Loose',unit='kgs',printed='30 kgs',qty='30',actual='30')]
        source['payload']=json.dumps(dict(vouchers={'a':v}))
        base=sales.calculate(*args)
        self.assertEqual(len(base['excluded_bulk']),2)
        self.assertEqual(base['unmapped_count'],1)
        self.assertEqual(base['setup_suggestions'][0]['factor'],'1')
        preview=products(sales.calculate(*args,preview_packets=base['setup_suggestions']))
        self.assertEqual(float(preview['products'][0]['net']),100)
        self.assertEqual(preview['issues'],0)
        v['items']=v['items'][1:]
        source['payload']=json.dumps(dict(vouchers={'a':v}))
        self.assertEqual(sales.calculate(*args)['issue_count'],0)
        self.assertFalse(sales.calculate(*args)['rows'])
