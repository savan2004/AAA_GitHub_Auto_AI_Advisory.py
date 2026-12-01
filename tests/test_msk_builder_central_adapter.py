"""Exercise actual Builder entrypoints with synthetic evidence; no live release."""
import tempfile
import unittest
import json
from pathlib import Path
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from msk_ai_builder_automatic import approved_plan,automatic_available,build_automatic_pdf,ResearchUnavailable
from msk_ai_builder_profile import ResearchProfile
from msk_central_builder_adapter_v4 import BuilderCentralGate
from msk_central_consumer_v4 import DailyConsumer,daily_keys
from msk_central_evidence_v4 import Receipt,Resolution
from msk_central_shadow_store_v4 import ShadowEvidenceStore
from test_msk_ai_builder_automatic import fixture,flags,SESSION

class BuilderCentralTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=ShadowEvidenceStore(Path(tmp.name)/"evidence.sqlite")
        self.payload=fixture()
        self.identities={r["symbol"]:r["isin"] for r in self.payload["companies"]}
        self.receipts={}
        self.reader=DailyConsumer(self.store,identities=self.identities,
                       verify=self.verify,completed_session=lambda day:day==SESSION)
        self.gate=BuilderCentralGate(self.reader,SESSION,"r1")
        self.profile=ResearchProfile(15_000_000,"high",60)

    def verify(self,receipt,key):
        return self.receipts.get(key)==receipt

    def seed(self,skip=None):
        for symbol,isin in self.identities.items():
            if symbol==skip:
                continue
            for key,value in zip(daily_keys(symbol,isin,SESSION),("99","101","98","100","2000")):
                receipt=Receipt(key,Decimal(value),
                    "https://nsearchives.nseindia.com/content/test.csv","a"*64,SESSION,symbol)
                self.receipts[key]=receipt
                self.store.remember(key,"r1",Resolution("verified",(receipt,)),
                                   as_of=SESSION,verify=self.verify)

    def plan(self,gate):
        return approved_plan(self.profile,json.dumps(self.payload),latest_session=SESSION,central_gate=gate)

    def test_twenty_candidates_verified_in_two_bounded_reads(self):
        self.seed()
        with patch("msk_ai_builder_automatic.require_reviewed_research",return_value=True), \
             patch.object(self.reader,"read",wraps=self.reader.read) as read:
            plan,_=self.plan(self.gate)
            self.assertEqual(len(plan.positions),20)
            self.assertEqual(read.call_count,2)
            self.assertEqual([len(c.args[1]) for c in read.call_args_list],[10,10])
            self.assertEqual(plan.cash+sum(p.cost for p in plan.positions),Decimal(15_000_000))

    def test_default_off_no_central_access(self):
        with patch("msk_ai_builder_automatic.require_reviewed_research",return_value=True), \
             patch.object(self.reader,"read",side_effect=AssertionError("unexpected access")) as read:
            self.assertEqual(len(self.plan(None)[0].positions),20)
            read.assert_not_called()

    def test_missing_or_mismatched_close_blocks_allocation_and_pdf(self):
        self.seed(skip="QA19")
        with patch("msk_ai_builder_automatic.require_reviewed_research",return_value=True), \
             patch("msk_ai_builder_automatic.allocate_portfolio") as allocate:
            with self.assertRaises(ResearchUnavailable):
                self.plan(self.gate)
            allocate.assert_not_called()
            self.seed()
            self.payload["companies"][0]["close_rupees"]="100.01"
            with self.assertRaises(ResearchUnavailable):
                build_automatic_pdf(1_000_000,"high",60,environ=flags(self.payload),
                                     latest_session=SESSION,central_gate=self.gate)
            allocate.assert_not_called()

    def test_issuer_gate_cannot_be_bypassed_by_central_prices(self):
        self.seed()
        with patch("msk_ai_builder_automatic.require_reviewed_research",side_effect=ValueError("unapproved")), \
             patch.object(self.reader,"read",wraps=self.reader.read) as read:
            with self.assertRaises(ResearchUnavailable):
                self.plan(self.gate)
            read.assert_not_called()

    def test_availability_and_pdf_entrypoints_use_same_gate(self):
        with patch("msk_ai_builder_automatic.require_reviewed_research",return_value=True), \
             patch("msk_ai_builder_automatic._completed_session",return_value=SESSION):
            self.assertFalse(automatic_available(flags(),central_gate=self.gate))
            self.seed()
            self.assertTrue(automatic_available(flags(),central_gate=self.gate))
            pdf=build_automatic_pdf(1_000_000,"medium",36,environ=flags(),
                                      latest_session=SESSION,central_gate=self.gate)
            self.assertTrue(pdf.startswith(b"%PDF-"))

if __name__=="__main__":
    unittest.main()
