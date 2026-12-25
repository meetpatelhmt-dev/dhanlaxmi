import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import ageing_columns as columns


class OpeningTests(unittest.TestCase):
    def report(self,limit,credit=0,difference=0):
        evidence=dict(coverage_start='2026-04-01',opening_balance=100000)
        row=dict(as_of='2026-12-16',unapplied_credit=credit,unknown=61000,
                 outstanding=61000-credit,control=61000-credit,difference=difference,
                 status='review',bills=[
                     dict(id='opening',remaining=60000,days=None,bill_date=None),
                     dict(id='other',remaining=1000,days=None,bill_date=None)])
        return columns.project(evidence,row,columns.from_limits([limit]),'2026-04-01')

    def test_minimum_age(self):
        report=self.report(259)
        self.assertEqual(report['opening_min_days'],260)
        self.assertEqual(report['range_amounts'],[0,60000])
        self.assertEqual(report['opening_separate'],0)
        self.assertEqual(report['other_undated'],1000)
        self.assertIsNone(report['bills'][0]['bill_date'])

    def test_unresolved(self):
        for report in (self.report(260),self.report(120,credit=500),self.report(120,difference=None),
                       self.report(120,difference=1)):
            self.assertEqual(report['range_amounts'],[0,0])
            self.assertEqual(report['opening_separate'],60000)
