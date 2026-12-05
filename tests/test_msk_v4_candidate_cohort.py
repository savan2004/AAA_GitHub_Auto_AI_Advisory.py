"""Synthetic regression tests for the read-only daily release audit."""
import unittest
from datetime import date
import pandas as pd
from scripts.msk_v4_candidate_cohort import latest_matches, select_candidate


class CandidateCohortTests(unittest.TestCase):
    def test_candidate_admission_preserves_core_and_requires_eq_master(self):
        day = date(2026,12,4)
        core = {f"C{i:03}": f"IN{i:010}" for i in range(500)}
        total = {**core, **{f"E{i:03}": f"IN{i+500:010}" for i in range(205)}}
        kinds = {s:"EQ" for s in total}
        kinds["E000"] = "BE"
        master = {s:(i,day) for s,i in total.items()}
        master["E001"] = ("IN9999999999",day)
        c,e = select_candidate(core,total,kinds,master,day)
        self.assertEqual(c,core)
        self.assertEqual(len(e),200)
        self.assertNotIn("E000",e)
        self.assertNotIn("E001",e)
        self.assertEqual(len(set(c.values())|set(e.values())),700)

    def test_only_exact_completed_raw_bar_counts(self):
        day = date(2026,12,4)
        ref = dict(Open=100.,High=105.,Low=99.,Close=103.,Volume=1000.)
        frame = pd.DataFrame([ref],index=pd.DatetimeIndex(["2026-12-04"]))
        self.assertTrue(latest_matches(frame,day,ref))
        self.assertFalse(latest_matches(frame,day,dict(ref,Volume=1001.)))
        self.assertFalse(latest_matches(frame,date(2026,12,5),ref))
        self.assertFalse(latest_matches(pd.concat([frame,frame]),day,ref))
        bad = frame.copy()
        bad["High"] = 98.
        self.assertFalse(latest_matches(bad,day,ref))
