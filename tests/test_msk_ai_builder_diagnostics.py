"""Offline regression for fast per-company source diagnostics and safe artifacts."""
import contextlib
import io
import json
import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import Mock, patch

from msk_ai_builder_diagnostics import (
    classify_failure, diagnose_quarter, diagnostic_summary,
    diagnostic_markdown, main, ai_source_hints, issuer_source_hints,
)
from msk_ai_builder_evidence import EvidenceError
from msk_ai_builder_filings import DownloadedFiling
from test_msk_ai_builder_quarter_check import QuarterCheckTests
from test_msk_ai_builder_filings import MEMBER, NOW, URL, fixture


class ResearchFailureDiagnostics(unittest.TestCase):
    def test_matched_quarter_still_lists_release_evidence_for_every_issuer(self):
        rows = [{"symbol": "FIXTURE", "status": "LATEST_QUARTER_MATCHED_ONLY",
                 "period": "2026-09-30", "scope": "consolidated"},
                {"symbol": "MISSING", "status": "FILING_METADATA_COVERAGE"}]
        summary = diagnostic_summary(rows, requested=2)
        self.assertEqual(len(summary["release_coverage"]), 2)
        for row in summary["release_coverage"]:
            self.assertEqual(row["publication_status"], "WITHHELD")
            self.assertIn("completed-session price reconciliation", row["remaining_evidence"])
        rendered = diagnostic_markdown(summary)
        self.assertIn("FIXTURE | 2026-09-30 | consolidated", rendered)
        self.assertIn("MISSING", rendered)
        self.assertFalse(summary["rehearsal_passed"])

    def test_restart_prioritizes_unattempted_and_rechecks_each_receipt(self):
        from types import SimpleNamespace
        from msk_ai_builder_diagnostics import audit_quarter_history
        from msk_ai_builder_bank import encode_recovery_memory
        snap,listing,download=self.inputs()
        latest=diagnose_quarter(MEMBER,snap,listing=listing,download=download,clock=lambda:NOW)
        company=SimpleNamespace(member=MEMBER,evidence=snap)
        days=[p.end for p in snap.quarterly]
        snapshot={"publication_status":"WITHHELD","companies":[{
            "symbol":MEMBER.symbol,"isin":MEMBER.isin,"scope":snap.scope,
            "quarterly":[{"end":day.isoformat()} for day in days]}]}
        saved=[]
        def checkpoint(report):
            saved.append(json.loads(encode_recovery_memory(report,snapshot)[1]))
        calls=[]
        def verify(member,evidence,*,period_end):
            calls.append(period_end)
            if period_end==days[-3]:
                raise EvidenceError("QUARTER_CHECK_VALUE_MISMATCH")
            return dict(latest,period=period_end.isoformat(),revision_sha256="b"*64,
                        status="HISTORICAL_QUARTER_MATCHED_ONLY")
        def run(prior=None,clock=lambda:0,checker=verify):
            return audit_quarter_history([company],[latest],verify=checker,prior_records=prior,
                clock=clock,deadline_seconds=1,checkpoint=checkpoint,discovery_limit=0,retry_limit=0)
        first=run(clock=Mock(side_effect=[0,0,0,2]))
        self.assertEqual((first["attempted"],first["matched"],len(saved)),(3,2,3))
        prior=saved[-1]["records"]
        calls.clear()
        partial=run(prior,Mock(side_effect=[0,0,2]))
        self.assertEqual(calls,[days[-4]])
        self.assertEqual(partial["matched"],2)
        self.assertEqual(saved[-1]["records"][-2]["pending_sha256"],latest["document_sha256"])
        calls.clear()
        final=run(saved[-1]["records"])
        self.assertEqual(calls[:5],[*reversed(days[:4]),days[-3]])
        self.assertEqual((final["matched"],final["attempted"],final["requested"]),(7,8,8))
        complete=saved[-1]
        run(complete["records"])
        self.assertEqual(complete,saved[-1])
        for field in ("document_sha256","revision_sha256"):
            def changed(*args,**kwargs):
                return dict(verify(*args,**kwargs),**{field:"c"*64})
            self.assertEqual(run(complete["records"],checker=changed)["matched"],1)
        with self.assertRaisesRegex(EvidenceError,"HISTORY_MEMORY_IDENTITY"):
            run([dict(row,isin="WRONG") for row in prior])
        with self.assertRaisesRegex(EvidenceError,"HISTORY_MEMORY_DIGEST"):
            run([dict(row,document_sha256="broken") for row in prior])
        deny=Mock(side_effect=EvidenceError("FILING_HTTP_403"))
        stopped=run(prior,checker=deny)
        self.assertEqual(stopped["source_stop_reason"],"FILING_HTTP_403")
        deny.assert_called_once()
        self.assertEqual(saved[-1]["source_stop_reason"],"FILING_HTTP_403")

    def test_history_audit_reuses_latest_and_never_approves(self):
        from types import SimpleNamespace
        from msk_ai_builder_diagnostics import audit_quarter_history
        snap,listing,download=self.inputs()
        latest=diagnose_quarter(MEMBER,snap,listing=listing,download=download,clock=lambda:NOW)
        company=SimpleNamespace(member=MEMBER,evidence=snap)
        def verify(member,evidence,*,period_end):
            if period_end==snap.quarterly[-2].end:
                raise EvidenceError("FILING_METADATA_COVERAGE")
            return dict(latest,period=period_end.isoformat(),status="HISTORICAL_QUARTER_MATCHED_ONLY")
        call=Mock(side_effect=verify)
        report=audit_quarter_history([company],[latest],verify=call,clock=lambda:0)
        self.assertEqual((report["matched"],report["requested"],report["attempted"]),(7,8,8))
        self.assertEqual(report["companies_complete"],0)
        self.assertEqual(report["recovery_queue"]["pending_count"],1)
        self.assertEqual(report["recovery_queue"]["groups"],{"OFFICIAL_SOURCE_DISCOVERY":1})
        self.assertEqual(call.call_count,7)
        self.assertNotIn(snap.quarterly[-1].end,[c.kwargs["period_end"] for c in call.call_args_list])
        self.assertEqual(report["publication_status"],"WITHHELD")
        self.assertEqual(report["companies"][0]["periods"][snap.quarterly[-2].end.isoformat()]["status"],
                         "FILING_METADATA_COVERAGE")

    def test_history_audit_deadline_marks_unattempted_and_wrong_identity_rejected(self):
        from types import SimpleNamespace
        from msk_ai_builder_diagnostics import audit_quarter_history
        snap,listing,download=self.inputs()
        latest=diagnose_quarter(MEMBER,snap,listing=listing,download=download,clock=lambda:NOW)
        company=SimpleNamespace(member=MEMBER,evidence=snap)
        call=Mock(return_value=dict(latest,isin="WRONG",status="HISTORICAL_QUARTER_MATCHED_ONLY",
                                   period=snap.quarterly[-2].end.isoformat()))
        report=audit_quarter_history([company],[latest],verify=call,
                deadline_seconds=1,clock=Mock(side_effect=[0,0,2]))
        self.assertEqual((report["matched"],report["attempted"],report["requested"]),(1,2,8))
        self.assertEqual(report["companies"][0]["periods"][snap.quarterly[-2].end.isoformat()]["status"],
                         "HISTORY_AUDIT_OBSERVATION_IDENTITY")
        self.assertEqual(report["companies"][0]["periods"][snap.quarterly[-3].end.isoformat()]["status"],
                         "NOT_ATTEMPTED")
        with self.assertRaises(EvidenceError):
            audit_quarter_history([company],[dict(latest,isin="WRONG")],verify=call)


    def test_history_recovery_batch_retries_only_transient_failures(self):
        from types import SimpleNamespace
        from collections import Counter
        from msk_ai_builder_diagnostics import audit_quarter_history
        snap,listing,download=self.inputs()
        latest=diagnose_quarter(MEMBER,snap,listing=listing,download=download,clock=lambda:NOW)
        company=SimpleNamespace(member=MEMBER,evidence=snap)
        transient=snap.quarterly[-2].end
        mismatch=snap.quarterly[-3].end
        attempts=Counter()
        def verify(member,evidence,*,period_end):
            attempts[period_end]+=1
            if period_end==transient and attempts[period_end]==1:
                raise EvidenceError("FILING_METADATA_HTTP_503")
            if period_end==mismatch:
                raise EvidenceError("QUARTER_CHECK_VALUE_MISMATCH")
            return dict(latest,period=period_end.isoformat(),status="HISTORICAL_QUARTER_MATCHED_ONLY")
        report=audit_quarter_history([company],[latest],verify=verify,clock=lambda:0)
        self.assertEqual(report["matched"],7)
        self.assertEqual(attempts[transient],2)
        self.assertEqual(attempts[mismatch],1)
        self.assertEqual(attempts[snap.quarterly[-1].end],0)
        self.assertEqual(report["recovery_queue"]["groups"],{"FINANCIAL_RECONCILIATION":1})
        self.assertEqual(report["companies"][0]["periods"][transient.isoformat()]["recovery_retry"]["result"],"MATCHED")
        self.assertFalse(report["recovery_queue"]["production_ready"])
        self.assertEqual(report["publication_status"],"WITHHELD")

    def test_history_recovery_retry_budget_and_security_contracts(self):
        from types import SimpleNamespace
        from msk_ai_builder_diagnostics import audit_quarter_history,history_recovery_route
        snap,listing,download=self.inputs()
        latest=diagnose_quarter(MEMBER,snap,listing=listing,download=download,clock=lambda:NOW)
        company=SimpleNamespace(member=MEMBER,evidence=snap)
        call=Mock(side_effect=EvidenceError("FILING_METADATA_HTTP_503"))
        report=audit_quarter_history([company],[latest],verify=call,clock=lambda:0,retry_limit=2)
        self.assertEqual(call.call_count,3)
        self.assertEqual(report["matched"],1)
        self.assertEqual(report["attempted"],4)
        self.assertEqual(report["source_stop_reason"],"CONSECUTIVE_SOURCE_FAILURES")
        self.assertEqual(report["recovery_queue"]["pending_count"],7)
        self.assertEqual(sum(q["retry_attempted"] for q in report["recovery_queue"]["items"]),0)
        self.assertEqual(history_recovery_route("LEGACY_METADATA_IDENTITY"),"SECURITY_IDENTITY_REVIEW")
        self.assertEqual(history_recovery_route("FILING_METADATA_HTTP_429"),"SOURCE_ACCESS_REVIEW")
        self.assertEqual(history_recovery_route("FILING_PERIOD_UNSUPPORTED"),"REPORTING_PERIOD_SCOPE_REVIEW")
        self.assertEqual(history_recovery_route("LEGACY_XML_VALUE_MISMATCH"),"FINANCIAL_RECONCILIATION")
        with self.assertRaises(EvidenceError):
            audit_quarter_history([company],[latest],verify=call,retry_limit=11)


    def test_history_access_denial_immediately_stops_and_preserves_latest(self):
        from types import SimpleNamespace
        from msk_ai_builder_diagnostics import audit_quarter_history
        snap,listing,download=self.inputs()
        latest=diagnose_quarter(MEMBER,snap,listing=listing,download=download,clock=lambda:NOW)
        company=SimpleNamespace(member=MEMBER,evidence=snap)
        for code in ("FILING_METADATA_HTTP_403","FILING_METADATA_SESSION_HTTP_429"):
            verify=Mock(side_effect=EvidenceError(code))
            checkpoint=Mock()
            report=audit_quarter_history([company],[latest],verify=verify,clock=lambda:0,
                checkpoint=checkpoint)
            verify.assert_called_once()
            self.assertEqual(report["source_stop_reason"],code)
            self.assertEqual((report["matched"],report["attempted"]),(1,2))
            self.assertEqual(report["publication_status"],"WITHHELD")
            self.assertEqual(checkpoint.call_args.args[0]["source_stop_reason"],code)

    def test_history_source_discovery_is_bounded_and_never_promotes_leads(self):
        from types import SimpleNamespace
        from msk_ai_builder_diagnostics import audit_quarter_history
        snap,listing,download=self.inputs()
        latest=diagnose_quarter(MEMBER,snap,listing=listing,download=download,clock=lambda:NOW)
        company=SimpleNamespace(member=MEMBER,evidence=snap)
        good="https://www.bseindia.com/XBRLFILES/fixture.xml"
        ai=Mock(return_value={"status":"UNVERIFIED_SOURCE_HINTS","urls":[good,
            "https://evil.example/fixture.xml","https://www.bseindia.com/XBRLFILES/../private.xml"]})
        verify=Mock(side_effect=EvidenceError("FILING_METADATA_COVERAGE"))
        env={"MSK_BUILDER_AI_SOURCE_HINTS":"1","MSK_AI_RECOVERY_FREE_CONFIRMED":"1",
             "GROQ_API_KEY":"fixture","OPENAI_API_KEY":"never-forward"}
        report=audit_quarter_history([company],[latest],verify=verify,clock=lambda:0,
            discovery_limit=2,environ=env,ai_discover=ai)
        self.assertEqual(ai.call_count,2)
        self.assertNotIn("OPENAI_API_KEY",ai.call_args.kwargs["environ"])
        self.assertEqual(report["matched"],1)
        self.assertEqual(report["recovery_queue"]["pending_count"],7)
        discovered=[q["source_recovery"] for q in report["recovery_queue"]["items"] if q["source_recovery"]]
        self.assertEqual(len(discovered),2)
        self.assertTrue(all(x["urls"]==[good] and not x["verified"] for x in discovered))
        self.assertEqual(report["publication_status"],"WITHHELD")
        self.assertEqual(verify.call_count,7)

    def test_history_source_discovery_requires_confirmed_free_provider(self):
        from msk_ai_builder_diagnostics import discover_history_sources
        from datetime import date
        ai=Mock()
        result=discover_history_sources(MEMBER,date(2024,12,31),"consolidated",
              environ={"MSK_BUILDER_AI_SOURCE_HINTS":"1"},ai_discover=ai)
        ai.assert_not_called()
        self.assertEqual(result["ai_status"],"FREE_PROVIDER_NOT_CONFIRMED")
        self.assertFalse(result["verified"])

    def test_reviewed_issuer_discovery_precedes_ai_and_rejects_unrelated_urls(self):
        from datetime import date
        from msk_ai_builder_primary import IndexMember
        from msk_ai_builder_diagnostics import discover_history_sources
        member=IndexMember("MCX","INE745G01043")
        good="https://www.mcxindia.com/docs/default-source/fixture.pdf"
        issuer=Mock(return_value={"urls":[good,"https://evil.example/fixture.pdf"]})
        ai=Mock()
        result=discover_history_sources(member,date(2026,9,30),"consolidated",
             environ={"MSK_BUILDER_AI_SOURCE_HINTS":"1","MSK_AI_RECOVERY_FREE_CONFIRMED":"1"},
             issuer_discover=issuer,ai_discover=ai)
        issuer.assert_called_once()
        ai.assert_not_called()
        self.assertEqual(result["urls"],[good])
        self.assertEqual(result["publication_status"],"WITHHELD")
        self.assertFalse(result["verified"])


    def test_discovered_source_requires_exact_independent_receipt(self):
        from msk_ai_builder_diagnostics import verify_history_source_leads
        snap,listing,download=self.inputs()
        period=snap.quarterly[-2].end
        observation={"symbol":MEMBER.symbol,"isin":MEMBER.isin,"period":period.isoformat(),
            "scope":snap.scope,"status":"HISTORICAL_QUARTER_MATCHED_ONLY",
            "publication_status":"WITHHELD","filing_url":URL,"document_sha256":"a"*64}
        leads={"urls":[URL]}
        verify=Mock(return_value=observation)
        trace,recovered=verify_history_source_leads(MEMBER,snap,period,leads,verify=verify)
        self.assertEqual(recovered,observation)
        self.assertTrue(trace["verified"])
        verify.assert_called_once_with(MEMBER,snap,period_end=period)
        for change in ({"isin":"WRONG"},{"period":"2000-01-01"},{"scope":"wrong"},
                       {"publication_status":"APPROVED"},{"filing_url":URL.replace("nsearchives","archives")},
                       {"document_sha256":"invalid"},{"status":"LATEST_QUARTER_MATCHED_ONLY"}):
            trace,recovered=verify_history_source_leads(MEMBER,snap,period,leads,
                verify=Mock(return_value=dict(observation,**change)))
            self.assertIsNone(recovered)
            self.assertFalse(trace["verified"])
        bad=Mock()
        trace,recovered=verify_history_source_leads(MEMBER,snap,period,
            {"urls":["https://evil.example/filing.xml","https://www.bseindia.com/XBRLFILES/fixture.xml"]},verify=bad)
        bad.assert_not_called()
        self.assertIsNone(recovered)
        self.assertEqual(trace["status"],"NO_SUPPORTED_SOURCE")

    def test_history_source_retry_integration_preserves_prior_failure(self):
        from types import SimpleNamespace
        from collections import Counter
        from msk_ai_builder_diagnostics import audit_quarter_history
        snap,listing,download=self.inputs()
        latest=diagnose_quarter(MEMBER,snap,listing=listing,download=download,clock=lambda:NOW)
        company=SimpleNamespace(member=MEMBER,evidence=snap)
        period=snap.quarterly[-2].end
        attempts=Counter()
        def verify(member,evidence,*,period_end):
            attempts[period_end]+=1
            if period_end==period and attempts[period_end]==1:
                raise EvidenceError("FILING_METADATA_COVERAGE")
            return dict(latest,period=period_end.isoformat(),status="HISTORICAL_QUARTER_MATCHED_ONLY")
        ai=Mock(return_value={"urls":[URL]})
        env={"MSK_BUILDER_AI_SOURCE_HINTS":"1","MSK_AI_RECOVERY_FREE_CONFIRMED":"1"}
        report=audit_quarter_history([company],[latest],verify=verify,clock=lambda:0,
            environ=env,ai_discover=ai)
        self.assertEqual(report["matched"],8)
        self.assertEqual(report["recovery_queue"]["pending_count"],0)
        obs=report["companies"][0]["periods"][period.isoformat()]
        self.assertEqual(obs["prior_source_failure"]["status"],"FILING_METADATA_COVERAGE")
        self.assertTrue(obs["source_recovery"]["verification"]["verified"])
        self.assertEqual(obs["publication_status"],"WITHHELD")
        self.assertEqual(attempts[period],2)
        self.assertEqual(attempts[snap.quarterly[-1].end],0)

    def inputs(self):
        return QuarterCheckTests().setup_inputs()

    def test_match_is_only_quarter_and_never_publication(self):
        snap, listing, download = self.inputs()
        result = diagnose_quarter(
            MEMBER, snap, listing=listing, download=download, clock=lambda: NOW)
        self.assertEqual(result["status"], "LATEST_QUARTER_MATCHED_ONLY")
        self.assertEqual(result["stage"], "LATEST_QUARTER_ONLY")
        self.assertEqual(result["listing_total"], 1)
        self.assertEqual(result["publication_status"], "WITHHELD")
        self.assertFalse(diagnostic_summary([result], requested=20)["rehearsal_passed"])

    def test_zero_listing_captures_precise_company_stage_and_next_action(self):
        snap, listing, download = self.inputs()
        listing.return_value = {"totalCount": 0, "data": []}
        result = diagnose_quarter(
            MEMBER, snap, listing=listing, download=download, clock=lambda: NOW)
        self.assertEqual(result["status"], "FILING_METADATA_COVERAGE")
        self.assertEqual(result["stage"], "DISCOVERY")
        self.assertEqual(result["listing_total"], 0)
        self.assertEqual(result["listing_rows"], 0)
        self.assertIn("official", result["next_action"])
        download.assert_not_called()
        summary = diagnostic_summary([result], requested=20)
        self.assertEqual(summary["matched"], 0)
        self.assertEqual(summary["failure_counts_by_stage"], {"DISCOVERY": 1})
        self.assertIn("FIXTURE", diagnostic_markdown(summary))
        self.assertIn("FILING_METADATA_COVERAGE", diagnostic_markdown(summary))
        self.assertEqual(summary["publication_status"], "WITHHELD")

    def test_mcx_official_archive_exact_period_and_identity(self):
        from datetime import date
        from msk_ai_builder_primary import IndexMember
        member = IndexMember("MCX","INE745G01043")
        period = date(2026,9,30)
        archive = b'<table><tr><td>Financial Results Q2 FY 2026-2027</td><td><a href="/docs/default-source/fixture.pdf">View PDF</a></td></tr><tr><td>Financial Results Q1 FY 2026-2027</td><td><a href="/docs/default-source/old.pdf">View PDF</a></td></tr></table>'
        fetch = Mock(return_value=archive)
        result = issuer_source_hints(member,period,fetch=fetch)
        self.assertEqual(result["status"],"ISSUER_DOCUMENT_DISCOVERED_ONLY")
        self.assertEqual(result["urls"],["https://www.mcxindia.com/docs/default-source/fixture.pdf"])
        self.assertIn("press-release",result["press_release_url"])
        fetch.assert_called_once_with("https://www.mcxindia.com/investor-relations/archive")
        fetch.reset_mock()
        self.assertEqual(issuer_source_hints(IndexMember("MCX","WRONG"),period,fetch=fetch)["urls"],[])
        fetch.assert_not_called()
        for bad in (archive.replace(b'/docs/default-source/fixture.pdf',b'https://evil.example/fixture.pdf'),
                    archive.replace(b'/docs/default-source/fixture.pdf',b'/docs/default-source/../fixture.pdf'),
                    archive.replace(b'Q2 FY 2026-2027',b'Q2 FY 2025-2026')):
            self.assertEqual(issuer_source_hints(member,period,fetch=lambda _:bad)["urls"],[])
        self.assertEqual(issuer_source_hints(member,period,fetch=lambda _:b'error')["status"],"ISSUER_DOCUMENT_NOT_UNIQUE")
        self.assertEqual(issuer_source_hints(member,period,fetch=lambda _:None)["status"],"ISSUER_ARCHIVE_UNAVAILABLE")

    def test_ai_only_proposes_allowlisted_sources_without_paid_fallback(self):
        from types import SimpleNamespace
        from datetime import date
        url = "https://www.bseindia.com/XBRLFILES/filing.xml"
        request = Mock(return_value=SimpleNamespace(ok=True, text=json.dumps([
            url, "https://evil.example/filing.xml",
            "https://www.bseindia.com/XBRLFILES/../private.xml"])))
        self.assertEqual(ai_source_hints("MCX", date(2026,9,30), "consolidated",
                         environ={}, request=request)["status"], "DISABLED")
        request.assert_not_called()
        result = ai_source_hints("MCX", date(2026,9,30), "consolidated",
                         environ={"MSK_BUILDER_AI_SOURCE_HINTS":"1",
                                  "GROQ_API_KEY":"fixture", "MSK_AI_ALLOW_PAID":"1",
                                  "OPENAI_API_KEY":"not-forwarded"}, request=request)
        self.assertEqual(result, {"status":"UNVERIFIED_SOURCE_HINTS","urls":[url]})
        self.assertEqual(request.call_args.kwargs["env"], {"GROQ_API_KEY":"fixture"})

    def test_ai_recovery_never_turns_missing_listing_into_pass(self):
        snap, listing, download = self.inputs()
        listing.return_value = {"totalCount":0,"data":[]}
        hint = {"status":"UNVERIFIED_SOURCE_HINTS","urls":["https://www.bseindia.com/XBRLFILES/filing.xml"]}
        with patch.dict("os.environ", {"MSK_BUILDER_AI_SOURCE_HINTS":"1"}), \
             patch("msk_ai_builder_diagnostics.ai_source_hints", return_value=hint) as ai:
            result = diagnose_quarter(MEMBER, snap, listing=listing, download=download, clock=lambda: NOW)
            ai.assert_called_once()
        self.assertEqual(result["ai_source_hints"],hint)
        self.assertEqual(result["status"],"FILING_METADATA_COVERAGE")
        self.assertEqual(result["publication_status"],"WITHHELD")
        self.assertFalse(diagnostic_summary([result],requested=1)["rehearsal_passed"])
        download.assert_not_called()

    def test_numeric_revenue_disagreement_shows_comparison_stage(self):
        snap, listing, download = self.inputs()
        changed = replace(snap, quarterly=snap.quarterly[:-1] +
                          (replace(snap.quarterly[-1], revenue_cr=Decimal("999")),))
        result = diagnose_quarter(
            MEMBER, changed, listing=listing, download=download, clock=lambda: NOW)
        self.assertEqual(result["status"], "QUARTER_CHECK_VALUE_MISMATCH")
        self.assertEqual(result["stage"], "NUMERIC_COMPARISON")
        self.assertIn("do not alter", result["next_action"])
        self.assertEqual(result["publication_status"], "WITHHELD")

    def test_source_schema_missing_field_reports_parser_stage(self):
        snap, listing, download = self.inputs()
        download.return_value = DownloadedFiling(
            URL, fixture().replace(b"Revenue from operations", b"Unknown revenue"), NOW)
        result = diagnose_quarter(
            MEMBER, snap, listing=listing, download=download, clock=lambda: NOW)
        self.assertEqual(result["status"], "FILING_FINANCIAL_LAYOUT")
        self.assertEqual(result["stage"], "PARSER_LAYOUT")
        self.assertIn("income-statement", result["next_action"])

    def test_reason_codes_never_echo_secrets_or_raw_exceptions(self):
        suspect = EvidenceError("https://example.org/private?api_key=should-never-print")
        result = classify_failure(suspect)
        self.assertEqual(result["reason_code"], "UNRECOGNIZED_EVIDENCE_ERROR")
        self.assertNotIn("api_key", json.dumps(result))
        self.assertEqual(
            classify_failure(EvidenceError("FILING_MISSING_OR_AMBIGUOUS_FIELD_TOTAL_INCOME"))["stage"],
            "PARSER_FIELD")
        self.assertEqual(
            classify_failure(EvidenceError("BANK_INCOME_RECONCILIATION"))["stage"],
            "BANK_RECONCILIATION")

    def test_report_keeps_per_company_failures_and_no_approval(self):
        matched = {"symbol": "TESTPASS", "status": "LATEST_QUARTER_MATCHED_ONLY",
                   "publication_status": "WITHHELD"}
        mcx = {"symbol": "TESTMISS", "status": "FILING_METADATA_COVERAGE",
               "stage": "DISCOVERY", "next_action": "Inspect issuer filing",
               "listing_total": 0, "listing_rows": 0,
               "publication_status": "WITHHELD"}
        result = diagnostic_summary([matched, mcx], requested=2)
        self.assertEqual((result["matched"], result["checked"]), (1, 2))
        self.assertFalse(result["rehearsal_passed"])
        self.assertEqual(result["failures"][0]["symbol"], "TESTMISS")
        self.assertNotIn("approved", json.dumps(result).lower())
        self.assertIn("TESTMISS", diagnostic_markdown(result))
        self.assertEqual(
            diagnostic_summary([matched], requested=1)["rehearsal_passed"], True)
        self.assertEqual(
            diagnostic_summary([matched], requested=2)["rehearsal_passed"], False)

    def test_single_symbol_diagnostic_avoids_full_bank_fetch_and_preserves_gate(self):
        payload = {"totalCount": 0, "data": []}
        buff = io.StringIO()
        with patch("msk_ai_builder_diagnostics.fetch_listing", return_value=payload) as listing, \
             contextlib.redirect_stdout(buff):
            rc = main(["--symbol", "MCX", "--period-end", "2026-09-30",
                       "--scope", "consolidated"])
        self.assertEqual(rc, 1)
        listing.assert_called_once()
        parsed = json.loads(buff.getvalue())
        self.assertEqual(parsed["status"], "FILING_METADATA_COVERAGE")
        self.assertEqual(parsed["publication_status"], "WITHHELD")


if __name__ == "__main__":
    unittest.main()


class WeeklyRejectionSummaryTests(unittest.TestCase):
    def test_blocked_batch_reports_actual_candidate_failure(self):
        from msk_ai_builder_diagnostics import diagnostic_summary, diagnostic_markdown
        denied = {"symbol":"TEST","status":"FILING_METADATA_SESSION_HTTP_403",
                  "stage":"DISCOVERY","publication_status":"WITHHELD"}
        result = diagnostic_summary([], requested=20, rejected=[denied])
        self.assertEqual(result["checked"],1)
        self.assertEqual(result["matched"],0)
        self.assertEqual(result["rejected_candidates"],1)
        self.assertFalse(result["rehearsal_passed"])
        self.assertIn("FILING_METADATA_SESSION_HTTP_403",diagnostic_markdown(result))

    def test_replaced_candidates_do_not_invalidate_twenty_matched_companies(self):
        from msk_ai_builder_diagnostics import diagnostic_summary
        selected=[{"symbol":f"TEST{i}","status":"LATEST_QUARTER_MATCHED_ONLY"}
                  for i in range(20)]
        rejected=[{"symbol":"OTHER","status":"FILING_METADATA_COVERAGE","stage":"DISCOVERY"}]
        result=diagnostic_summary(selected,requested=20,rejected=rejected)
        self.assertEqual(result["checked"],21)
        self.assertEqual(result["matched"],20)
        self.assertEqual(result["rejected_candidates"],1)
        self.assertTrue(result["rehearsal_passed"])
        self.assertEqual(len(result["release_coverage"]),21)
