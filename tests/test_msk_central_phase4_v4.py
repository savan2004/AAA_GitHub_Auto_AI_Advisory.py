import unittest
from datetime import date
from unittest.mock import Mock

from scripts.msk_central_100_pilot import daily_shadow_coverage, plan_batches
from scripts.msk_central_250_pilot import discover_priority
from scripts.msk_central_750_pilot import select_shadow, parse_total, identity_audit, recovery_bank, daily_stage_pass, phase4_quality
from msk_central_missing_v4 import build_recovery_bank
from msk_central_data_v4 import CORE_LIMIT, TOTAL_LIMIT


class PhaseFourTests(unittest.TestCase):
    def setUp(self):
        self.total = {f"S{i:03}":f"IN{i:010}" for i in range(752)}
        self.core = dict(list(self.total.items())[:500])
        self.selected,_ = select_shadow(self.core,self.total)
        self.rows = {s:{"isin":i,"batch_status":"observed","latest_raw_ohlcv_match":True,
                        "history_shape_valid":True,"technical_calculated":True,
                        "financial_status":"fresh_secondary_candidate"}
                     for s,i in self.selected.items()}
        self.day = date(2026,11,27)

    def test_shadow_selection_and_limits(self):
        selected,overflow = select_shadow(self.core,self.total)
        self.assertEqual(len(selected),750)
        self.assertEqual(tuple(selected)[:500],tuple(self.core))
        self.assertEqual(set(overflow),{"S750","S751"})
        self.assertEqual(set(selected)|set(overflow),set(self.total))
        self.assertEqual([len(b) for b in plan_batches(selected,self.total,target=750,preserve_order=True)],[10]*75)
        self.assertEqual((CORE_LIMIT,TOTAL_LIMIT),(500,700))
        with self.assertRaises(ValueError):
            select_shadow(dict(self.core,S000="IN9999999999"),self.total)

    def test_total_roster_strict_identity_and_series(self):
        def csv_for(n):
            return ("Company Name,Symbol,Series,ISIN Code\n"+"\n".join(
                f"Company {i},S{i:03},EQ,IN{i:010}" for i in range(n))).encode()
        roster,series,placeholder = parse_total(csv_for(752))
        self.assertEqual(len(roster),752)
        self.assertEqual(set(series.values()),{"EQ"})
        self.assertEqual(placeholder,[])
        for n in (749,761):
            with self.assertRaises(ValueError):
                parse_total(csv_for(n))

    def test_735_boundary(self):
        for n in (734,735,750):
            rows={s:dict(r,latest_raw_ohlcv_match=i<n) for i,(s,r) in enumerate(self.rows.items())}
            gate=daily_shadow_coverage(rows,completed=750,target=750)
            self.assertEqual(gate["stage_eligible"],n>=735)
            self.assertEqual(gate["missing"],750-n)
            self.assertFalse(gate["production_ready"])

    def test_identity_audit_fail_closed(self):
        report={"stocks":self.rows,"completed":750,"roster_sha256":"abc",
                "nifty100_source":{"sha256":"abc","official_roster_count":752}}
        evidence={"status":"withheld_partial","roster_sha256":"abc","roster_count":752,
                  "missing":["S000"],"rejected":["S001"]}
        gate,_=identity_audit(report,self.day,audit=lambda _:evidence)
        self.assertEqual(gate["matched"],748)
        self.assertEqual(gate["unverified_symbols"],["S000","S001"])
        gate,_=identity_audit(report,self.day,audit=lambda _:dict(evidence,roster_sha256="changed"))
        self.assertEqual(gate["matched"],0)
        self.assertFalse(gate["stage_eligible"])

    def test_all_intermediate_gates_required(self):
        keys=("first_100_gate","first_250_gate","first_500_gate","daily_shadow_coverage","exact_identity_daily_coverage")
        report={k:{"stage_eligible":True} for k in keys[:3]}
        gate={"target":750,"matched":700,"missing":50,"exact_identity_audit_consistent":True,"stage_eligible":False}
        report.update(daily_shadow_coverage=gate,exact_identity_daily_coverage=gate)
        self.assertTrue(daily_stage_pass(report))
        for key in keys:
            self.assertFalse(daily_stage_pass({k:v for k,v in report.items() if k!=key}))

    def test_700_floor_and_735_preferred_distinct(self):
        for n,expected in ((699,"withheld"),(700,"acceptable"),(734,"acceptable"),(735,"preferred"),(750,"preferred")):
            gate={"target":750,"matched":n,"missing":750-n,"exact_identity_audit_consistent":True}
            quality=phase4_quality(gate)
            self.assertEqual(quality["quality"],expected)
            self.assertFalse(quality["production_ready"])
            self.assertFalse(phase4_quality(dict(gate,exact_identity_audit_consistent=False))["minimum_met"])

    def test_exact_two_corporate_action_placeholders_only(self):
        from scripts.msk_central_500_evidence import _roster_details
        rows=["Company Name,Symbol,Series,ISIN Code"]+[f"Company {i},S{i:03},EQ,IN{i:010}" for i in range(750)]
        dummy=["Dummy HEG Ltd.,DUMMYHEG,EQ,DUM545A01024",
               "Dummy Inox Green Ltd.,DUMMYINXGN,EQ,DUM510W01014"]
        raw=lambda extras: ("\n".join(rows+extras)).encode()
        # Both known nontradable placeholders may coexist; neither counts as a stock.
        roster,series,excluded=parse_total(raw(dummy))
        self.assertEqual(len(roster),750)
        self.assertEqual(excluded,["DUMMYHEG","DUMMYINXGN"])
        for invalid in ([dummy[1].replace("DUM510W01014","DUM510W01015")],
                        [dummy[1].replace("Dummy Inox Green Ltd.","Unknown")],
                        [dummy[0],dummy[0]]):
            with self.assertRaises(ValueError):
                parse_total(raw(invalid))
        with self.assertRaises(ValueError):
            _roster_details(("\n".join(rows[:501]+[dummy[1]])).encode())

    def test_documented_series_not_arbitrary_series(self):
        rows=["Company Name,Symbol,Series,ISIN Code"]+[f"Company {i},S{i:03},EQ,IN{i:010}" for i in range(750)]
        rows[1]=rows[1].replace(",EQ,",",BZ,")
        roster,series,_=parse_total(("\n".join(rows)).encode())
        self.assertEqual(series["S000"],"BZ")
        rows[1]=rows[1].replace(",BZ,",",ZZ,")
        with self.assertRaisesRegex(ValueError,"unsupported roster series: S000"):
            parse_total(("\n".join(rows)).encode())

    def test_recovery_bank_retains_every_stock_with_shadow_opt_in(self):
        report={"target":750,"stocks":self.rows,"session":str(self.day),
                "nifty100_source":{"overflow_not_collected":{"S750":self.total["S750"]}}}
        with self.assertRaises(ValueError):
            build_recovery_bank(report,self.day)
        bank=recovery_bank(report,self.day)
        self.assertEqual(bank["pending_stock_count"],750)
        self.assertEqual(bank["roster_overflow_pending_admission"],{"S750":self.total["S750"]})
        self.assertTrue(bank["shadow_only"])
        self.assertTrue(all(i["publish_allowed"] is False for i in bank["items"]))

    def test_ai_priority_fifteen_no_paid_default(self):
        for s in list(self.rows)[:17]:
            self.rows[s]["latest_raw_ohlcv_match"]=False
        report={"target":750,"stocks":self.rows,"session":str(self.day)}
        adapter=Mock(return_value={"source_urls":["https://nsearchives.nseindia.com/content/test.csv"]})
        discover_priority(report,discover=adapter)
        adapter.assert_not_called()
        out=discover_priority(report,discover=adapter,free_confirmed=True)
        self.assertEqual(adapter.call_count,15)
        self.assertEqual(len(out["missing_daily_symbols"]),17)
        self.assertEqual(len(out["remaining_daily_symbols"]),2)
        self.assertTrue(all(v["verified"] is False for v in out["leads"].values()))



    def test_non_eq_daily_recovery_requires_matching_receipt_and_roster(self):
        from scripts.msk_central_750_pilot import apply_non_eq_recovery
        row=dict(self.rows["S000"],series="BE",latest_raw_ohlcv_match=False,
                 history_shape_valid=False,technical_calculated=False)
        other=dict(self.rows["S001"],series="EQ",latest_raw_ohlcv_match=False)
        report={"stocks":{"S000":row,"S001":other},"roster_sha256":"a"*64}
        receipt={"isin":row["isin"],"series":"BE","official_daily_receipt":True,
                 "independent_latest_match":True,"publication_allowed":False,
                 "history_shape_valid":True,"history_bars":220,
                 "document_sha256":"b"*64,
                 "source_url":"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261127_F_0000.csv.zip"}
        evidence={"status":"observed_only","production_ready":False,"session":str(self.day),
                  "roster_sha256":"a"*64,"stocks":{"S000":receipt}}
        for bad in (dict(evidence,session="2026-11-26"),dict(evidence,roster_sha256="c"*64),
                    dict(evidence,stocks={"S000":dict(receipt,series="EQ")}),
                    dict(evidence,stocks={"S000":dict(receipt,independent_latest_match=False)})):
            out=apply_non_eq_recovery(report,self.day,recover=lambda *args:bad)
            self.assertEqual(out["recovered"],[])
            self.assertFalse(row["latest_raw_ohlcv_match"])
        out=apply_non_eq_recovery(report,self.day,recover=lambda *args:evidence)
        self.assertEqual(out["recovered"],["S000"])
        self.assertTrue(row["latest_raw_ohlcv_match"])
        self.assertFalse(row["technical_calculated"])
        self.assertFalse(other["latest_raw_ohlcv_match"])
        self.assertFalse(out["production_ready"])


if __name__=="__main__":
    unittest.main()
