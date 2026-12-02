"""Synthetic regression fixtures; not live market evidence."""
import unittest
from datetime import date, datetime
import pandas as pd
from portfolio_doctor_live import IST
from central_incremental_probe import reconcile_public_final_bar, recovered_incremental_parity

PRIOR = date(2026, 11, 16)
DAY = date(2026, 11, 17)
NOW = datetime(2026, 11, 18, 1, 35, tzinfo=IST)
BEFORE = dict(Open=100., High=101., Low=99., Close=100., Volume=10000., PreviousClose=99.)
LATEST = dict(Open=102., High=104., Low=101., Close=103., Volume=12000., PreviousClose=100.)
FIELDS = ("Open", "High", "Low", "Close", "Volume")


class ConflictRecoveryTests(unittest.TestCase):
    def setUp(self):
        prefix = pd.DataFrame([{k: BEFORE[k] for k in FIELDS}] * 80,
                             index=pd.bdate_range(end=PRIOR, periods=80))
        bad = {k: LATEST[k] for k in FIELDS}
        bad.update(Open=102.5, Volume=11000.)
        self.full = pd.concat([prefix, pd.DataFrame([bad], index=[pd.Timestamp(DAY)])])

    def recover(self, frame=None, prior=None, latest=None):
        return reconcile_public_final_bar(self.full if frame is None else frame,
            prior=BEFORE if prior is None else prior, latest=LATEST if latest is None else latest,
            prior_day=PRIOR, session=DAY, now=NOW)

    def parity(self, repaired, delta):
        return recovered_incremental_parity(self.full, delta, repaired, prior=BEFORE,
                                            latest=LATEST, prior_day=PRIOR, session=DAY)

    def test_conflicting_current_bar_is_recovered_not_relabelled_raw(self):
        saved = self.full.copy(deep=True)
        repaired = self.recover()
        self.assertIsNotNone(repaired)
        self.assertEqual(float(repaired.iloc[-1].Volume), LATEST["Volume"])
        pd.testing.assert_frame_equal(saved, self.full)
        pd.testing.assert_frame_equal(repaired.iloc[:-1], saved.iloc[:-1], check_freq=False)
        self.assertIsNone(self.recover(frame=repaired))

    def test_missing_bar_uses_same_verified_overlap(self):
        self.assertIsNotNone(self.recover(frame=self.full.iloc[:-1]))

    def test_prior_volume_disagreement_withholds(self):
        self.assertIsNone(self.recover(prior=dict(BEFORE, Volume=10001.)))

    def test_previous_close_discontinuity_withholds(self):
        self.assertIsNone(self.recover(latest=dict(LATEST, PreviousClose=98.)))

    def test_exact_incremental_overlap_accepts_rejected_final_recovery(self):
        repaired = self.recover()
        self.assertIsNotNone(repaired)
        self.assertTrue(self.parity(repaired, self.full.tail(5)))
        self.assertTrue(self.parity(repaired, self.full.iloc[-5:-1]))

    def test_incremental_mismatched_overlap_rejected(self):
        delta = self.full.tail(5).copy()
        delta.iloc[0, delta.columns.get_loc("Volume")] += 1
        self.assertFalse(self.parity(self.recover(), delta))
