import tempfile
import unittest
from pathlib import Path

from msk_central_admission_v4 import AdmissionLedger
from msk_central_coverage_v4 import summarize


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "admission.sqlite"
        self.core = {f"S{i}": f"IN{i:09d}{i % 10}" for i in range(500)}

    def tearDown(self):
        self.tmp.cleanup()

    def test_atomic_cap_and_idempotent_replay(self):
        ledger = AdmissionLedger(self.db)
        snap = ledger.replace_roster("nifty-500-2026-12-15", self.core,
            {"EXTRA": ("IN9999999909", "EQ")}, source_sha256="a" * 64,
            source_url="https://nsearchives.nseindia.com/official.csv")
        self.assertEqual((snap["core_count"], snap["extra_count"], snap["total_count"]), (500, 1, 501))
        self.assertEqual(ledger.replace_roster("nifty-500-2026-12-15", self.core,
            {"EXTRA": ("IN9999999909", "EQ")}, source_sha256="a" * 64,
            source_url="https://nsearchives.nseindia.com/official.csv")["total_count"], 501)
        with self.assertRaises(ValueError):
            ledger.replace_roster("too-large", self.core,
                {f"E{i}": f"IN{i+500:09d}{i % 10}" for i in range(201)},
                source_sha256="b" * 64, source_url="https://nse.example/roster.csv")

    def test_duplicate_isin_is_rejected_before_commit(self):
        ledger = AdmissionLedger(self.db)
        bad = dict(self.core)
        bad["S499"] = bad["S0"]
        with self.assertRaises(ValueError):
            ledger.replace_roster("bad", bad, source_sha256="a" * 64,
                                  source_url="https://nse.example/roster.csv")
        self.assertIsNone(ledger.snapshot("bad"))

    def test_coverage_reports_real_gaps(self):
        result = summarize(["A", "B", "C"], daily=["A", "B"], technical=["A"], fundamentals=["A", "B", "C"])
        self.assertEqual(result["daily"]["missing"], ["C"])
        self.assertEqual(result["technical"]["matched"], 1)
        self.assertFalse(result["release_ready"])


if __name__ == "__main__":
    unittest.main()
