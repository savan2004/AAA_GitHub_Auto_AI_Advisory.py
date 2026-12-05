"""Synthetic regression tests for fixed-cohort daily evidence diagnostics."""
import unittest
from datetime import date
import pandas as pd
from scripts.msk_v4_candidate_cohort import compare_history, latest_matches, select_candidate


class CandidateCohortTests(unittest.TestCase):
    def test_candidate_admission_preserves_core_and_requires_eq_master(self):
        day = date(2026, 12, 4)
        core = {f"C{i:03}": f"IN{i:010}" for i in range(500)}
        total = {**core, **{f"E{i:03}": f"IN{i+500:010}" for i in range(205)}}
        kinds = {s: "EQ" for s in total}
        kinds["E000"] = "BE"
        master = {s: (i, day) for s, i in total.items()}
        master["E001"] = ("IN9999999999", day)
        c, e = select_candidate(core, total, kinds, master, day)
        self.assertEqual(c, core)
        self.assertEqual(len(e), 200)
        self.assertNotIn("E000", e)
        self.assertNotIn("E001", e)
        self.assertEqual(len(set(c.values()) | set(e.values())), 700)

    def test_only_exact_completed_raw_bar_counts(self):
        day = date(2026, 12, 4)
        ref = dict(Open=100., High=105., Low=99., Close=103., Volume=1000.)
        frame = pd.DataFrame([ref], index=pd.DatetimeIndex(["2026-12-04"]))
        self.assertTrue(latest_matches(frame, day, ref))
        self.assertFalse(latest_matches(frame, date(2026, 12, 5), ref))
        self.assertFalse(latest_matches(pd.concat([frame, frame]), day, ref))
        bad = frame.copy()
        bad["High"] = 98.
        self.assertFalse(latest_matches(bad, day, ref))

    def test_report_classifies_each_exact_field_and_identity(self):
        day = date(2026, 12, 4)
        ref = dict(Open=100., High=105., Low=99., Close=103., Volume=1000.)
        row = dict(ref, Volume=1001.)
        frame = pd.DataFrame([row], index=pd.DatetimeIndex(["2026-12-04"]))
        result = compare_history(frame, day, ref, symbol="TEST", source="yahoo_bulk_50")
        self.assertEqual(result["status"], "field_mismatch")
        self.assertEqual(result["mismatched_fields"], ["Volume"])
        self.assertEqual(result["observed_session"], "2026-12-04")
        self.assertEqual(result["identity"]["expected_symbol"], "TEST")
        self.assertTrue(result["identity"]["verified"])
        wrong_identity = compare_history(frame, day, ref, symbol="TEST", source="yahoo",
                                         identity_verified=False)
        self.assertEqual(wrong_identity["status"], "identity_mismatch")

    def test_report_distinguishes_missing_session_and_missing_field(self):
        day = date(2026, 12, 4)
        ref = dict(Open=100., High=105., Low=99., Close=103., Volume=1000.)
        prior = pd.DataFrame([ref], index=pd.DatetimeIndex(["2026-12-03"]))
        missing_session = compare_history(prior, day, ref, symbol="TEST", source="yahoo")
        self.assertEqual(missing_session["status"], "session_missing")
        self.assertEqual(missing_session["observed_session"], "2026-12-03")
        no_volume = pd.DataFrame([{k: v for k, v in ref.items() if k != "Volume"}],
                                 index=pd.DatetimeIndex(["2026-12-04"]))
        missing_field = compare_history(no_volume, day, ref, symbol="TEST", source="yahoo")
        self.assertEqual(missing_field["status"], "missing_or_duplicate_columns")
        self.assertEqual(missing_field["missing_fields"], ["Volume"])

    def test_acceptance_floors_remain_fixed(self):
        from msk_central_admission_v4 import verified_coverage
        for target, required in ((500, 496), (700, 695)):
            admitted = {f"STOCK{i}": f"IN{i:010d}" for i in range(target)}
            verified = dict(list(admitted.items())[:required])
            self.assertTrue(verified_coverage(admitted, verified, target=target)["eligible"])
            verified["STOCK0"] = "IN9999999999"
            self.assertFalse(verified_coverage(admitted, verified, target=target)["eligible"])
            self.assertFalse(verified_coverage(dict(list(admitted.items())[:-1]), admitted,
                                               target=target)["eligible"])
