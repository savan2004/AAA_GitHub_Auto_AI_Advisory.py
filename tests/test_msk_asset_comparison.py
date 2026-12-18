"""Synthetic unit fixtures ONLY; not investment evidence."""
import unittest
from dataclasses import replace
from datetime import date
from msk_asset_comparison import (
    ComparisonRefused, MonthlyObservation, Series, compare_gold, strategy_builder,
)

AS_OF = date(2026, 11, 30)


def fixtures():
    end = AS_OF.year * 12 + AS_OF.month - 1
    rows = tuple(MonthlyObservation(date(m // 12, m % 12 + 1, 20), 100.0)
                 for m in range(end - 121, end))
    return tuple(Series(kind, kind, basis, "https://primary.example/data",
                        "https://secondary.example/data", rows)
                 for kind, basis in (
                     ("physical_gold", "benchmark_inr"),
                     ("gold_etf", "nav_inr_growth"),
                     ("gold_fof", "direct_growth_nav_inr")))


class AssetComparisonTest(unittest.TestCase):
    def test_flat_prices(self):
        out = compare_gold(fixtures(), as_of=AS_OF)
        self.assertEqual(out["status"], "calculated_unverified_inputs_not_for_release")
        for product in out["products"].values():
            self.assertEqual([r["years"] for r in product["history"]], [1, 3, 5, 10])
            for row in product["history"]:
                self.assertAlmostEqual(row["gross_cagr"], 0)
                self.assertAlmostEqual(row["sip_cost_scenario_xirr"], 0)
                self.assertAlmostEqual(row["sip_cost_scenario_value"], row["sip_contributed"])
                self.assertAlmostEqual(row["gross_lump_sum_value"], 1_000_000)
                self.assertEqual(row["monthly_observed_max_drawdown"], 0)

    def test_costs(self):
        a, b, c = fixtures()
        out = compare_gold((replace(a, entry_cost=.03, exit_cost=.02), b, c), as_of=AS_OF)
        row = out["products"]["physical_gold"]["history"][-1]
        self.assertAlmostEqual(row["cost_scenario_lump_sum_value"], 1_000_000*.97*.98)
        self.assertAlmostEqual(row["sip_cost_scenario_value"], 1_200_000*.97*.98)
        self.assertLess(row["sip_cost_scenario_xirr"], 0)

    def test_missing_duplicate_or_stale(self):
        a, b, c = fixtures()
        for rows in (a.observations[:-1], a.observations[:-1]+(a.observations[-2],),
                     a.observations[1:]+(MonthlyObservation(AS_OF, 100),)):
            with self.subTest(rows=len(rows)), self.assertRaises(ComparisonRefused):
                compare_gold((replace(a, observations=rows), b, c), as_of=AS_OF)

    def test_bad_price(self):
        a, b, c = fixtures()
        for bad in (float("nan"), float("inf"), 0, -1, True):
            rows = a.observations[:-1]+(replace(a.observations[-1], price_inr=bad),)
            with self.assertRaises(ComparisonRefused):
                compare_gold((replace(a, observations=rows), b, c), as_of=AS_OF)

    def test_misaligned_dates(self):
        a, b, c = fixtures()
        rows = a.observations[:-1]+(replace(a.observations[-1], day=date(2026,10,19)),)
        with self.assertRaises(ComparisonRefused):
            compare_gold((replace(a, observations=rows), b, c), as_of=AS_OF)

    def test_invalid_evidence_or_identity(self):
        a, b, c = fixtures()
        for changed in (replace(a, source_url="http://example.com"),
                        replace(a, reconciliation_url=a.source_url),
                        replace(a, basis="nav_inr_growth"), replace(a, entry_cost=1)):
            with self.assertRaises(ComparisonRefused):
                compare_gold((changed,b,c), as_of=AS_OF)
        with self.assertRaises(ComparisonRefused):
            compare_gold((a,a,c), as_of=AS_OF)

    def test_increasing_prices(self):
        a,b,c = fixtures()
        rows = tuple(replace(x, price_inr=100*(1.01**i)) for i,x in enumerate(a.observations))
        out = compare_gold(tuple(replace(x, observations=rows) for x in (a,b,c)), as_of=AS_OF)
        row = out["products"]["gold_fof"]["history"][-1]
        self.assertAlmostEqual(row["gross_lump_sum_value"], 1_000_000*1.01**120)
        self.assertGreater(row["sip_cost_scenario_xirr"], 0)
        self.assertEqual(row["monthly_observed_max_drawdown"], 0)

    def test_strategy(self):
        kwargs = dict(goal="monthly", etf_available=True, wants_demat=True)
        self.assertEqual(strategy_builder(**kwargs, fof_sip_available=True)["preferred"], "gold_fof")
        self.assertEqual(strategy_builder(**kwargs, fof_sip_available=False)["preferred"], "gold_etf")
        self.assertIsNone(strategy_builder(goal="monthly", etf_available=False, wants_demat=False,
                                           fof_sip_available=False)["preferred"])

if __name__ == "__main__":
    unittest.main()
