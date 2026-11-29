import unittest
from datetime import date
from dataclasses import replace
from msk_central_autorecovery_v4 import *

DAY=date(2026,11,27)
ISIN="INE669C01036"
EVENT=CorporateEvent("symbol_change",ISIN,"TECHM",DAY,
    "https://nsearchives.nseindia.com/content/circular.pdf","a"*64,"OLD",ISIN)

class RecoveryTests(unittest.TestCase):
    def test_identity_and_original_document_required(self):
        for e in (replace(EVENT,isin="INE002A01018"),replace(EVENT,source_url="https://example.com/x"),
                  replace(EVENT,effective=date(2026,11,28)),replace(EVENT,document_sha256="bad")):
            self.assertFalse(verified_event(e,symbol="TECHM",isin=ISIN,session=DAY,verify=lambda e:True))
        self.assertFalse(verified_event(EVENT,symbol="TECHM",isin=ISIN,session=DAY,verify=lambda e:False))
        self.assertTrue(verified_event(EVENT,symbol="TECHM",isin=ISIN,session=DAY,verify=lambda e:True))
    def test_actions_do_not_join_different_securities(self):
        self.assertIn("alias",corporate_plan(EVENT))
        self.assertIn("separate",corporate_plan(replace(EVENT,previous_isin="INE002A01018")))
        for kind in ("split","bonus"):
            self.assertIn("verified_exchange_factor",corporate_plan(replace(EVENT,kind=kind)))
        for kind in ("demerger","merger","isin_change"):
            self.assertIn("separate",corporate_plan(replace(EVENT,kind=kind)))
        self.assertIn("real_bars",corporate_plan(replace(EVENT,kind="listing")))
    def test_ai_lead_not_evidence(self):
        kw=dict(symbol="TECHM",isin=ISIN,session=DAY,lookup=lambda *a:[],
                discover=lambda *a:{"source_urls":[EVENT.source_url]},fetch_lead=lambda *a:[EVENT])
        self.assertEqual(discover_events(**kw,verify=lambda e:False),())
        self.assertEqual(discover_events(**kw,verify=lambda e:True),(EVENT,))
        kw["discover"]=lambda *a:{"source_urls":[EVENT.source_url],"ratio":2}
        self.assertEqual(discover_events(**kw,verify=lambda e:True),())
    def test_retry_cap_and_no_short_history_retry(self):
        good=dict(isin=ISIN,history_shape_valid=True,latest_raw_ohlcv_match=True,
                  technical_calculated=True,financial_status="fresh_secondary_candidate")
        short=dict(good,technical_calculated=False,technical_status="insufficient_bars_for_sma200")
        missing=dict(good,latest_raw_ohlcv_match=False)
        rows={f"S{i:03}":missing for i in range(20)}
        rows.update(VAML=short,GOOD=good)
        self.assertEqual(len(retry_candidates(rows)),10)
        self.assertNotIn("VAML",retry_candidates({"VAML":short}))
        self.assertEqual(retry_candidates({"VAML":short,"ENRIN":dict(good,financial_status="stale_or_undated")}),("ENRIN",))
    def test_retry_never_overwrites_good_or_conflicting_evidence(self):
        original=dict(isin=ISIN,history_shape_valid=True,latest_raw_ohlcv_match=True,
                      technical_calculated=True,financial_status="fresh_secondary_candidate",
                      official_quarter_comparison="mismatch")
        self.assertEqual(merge_retry(original,dict(original,isin="WRONG")),original)
        out=merge_retry(original,dict(original,latest_raw_ohlcv_match=False,
                                      financial_status="missing",official_quarter_comparison="partial_match"))
        self.assertTrue(out["latest_raw_ohlcv_match"])
        self.assertEqual(out["official_quarter_comparison"],"mismatch")
        out=merge_retry(original,dict(original,corporate_action_suspected=True))
        self.assertFalse(out["technical_calculated"])
        self.assertTrue(out["corporate_action_suspected"])


    def test_listed_but_short_history_retries_unlike_recent_listing(self):
        row=dict(isin=ISIN,history_shape_valid=True,latest_raw_ohlcv_match=True,
                 technical_calculated=False,technical_status="insufficient_bars_for_sma200",
                 financial_status="fresh_secondary_candidate",
                 listing_status="current_master_identity_matched")
        self.assertEqual(retry_candidates({"TECHM":row}),("TECHM",))
        self.assertEqual(retry_candidates({"VAML":dict(row,sma200_applicability="not_yet_eligible")}),())

class ReviewedFilingRetryTests(unittest.TestCase):
    def setUp(self):
        self.good = dict(history_shape_valid=True, latest_raw_ohlcv_match=True,
                         technical_calculated=True, financial_status="fresh_secondary_candidate")
        self.partial = dict(self.good, financial_status="stale_or_undated",
                            primary_quarter_recovery={"status":"reviewed_primary_quarter_matched",
                                                      "full_fundamentals_independently_verified":False})

    def test_reviewed_partial_remains_pending_but_no_duplicate_retry(self):
        self.assertIn("filing_recovery", classify(self.partial))
        self.assertEqual(retry_candidates({"ENRIN":self.partial}), ())

    def test_other_missing_evidence_still_retried(self):
        for extra in ({"latest_raw_ohlcv_match":False},{"history_shape_valid":False},{"technical_calculated":False}):
            self.assertEqual(retry_candidates({"ENRIN":dict(self.partial,**extra)}), ("ENRIN",))

    def test_unverified_and_conflict_still_retry(self):
        self.assertEqual(retry_candidates({"ENRIN":dict(self.partial,primary_quarter_recovery={})}), ("ENRIN",))
        self.assertEqual(retry_candidates({"ENRIN":dict(self.partial,official_quarter_comparison="mismatch")}), ("ENRIN",))

    def test_known_short_listing_and_corporate_not_retried(self):
        short=dict(self.good,technical_calculated=False,technical_status="insufficient_bars_for_sma200",
                   listing_status="current_master_identity_matched",sma200_applicability="not_yet_eligible")
        self.assertEqual(retry_candidates({"VAML":short,"VEDL":dict(self.good,corporate_action_suspected=True)}), ())
