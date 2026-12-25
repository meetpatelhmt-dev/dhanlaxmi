"""Offline regression tests for revision intake and durable module work."""
from contextlib import contextmanager
import copy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import company_changes as sync
import tally_reports
from tally_errors import ConnectorError
import voucher_master_dependencies as proof

COMPANY = 'company-guid'
DAY = '2026-12-09'
CFG = dict(verified_guid=COMPANY, company='Tally Company', port=9000,
           dealer_group='Sundry Debtors', from_date='2026-04-01', to_date=DAY)
KEY = sync.scope_key(CFG)
ROW = dict(guid=COMPANY+'-voucher', masterid=7, alterid=100, date='20261014',
           kind='Receipt', number='14', flags={k:'No' for k in sync.transport.FLAGS},
           ledger_names=['Bank', 'Dealer'], membership_issues=[])
PROOF = {'ledgers': {'Bank': [COMPANY+'-bank', 12], 'Dealer': [COMPANY+'-dealer', 13]},
         'types': {'Receipt': [COMPANY+'-receipt', 4]}}


class Store:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()


class CompanyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name)/'test.sqlite3')
        self.connector = Mock(store=self.store)
        with self.store.db() as db:
            db.executescript(sync.SCHEMA + sync.identity.SCHEMA + proof.SCHEMA + """
                CREATE TABLE collection_sources(company,month,run_id,calculation_status,scope);
                CREATE TABLE collection_sync_checkpoints(company,root,boundary);
                CREATE TABLE tally_ledgers(company,guid,name,active,dealer,balance);
                CREATE TABLE tally_companies(guid,balance_date);
                CREATE TABLE debtor_ageing_sources(company,root,party);
                CREATE TABLE ageing_carry(scope,party,vouchers,masters);
                CREATE TABLE directory_age_revisions(company,party,revision);
            """)
            db.execute('INSERT INTO company_change_intake VALUES(?,?,?,?)', (KEY,100,20,DAY))
            db.execute('INSERT INTO sync_identity_head VALUES(?,?,?,?)', (KEY,100,20,DAY))
            db.execute('INSERT INTO sync_identity_rows VALUES(?,?,?)', (KEY,ROW['guid'],json.dumps(ROW)))
            db.executemany('INSERT INTO sync_identity_members VALUES(?,?,?)',
                           [(KEY,n,ROW['guid']) for n in ROW['ledger_names']])
            db.execute('INSERT INTO age_master_history VALUES(?,?,?,?)', (KEY,20,COMPANY+'-dealer','13'))
            proof.save(db,KEY,20,PROOF)
        self.marker = self.mock(sync,'marker',return_value=(100,21))
        self.live = self.mock(proof,'collect',return_value=copy.deepcopy(PROOF))
        self.census = self.mock(sync,'resumable_census',return_value=({ROW['guid']:ROW},99,0))
        self.pages = self.mock(sync,'pages',return_value={})
        self.mock(sync,'route',return_value=set())
        self.age_reconcile = self.mock(sync.identity,'reconcile_ageing',return_value=1)

    def mock(self, owner, name, **kwargs):
        patcher = patch.object(owner,name,**kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def capture(self):
        return sync.capture(self.connector,CFG,lambda:None)['coverage']

    def state(self):
        with self.store.db() as db:
            return (
                tuple(db.execute('SELECT vouchers,masters FROM company_change_intake').fetchone()),
                {tuple(row) for row in db.execute('SELECT module,target FROM company_change_work')})

    def test_broad_master_change_reuses_voucher_lists_and_routes_other_modules(self):
        self.live.return_value['ledgers']['Dealer'][1] = 21
        self.live.return_value['ledgers']['New Dealer'] = [COMPANY+'-new',21]
        result = self.capture()
        self.census.assert_not_called()
        self.assertEqual(result['identity_requests'],0)
        self.assertEqual(result['master_dependency_status'],'verified_voucher_master_dependencies')
        boundary, work = self.state()
        self.assertEqual(boundary,(100,21))
        self.assertIn(('directory','all'),work)
        self.assertIn(('collections','2026-10'),work)
        self.assertIn(('stock','2026-10-01..2026-10-31'),work)
        self.age_reconcile.assert_called_once()
        with self.store.db() as db:
            self.assertIsNotNone(proof.saved(db,KEY,21))

    def test_rename_runs_census_and_rebuilds_membership(self):
        self.live.return_value['ledgers']['New Dealer'] = self.live.return_value['ledgers'].pop('Dealer')
        revised = dict(ROW,ledger_names=['Bank','New Dealer'])
        self.census.return_value = ({ROW['guid']:revised},99,0)
        self.assertEqual(self.capture()['identity_rebuild_reason'],'referenced_ledger_identity_changed')
        with self.store.db() as db:
            self.assertEqual(sync.identity.indexed_rows(db,KEY,'Dealer'),[])
            self.assertEqual(sync.identity.indexed_rows(db,KEY,'New Dealer'),[revised])

    def test_same_name_with_different_guid_runs_census(self):
        self.live.return_value['ledgers']['Dealer'][0] = COMPANY+'-replacement'
        self.assertEqual(self.capture()['identity_rebuild_reason'],'referenced_ledger_identity_changed')

    def test_voucher_type_edit_runs_census(self):
        self.live.return_value['types']['Receipt'][1] = 21
        self.assertEqual(self.capture()['identity_rebuild_reason'],'referenced_voucher_type_changed')

    def test_unavailable_report_uses_previous_safe_census(self):
        self.live.side_effect = ConnectorError('report invalid')
        self.assertEqual(self.capture()['identity_rebuild_reason'],'master_dependency_report_unavailable')
        self.census.assert_called_once()

    def test_missing_proof_can_be_seeded_at_unchanged_master_without_census(self):
        self.marker.return_value = (100,20)
        with self.store.db() as db:
            db.execute('DELETE FROM sync_voucher_master_proof')
        self.assertIsNone(self.capture()['identity_rebuild_reason'])
        self.census.assert_not_called()
        with self.store.db() as db:
            self.assertIsNotNone(proof.saved(db,KEY,20))

    def test_first_master_advance_with_no_baseline_runs_census_once(self):
        with self.store.db() as db:
            db.execute('DELETE FROM sync_voucher_master_proof')
        self.assertEqual(self.capture()['identity_rebuild_reason'],'master_dependency_baseline_missing')
        self.census.assert_called_once()
        with self.store.db() as db:
            self.assertIsNotNone(proof.saved(db,KEY,21))

    def test_unexplained_voucher_gap_reconciles_disappearance(self):
        self.marker.return_value = (101,21)
        self.census.return_value = ({},99,0)
        self.assertEqual(self.capture()['identity_rebuild_reason'],'unexplained_voucher_revision_gap')
        self.assertIn(('collections','2026-10'),self.state()[1])
        with self.store.db() as db:
            self.assertEqual(sync.identity.indexed_rows(db,KEY,'Dealer'),[])

    def test_in_run_voucher_gap_restarts_with_census(self):
        self.marker.side_effect = [(100,21),(100,21),(101,21), (101,21),(101,21),(101,21)]
        self.census.return_value = ({},99,0)
        self.assertEqual(self.capture()['identity_rebuild_reason'],
                         'unexplained_voucher_revision_during_verification')
        self.assertEqual(self.state()[0],(101,21))

    def test_backdated_voucher_move_routes_both_months(self):
        self.marker.return_value = (101,21)
        revised = dict(ROW, alterid=101, date='20260914')
        self.pages.return_value = {ROW['guid']:revised}
        self.assertIsNone(self.capture()['identity_rebuild_reason'])
        self.census.assert_not_called()
        self.assertTrue({('collections','2026-09'),('collections','2026-10')} <= self.state()[1])
        with self.store.db() as db:
            self.assertEqual(sync.identity.indexed_rows(db,KEY,'Dealer'),[revised])

    def test_explicit_voucher_deletion_keeps_previous_party_routing(self):
        self.marker.return_value = (101,21)
        deleted = dict(ROW, alterid=101, flags=dict(ROW['flags'],ISDELETED='Yes'))
        self.pages.return_value = {ROW['guid']:deleted}
        result = self.capture()
        self.census.assert_not_called()
        self.assertEqual(result['deleted_voucher_guids'],[ROW['guid']])
        with self.store.db() as db:
            self.assertEqual(sync.identity.indexed_rows(db,KEY,'Dealer'),[])
        self.assertIn(('collections','2026-10'),self.state()[1])

    def test_master_changes_during_capture_keep_saved_boundary_and_work(self):
        self.marker.side_effect = [(100,21),(100,22)]
        with self.assertRaises(sync.MasterChanged):
            self.capture()
        self.assertEqual(self.state(),((100,20),set()))

    def test_master_changes_at_final_check_keep_saved_boundary(self):
        self.marker.side_effect = [(100,21),(100,21),(100,21),(100,22)]
        with self.assertRaises(sync.MasterChanged):
            self.capture()
        self.assertEqual(self.state(),((100,20),set()))

    def test_conflict_keeps_only_affected_dealer(self):
        self.marker.return_value = (100,20)
        with self.store.db() as db:
            for target in ('a','b'):
                db.execute("INSERT INTO tally_ledgers VALUES(?,?,?,1,1,0)",(COMPANY,target,target))
                db.execute("INSERT INTO company_change_work VALUES(?,'ageing',?)",(KEY,target))
        self.mock(sync.ageing,'start',side_effect=[ConnectorError('Ageing: bill identity changed across periods. Conflict'),{'verified_revision':[100,20]}])
        sync.process(self.connector,{'id':1},CFG,lambda label,fn,export=True:fn(),lambda:None)
        self.assertEqual(self.state()[1],{('ageing','a')})

    def test_bad_encoding_continues_queue(self):
        self.marker.return_value = (100,20)
        with self.store.db() as db:
            for target in ('a','b'):
                db.execute("INSERT INTO tally_ledgers VALUES(?,?,?,1,1,0)",(COMPANY,target,target))
                db.execute("INSERT INTO company_change_work VALUES(?,'ageing',?)",(KEY,target))
        self.mock(sync.ageing,'start',side_effect=[ConnectorError('Ageing source: unsupported response encoding. Original export retained.'),{'verified_revision':[100,20]}])
        sync.process(self.connector,{'id':1},CFG,lambda label,fn,export=True:fn(),lambda:None)
        self.assertEqual(self.state()[1],{('ageing','a')})

    def test_connection_reset_retries_saved_boundary(self):
        self.connector.cooldown_until = 0
        error = ConnectorError('read interrupted')
        error.__cause__ = ConnectionResetError()
        run = self.mock(sync,'process_boundary',side_effect=[error,None])
        self.mock(sync.time,'monotonic',side_effect=[0,5])
        sync.process(self.connector,{},CFG,lambda label,fn,export=True:fn(),lambda:None)
        self.assertEqual(run.call_count,2)

    def test_later_changes_bounded(self):
        run=self.mock(sync,'process_boundary',side_effect=sync.LaterVouchers('advanced'))
        with self.assertRaises(sync.PendingChanges):
            sync.process(self.connector,{},CFG,lambda *args,**kw:None,lambda:None)
        self.assertEqual(run.call_count,2)

    def test_directory_cache_scope(self):
        import sync_diagnostics as diag, raw_staging as raw
        trace=diag.Trace()
        self.addCleanup(diag.ACTIVE.reset,diag.ACTIVE.set(trace))
        with self.store.db() as db:
            db.executescript(raw.SCHEMA)
        self.mock(raw,'refs',return_value='base')
        import actual_refresh
        self.mock(actual_refresh,'validate_scope')
        live=Mock(return_value=b'verified')
        for revision in (100,100,101):
            session=raw.Session(self.connector,{'id':1},'inventory',CFG,{'voucher_merge':True},revision)
            try:
                session.boundary=(revision,20)
                reader=tally_reports.Reader(CFG)
                def read(guid):
                    token=session.nonce(4)
                    return session.exchange('json:Dealers',9000,{},token.encode(),100,live)
                reader._verified_directory=read
                self.assertEqual(reader.masters(COMPANY),b'verified')
            finally:
                session.close()
        self.assertEqual(live.call_count,2)
        self.assertEqual(trace.directory_hits,1)

    def test_receipt_shift(self):
        import sync_review,actual_refresh
        with self.store.db() as db:
            db.executescript("""
                ALTER TABLE collection_sync_checkpoints ADD source_run INTEGER;
                ALTER TABLE collection_sources ADD payload;
                CREATE TABLE collection_publications(source_run,source_sha256,scope_sha256);
                CREATE TABLE performance_results(saved_at);
            """)
            scope=json.dumps(CFG)
            for n in (1,2):
                receipt=dict(family='receipt',date='2026-10-14',number='7',cash_bank_net=-20000000,
                    alter_id='1',rows=[1] if n==1 else [],entry_evidence=[dict(ledger_guid='g',dealer=n==1,amount=20000000)])
                data=json.dumps(dict(source_evidence=dict(monthly={'v':receipt})))
                db.execute("INSERT INTO collection_sources(run_id,company,month,scope,payload) VALUES(?,?,'2026-10',?,?)",(n,COMPANY,scope,data))
                db.execute('INSERT INTO collection_publications VALUES(?,?,?)',(n,actual_refresh.digest(data),actual_refresh.digest(scope)))
            db.execute('INSERT INTO collection_sync_checkpoints VALUES(?,?,NULL,2)',(COMPANY,CFG['dealer_group']))
        for _ in range(2):
            result=sync_review.audit(self.connector,CFG,lambda:None)
            self.assertEqual(result['coverage']['count'],1)
            self.assertEqual(result['coverage']['changes'][0]['after'],'Outside')

    def test_stock_resume(self):
        import seasonal_sales
        self.marker.return_value = (100, 20)
        self.connector.cooldown_until = 0
        with self.store.db() as db:
            for target in ['2026-11-01..2026-11-30', '2026-11-08..2026-11-25', '2026-11-29']:
                db.execute("INSERT INTO company_change_work VALUES(?, 'stock', ?)", (KEY,target))
        season = self.mock(seasonal_sales, 'start_read', side_effect=[{},ConnectorError('interrupted'),{},{}])
        def run():
            sync.process(self.connector, {'id':1}, CFG, lambda label,fn,export=True:fn(), lambda:None)
        with self.assertRaises(ConnectorError):
            run()
        self.assertEqual(self.state()[1], {('stock','2026-11-15..2026-11-28'),('stock','2026-11-29..2026-11-30')})
        run()
        self.assertFalse(self.state()[1])
        self.assertEqual([c.args[2]['start'] for c in season.call_args_list],
                         ['2026-11-01','2026-11-15','2026-11-15','2026-11-29'])
        self.census.assert_not_called()
        self.connector.sync.assert_not_called()

    def test_pending_modules_are_acknowledged_independently(self):
        import seasonal_sales
        self.marker.return_value = (100,20)
        with self.store.db() as db:
            db.execute('INSERT INTO tally_ledgers VALUES(?,?,?,1,1,0)', (COMPANY,COMPANY+'-dealer','Dealer'))
            db.executemany('INSERT INTO company_change_work VALUES(?,?,?)',[
                (KEY,'collections','2026-10'),(KEY,'stock',DAY),(KEY,'ageing',COMPANY+'-dealer')])
        self.connector.sync.return_value = dict(calculation_status='review')
        season = self.mock(seasonal_sales,'start_read',return_value={})
        age = self.mock(sync.ageing,'start',return_value={})
        def stage(label, fn, export=True):
            return fn()
        sync.process(self.connector,{'id':1},CFG,stage,lambda:None)
        self.connector.sync.assert_called_once()
        season.assert_called_once()
        age.assert_called_once()
        self.assertEqual(self.state()[1],{('collection_review','2026-10')})

    def test_sync_retries_from_saved_identity_when_master_changes_in_module_work(self):
        import seasonal_sales
        self.marker.return_value = (100,20)
        with self.store.db() as db:
            db.execute('INSERT INTO company_change_work VALUES(?,?,?)',(KEY,'collections','2026-10'))
        def source_read(*args,**kwargs):
            self.marker.return_value = (100,21)
            return {'calculation_status':'ready'}
        self.connector.sync.side_effect = source_read
        self.mock(seasonal_sales,'start_read',return_value={})
        stages = []
        def stage(label, fn, export=True):
            stages.append(label)
            return fn()
        sync.process(self.connector,{'id':1},CFG,stage,lambda:None)
        self.assertIn('Master revision retry',stages)
        self.census.assert_not_called()
        self.assertEqual(self.state(),((100,21),set()))

    def test_mid_queue_master_change_keeps_unread_tasks(self):
        self.marker.return_value = (100,20)
        with self.store.db() as db:
            db.executemany('INSERT INTO company_change_work VALUES(?,?,?)',
                           [(KEY,'collections','2026-10'),(KEY,'stock',DAY)])
        def collection_read(*args,**kwargs):
            self.marker.return_value = (100,21)
            return {'calculation_status':'ready'}
        self.connector.sync.side_effect = collection_read
        def stage(label, fn, export=True):
            return fn()
        with self.assertRaises(sync.MasterChanged):
            sync.process_boundary(self.connector,{'id':1},CFG,stage,lambda:None)
        self.assertEqual(self.state()[1],{('collections','2026-10'),('stock',DAY)})


class AutomationTests(unittest.TestCase):
    def test_legacy_space_in_guid_report(self):
        import ageing_export_transport as wire
        import voucher_ageing as reader
        name = 'Patil Agro Traders, \u00a0ijeri'
        data = b'<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><BODY><DATA><COLLECTION><LEDGER NAME="Patil Agro Traders, \xa0ijeri"><GUID>p</GUID><OPENINGBALANCE>-10</OPENINGBALANCE><CLOSINGBALANCE TYPE="Amount">-11</CLOSINGBALANCE></LEDGER></COLLECTION></DATA></BODY></ENVELOPE>'
        repaired = wire.ageing_xml_bytes(data)
        self.assertEqual(reader.exact_ledger(repaired,'p',name)[0],(1000,1100))
        with self.assertRaises(ConnectorError):
            reader.exact_ledger(repaired,'q',name)
        valid = 'ગુજરાતી \u00a0'.encode()
        self.assertEqual(wire.ageing_xml_bytes(valid),valid)
        self.assertEqual(wire.ageing_xml_bytes(valid+b'\xa0'),valid+b'\xc2\xa0')

    def test_invalid_encoding_isolated(self):
        import ageing_export_transport as wire
        with self.assertRaisesRegex(ConnectorError,'unsupported response encoding'):
            wire.ageing_xml_bytes(b'\xff\xa0')

    def test_guid_lookup(self):
        import voucher_ageing as reader
        pid='1ce5c26c-322d-475d-a0e6-3c5346324003-000004c2'
        request=reader.guid_request('Sample',pid,'2026-04-01','2026-04-30')
        self.assertEqual(ET.fromstring(request).findtext('./HEADER/TALLYREQUEST'),'Export')
        reply=f'<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><BODY><DATA><COLLECTION><LEDGER NAME="A B"><GUID>{pid}</GUID><OPENINGBALANCE>-10</OPENINGBALANCE><CLOSINGBALANCE TYPE="Amount">-11</CLOSINGBALANCE></LEDGER></COLLECTION></DATA></BODY></ENVELOPE>'.encode()
        self.assertEqual(reader.exact_ledger(reply,pid,'A\u00a0B')[0],(1000,1100))
        with self.assertRaises(ConnectorError):
            reader.exact_ledger(reply,pid[:-1]+'3','A B')
        with self.assertRaises(ConnectorError):
            reader.exact_ledger(reply,pid,'A C')

    def test_bill_conflict(self):
        import ageing_integration as age
        events=[dict(date='2026-04-0'+str(n),master_id=str(n),allocations=[
            dict(id='9',name='bill'+str(n),date='2026-04-0'+str(n),kind='New Ref')]) for n in (1,2)]
        self.assertEqual(age.distinct_bill_origins([dict(events=events)]),{'9'})
        events[1]['allocations'][0]['kind']='Agst Ref'
        self.assertFalse(age.distinct_bill_origins([dict(events=events)]))

    def test_exclusion(self):
        import app_collections as app, actual_refresh, tempfile
        import app as server
        with tempfile.TemporaryDirectory() as folder:
            srv=server.make_server('127.0.0.1',0,folder,collections_checkpoint_trial=True)
            try:
                conn=srv.store.connector
                scope=dict(CFG,from_date='2026-10-01',to_date='2026-10-31')
                voucher=dict(guid='p',family='payment',date='2026-10-05',cash_bank_net=500,dealer_net=-500,
                    rows=[dict(ledger_guid='a',amount=-500)],entry_evidence=[],narration='REJECT:123:returned')
                evidence=dict(monthly={'p':voucher},histories={},money_entry_count=2,history_party_count=0)
                data=dict(source_evidence=evidence,coverage_from=scope['from_date'],coverage_to=scope['to_date'])
                with conn.store.db() as db, patch.object(actual_refresh,'authority'), patch.object(conn,'settings',return_value=CFG):
                    db.execute("INSERT INTO collection_sources VALUES(1,?,'2026-10',?,?,'now','review',NULL,'')",(COMPANY,json.dumps(data),json.dumps(scope)))
                    for _ in range(2):
                        outcome=app.calculate_in_transaction(conn,db,{'role':'admin','id':1},'2026-10')
                        self.assertEqual(outcome['calculation_status'],'provisional')
                        self.assertEqual(outcome['coverage']['unlinked_bank_returns'],1)
                    self.assertEqual(db.execute('SELECT count(*) FROM dashboard_payment_exclusions').fetchone()[0],1)
                    self.assertEqual(db.execute('SELECT count(*) FROM collection_sync_checkpoints').fetchone()[0],0)
            finally:
                srv.server_close()


class DashboardTests(unittest.TestCase):
    def test_scoped_dashboard(self):
        import app_collections, performance_cache
        dealers=[dict(guid='a',balance=400,active=True)]
        rows=[dict(ledger_guid=k,category=c,amount=n) for k,c,n in [
            ('a','receipt',900),('a','reversal',-200),('a','refund',-300),('b','receipt',500)]]
        totals=app_collections.daily_totals(dealers,{'v':dict(rows=rows),'cancelled':dict(rows=rows,inactive=True)})
        self.assertEqual(set(totals),{'a'})
        self.assertEqual(totals['a']['net_collections'],700)
        result=dict(month='2026-12',dealers=dealers,planning={'state':'open','can_close':True},
                    achievement_ready=False,collection_targets={'a':1000},party_collections={},
                    daily_projection=dict(parties=totals,through='2026-12-15'))
        view=performance_cache.project(result,'collections','dashboard')
        self.assertEqual(view['dashboard']['planned_actual'],700)
        self.assertTrue(view['achievement_ready'])
        self.assertFalse(result['achievement_ready'])
        self.assertFalse(performance_cache.project(result,'collections','summary')['planning']['can_close'])

    def test_closed_month(self):
        import app_collections
        self.assertIsNone(app_collections.daily_projection(None,{},dict(
            collection_source={'calculation_status':'review'},planning={'state':'closed'})))


class ContractTests(unittest.TestCase):
    def data(self):
        return dict(meta=dict(company=COMPANY,ledgers='2',types='1'),
                    end=dict(complete='SCVM1'), **{
                        k:[dict(name=n,guid=g,revision=str(r)) for n,(g,r) in rows.items()]
                        for k,rows in PROOF.items()})

    @patch.object(tally_reports, 'PAUSE_SECONDS', 0)
    def test_dense_inventory(self):
        import financial_delta as delta
        import seasonal_tally as stock
        from datetime import date, timedelta
        for days in [14, 14, 2]:
            reader = tally_reports.Reader(CFG)
            reader.request_count = 20
            def fetch(kind, scope):
                reader.make_request(kind, scope)
                return scope
            reader.fetch = fetch
            start = date(2026,11,1)
            end = start + timedelta(days=days-1)
            scope = dict(CFG, from_date=str(start), to_date=str(end))
            def rows(span):
                return {str(i):(i,i,str(start+timedelta(days=i-1))) for i in range(1,days+1)
                        if span['from_date'] <= str(start+timedelta(days=i-1)) <= span['to_date']}
            def index(reader, kind, span):
                fetch(kind, span)
                return rows(span)
            with patch.object(delta,'index',side_effect=index), patch.object(stock,'census',
                    side_effect=lambda span,*args,**kw: {'vouchers':rows(span)}), patch.object(
                    stock,'line_counts',return_value={}), patch.object(stock,'parse',
                    side_effect=lambda span,*args:{k:{'alterid':v[0]} for k,v in rows(span).items()}):
                records, count = delta.stock(reader,scope,{},weekly_index=True,compact_index=True)
                self.assertEqual(count, days)
                self.assertLess(reader.request_count,100)
                before = reader.request_count
                self.assertEqual(delta.stock(reader,scope,records,weekly_index=True,compact_index=True)[1],0)
                self.assertEqual(reader.request_count-before,2*len(stock.week_chunks(str(start),str(end))))

    def test_revision_hints_cover_gaps(self):
        identity = sync.identity
        rows = [dict(ROW, guid=COMPANY+'-'+str(i), masterid=i, alterid=i)
                for i in range(1,156) if i != 34]
        def reply(raw, low, high, **kw):
            return [r for r in rows if low < r['alterid'] <= high][:51]
        with patch.object(identity,'exchange',return_value=b''), patch.object(identity.wire,'delta',side_effect=reply):
            result, count = identity.census(dict(CFG,from_date='2026-10-14',to_date='2026-10-14'),
                                             155,lambda:None,range(1,100))
        self.assertEqual(set(result),{r['guid'] for r in rows})
        self.assertGreater(count,3)

    def test_reconnect(self):
        import sync_diagnostics as diagnostics
        trace = diagnostics.Trace()
        token = diagnostics.ACTIVE.set(trace)
        self.addCleanup(diagnostics.ACTIVE.reset,token)
        conn = Mock()
        with patch.object(diagnostics.time,'sleep'):
            conn.connect.side_effect = [ConnectionRefusedError(),TimeoutError(),None]
            diagnostics.connect(conn)
            self.assertEqual(trace.connection_retries,2)
            conn.connect.side_effect = ConnectionRefusedError()
            for _ in range(3):
                with self.assertRaises(ConnectionRefusedError):
                    diagnostics.connect(conn)
            self.assertEqual(trace.connection_retries,6)
            conn.request.assert_not_called()

    def test_export_only_and_parsing(self):
        headers, raw = tally_reports.build_request('VoucherMasterDependencies',CFG)
        self.assertEqual(headers['tallyrequest'],'Export')
        doc = json.loads(raw.decode('utf-8-sig'))
        types = {a['Type'] for d in doc['tdlmessage'][0]['definitions']
                 if d['metadata']['type']=='Collection' for a in d['attributes'] if 'Type' in a}
        self.assertEqual(types,{'Ledger','VoucherType'})
        self.assertEqual(proof.parse(self.data(),CFG,40),PROOF)
        self.assertEqual(ET.fromstring(sync.transport.delta_request(CFG,100,101)[1]).findtext('./HEADER/TALLYREQUEST'),'Export')

    def test_grouped_counts_reject_truncation(self):
        data = self.data()
        data['meta'] = [{'company': COMPANY}]
        data['end'] = [{'complete': 'SCVM2'}]
        data['ledgerscount'] = [{'count': '2'}]
        data['typescount'] = [{'count': '1'}]
        self.assertEqual(proof.parse(data,CFG,40),PROOF)
        data['ledgers'].pop()
        with self.assertRaisesRegex(ConnectorError,'count mismatch'):
            proof.parse(data,CFG,40)

    def test_bounded_native_reader_passes_verified_report(self):
        raw = json.dumps({'status':'1','data':self.data()}).encode()
        with patch.object(tally_reports.Reader,'_fetch_raw',return_value=raw) as exchange:
            self.assertEqual(proof.collect(CFG,40),PROOF)
        kind, headers, _, limit = exchange.call_args.args
        self.assertEqual((kind,headers['tallyrequest'],limit),
                         ('VoucherMasterDependencies','Export',8*1024*1024))

    def test_bad_footer_truncation_duplicate_wrong_company_or_future_revision(self):
        for alter in (
            lambda d: d.pop('end'),
            lambda d: d['ledgers'].pop(),
            lambda d: d['ledgers'][0].update(name='dealer'),
            lambda d: d['meta'].update(company='Another'),
            lambda d: d['types'][0].update(revision='41'),
        ):
            with self.subTest(alter=alter):
                doc = self.data()
                alter(doc)
                with self.assertRaises(ConnectorError):
                    proof.parse(doc,CFG,40)


if __name__ == '__main__':
    unittest.main()
