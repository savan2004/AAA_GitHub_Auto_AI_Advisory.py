import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from msk_central_data_v4 import Dataset
from msk_central_evidence_v4 import EvidenceKey, Receipt, Resolution
from msk_central_shadow_store_v4 import ShadowEvidenceStore, collect_batch

DAY = date(2026, 11, 27)
NEXT = date(2026, 11, 30)
KEY = EvidenceKey("SBIN", Dataset.DAILY_OHLCV, "close", DAY, "raw", "INR", DAY, "INE062A01020")


def result(key=KEY, value="100", published=DAY, digest="a"):
    return Resolution("verified", (Receipt(key, Decimal(value),
        "https://nsearchives.nseindia.com/content/test.csv", digest * 64, published, "row 1"),))


def verify(receipt, key):
    return True  # synthetic test only; actual adapter must verify source bytes


class ShadowStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "shadow.sqlite"
        self.store = ShadowEvidenceStore(self.path)

    def test_restart_reuses_evidence_without_provider_request(self):
        provider = Mock(return_value=result())
        for _ in range(2):
            store = ShadowEvidenceStore(self.path)
            got = collect_batch(store, [KEY], revision="r1", as_of=DAY,
                                verify=verify, resolve_missing=provider)
            self.assertEqual(got[KEY].value, Decimal("100"))
        provider.assert_called_once_with(KEY)

    def test_concurrent_conflict_is_sticky(self):
        def write(value):
            return self.store.remember(KEY, "r1", result(value=value), as_of=DAY, verify=verify)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(write, ["100", "101"]))
        provider = Mock()
        got = collect_batch(ShadowEvidenceStore(self.path), [KEY], revision="r1",
                            as_of=NEXT, verify=verify, resolve_missing=provider)
        self.assertEqual(got[KEY].status, "withheld_conflict")
        provider.assert_not_called()
        self.assertEqual(self.store.load(KEY, "r2", as_of=NEXT, verify=verify).status, "withheld_missing")

    def test_invalid_or_future_receipts_not_reused(self):
        with self.assertRaises(ValueError):
            self.store.remember(KEY, "r1", result(), as_of=DAY, verify=lambda *_: False)
        self.store.remember(KEY, "r1", result(published=NEXT), as_of=NEXT, verify=verify)
        self.assertEqual(self.store.load(KEY, "r1", as_of=DAY, verify=verify).status, "withheld_missing")
        self.assertEqual(self.store.load(KEY, "r1", as_of=NEXT, verify=lambda *_: False).status,
                         "withheld_invalid_receipt")

    def test_missing_and_failure_remain_in_denominator(self):
        other = EvidenceKey("SBIN", Dataset.DAILY_OHLCV, "open", DAY, "raw", "INR", DAY, KEY.isin)
        def provider(key):
            if key == KEY:
                raise TimeoutError
            return Resolution("withheld_missing")
        got = collect_batch(self.store, [KEY, other], revision="r1", as_of=DAY,
                            verify=verify, resolve_missing=provider)
        self.assertEqual(set(got), {KEY, other})
        self.assertEqual(got[KEY].status, "withheld_provider_failure")
        self.assertEqual(got[other].status, "withheld_missing")

    def test_reject_duplicate_keys_and_future_requests(self):
        provider = Mock()
        with self.assertRaises(ValueError):
            collect_batch(self.store, [KEY, KEY], revision="r1", as_of=DAY,
                          verify=verify, resolve_missing=provider)
        got = collect_batch(self.store, [KEY], revision="r1", as_of=date(2026, 11, 26),
                            verify=verify, resolve_missing=provider)
        self.assertEqual(got[KEY].status, "withheld_future_period")
        provider.assert_not_called()

    def test_verified_conflict_cannot_be_overwritten(self):
        r = Resolution("withheld_conflict", result().receipts + result(value="101", digest="b").receipts)
        self.assertEqual(self.store.remember(KEY, "r1", r, as_of=DAY, verify=verify), "withheld_conflict")
        self.assertEqual(self.store.remember(KEY, "r1", result(), as_of=DAY, verify=verify), "withheld_conflict")

if __name__ == "__main__":
    unittest.main()
