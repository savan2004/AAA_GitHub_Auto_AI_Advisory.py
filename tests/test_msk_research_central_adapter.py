"""Exercise actual research history entrypoint with synthetic fixtures only."""
import tempfile
import unittest
from pathlib import Path
from datetime import date
from decimal import Decimal
from unittest.mock import Mock,patch
from msk_central_consumer_v4 import DailyConsumer,daily_keys
from msk_central_evidence_v4 import Receipt,Resolution
from msk_central_shadow_store_v4 import ShadowEvidenceStore
from msk_central_research_adapter_v4 import ResearchCentralGate
from research_pdf_fresh_history import verified_pdf_history
from test_research_pdf_fresh_history import bars,SESSION

DAY=date.fromisoformat(SESSION)
SYMBOL="SBIN"
ISIN="INE062A01020"

class ResearchCentralTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=ShadowEvidenceStore(Path(tmp.name)/"shadow.sqlite")
        self.receipts={}
        self.reader=DailyConsumer(self.store,identities={SYMBOL:ISIN},
               verify=lambda r,k:self.receipts.get(k)==r,completed_session=lambda d:d==DAY)
        self.gate=ResearchCentralGate(self.reader,DAY,"r1")
        self.frame=bars()

    def seed(self):
        row=self.frame.iloc[-1]
        for key,col in zip(daily_keys(SYMBOL,ISIN,DAY),("Open","High","Low","Close","Volume")):
            receipt=Receipt(key,Decimal(str(row[col])),
                    "https://nsearchives.nseindia.com/content/fixture.csv","a"*64,DAY,"fixture-row")
            self.receipts[key]=receipt
            self.store.remember(key,"r1",Resolution("verified",(receipt,)),
                           as_of=DAY,verify=self.reader.verify)

    def test_default_off_no_central_access(self):
        with patch.object(self.reader,"read",side_effect=AssertionError("unexpected read")) as read:
            result=verified_pdf_history(SYMBOL,lambda s,p:self.frame,SESSION)
            self.assertEqual(len(result),245)
            read.assert_not_called()

    def test_primary_agreement_and_bounded_alternate(self):
        self.seed()
        alternate=Mock(return_value=self.frame)
        result=verified_pdf_history(SYMBOL,lambda s,p:self.frame,SESSION,alternate,central_gate=self.gate)
        self.assertEqual(len(result),245)
        alternate.assert_not_called()
        bad=self.frame.copy()
        bad.loc[bad.index[-1],"Close"]-=1
        result=verified_pdf_history(SYMBOL,lambda s,p:bad,SESSION,alternate,central_gate=self.gate)
        self.assertEqual(result.iloc[-1]["Close"],self.frame.iloc[-1]["Close"])
        alternate.assert_called_once_with(SYMBOL)

    def test_missing_or_conflicting_central_data_withholds(self):
        with self.assertRaisesRegex(ValueError,"withheld"):
            verified_pdf_history(SYMBOL,lambda s,p:self.frame,SESSION,
                                 lambda s:self.frame,central_gate=self.gate)
        self.seed()
        bad=self.frame.copy()
        bad.loc[bad.index[-1],"Volume"]+=1
        with self.assertRaisesRegex(ValueError,"withheld"):
            verified_pdf_history(SYMBOL,lambda s,p:bad,SESSION,
                                 lambda s:bad,central_gate=self.gate)

    def test_incremental_snapshot_cannot_bypass_gate(self):
        with patch.dict("os.environ",{"MSK_PUBLIC_HISTORY_PATH":"/unused-test-path"}), \
             patch("msk_public_incremental_history.refresh_public_history",return_value=self.frame), \
             patch("research_pdf_fresh_history._alternate_history",return_value=self.frame):
            with self.assertRaisesRegex(ValueError,"withheld"):
                verified_pdf_history(SYMBOL,lambda s,p:self.frame,SESSION,central_gate=self.gate)
            self.seed()
            base=Mock(side_effect=AssertionError("snapshot already verified"))
            self.assertEqual(len(verified_pdf_history(SYMBOL,base,SESSION,central_gate=self.gate)),245)
            base.assert_not_called()

    def test_existing_minimum_history_requirement_preserved(self):
        self.seed()
        short=self.frame.iloc[-60:]
        with self.assertRaisesRegex(ValueError,"withheld"):
            verified_pdf_history(SYMBOL,lambda s,p:short,SESSION,
                                 lambda s:short,central_gate=self.gate)
