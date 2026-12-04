import unittest
from unittest.mock import Mock
from scripts.msk_central_100_pilot import plan_batches, daily_shadow_coverage
from scripts.msk_central_250_pilot import load_membership, component, discover_priority


def csv_data(start, count):
    return ("Symbol,ISIN Code\n" + "\n".join(f"S{i:03},IN{i:010}" for i in range(start,start+count))).encode()


class PhaseTwoTests(unittest.TestCase):
    def test_exact_components_and_batch_order(self):
        def get(url, limit):
            return csv_data(0,100) if "nifty100" in url else csv_data(100,150)
        roster, receipts = load_membership(get=get)
        self.assertEqual(len(roster),250)
        self.assertEqual([r["count"] for r in receipts],[100,150])
        batches = plan_batches(roster,roster,target=250,preserve_order=True)
        self.assertEqual([len(b) for b in batches],[10]*25)
        self.assertEqual(tuple(s for b in batches[:10] for s in b),tuple(roster)[:100])

    def test_reject_short_or_overlapping_components(self):
        with self.assertRaises(ValueError):
            component(csv_data(0,99),100)
        with self.assertRaises(ValueError):
            load_membership(get=lambda url,limit: csv_data(0,100 if "nifty100" in url else 150))

    def test_245_boundary_and_denominator(self):
        for n in (244,245,250):
            rows={str(i):{"batch_status":"observed","latest_raw_ohlcv_match":i<n} for i in range(250)}
            gate=daily_shadow_coverage(rows,completed=250,target=250)
            self.assertEqual(gate["stage_eligible"],n>=245)
            self.assertEqual(gate["missing"],250-n)
            self.assertFalse(gate["production_ready"])
        rows.pop("0")
        self.assertFalse(daily_shadow_coverage(rows,completed=249,target=250)["stage_eligible"])

    def test_ai_scope_keeps_all_gaps_and_no_paid_default(self):
        rows={f"S{i:03}":{"batch_status":"observed","latest_raw_ohlcv_match":False,"isin":f"IN{i:010}"} for i in range(7)}
        rows["S009"]={"batch_status":"not_attempted","isin":"IN0000000009"}
        report={"stocks":rows,"session":"2026-11-27"}
        discover=Mock(return_value={"source_urls":["https://nsearchives.nseindia.com/content/test.csv"]})
        result=discover_priority(report,discover=discover)
        discover.assert_not_called()
        result=discover_priority(report,discover=discover,free_confirmed=True)
        self.assertEqual(discover.call_count,5)
        self.assertEqual(len(result["missing_daily_symbols"]),8)
        self.assertEqual(len(result["remaining_daily_symbols"]),3)
        self.assertFalse(result["publish_allowed"])
        self.assertTrue(all(x["verified"] is False for x in result["leads"].values()))
        self.assertTrue(all(not r.get("latest_raw_ohlcv_match") for r in rows.values()))

    def test_ai_numbers_or_unapproved_urls_rejected(self):
        report={"stocks":{"SBIN":{"batch_status":"observed","isin":"INE062A01020"}},"session":"2026-11-27"}
        for response in ({"source_urls":["https://example.com/price"]},{"source_urls":[],"price":100}):
            out=discover_priority(report,discover=lambda *_:response,free_confirmed=True)
            self.assertEqual(out["leads"]["SBIN"]["source_urls"],[])

if __name__=="__main__":
    unittest.main()
