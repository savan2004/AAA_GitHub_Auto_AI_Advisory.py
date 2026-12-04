"""Actual Smart Chart individual history integration; synthetic fixture only."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
import pandas as pd
from msk_central_chart_adapter_v4 import SmartChartCentralGate
from msk_central_consumer_v4 import DailyConsumer,daily_keys
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_shadow_store_v4 import ShadowEvidenceStore,collect_batch
from smart_chart_eod_recovery import individual_chart_history
from test_msk_central_consumer_v4 import DAY,OBSERVED,IDENTITIES,URL,archive

class ChartCentralTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=ShadowEvidenceStore(Path(tmp.name)/"shadow.sqlite")
        self.doc=OfficialDailyDocument(archive(),URL,session=DAY,observed_on=OBSERVED,
                  identities=IDENTITIES,series={"INFY":"EQ"})
        self.reader=DailyConsumer(self.store,identities=IDENTITIES,
                  verify=self.doc.verify,completed_session=lambda d:d==DAY)
        self.gate=SmartChartCentralGate(self.reader,OBSERVED,"r1")
        dates=pd.bdate_range(end=DAY,periods=80)
        self.frame=pd.DataFrame({"Open":1140.,"High":1160.,"Low":1130.,
                    "Close":1151.3,"Volume":10015114.},index=dates)
    def seed(self):
        collect_batch(self.store,daily_keys("INFY",IDENTITIES["INFY"],DAY),
                      revision="r1",as_of=OBSERVED,verify=self.doc.verify,
                      resolve_missing=self.doc.resolve)
    def test_default_off_no_central_read(self):
        with patch.object(self.reader,"read",side_effect=AssertionError("unexpected read")) as read:
            result=individual_chart_history("INFY.NS",DAY,fetch=lambda s:self.frame)
            self.assertEqual(len(result),80)
            read.assert_not_called()
    def test_matching_primary_accepted(self):
        self.seed()
        alt=Mock(side_effect=AssertionError("unnecessary alternate"))
        result=individual_chart_history("INFY.NS",DAY,fetch=lambda s:self.frame,
                                      alternate=alt,central_gate=self.gate)
        self.assertEqual(len(result),80)
        alt.assert_not_called()
    def test_mismatch_requires_verified_alternate(self):
        self.seed()
        bad=self.frame.copy()
        bad.loc[bad.index[-1],"Close"]=1152.
        alt=Mock(return_value=self.frame)
        result=individual_chart_history("INFY.NS",DAY,fetch=lambda s:bad,
                                       alternate=alt,central_gate=self.gate)
        self.assertEqual(result.iloc[-1]["Close"],1151.3)
        alt.assert_called_once_with("INFY.NS")
        self.assertEqual(bad.iloc[-1]["Close"],1152.)
    def test_missing_and_mismatched_all_sources_withheld(self):
        self.assertIsNone(individual_chart_history("INFY.NS",DAY,fetch=lambda s:self.frame,
                                                 central_gate=self.gate))
        self.seed()
        bad=self.frame.copy()
        bad.loc[bad.index[-1],"Volume"]+=1
        self.assertIsNone(individual_chart_history("INFY.NS",DAY,fetch=lambda s:bad,
                         alternate=lambda s:bad,official=lambda s:bad,central_gate=self.gate))
    def test_recovery_still_requires_central_agreement(self):
        self.seed()
        old=self.frame.iloc[:-1]
        recover=Mock(return_value=self.frame)
        self.assertIsNotNone(individual_chart_history("INFY.NS",DAY,fetch=lambda s:old,
                            recovery=recover,central_gate=self.gate))
        recover.assert_called_once()
        self.assertIsNone(individual_chart_history("INFY.NS",DAY,fetch=lambda s:self.frame.iloc[-20:],
                            recovery=lambda s,f:None,central_gate=self.gate))
        self.assertIsNone(individual_chart_history("INFY.BO",DAY,fetch=lambda s:self.frame,
                            central_gate=self.gate))
