import json,sys,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from xml.etree import ElementTree as ET
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import voucher_ageing as v

class Recovery(unittest.TestCase):
    def test_unusable_proof_rebuilds_selected_dealer_only(self):
        old=dict(id=7,digest='old',start='2026-04-01',end='2026-04-30',
                 payload=json.dumps(dict(evidence=dict(source_version='unusable'))))
        cfg=dict(verified_guid='company-guid',company='COMPANY',dealer_group='Sundry Debtors',port=9000,from_date='2026-04-01',to_date='2026-04-30')
        party=dict(guid='company-guid-party',name='Dealer')
        kinds=[]
        def fetch(kind,*args):
            kinds.append(kind)
            return b'',None
        doc=ET.fromstring('<ENVELOPE><BODY><DATA><COLLECTION/><TALLYMESSAGE><LEDGER><ISBILLWISEON>Yes</ISBILLWISEON></LEDGER></TALLYMESSAGE></DATA></BODY></ENVELOPE>')
        with patch.object(v.inc,'baseline',return_value=(old,None)),patch.object(v.inc,'saved_periods',return_value=([],[])),patch.object(v,'document',return_value=doc),patch.object(v.inc,'index',return_value=[]),patch.object(v,'control',return_value=(0,0)),patch.object(v.age,'normalize'),patch.object(v.inc,'scope',return_value='scope'):
            periods,raw,proof=v.read(Mock(),cfg,party,[('2026-04-01','2026-04-30')],fetch,lambda:None)
        self.assertEqual(kinds,['index','ledger'])
        self.assertEqual(proof['baseline_id'],7)
        self.assertEqual(proof['baseline_digest'],'old')
        self.assertTrue(proof['rebuilt_unverified_baseline'])
        self.assertEqual((proof['reused_periods'],proof['refreshed_periods']),(0,1))
        self.assertEqual(periods[0]['closing'],0)
    def test_integrity_failure_never_reads(self):
        fetch=Mock()
        with patch.object(v.inc,'baseline',side_effect=v.ConnectorError('Ageing incremental baseline integrity failed; no read sent.')):
            with self.assertRaises(v.ConnectorError):
                v.read(Mock(),{}, {}, [('2026-04-01','2026-04-30')],fetch,lambda:None)
        fetch.assert_not_called()
