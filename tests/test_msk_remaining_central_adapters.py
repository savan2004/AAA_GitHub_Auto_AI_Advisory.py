"""Opt-in public consumer integration tests; synthetic fixture only."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock,patch
import pandas as pd
from msk_central_scan_adapter_v4 import ScanCentralGate
from msk_central_consumer_v4 import DailyConsumer,daily_keys
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_shadow_store_v4 import ShadowEvidenceStore,collect_batch
from overnight_index_sources import collect_completed_index_histories
from smart_chart_fast_scan import choose_auto_chart,ChartScanUnavailable
from stocks_buzz import analyze_stock
from test_msk_central_consumer_v4 import DAY,OBSERVED,IDENTITIES,URL,archive

class RemainingConsumerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=ShadowEvidenceStore(Path(tmp.name)/"shadow.sqlite")
        self.doc=OfficialDailyDocument(archive(),URL,session=DAY,observed_on=OBSERVED,
                   identities=IDENTITIES,series={"INFY":"EQ"})
        self.reader=DailyConsumer(self.store,identities=IDENTITIES,verify=self.doc.verify,
                                  completed_session=lambda d:d==DAY)
        self.gate=ScanCentralGate(self.reader,OBSERVED,"r1")
        self.frame=pd.DataFrame({"Open":1140.,"High":1160.,"Low":1130.,"Close":1151.3,
                     "Volume":10015114.},index=pd.bdate_range(end=DAY,periods=160))
    def seed(self):
        collect_batch(self.store,daily_keys("INFY",IDENTITIES["INFY"],DAY),
               revision="r1",as_of=OBSERVED,verify=self.doc.verify,resolve_missing=self.doc.resolve)
    def test_top5_accepts_only_matching_central_history(self):
        with patch("smart_chart_eod_recovery.ArchiveRecovery",return_value=lambda *a:None), \
             patch("smart_chart_eod_recovery.yahoo_host_history",return_value=None), \
             patch("overnight_index_sources._verified_full_history_alternate",return_value=None):
            args=dict(download=lambda **k:self.frame,central_gate=self.gate)
            self.assertEqual(collect_completed_index_histories(["INFY"],DAY,**args),{})
            self.seed()
            self.assertIn("INFY",collect_completed_index_histories(["INFY"],DAY,**args))
            bad=self.frame.copy()
            bad.loc[bad.index[-1],"Volume"]+=1
            self.assertEqual(collect_completed_index_histories(["INFY"],DAY,download=lambda **k:bad,central_gate=self.gate),{})
    def test_buzz_missing_or_mismatch_rejected_before_analysis(self):
        with patch("stocks_buzz.rsi_series",side_effect=AssertionError("unverified analysis")):
            self.assertIsNone(analyze_stock("INFY",self.frame,central_gate=self.gate,session=DAY))
            self.seed()
            bad=self.frame.copy()
            bad.loc[bad.index[-1],"Close"]+=1
            self.assertIsNone(analyze_stock("INFY",bad,central_gate=self.gate,session=DAY))
        self.assertTrue(self.gate.matches("stocks_buzz","INFY",self.frame,session=DAY))
        with patch.object(self.reader,"read",wraps=self.reader.read) as read:
            analyze_stock("INFY",self.frame,central_gate=self.gate,session=DAY)
            read.assert_called_once()
    def test_scanner_never_scores_unverified_candle(self):
        scorer=Mock(return_value={"sym":"INFY.NS","close":1151.3,"score":15})
        args=dict(download=lambda **k:self.frame,scorer=scorer,session_key=DAY,
                  central_gate=self.gate,scan_all=True)
        with self.assertRaises(ChartScanUnavailable):
            choose_auto_chart([("INFY.NS","INFY")],**args)
        scorer.assert_not_called()
        self.seed()
        winner,*_=choose_auto_chart([("INFY.NS","INFY")],**args)
        self.assertEqual(winner["sym"],"INFY.NS")
        self.assertEqual(scorer.call_count,1)
