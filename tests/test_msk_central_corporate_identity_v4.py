import unittest
from dataclasses import replace
from datetime import date
from corporate_identity_v4 import Event, route

DAY = date(2026, 11, 27)
ISIN = "INE205A01025"
EVENT = Event("demerger", "TEST", ISIN, date(2026, 4, 30), date(2026, 4, 22),
              "https://nsearchives.nseindia.com/content/circular.pdf", "a" * 64)


class CorporateTests(unittest.TestCase):
    def plan(self, *events, verify=lambda e: True, bars=None):
        return route("TEST", ISIN, DAY, list(events), verify=verify, bars=bars)

    def test_unreviewed_and_invalid_receipts(self):
        for e in (replace(EVENT, isin="INE002A01018"), replace(EVENT, sha256="bad"),
                  replace(EVENT, url="https://nsearchives.nseindia.com.example.com/x"),
                  replace(EVENT, effective=date(2026, 11, 28)),
                  replace(EVENT, published=date(2026, 11, 28))):
            self.assertEqual(self.plan(e)["status"], "WITHHELD")
        self.assertEqual(self.plan(EVENT, verify=lambda e: 1)["status"], "WITHHELD")

    def test_recent_listing_not_fabricated(self):
        e = replace(EVENT, kind="listing", effective=date(2026, 6, 15))
        r = self.plan(e, bars=115)
        self.assertEqual(r["sma200"], "not_yet_eligible")
        self.assertFalse(r["publish_allowed"])
        self.assertEqual(self.plan(e, bars=200)["status"], "WITHHELD")
        self.assertEqual(self.plan(replace(e, effective=date(2025, 1, 1)), bars=115)["sma200"], "unverified")

    def test_rename_requires_same_identity(self):
        e = replace(EVENT, kind="symbol_change", previous_symbol="OLD", previous_isin=ISIN)
        self.assertIn("same_isin", self.plan(e)["action"])
        self.assertIn("separate_price_basis", self.plan(replace(e, previous_isin="INE002A01018"))["action"])
        self.assertIn("separate_price_basis", self.plan(replace(e, previous_symbol=""))["action"])

    def test_split_bonus_no_assumed_factor(self):
        for k in ("split", "bonus"):
            r = self.plan(replace(EVENT, kind=k))
            self.assertIn("verified_factor", r["action"])
            self.assertFalse(r["adjustment_verified"])
            self.assertFalse(r["publish_allowed"])

    def test_structural_changes_separate_basis(self):
        for k in ("merger", "demerger", "isin_change"):
            r = self.plan(replace(EVENT, kind=k))
            self.assertIn("separate_price_basis", r["action"])
            self.assertFalse(r["adjustment_verified"])

    def test_conflicting_events_withheld_duplicate_receipts_ok(self):
        self.assertEqual(self.plan(EVENT, replace(EVENT, kind="split"))["status"], "WITHHELD")
        self.assertEqual(self.plan(EVENT, replace(EVENT, sha256="b" * 64))["status"], "REVIEWED_EVENT")

    def test_verifier_failure_and_limit(self):
        def fail(e):
            raise RuntimeError("source unavailable")
        self.assertEqual(self.plan(EVENT, verify=fail)["status"], "WITHHELD")
        self.assertEqual(self.plan(*([EVENT] * 21))["status"], "WITHHELD")


if __name__ == "__main__":
    unittest.main()
