"""Offline regression suite for full-universe overnight index reports."""
import os
import tempfile
import unittest
from contextlib import nullcontext
from datetime import date, datetime, time
from pathlib import Path
from unittest.mock import Mock, patch

import overnight_index_reports as n
import index_top5 as live


def make_universe(profile="moderate",count=100):
    return {
        "name":{"conservative":"Nifty 100","moderate":"Nifty Midcap 100",
                "aggressive":"Nifty Smallcap 100"}[profile],
        "cap":{"conservative":"Large Cap","moderate":"Mid Cap",
               "aggressive":"Small Cap"}[profile],
        "symbols":tuple("TEST%03d"%i for i in range(count)),
        "industries":{"TEST%03d"%i:"Sector%d"%(i%7) for i in range(count)},
        "source":"Official NSE constituent CSV", "asof":"29 Oct 2026"
    }


def evidence(profile="moderate",status="VALIDATED"):
    return dict(fund_status=status, fund_score=80 if status=="VALIDATED" else 91,
                fund_known=5, fund_reason="qualified" if status=="VALIDATED" else "eps_missing",
                roe=18.2, pe=24.3, de=.13, eps=8.1, quarter="2026-09-30")


def technical(sym,session="2026-10-29",signal="CONDITIONAL BUY",risk=5.):
    return dict(sym=sym,asof=session, tech_score=82, score=82,
                ltp=500.,chg=1.2,adx=27.1,rsi=61.,volx=1.8,
                risk_pct=risk,signal=signal,entry=505.,sl=480.,t1=555.,t2=580.)


class OvernightLedgerTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory()
        self.store=n.EvidenceStore("sqlite:///"+str(Path(self.t.name)/"ledger.db"))
        self.day=date(2026,10,29)
    def tearDown(self):
        self.store.db.close()
        self.t.cleanup()

    def test_mandatory_full_100_100_100_fundamental_attempts(self):
        for profile,count in (("conservative",100),("moderate",100),("aggressive",100)):
            universe=make_universe(profile,count)
            with patch.object(n,"get_index_universe",return_value=universe), \
                 patch("overnight_index_sources.collect_completed_index_histories",return_value={
                    sym:Mock(empty=False) for sym in universe["symbols"]}) as bulk, \
                 patch("top5_technical_ratings.technical_candidate",
                       side_effect=lambda sym,*args:technical(sym)) as candle, \
                 patch("top5_company_ratings.fetch_company_evidence",
                       side_effect=lambda *args:evidence(profile)) as fin:
                result=n.collect_profile(profile,self.store,self.day,delay_s=0)
            self.assertEqual(result["expected"],count)
            self.assertEqual(result["examined"],count)
            self.assertEqual(fin.call_count,count,
                             "Must NOT silently stop at 28 fundamentals")
            self.assertEqual(candle.call_count,count)
            self.assertEqual(len(bulk.call_args.args[0]),count)
            self.assertEqual(len(self.store.rows(self.day,profile)),count)
            with patch.object(n,"get_index_universe",return_value=universe), \
                 patch("overnight_index_sources.collect_completed_index_histories") as repeat, \
                 patch("top5_company_ratings.fetch_company_evidence") as duplicated:
                result=n.collect_profile(profile,self.store,self.day,delay_s=0)
                self.assertEqual(result["examined"],count)
                duplicated.assert_not_called()
                repeat.assert_not_called()

    def test_official_dummy_constituent_is_recorded_not_quoted_or_ranked(self):
        universe=make_universe("aggressive",100)
        members=list(universe["symbols"])
        members[-1]="DUMMYHEG"
        universe["symbols"]=tuple(members)
        universe["industries"]["DUMMYHEG"]="Capital Goods"
        with patch.object(n,"get_index_universe",return_value=universe), \
             patch("overnight_index_sources.collect_completed_index_histories",return_value={
                 sym:Mock(empty=False) for sym in members if sym!="DUMMYHEG"
             }) as price, \
             patch("top5_technical_ratings.technical_candidate",
                   side_effect=lambda sym,*a:technical(sym)), \
             patch("top5_company_ratings.fetch_company_evidence",
                   return_value=evidence("aggressive")) as financial:
            n.collect_profile("aggressive",self.store,self.day,delay_s=0)
        self.assertNotIn("DUMMYHEG",price.call_args.args[0])
        self.assertEqual(financial.call_count,99)
        row=self.store.row(self.day,"aggressive","DUMMYHEG")
        self.assertEqual(row["price_reason"],
                         "official_nse_nonstradable_placeholder")
        self.assertIsNone(row["technical"])
        self.assertEqual(row["fund_status"],"REJECTED")
        state,stats,body=n.render_snapshot(
            "aggressive",universe,self.store.rows(self.day,"aggressive"),self.day)
        self.assertEqual(stats["expected"],100)
        self.assertEqual(stats["price_fresh"],99)
        self.assertNotIn("DUMMYHEG</b>",body)

    def test_previously_unavailable_fundamentals_get_one_bounded_recovery(self):
        universe=make_universe("conservative",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"conservative",sym,{
                "symbol":sym,"membership_hash":digest,
                "fund_attempted":True,"fund_attempts":2,
                "fund_status":"UNVERIFIED",
                "fundamental":{"fund_reason":"provider_unavailable"},
                "technical":technical(sym)
            })
        with patch.object(n,"get_index_universe",return_value=universe), \
             patch("overnight_index_sources.collect_completed_index_histories") as bulk, \
             patch("top5_company_ratings.fetch_company_evidence",
                   return_value=evidence("conservative")) as fetch:
            n.collect_profile("conservative",self.store,self.day,delay_s=0)
            self.assertEqual(fetch.call_count,100)
            bulk.assert_not_called()
            n.collect_profile("conservative",self.store,self.day,delay_s=0)
            self.assertEqual(fetch.call_count,100)

    def test_no_ranked_top5_if_even_one_member_not_reviewed(self):
        universe=make_universe("moderate",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"][:-1]:
            self.store.write_row(self.day,"moderate",sym,{
                "symbol":sym,"trade_date":str(self.day),"membership_hash":digest,
                "fund_attempted":True,"fund_status":"VALIDATED",
                "fundamental":evidence(),"technical":technical(sym)
            })
        state,counts,body=n.render_snapshot("moderate",universe,
                                          self.store.rows(self.day,"moderate"),self.day)
        self.assertEqual(state,"PARTIAL")
        self.assertEqual(counts["reviewed"],99)
        self.assertIn("TOP 5 WITHHELD",body.upper())
        self.assertNotIn("1. TEST",body)
        self.assertIn("Not reviewed: 1",body)

    def test_changed_official_membership_revokes_stale_old_row_evidence(self):
        universe=make_universe("moderate",100)
        digest=n._member_hash(universe)
        old_digest="previous-official-membership"
        for i,sym in enumerate(universe["symbols"]):
            self.store.write_row(self.day,"moderate",sym,{
                "symbol":sym,"trade_date":str(self.day),
                "membership_hash":old_digest if i==0 else digest,
                "fund_attempted":True,"fund_status":"VALIDATED",
                "fundamental":evidence(),"technical":technical(sym)
            })
        state,stats,msg=n.render_snapshot("moderate",universe,
                                          self.store.rows(self.day,"moderate"),self.day)
        self.assertEqual(state,"PARTIAL")
        self.assertEqual(stats["reviewed"],99)
        self.assertEqual(stats["price_fresh"],99)
        self.assertEqual(stats["validated"],99)
        self.assertNotIn("1. TEST",msg)
        self.assertIn("TOP 5 WITHHELD",msg.upper())

    def test_morning_readiness_checks_all_profiles_and_exact_session(self):
        for profile,nmembers in (("conservative",100),("moderate",100),
                                 ("aggressive",100)):
            universe=make_universe(profile,nmembers)
            stats={"expected":nmembers,"reviewed":nmembers,
                   "price_fresh":nmembers,
                   "membership_hash":n._member_hash(universe)}
            for sym in universe["symbols"]:
                self.store.write_row(self.day,profile,sym,{
                    "symbol":sym,"membership_hash":stats["membership_hash"],
                    "fund_attempted":True,"technical":technical(sym)
                })
            self.store.save_report(self.day,profile,"READY",stats,"SYNTHETIC READY")
        state=n.readiness_check(self.store,self.day)
        # A synthetic READY summary with no actual qualifying Smallcap pick
        # must not satisfy the aggregate morning publication gate.
        self.assertFalse(state["ready"])
        self.assertEqual([row["ready"] for row in state["profiles"]],
                         [True, True, False])
        self.assertEqual([row["expected"] for row in state["profiles"]],
                         [100,100,100])
        # Without any real records on the following session, a healthy DB
        # never promotes the previous reports to current readiness.
        tomorrow=date(2026,10,30)
        self.assertFalse(n.readiness_check(self.store,tomorrow)["ready"])

    def test_readiness_rejects_partial_low_coverage_and_wrong_membership(self):
        u=make_universe("moderate",100)
        good={"expected":100,"reviewed":100,"price_fresh":95,
              "membership_hash":n._member_hash(u)}
        for sym in u["symbols"]:
            self.store.write_row(self.day,"moderate",sym,{
                "symbol":sym,"membership_hash":good["membership_hash"],
                "fund_attempted":True,
                "technical":technical(sym) if int(sym[-3:])<95 else None
            })
        for status,stat in (
            ("PARTIAL",good),
            ("READY",{**good,"reviewed":99}),
            ("READY",{**good,"price_fresh":80}),
            ("READY",{**good,"expected":28,"reviewed":28}),
            ("READY",{**good,"membership_hash":"MISSING"}),
        ):
            with self.subTest(status=status,stats=stat):
                self.store.save_report(self.day,"moderate",status,stat,"QA")
                outcome=n.readiness_check(self.store,self.day,("moderate",))
                self.assertFalse(outcome["ready"])
        self.store.save_report(self.day,"moderate","READY",good,"QA")
        self.assertTrue(n.readiness_check(
            self.store,self.day,("moderate",))["ready"])

    def test_legacy_midcap150_ready_record_is_rejected_after_midcap100_switch(self):
        # A former index's same-session READY text cannot masquerade as today's
        # official 100-member universe, even if the DB still holds its rows.
        old=make_universe("moderate",150)
        digest=n._member_hash(old)
        for sym in old["symbols"]:
            self.store.write_row(self.day,"moderate",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "technical":technical(sym)
            })
        self.store.save_report(
            self.day,"moderate","READY",
            {"expected":150,"reviewed":150,"price_fresh":150,
             "membership_hash":digest},"OLD MIDCAP150 PICK — NEVER RELEASE")
        gate=n.readiness_check(self.store,self.day,("moderate",))
        self.assertFalse(gate["ready"])
        reply=n.load_prepared_report("moderate",store=self.store,
                                    now=datetime(2026,10,30,8,5,tzinfo=n.IST))
        self.assertIn("withheld",reply.lower())
        self.assertNotIn("OLD MIDCAP150 PICK",reply)
        # The actual user-facing Mid Cap Top 5 renderer must enforce the gate
        # too; merely relabeling a 150-stock old row is not acceptable.
        from msk_daily_reports import render_latest_profile
        with patch.object(n, "EvidenceStore", return_value=nullcontext(self.store)):
            with self.assertRaisesRegex(ValueError, "midcap100_index_evidence_not_ready"):
                render_latest_profile(
                    "moderate", now=datetime(2026,10,30,8,5,tzinfo=n.IST))

    def test_readiness_rejects_orphan_summary_and_ledger_mismatch(self):
        universe=make_universe("conservative",100)
        digest=n._member_hash(universe)
        stats={"expected":100,"reviewed":100,"price_fresh":100,
               "membership_hash":digest}
        self.store.save_report(self.day,"conservative","READY",stats,"QA")
        self.assertFalse(n.readiness_check(
            self.store,self.day,("conservative",))["ready"],
            "READY summary without company records must fail closed")
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"conservative",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "technical":technical(sym)
            })
        self.assertTrue(n.readiness_check(
            self.store,self.day,("conservative",))["ready"])
        bad=universe["symbols"][0]
        self.store.write_row(self.day,"conservative",bad,{
            "symbol":bad,"membership_hash":digest,"fund_attempted":False,
            "technical":technical(bad)
        })
        self.assertFalse(n.readiness_check(
            self.store,self.day,("conservative",))["ready"])

    def test_repaired_financials_invalidate_outdated_ready_report(self):
        universe=make_universe("moderate",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"moderate",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"UNVERIFIED","technical":technical(sym)
            })
        with patch.object(n,"get_index_universe",return_value=universe):
            initial=n.finalize_profile("moderate",self.store,self.day)
        self.assertTrue(n.readiness_check(
            self.store,self.day,("moderate",))["ready"])
        symbol=universe["symbols"][0]
        fixed=self.store.row(self.day,"moderate",symbol)
        fixed["fund_status"]="VALIDATED"
        fixed["fundamental"]=evidence()
        self.store.write_row(self.day,"moderate",symbol,fixed)
        self.assertFalse(n.readiness_check(
            self.store,self.day,("moderate",))["ready"])
        hidden=n.load_prepared_report("moderate",store=self.store,
                         now=datetime(2026,10,30,8,10,tzinfo=n.IST))
        self.assertIn("withheld",hidden.lower())
        with patch.object(n,"get_index_universe",return_value=universe):
            updated=n.finalize_profile("moderate",self.store,self.day)
        self.assertEqual(updated["stats"]["validated"],1)
        self.assertTrue(n.readiness_check(
            self.store,self.day,("moderate",))["ready"])

    def test_impossible_candidate_count_cannot_be_released(self):
        universe=make_universe("conservative",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"conservative",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"UNVERIFIED","technical":technical(sym)
            })
        stats={"expected":100,"reviewed":100,"price_fresh":100,
               "membership_hash":digest,"validated":0,"provisional":0,
               "candidate_count":5}
        self.store.save_report(self.day,"conservative","READY",stats,
                               "FALSE FIVE PICKS")
        self.assertFalse(n.readiness_check(
            self.store,self.day,("conservative",))["ready"])

    def test_telegram_withholds_orphan_ready_and_missing_company_evidence(self):
        universe=make_universe("conservative",100)
        digest=n._member_hash(universe)
        stats={"expected":100,"reviewed":100,"price_fresh":100,
               "membership_hash":digest}
        self.store.save_report(self.day,"conservative","READY",stats,
                               "FALSE TOP 5 SUMMARY")
        now=datetime(2026,10,30,8,10,tzinfo=n.IST)
        message=n.load_prepared_report("conservative",store=self.store,now=now)
        self.assertIn("withheld",message.lower())
        self.assertNotIn("FALSE TOP 5 SUMMARY",message)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"conservative",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "technical":technical(sym)
            })
        self.assertEqual(
            n.load_prepared_report("conservative",store=self.store,now=now),
            "FALSE TOP 5 SUMMARY")
        self.store.write_row(self.day,"conservative",universe["symbols"][0],{
            "symbol":universe["symbols"][0],"membership_hash":digest,
            "fund_attempted":False,"technical":technical(universe["symbols"][0])
        })
        self.assertIn("withheld",n.load_prepared_report(
            "conservative",store=self.store,now=now).lower())

    def test_missing_eps_is_unverified_and_never_ranked(self):
        universe=make_universe("conservative",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"conservative",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"PRELIMINARY",
                "fundamental":evidence(status="PRELIMINARY"),
                "technical":technical(sym)
            })
        state,stats,body=n.render_snapshot("conservative",universe,
                                             self.store.rows(self.day,"conservative"),self.day)
        self.assertEqual(state,"READY")
        self.assertEqual(stats["validated"],0)
        self.assertIn("No fully rule-validated conditional setups",body)
        self.assertNotIn("1. TEST",body)
        self.assertIn("Provisional 100",body)

    def test_wait_watchlist_contains_reasons_but_never_buy_entries(self):
        universe=make_universe("moderate",100)
        digest=n._member_hash(universe)
        for i,sym in enumerate(universe["symbols"]):
            tech=technical(sym,signal="WAIT",risk=9.2 if i<3 else 17.2)
            tech["signal_reasons"]=["breakout_not_confirmed"]
            tech["tech_score"]=85 if i<3 else 50
            self.store.write_row(self.day,"moderate",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"VALIDATED" if i<3 else "UNVERIFIED",
                "fundamental":evidence(),
                "technical":tech
            })
        state,stats,body=n.render_snapshot(
            "moderate",universe,self.store.rows(self.day,"moderate"),self.day)
        self.assertEqual(state,"READY")
        self.assertEqual(stats["candidate_count"],0)
        self.assertIn("RESEARCH WATCHLIST ONLY",body)
        self.assertIn("breakout not confirmed",body)
        self.assertIn("planned stop risk 9.2%",body)
        self.assertNotIn("planned stop risk 17.2%",body)
        self.assertIn("TEST000",body)
        self.assertNotIn("Conditional entry",body)

    def test_excess_risk_waits_never_enter_watchlist(self):
        universe=make_universe("conservative",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            tech=technical(sym,signal="WAIT",risk=20.0)
            self.store.write_row(self.day,"conservative",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"VALIDATED","fundamental":evidence(),
                "technical":tech
            })
        state,stats,body=n.render_snapshot(
            "conservative",universe,self.store.rows(self.day,"conservative"),self.day)
        self.assertEqual(state,"READY")
        self.assertEqual(stats["candidate_count"],0)
        self.assertIn("Data review: <b>COMPLETE</b>", body)
        self.assertIn("Entry setups: <b>0/5 — NO ENTRY CONFIRMED</b>", body)
        self.assertNotIn("Report status: <b>READY</b>", body)
        self.assertIn("No research watchlist passes",body)
        self.assertNotIn("RESEARCH WATCHLIST ONLY",body)
        self.assertNotIn("Conditional entry",body)

    def test_no_picks_explains_wait_without_fabricating_buy(self):
        universe=make_universe("moderate",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            signal=technical(sym,signal="WAIT")
            self.store.write_row(self.day,"moderate",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"VALIDATED","fundamental":evidence(),
                "technical":signal
            })
        state,stats,body=n.render_snapshot(
            "moderate",universe,self.store.rows(self.day,"moderate"),self.day
        )
        self.assertEqual(state,"READY")
        self.assertEqual(stats["candidate_count"],0)
        self.assertIn("all 100 financially rule-qualified stocks currently show wait",body.lower())
        self.assertIn("No Top 5 issued",body)
        self.assertNotIn("Conditional entry",body)

    def test_old_smallcap250_report_is_blocked_from_smallcap100_button(self):
        # Even the old index's 250 valid records must not be relabeled 100.
        universe=make_universe("aggressive",250)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"aggressive",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"VALIDATED","technical":technical(sym),
            })
        stats={"expected":250,"reviewed":250,"price_fresh":250,
               "membership_hash":digest,"candidate_count":1}
        self.store.save_report(self.day,"aggressive","READY",stats,
                               "OLD SMALLCAP250 PICK -- NEVER RELEASE")
        self.assertFalse(n.readiness_check(
            self.store,self.day,("aggressive",))["ready"])
        from msk_daily_reports import render_latest_profile
        with patch.object(n,"EvidenceStore",return_value=nullcontext(self.store)):
            with self.assertRaisesRegex(ValueError,
                                         "smallcap100_index_evidence_not_ready"):
                render_latest_profile(
                    "aggressive",now=datetime(2026,10,30,8,5,tzinfo=n.IST))

    def test_midcap100_full_new_ledger_ignores_old_150_extras(self):
        universe=make_universe("moderate",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"moderate",sym,{
                "symbol":sym,"membership_hash":digest,
                "fund_attempted":True,"fund_status":"VALIDATED",
                "technical":technical(sym)
            })
        self.store.write_row(self.day,"moderate","EXTRAOLD150",{
            "symbol":"EXTRAOLD150","membership_hash":"old-index-membership",
            "fund_attempted":True,"fund_status":"VALIDATED",
            "technical":technical("EXTRAOLD150"),
        })
        self.store.save_report(self.day,"moderate","READY",{
            "expected":100,"reviewed":100,"price_fresh":100,
            "membership_hash":digest},"CURRENT MIDCAP100")
        self.assertTrue(n.readiness_check(
            self.store,self.day,("moderate",))["ready"])

    def test_smallcap100_full_new_ledger_ignores_old_250_extras(self):
        # Verified new-issuer rows win, old entries do not count toward readiness.
        current=make_universe("aggressive",100)
        new_hash=n._member_hash(current)
        old_hash="old-index-membership"
        for sym in current["symbols"]:
            self.store.write_row(self.day,"aggressive",sym,{
                "symbol":sym,"membership_hash":new_hash,
                "fund_attempted":True,"fund_status":"VALIDATED",
                "technical":technical(sym)
            })
        self.store.write_row(self.day,"aggressive","EXTRAOLD250",{
            "symbol":"EXTRAOLD250","membership_hash":old_hash,
            "fund_attempted":True,"fund_status":"VALIDATED",
            "technical":technical("EXTRAOLD250"),
        })
        stats={"expected":100,"reviewed":100,"price_fresh":100,
               "membership_hash":new_hash,"candidate_count":1}
        self.store.save_report(self.day,"aggressive","READY",stats,"CURRENT 100")
        gate=n.readiness_check(self.store,self.day,("aggressive",))
        self.assertTrue(gate["ready"])

    def test_smallcap_complete_but_zero_candidates_is_not_ready(self):
        universe=make_universe("aggressive",100)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"aggressive",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"VALIDATED","fundamental":evidence(),
                "technical":technical(sym,signal="WAIT")
            })
        with patch.object(n,"get_index_universe",return_value=universe):
            report=n.finalize_profile("aggressive",self.store,self.day)
        self.assertEqual(report["state"],"NO_CANDIDATES")
        self.assertEqual(report["stats"]["candidate_count"],0)
        self.assertFalse(n.readiness_check(
            self.store,self.day,("aggressive",))["ready"])
        msg=n.load_prepared_report(
            "aggressive",store=self.store,
            now=datetime(2026,10,30,8,10,tzinfo=n.IST))
        self.assertIn("SCREENING COMPLETE — NO QUALIFYING SETUP TODAY",msg)
        self.assertNotIn("1. TEST",msg)

        # The actual button may deliver a verified no-setup result without
        # promoting the report to trade readiness, even with a newer row present.
        from msk_daily_reports import render_latest_profile
        self.store.save_report("2026-10-30", "aggressive", "PARTIAL", {}, "NEWER PARTIAL")
        with patch.object(n,"EvidenceStore",return_value=nullcontext(self.store)):
            output = render_latest_profile("aggressive", now=datetime(2026,10,30,16,45,tzinfo=n.IST))
            self.assertIn("SCREENING COMPLETE — NO QUALIFYING SETUP TODAY", output)
            self.assertIn("No stock met the Small Cap entry rules", output)
            self.assertIn("Financial reviews: 100/100", output)
            self.assertIn("Data as of 2026-10-29", output)
            self.assertNotIn("1. TEST", output)
            for sym in universe["symbols"][:5]:
                row = self.store.row(self.day, "aggressive", sym)
                row["price_reason"] = "ok"
                row["fundamental"]["profit_growth"] = 14.0
                self.store.write_row(self.day, "aggressive", sym, row)
            watchlist = render_latest_profile("aggressive", now=datetime(2026,10,30,16,45,tzinfo=n.IST))
            self.assertIn("No stock met the Small Cap entry rules", watchlist)
            self.assertEqual(watchlist.count("Status: <b>WAIT</b>"), 5)
            self.assertNotIn("Status: <b>BUY</b>", watchlist)
            self.store.write_row(self.day,"aggressive",universe["symbols"][0],{})
            with self.assertRaisesRegex(ValueError, "smallcap100_index_evidence_not_ready"):
                render_latest_profile("aggressive", now=datetime(2026,10,30,16,45,tzinfo=n.IST))

    def test_report_availability_cli_accepts_only_verified_no_setup(self):
        universe=make_universe("aggressive",99)
        digest=n._member_hash(universe)
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"aggressive",sym,{
                "symbol":sym,"membership_hash":digest,"fund_attempted":True,
                "fund_status":"VALIDATED","fundamental":evidence(),
                "technical":technical(sym,signal="WAIT")
            })
        with patch.object(n,"get_index_universe",return_value=universe):
            result=n.finalize_profile("aggressive",self.store,self.day)
        self.assertEqual(result["state"],"NO_CANDIDATES")
        args=["check-readiness","--profile","aggressive","--session",str(self.day)]
        with patch.object(n,"EvidenceStore",return_value=nullcontext(self.store)), \
             patch("builtins.print"):
            self.assertEqual(n.main(args),2)
            self.assertEqual(n.main(args+["--allow-no-candidates"]),0)
            self.store.write_row(self.day,"aggressive",universe["symbols"][0],{})
            self.assertEqual(n.main(args+["--allow-no-candidates"]),2)
        message=n.load_prepared_report("aggressive",store=self.store,
            now=datetime(2026,10,30,8,10,tzinfo=n.IST))
        self.assertIn("withheld",message.lower())

    def test_membership_survives_restart_during_provider_outage(self):
        from index_constituents import _OFFICIAL_MIRROR

        now = datetime(2026, 10, 29, 18, tzinfo=n.IST)

        class FixedClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else now.astimezone(tz)

        for profile, count in (("conservative", 100), ("aggressive", 99)):
            with self.subTest(profile=profile):
                universe = dict(make_universe(profile, count),
                                source_urls=[_OFFICIAL_MIRROR + n.INDEXES[profile]["filename"]])
                with patch.object(n, "datetime", FixedClock), patch.object(
                        n, "get_index_universe", return_value=universe):
                    n._session_universe(profile, self.store, self.day)
                with n.EvidenceStore(self.store.url) as reopened, patch.object(
                        n, "get_index_universe", side_effect=RuntimeError("NSE unavailable")):
                    saved = n._session_universe(profile, reopened, self.day)
                    self.assertEqual(saved["symbols"], universe["symbols"])
                    with self.assertRaisesRegex(RuntimeError, "NSE unavailable"):
                        n._session_universe(profile, reopened, date(2026, 10, 30))

    def test_recovery_cli_keeps_explicit_session_and_quarter_hour_budget(self):
        with patch.object(n,"EvidenceStore",return_value=nullcontext(self.store)), \
             patch.object(n,"collect_profile",return_value={"session":str(self.day)}) as collect, \
             patch.object(n,"finalize_profile",return_value={"state":"PARTIAL","stats":{}}) as finalize, \
             patch("builtins.print"):
            n.main(["run","--profile","moderate","--session",str(self.day),
                    "--budget-hours","0.25"])
        collect.assert_called_once_with("moderate",self.store,self.day,
                                       delay_s=0.8,max_seconds=900)
        finalize.assert_called_once_with("moderate",self.store,str(self.day))

    def test_scheduled_finalizer_resumes_only_incomplete_same_session(self):
        workflow=(Path(__file__).resolve().parent.parent /
                  ".github/workflows/msk-index-overnight.yml").read_text(encoding="utf-8")
        self.assertIn('slot=(--scheduled-time 08:05 --allow-no-candidates)',workflow)
        self.assertIn('_session(scheduled_time="07:13")',workflow)
        self.assertIn('needs_recovery=false',workflow)
        self.assertIn('if [ "$rc" -ne 2 ]; then exit "$rc"; fi',workflow)
        self.assertEqual(workflow.count("if: steps.finalize.outputs.needs_recovery == 'true'"),2)
        self.assertIn('--session "$SESSION" --pause 0.8 --budget-hours 0.25',workflow)
        self.assertIn('--session "$SESSION" --allow-no-candidates',workflow)

    def test_current_complete_rule_gated_watchlist_and_risk_limit(self):
        universe=make_universe("aggressive",100)
        h=n._member_hash(universe)
        for i,sym in enumerate(universe["symbols"]):
            self.store.write_row(self.day,"aggressive",sym,{
                "symbol":sym,"membership_hash":h,"fund_attempted":True,
                "fund_status":"VALIDATED" if i<10 else "PRELIMINARY",
                "fundamental":evidence(status="VALIDATED" if i<10 else "PRELIMINARY"),
                "technical":technical(sym,risk=25. if i==0 else 6.)
            })
        state,stats,body=n.render_snapshot("aggressive",universe,
                                         self.store.rows(self.day,"aggressive"),self.day)
        self.assertEqual(state,"READY")
        self.assertEqual(stats["reviewed"],100)
        self.assertEqual(stats["price_fresh"],100)
        self.assertGreaterEqual(stats["eligible_count"],7)
        self.assertNotIn("TEST000</b>",body) # 25% stop too wide
        self.assertIn("Conditional entry",body)
        self.assertIn("Issuer filing independently audited",body)
        self.store.save_report(self.day,"aggressive",state,stats,body)
        shown=n.load_prepared_report("aggressive",store=self.store,
              now=datetime(2026,10,30,8,10,tzinfo=n.IST))
        self.assertIn("Nifty Smallcap 100",shown)
        self.assertIn("100/100",shown)
        self.assertEqual(self.store.get_report("aggressive")["state"],"READY")

    def test_conservative_collection_requires_intact_session_roster(self):
        roster = make_universe("conservative")
        rows = {sym: dict(symbol=sym, trade_date=str(self.day),
                          membership_hash=n._member_hash(roster), index_source=roster["source"])
                for sym in roster["symbols"]}
        recover = n._collected_conservative_membership
        self.assertEqual(recover(rows, self.day)["symbols"], roster["symbols"])
        sym = roster["symbols"][0]
        for field in ("symbol", "membership_hash", "trade_date", "index_source"):
            changed = dict(rows)
            changed[sym] = dict(rows[sym], **{field: "invalid"})
            self.assertIsNone(recover(changed, self.day))
        del rows[sym]
        self.assertIsNone(recover(rows, self.day))

    def test_stale_market_candles_cannot_generate_overnight_ready(self):
        universe=make_universe("conservative",100)
        with patch.object(n,"get_index_universe",return_value=universe), \
             patch("overnight_index_sources.collect_completed_index_histories",return_value={
               sym:Mock(empty=False) for sym in universe["symbols"]}), \
             patch("top5_technical_ratings.technical_candidate",
                   side_effect=lambda sym,*a:technical(sym,"2026-10-28")), \
             patch("top5_company_ratings.fetch_company_evidence",
                   return_value=evidence()):
            n.collect_profile("conservative",self.store,self.day,delay_s=0)
        with patch.object(n,"get_index_universe",side_effect=AssertionError("redundant HTTP")):
            ready=n.finalize_profile("conservative",self.store,self.day)
        self.assertEqual(ready["state"],"PARTIAL")
        self.assertEqual(ready["stats"]["price_fresh"],0)
        self.assertIn("SCREENING INCOMPLETE — VERIFIED DATA PENDING",ready["text"])
        self.assertIn("current-session price records: 0/100",ready["text"])
        self.assertIn("Data as of",ready["text"])
        self.assertIn("not ready",n.load_prepared_report("conservative",store=self.store,
              now=datetime(2026,11,12,10,tzinfo=n.IST)).lower())

    def test_shared_nse_recovery_preserves_validated_financials(self):
        import pandas as pd
        universe=make_universe("conservative",2)
        digest=n._member_hash(universe)
        repaired=pd.DataFrame({"Close":[100.]})
        repaired.attrs["history_source"]="Yahoo raw OHLCV + NSE final archive"
        for sym in universe["symbols"]:
            self.store.write_row(self.day,"conservative",sym,{
                "membership_hash":digest,"fund_attempted":True,
                "fund_status":"VALIDATED","fundamental":evidence(),
                "technical":None})
        with patch.object(n,"get_index_universe",return_value=universe), \
             patch("overnight_index_sources.collect_completed_index_histories",return_value={
                 sym:repaired for sym in universe["symbols"]}) as collect, \
             patch("top5_technical_ratings.technical_candidate",side_effect=lambda sym,*a:technical(sym)), \
             patch("top5_company_ratings.fetch_company_evidence") as financial:
            result=n.collect_profile("conservative",self.store,self.day,delay_s=0)
            financial.assert_not_called()
            self.assertEqual(result["history_verified"],2)
            self.assertEqual(collect.call_args.args[0],["TEST000","TEST001"])
        for row in self.store.rows(self.day,"conservative").values():
            self.assertEqual(row["price_reason"],"ok")
            self.assertEqual(row["price_source"],"Yahoo raw OHLCV + NSE final archive")
            self.assertEqual(row["fund_status"],"VALIDATED")
            self.assertEqual(row["fundamental"],evidence())

    def test_exact_history_collection_100_and_shared_recovery(self):
        import pandas as pd
        from overnight_index_sources import collect_completed_index_histories
        symbols=["TEST%03d"%i for i in range(100)]
        dates=pd.bdate_range(end=self.day,periods=100)
        fresh=pd.DataFrame(dict(Open=100.,High=101.,Low=99.,Close=100.,Volume=1000.),index=dates)
        stale=fresh.iloc[:-1]
        batches=[]
        def download(**kw):
            batches.append(kw["tickers"])
            self.assertEqual(kw["period"],"1y")
            self.assertFalse(kw["auto_adjust"])
            return pd.concat({sym:stale for sym in kw["tickers"]},axis=1)
        with patch("smart_chart_eod_recovery.ArchiveRecovery") as recovery, \
             patch("smart_chart_eod_recovery.yahoo_host_history") as alternate:
            recovery.return_value.return_value=fresh
            got=collect_completed_index_histories(symbols,self.day,download=download)
            recovery.assert_called_once_with([s+".NS" for s in symbols],str(self.day))
            self.assertEqual(recovery.return_value.call_count,100)
            alternate.assert_not_called()
        self.assertEqual([len(x) for x in batches],[20]*5)
        self.assertEqual(set(got),set(symbols))
        self.assertTrue(all(f.attrs["history_source"]=="Yahoo raw OHLCV + NSE final archive"
                            for f in got.values()))

    def test_missing_history_alternate_only_and_no_stale_acceptance(self):
        import pandas as pd
        from overnight_index_sources import collect_completed_index_histories
        dates=pd.bdate_range(end=self.day,periods=100)
        fresh=pd.DataFrame(dict(Open=100.,High=101.,Low=99.,Close=100.,Volume=1000.),index=dates)
        with patch("smart_chart_eod_recovery.ArchiveRecovery") as recovery, \
             patch("smart_chart_eod_recovery.yahoo_host_history",side_effect=[fresh,fresh.iloc[:-1]]) as alternate, \
             patch("overnight_index_sources._verified_full_history_alternate",return_value=None) as independent:
            recovery.return_value.return_value=None
            got=collect_completed_index_histories(["ONE","TWO","THREE"],self.day,
                download=lambda **kw:pd.concat({"ONE.NS":fresh},axis=1))
        self.assertEqual(set(got),{"ONE","TWO"})
        self.assertEqual([c.args[0] for c in alternate.call_args_list],["TWO.NS","THREE.NS"])
        self.assertEqual([c.args[0] for c in independent.call_args_list],["THREE"])

    def test_rejected_partial_final_open_reconciles_only_with_exact_prior(self):
        import pandas as pd
        from overnight_index_sources import _reconcile_rejected_final_observation
        from smart_chart_eod_recovery import ArchiveRecovery
        from portfolio_doctor_live import previous_doctor_session
        prior=previous_doctor_session(self.day)
        dates=pd.bdate_range(end=prior,periods=100)
        prefix=pd.DataFrame(dict(Open=100.,High=101.,Low=99.,Close=100.,Volume=1000.),index=dates)
        target=pd.DataFrame({"Open":[103.],"High":[float("nan")],"Low":[float("nan")],
                             "Close":[float("nan")],"Volume":[0.]},index=[pd.Timestamp(self.day)])
        raw=pd.concat([prefix,target])
        original=raw.copy()
        old=dict(Open=100.,High=101.,Low=99.,Close=100.,Volume=1000.,PreviousClose=100.)
        latest=dict(Open=100.,High=104.,Low=98.,Close=102.,Volume=1200.,PreviousClose=100.)
        for prior_row,latest_row,allowed in (
            (old,latest,True),(dict(old,Volume=999.),latest,False),
            (old,dict(latest,PreviousClose=90.),False),(old,None,False)):
            fetch=Mock(side_effect=lambda day,symbols:{"ONE.NS":latest_row if day==self.day else prior_row})
            recovery=ArchiveRecovery(["ONE.NS"],self.day,fetch=fetch)
            result=_reconcile_rejected_final_observation("ONE.NS",raw,recovery)
            if allowed:
                self.assertIsNotNone(result)
                self.assertEqual(result.iloc[-1].Close,102.)
                pd.testing.assert_frame_equal(result.iloc[:-1],prefix,check_freq=False,check_dtype=False)
                self.assertIsNotNone(_reconcile_rejected_final_observation("ONE.NS",raw,recovery))
                self.assertEqual(fetch.call_count,2)
            else:
                self.assertIsNone(result)
        pd.testing.assert_frame_equal(raw,original)

    def test_independent_full_history_requires_two_official_overlaps(self):
        import pandas as pd
        from overnight_index_sources import _verified_full_history_alternate
        from portfolio_doctor_live import previous_doctor_session
        from smart_chart_eod_recovery import ArchiveRecovery
        dates=pd.bdate_range(end=self.day,periods=100)
        fresh=pd.DataFrame(dict(Open=100.,High=101.,Low=99.,Close=100.,Volume=1000.),index=dates)
        prior=previous_doctor_session(self.day)
        official=dict(Open=100.,High=101.,Low=99.,Close=100.,Volume=1000.,PreviousClose=100.)
        fetch=Mock(return_value={"ONE.NS":official})
        recovery=ArchiveRecovery(["ONE.NS"],self.day,fetch=fetch)
        bad=fresh.copy()
        bad.loc[bad.index[-2],"Volume"]=999.
        bad2=fresh.copy()
        bad2.loc[bad2.index[-1],"Close"]=99.5
        providers=(("bad overlap",lambda:bad),("bad last",lambda:bad2))
        self.assertIsNone(_verified_full_history_alternate("ONE",self.day,recovery,providers=providers))
        got=_verified_full_history_alternate("ONE",self.day,recovery,
                    providers=providers+(("valid",lambda:fresh),))
        self.assertIsNotNone(got)
        self.assertEqual(got.attrs["history_source"],"valid + NSE final overlap")
        self.assertEqual(fetch.call_count,2)
        self.assertEqual(set(recovery.archives),{self.day,prior})

    def test_independent_prior_history_then_verified_final_archive(self):
        import pandas as pd
        from overnight_index_sources import _verified_full_history_alternate
        from portfolio_doctor_live import previous_doctor_session
        from smart_chart_eod_recovery import ArchiveRecovery
        prior=previous_doctor_session(self.day)
        dates=pd.bdate_range(end=prior,periods=100)
        stale=pd.DataFrame(dict(Open=100.,High=101.,Low=99.,Close=100.,Volume=1000.),index=dates)
        official=dict(Open=100.,High=101.,Low=99.,Close=100.,Volume=1000.,PreviousClose=100.)
        for mismatch in (False,True):
            raw=stale.copy()
            if mismatch:
                raw.iloc[-1,raw.columns.get_loc("Volume")]=999.
            fetch=Mock(return_value={"ONE.NS":official})
            recovery=ArchiveRecovery(["ONE.NS"],self.day,fetch=fetch)
            with patch("smart_chart_nse_history.official_nse_chart_history",return_value=None), \
                 patch("overnight_index_sources.fetch_tej_history",side_effect=[None,raw]) as tej:
                result=_verified_full_history_alternate("ONE",self.day,recovery)
            self.assertEqual([call.args for call in tej.call_args_list],[("ONE",self.day),("ONE",prior)])
            self.assertEqual(fetch.call_count,2)
            if mismatch:
                self.assertIsNone(result)
            else:
                self.assertIsNotNone(result)
                self.assertEqual(result.index[-1].date(),self.day)
                self.assertEqual(len(result),101)
                self.assertIn("TejHQ prior history",result.attrs["history_source"])

    def test_cleaning_nan_and_store_documented_no_connection(self):
        self.assertIsNone(n._clean(float("nan")))
        self.assertEqual(n._clean({"x":float("inf")}),{"x":None})
        with self.assertRaises(RuntimeError):
            n.EvidenceStore("")
        with self.assertRaises(ValueError):
            n.EvidenceStore("ftp://unknown")

    def test_buttons_fail_closed_on_missing_prepared_report_not_old_scan(self):
        with patch.dict(os.environ,{"MSK_INDEX_PREPARED_ONLY":"1"}), \
             patch("msk_daily_reports.render_latest_profile",return_value="⏳ Next EOD report is being prepared") as ready, \
             patch.object(live,"_build_index_top5") as heavy:
            answer=live.request_index_top5("moderate",42,lambda *a:None)
            self.assertIn("being prepared",answer)
            ready.assert_called_once_with("moderate")
            heavy.assert_not_called()
        self.assertEqual(live.request_index_top5("invalid",42,lambda *a:None),"❌ Unknown index profile.")

    def test_button_does_not_show_yesterdays_old_quote_as_today(self):
        self.store.save_report("2026-10-28","moderate","READY",
          {"reviewed":100},"OLD SESSION: DO NOT SHOW AS LIVE")
        text=n.load_prepared_report("moderate",store=self.store,
            now=datetime(2026,10,30,8,5,tzinfo=n.IST))
        self.assertIn("expected completed NSE session 2026-10-29",text)
        self.assertNotIn("OLD SESSION: DO NOT SHOW AS LIVE",text)

    def test_target_session_previous_trading_weekday_without_invented_holiday(self):
        with patch.object(n,"datetime",wraps=datetime) as clock:
            clock.now.return_value=datetime(2026,10,30,7,55,tzinfo=n.IST)
            self.assertEqual(n._session(),date(2026,10,29))
            clock.now.return_value=datetime(2026,11,2,7,40,tzinfo=n.IST)
            self.assertEqual(n._session(),date(2026,10,30))

    def test_delayed_morning_job_stays_on_its_original_nse_session(self):
        from datetime import timezone

        # 8 December's readiness job actually started at 19:06 IST.
        delayed = datetime(2026,12,8,13,36,tzinfo=timezone.utc)
        self.assertEqual(n._session(now=delayed), date(2026,12,8))
        for slot in ("05:13", "07:13", "08:05"):
            with self.subTest(slot=slot):
                self.assertEqual(n._session(now=delayed, scheduled_time=slot), date(2026,12,7))
        late_evening = datetime(2026,12,9,1,30,tzinfo=n.IST)
        self.assertEqual(n._session(now=late_evening, scheduled_time="22:13"), date(2026,12,8))
        self.assertEqual(n._session(now=delayed, scheduled_time="17:13"), date(2026,12,8))

    def test_rerun_uses_original_workflow_day_not_current_runner_day(self):
        now = datetime(2026, 12, 17, 23, 20, tzinfo=n.IST)
        with patch.dict(os.environ, {
            "MSK_SCHEDULED_RUN_CREATED_AT": "2026-12-15T13:00:00+00:00",
        }):
            self.assertEqual(n._session(now=now, scheduled_time="22:13"), date(2026, 12, 15))
        with patch.dict(os.environ, {
            "MSK_SCHEDULED_RUN_CREATED_AT": "2026-12-15T17:03:00+00:00",
        }):
            self.assertEqual(n._session(now=now, scheduled_time="05:13"), date(2026, 12, 15))

    def test_button_session_uses_reviewed_exchange_holiday_and_final_file_buffer(self):
        self.assertEqual(n._session(now=datetime(2026,12,9,16,59,tzinfo=n.IST)), date(2026,12,8))
        self.assertEqual(n._session(now=datetime(2026,12,9,17,0,tzinfo=n.IST)), date(2026,12,9))
        self.assertEqual(n._session(now=datetime(2026,12,25,19,0,tzinfo=n.IST)), date(2026,12,24))



@patch.dict(os.environ, {"MSK_RESEARCH_ONLY": "1"})
class IndependentFundamentalProviderTests(unittest.TestCase):
    def test_statement_failure_keeps_available_ratios_not_provider_unavailable(self):
        from top5_company_ratings import fetch_company_evidence
        ratios={"roe":18.5,"pe":22.1,"eps":12.3}
        with patch("fundamentals.get_fundamentals",return_value=ratios), \
             patch("research_data.get_statements",
                   side_effect=TimeoutError("provider offline")):
            result=fetch_company_evidence("SBIN","Financial Services",
                                          "moderate",date(2026,10,29))
        self.assertNotEqual(result["fund_reason"],"provider_unavailable")
        self.assertEqual(result["roe"],18.5)
        self.assertNotEqual(result["fund_status"],"VALIDATED")

    def test_ratio_failure_preserves_statement_provider_reason(self):
        from top5_company_ratings import fetch_company_evidence
        with patch("fundamentals.get_fundamentals",
                   side_effect=TimeoutError("ratios offline")), \
             patch("research_data.get_statements",return_value={
                 "source":"Screener.in","years":[],"quarters":[]}):
            result=fetch_company_evidence("SBIN","Financial Services",
                                          "moderate",date(2026,10,29))
        self.assertNotEqual(result["fund_reason"],"provider_unavailable")
        self.assertNotEqual(result["fund_status"],"VALIDATED")

    def test_both_providers_offline_remains_unverified(self):
        from top5_company_ratings import fetch_company_evidence
        with patch("fundamentals.get_fundamentals",
                   side_effect=TimeoutError("offline")), \
             patch("research_data.get_statements",
                   side_effect=TimeoutError("offline")):
            result=fetch_company_evidence("SBIN","Financial Services",
                                          "moderate",date(2026,10,29))
        self.assertEqual(result["fund_reason"],"provider_unavailable")
        self.assertEqual(result["fund_status"],"UNVERIFIED")


class ResearchWorkerConfigTests(unittest.TestCase):
    def test_finance_only_worker_does_not_require_telegram_secret(self):
        import subprocess
        import sys
        env=dict(os.environ)
        env.pop("TELEGRAM_TOKEN",None)
        env["MSK_RESEARCH_ONLY"]="1"
        outcome=subprocess.run(
            [sys.executable,"-c","import config; assert config.TELEGRAM_TOKEN == ''"],
            env=env,capture_output=True,text=True,timeout=15
        )
        self.assertEqual(outcome.returncode,0,outcome.stderr[:300])

    def test_normal_bot_requires_actual_telegram_secret(self):
        import subprocess
        import sys
        env=dict(os.environ)
        env.pop("TELEGRAM_TOKEN",None)
        env.pop("MSK_RESEARCH_ONLY",None)
        outcome=subprocess.run(
            [sys.executable,"-c","import config"],env=env,
            capture_output=True,text=True,timeout=15
        )
        self.assertNotEqual(outcome.returncode,0)
        self.assertIn("TELEGRAM_TOKEN",outcome.stderr)


class OptionalFallbackSafetyTests(unittest.TestCase):
    def test_no_telegram_secret_does_not_abort_bulk_price_download(self):
        import sys
        import market_data
        # A disabled legacy data engine cannot prevent valid Yahoo bulk rows
        # from being returned or a missing stock from being recorded.
        valid=Mock(empty=False)
        with patch.dict(sys.modules, {"data_engine": None}), \
             patch.object(market_data, "_download_chunk",
                          return_value={"RELIANCE.NS": valid}):
            result=market_data.bulk_history(
                ["RELIANCE", "DUMMYHEG"], "6mo", retries=0
            )
        self.assertIn("RELIANCE",result)
        self.assertNotIn("DUMMYHEG",result)


class TejFallbackTests(unittest.TestCase):
    def test_keyless_response_is_symbol_checked_and_session_checked(self):
        from overnight_index_sources import fetch_tej_history
        points=[]
        for i in range(99,-1,-1):
            day=date(2026,10,29)-n.timedelta(days=i)
            v=400+i*.3
            points.append(dict(date=day.isoformat(),open=v,high=v+3,
                               low=v-2,close=v+1,volume=85000))
        res=Mock(status_code=200)
        res.json.return_value={"meta":{"symbol":"BEL","exchange":"NSE"},"data":points}
        http=Mock(get=Mock(return_value=res))
        chart=fetch_tej_history("BEL",date(2026,10,29),http=http)
        self.assertIsNotNone(chart)
        self.assertEqual(len(chart),100)
        self.assertEqual(chart.index[-1].date().isoformat(),"2026-10-29")
        self.assertEqual(chart.iloc[-1]["Close"],401)
        self.assertTrue(http.get.call_args.args[0].endswith("/BEL"))
        res.json.return_value["meta"]["symbol"]="AAPL"
        self.assertIsNone(fetch_tej_history("BEL",date(2026,10,29),http=http))
        res.json.return_value["meta"]["symbol"]="BEL"
        res.json.return_value["data"][-1]["close"]=999999
        self.assertIsNone(fetch_tej_history("BEL",date(2026,10,29),http=http))

    def test_secondary_source_rejects_nan_and_infinite_prices(self):
        from overnight_index_sources import fetch_tej_history
        import math
        points=[]
        for i in range(99,-1,-1):
            day=date(2026,10,29)-n.timedelta(days=i)
            points.append(dict(date=day.isoformat(),open=100.,high=103.,
                               low=99.,close=101.,volume=5000))
        response=Mock(status_code=200)
        response.json.return_value={
            "meta":{"symbol":"BEL","exchange":"NSE"},"data":points}
        client=Mock(get=Mock(return_value=response))
        for field,nonfinite in (("close",float("nan")),
                                ("high",float("inf")),
                                ("volume",-float("inf"))):
            with self.subTest(field=field):
                points[-1][field]=nonfinite
                self.assertIsNone(fetch_tej_history("BEL",date(2026,10,29),http=client))
                points[-1][field]={"close":101.,"high":103.,"volume":5000}[field]

    def test_unavailable_primary_prices_get_secondary_EOD_without_provisional_topfive(self):
        universe=make_universe("conservative",100)
        with tempfile.TemporaryDirectory() as temp:
            with n.EvidenceStore("sqlite:///"+str(Path(temp)/"x.db")) as store:
                with patch.object(n,"get_index_universe",return_value=universe), \
                     patch.dict(os.environ,{"MSK_INDEX_TEJ_FALLBACK":"1"}), \
                     patch("overnight_index_sources.collect_completed_index_histories",return_value={}), \
                     patch("overnight_index_sources.fetch_tej_history",
                           return_value=Mock(empty=False)) as alternate, \
                     patch("top5_technical_ratings.technical_candidate",
                           side_effect=lambda sym,*args:technical(sym)), \
                     patch("top5_company_ratings.fetch_company_evidence",
                           return_value=evidence("conservative",status="PRELIMINARY")):
                    n.collect_profile("conservative",store,date(2026,10,29),delay_s=0)
                values=store.rows("2026-10-29","conservative")
                self.assertEqual(alternate.call_count,100)
                self.assertEqual(values["TEST000"]["price_source"],
                                 "TejHQ / NSE bhavcopy (raw EOD)")
                state,stats,msg=n.render_snapshot("conservative",universe,values,
                                                  date(2026,10,29))
                self.assertEqual(state,"READY")
                self.assertEqual(stats["reviewed"],100)
                self.assertEqual(stats["validated"],0)
                self.assertNotIn("1. TEST",msg)

if __name__=="__main__":
    unittest.main()
