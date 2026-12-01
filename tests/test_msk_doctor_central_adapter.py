"""Actual Doctor market_data boundary using synthetic prices only."""
import unittest
import tempfile
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
import pandas as pd
from market_data import crosscheck_doctor_current_frames
from portfolio_doctor_live import IST
from msk_central_consumer_v4 import DailyConsumer,daily_keys
from msk_central_doctor_adapter_v4 import DoctorCentralGate
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_shadow_store_v4 import ShadowEvidenceStore,collect_batch
from test_msk_central_consumer_v4 import DAY,OBSERVED,IDENTITIES,URL,archive

NOW=datetime(2026,11,30,12,0,tzinfo=IST)

class DoctorCentralTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=ShadowEvidenceStore(Path(tmp.name)/"shadow.sqlite")
        self.doc=OfficialDailyDocument(archive(),URL,session=DAY,observed_on=OBSERVED,
                 identities=IDENTITIES,series={"INFY":"EQ"})
        self.reader=DailyConsumer(self.store,identities=IDENTITIES,
                verify=self.doc.verify,completed_session=lambda d:d==DAY)
        self.gate=DoctorCentralGate(self.reader,OBSERVED,"r1")
        self.frame=pd.DataFrame({"Open":[1140.],"High":[1160.],"Low":[1130.],
                     "Close":[1151.3],"Volume":[10015114.]},index=pd.DatetimeIndex([DAY]))
        self.frames={"INFY":self.frame}

    def seed(self):
        collect_batch(self.store,daily_keys("INFY",IDENTITIES["INFY"],DAY),
           revision="r1",as_of=OBSERVED,verify=self.doc.verify,resolve_missing=self.doc.resolve)

    def check(self,legacy,gate):
        with patch("portfolio_doctor_bhavcopy.crosscheck_completed_doctor_frames",return_value=legacy):
            return crosscheck_doctor_current_frames(self.frames,["INFY"],now=NOW,central_gate=gate)

    def test_disabled_does_not_touch_central_store(self):
        with patch.object(self.reader,"read",side_effect=AssertionError("must not read")) as read:
            self.assertEqual(self.check(({"INFY"},{},{}),None),({"INFY"},{},{}))
            read.assert_not_called()

    def test_exact_central_agreement_and_missing_evidence(self):
        self.assertEqual(self.check(({"INFY"},{},{}),self.gate),(set(),{},{"INFY":(None,None)}))
        self.seed()
        self.assertEqual(self.check(({"INFY"},{},{}),self.gate),({"INFY"},{},{}))

    def test_conflict_never_overwrites_legacy_or_source_frame(self):
        self.seed()
        self.frame.loc[self.frame.index[-1],"Close"]=1152.
        self.assertEqual(self.check(({"INFY"},{},{}),self.gate),(set(),{},{"INFY":(None,None)}))
        self.assertEqual(self.frame.iloc[-1]["Close"],1152.)
        legacy=(set(),{},{"INFY":({"Close":100},{"Close":101})})
        self.assertEqual(self.check(legacy,self.gate),legacy)
        self.assertEqual(self.check((set(),{},{}),self.gate),(set(),{},{}))

    def test_repaired_history_is_checked_not_rejected_original(self):
        self.seed()
        corrected=self.frame.copy()
        self.frame.loc[self.frame.index[-1],"Close"]=1152.
        out=self.check((set(),{"INFY":corrected},{}),self.gate)
        self.assertIs(out[1]["INFY"],corrected)
        self.assertFalse(out[2])
