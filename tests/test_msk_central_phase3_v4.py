import unittest
from unittest.mock import Mock
from datetime import date
from scripts.msk_central_100_pilot import plan_batches, daily_shadow_coverage
from scripts.msk_central_250_pilot import discover_priority
from scripts.msk_central_500_pilot import select_core, daily_stage_pass, identity_audit, recovery_bank


class PhaseThreeTests(unittest.TestCase):
    def setUp(self):
        self.roster = {f"S{i:03}":f"IN{i:010}" for i in range(500)}
        self.first = {s:self.roster[s] for s in list(self.roster)[:250]}
        self.day = date(2026, 11, 27)
        self.rows = {s:{"isin":isin,"batch_status":"observed","latest_raw_ohlcv_match":True,
                        "financial_status":"fresh_secondary_candidate","technical_calculated":True}
                     for s,isin in self.roster.items()}

    def test_500_preserves_first_250_and_exact_batches(self):
        core, overflow = select_core(self.first,self.roster)
        self.assertEqual(len(core),500)
        self.assertEqual(overflow,{})
        batches=plan_batches(core,self.roster,target=500,preserve_order=True)
        self.assertEqual([len(b) for b in batches],[10]*50)
        self.assertEqual(tuple(s for b in batches[:25] for s in b),tuple(self.first))

    def test_transitional_overflow_is_not_silent(self):
        roster=dict(self.roster,S500="IN0000000500")
        core,overflow=select_core(self.first,roster)
        self.assertEqual(len(core),500)
        self.assertEqual(overflow,{"S500":"IN0000000500"})
        self.assertEqual(set(core)|set(overflow),set(roster))
        report={"target":500,"stocks":{},"nifty100_source":{"overflow_not_collected":overflow}}
        self.assertEqual(recovery_bank(report,self.day)["roster_overflow_pending_admission"],overflow)
        with self.assertRaises(ValueError):
            select_core(dict(self.first,S000="IN0000009999"),roster)

    def test_490_boundary(self):
        for n in (489,490,500):
            rows={s:dict(row,latest_raw_ohlcv_match=i<n) for i,(s,row) in enumerate(self.rows.items())}
            gate=daily_shadow_coverage(rows,completed=500,target=500)
            self.assertEqual(gate["stage_eligible"],n>=490)
            self.assertEqual(gate["missing"],500-n)
            self.assertFalse(gate["production_ready"])
        rows.pop("S000")
        self.assertFalse(daily_shadow_coverage(rows,completed=499,target=500)["stage_eligible"])

    def test_identity_audit_rejects_wrong_roster_or_missing_rows(self):
        report={"stocks":self.rows,"completed":500,"roster_sha256":"abc",
                "nifty100_source":{"sha256":"abc","official_roster_count":500}}
        evidence={"status":"withheld_partial","roster_sha256":"abc","roster_count":500,
                  "missing":["S000"],"rejected":["S001"]}
        gate,_=identity_audit(report,self.day,audit=lambda _:evidence)
        self.assertEqual(gate["matched"],498)
        self.assertEqual(gate["unverified_symbols"],["S000","S001"])
        gate,_=identity_audit(report,self.day,audit=lambda _:dict(evidence,roster_sha256="different"))
        self.assertFalse(gate["stage_eligible"])
        self.assertEqual(gate["matched"],0)

    def test_all_stage_gates_mandatory(self):
        keys=("first_100_gate","first_250_gate","daily_shadow_coverage","exact_identity_daily_coverage")
        report={k:{"stage_eligible":True} for k in keys}
        self.assertTrue(daily_stage_pass(report))
        for key in keys:
            self.assertFalse(daily_stage_pass({k:v for k,v in report.items() if k!=key}))

    def test_ai_budget_ten_no_paid_default_and_no_data_promotion(self):
        for s in list(self.rows)[:12]:
            self.rows[s]["latest_raw_ohlcv_match"]=False
        report={"target":500,"stocks":self.rows,"session":str(self.day)}
        adapter=Mock(return_value={"source_urls":["https://nsearchives.nseindia.com/content/test.csv"]})
        discover_priority(report,discover=adapter)
        adapter.assert_not_called()
        out=discover_priority(report,discover=adapter,free_confirmed=True)
        self.assertEqual(adapter.call_count,10)
        self.assertEqual(len(out["missing_daily_symbols"]),12)
        self.assertEqual(len(out["remaining_daily_symbols"]),2)
        self.assertTrue(all(v["verified"] is False for v in out["leads"].values()))
        self.assertFalse(out["publish_allowed"])


if __name__=="__main__":
    unittest.main()
