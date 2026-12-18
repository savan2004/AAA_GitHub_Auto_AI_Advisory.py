import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from datetime import date

from msk_ai_builder_bank import BankError
from msk_ai_builder_weekly import stage_week
from msk_ai_builder_weekly_job import run_weekly_job
from test_msk_ai_builder_evidence import NOW
from test_msk_ai_builder_weekly import CLOSE, inputs, provider


class WeeklyJobTests(unittest.TestCase):
    def test_history_budget_uses_safe_audit_cap_and_persistence_margin(self):
        from msk_ai_builder_weekly_job import _remaining_history_budget
        with patch("msk_ai_builder_weekly_job.time.monotonic",return_value=100):
            self.assertEqual(_remaining_history_budget(0,840),600)
            self.assertEqual(_remaining_history_budget(0,500),370)
            self.assertEqual(_remaining_history_budget(0,130),0)

    def test_checkpoint_is_saved_during_audit_not_only_after_return(self):
        from msk_ai_builder_weekly_job import _audit_staged_history
        bank=Mock()
        bank.read_for_review.return_value=("version",{})
        bank.save_recovery_memory.return_value="checkpoint-digest"
        result=SimpleNamespace(companies=("company",),primary_checks=("latest",))
        report={"matched":7,"requested":8,"publication_status":"WITHHELD",
                "source_stop_reason":None,"companies":[]}
        def audit(*args,checkpoint=None,**kwargs):
            checkpoint(report)
            return report
        with patch("msk_ai_builder_diagnostics.audit_quarter_history",side_effect=audit) as run:
            summary=_audit_staged_history(bank,result,"version",budget=120)
        self.assertEqual(run.call_args.kwargs["initial_report"],None)
        self.assertTrue(callable(run.call_args.kwargs["checkpoint"]))
        bank.save_recovery_memory.assert_called_once_with("version",report)
        self.assertEqual(summary["recovery_digest"],"checkpoint-digest")
        self.assertEqual(summary["publication_status"],"WITHHELD")

    def test_stored_recovery_checkpoint_rejects_missing_or_extra_records(self):
        from msk_ai_builder_weekly_job import _stored_recovery_report
        snapshot={"companies":[{"symbol":"ABC","isin":"INE000000001","scope":"consolidated",
            "quarterly":[{"end":f"2025-0{i}-30"} for i in range(1,9)]}]}
        records=[]
        for i in range(1,9):
            day=f"2025-0{i}-30"
            records.append({"symbol":"ABC","isin":"INE000000001","scope":"consolidated",
                "period":day,"publication_status":"WITHHELD",
                "status":"LATEST_QUARTER_MATCHED_ONLY" if i==8 else "NOT_ATTEMPTED",
                **({"document_sha256":"a"*64} if i==8 else {})})
        stored={"publication_status":"WITHHELD","production_ready":False,
            "requested":8,"matched":1,"records":records,"source_stop_reason":None}
        report=_stored_recovery_report(snapshot,stored)
        self.assertEqual(report["matched"],1)
        self.assertEqual(report["companies"][0]["periods"]["2025-01-30"]["status"],"NOT_ATTEMPTED")
        with self.assertRaises(BankError):
            _stored_recovery_report(snapshot,{**stored,"records":records[:-1]})
        mislabeled=[dict(row) for row in records]
        mislabeled[0]["status"]="LATEST_QUARTER_MATCHED_ONLY"
        mislabeled[0]["document_sha256"]="a"*64
        with self.assertRaises(BankError):
            _stored_recovery_report(snapshot,{**stored,"records":mislabeled})

    def test_default_disabled_without_database_or_provider(self):
        bank, refresh = Mock(), Mock()
        result = run_weekly_job(environ={}, bank_factory=bank, refresh=refresh)
        self.assertEqual(result["status"], "DISABLED")
        self.assertEqual(result["publication_status"], "WITHHELD")
        bank.assert_not_called()
        refresh.assert_not_called()

    def test_invalid_flag_and_disabled_bank_fail_closed(self):
        bank, refresh = Mock(return_value=None), Mock()
        with self.assertRaisesRegex(BankError, "INVALID_WEEKLY_JOB_FLAG"):
            run_weekly_job(environ={"MSK_BUILDER_WEEKLY_JOB_ENABLED": "true"},
                           bank_factory=bank, refresh=refresh)
        bank.assert_not_called()
        with self.assertRaisesRegex(BankError, "WEEKLY_BANK_DISABLED"):
            run_weekly_job(environ={"MSK_BUILDER_WEEKLY_JOB_ENABLED": "1"},
                           bank_factory=bank, refresh=refresh)
        refresh.assert_not_called()

    def test_enabled_invokes_once_per_week_and_withholds(self):
        bank = Mock()
        refresh = Mock(return_value=(SimpleNamespace(
            status="INTERNAL_SECONDARY_STAGING", attempted=("A", "B"),
            companies=("A",), failures={"B": "EOD_MISSING"}), "version"))
        result = run_weekly_job(environ={"MSK_BUILDER_WEEKLY_JOB_ENABLED": "1"},
                                bank_factory=Mock(return_value=bank), refresh=refresh)
        refresh.assert_called_once_with(bank, once_per_week=True)
        self.assertEqual(result["selected"], 1)
        self.assertEqual(result["failure_counts"], {"EOD_MISSING": 1})
        self.assertEqual(result["publication_status"], "WITHHELD")

    def test_default_enabled_job_uses_primary_verification(self):
        bank=Mock()
        result=SimpleNamespace(status="INTERNAL_SECONDARY_STAGING",attempted=(),
            companies=(),failures={},primary_checks=(),primary_rejections=(),reserves=())
        with patch("msk_ai_builder_weekly_job.stage_week",return_value=(result,"new")) as stage, \
             patch("msk_ai_builder_weekly_job._audit_staged_history",return_value={"status":"INCOMPLETE"}) as audit:
            summary=run_weekly_job(environ={"MSK_BUILDER_WEEKLY_JOB_ENABLED":"1"},
                           bank_factory=Mock(return_value=bank))
        audit.assert_called_once()
        self.assertEqual(audit.call_args.args,(bank,result,"new"))
        self.assertEqual(summary["historical_audit"]["status"],"INCOMPLETE")
        self.assertTrue(stage.call_args.kwargs["once_per_week"])
        self.assertTrue(callable(stage.call_args.kwargs["quarter_verifier"]))
        self.assertIs(stage.call_args.kwargs["quarter_verifier"].keywords["archive"],bank.archived_filing)

    def test_history_audit_uses_reviewed_adapters_and_persists_partial_report(self):
        from msk_ai_builder_weekly_job import _audit_staged_history
        bank=Mock()
        bank.save_recovery_memory.return_value="digest"
        result=SimpleNamespace(companies=("company",),primary_checks=("latest",))
        report={"matched":7,"requested":8,"publication_status":"WITHHELD",
                "source_stop_reason":None}
        bank.read_for_review.return_value=("version",{})
        def run_audit(*args,checkpoint=None,**kwargs):
            checkpoint(report)
            return report
        with patch("msk_ai_builder_diagnostics.audit_quarter_history",side_effect=run_audit) as audit:
            summary=_audit_staged_history(bank,result,"version",budget=120)
        self.assertEqual(audit.call_args.args,(result.companies,result.primary_checks))
        self.assertEqual(audit.call_args.kwargs["deadline_seconds"],90)
        self.assertEqual(audit.call_args.kwargs["environ"],{})
        self.assertTrue(callable(audit.call_args.kwargs["checkpoint"]))
        bank.save_recovery_memory.assert_called_once_with("version",report)
        self.assertEqual(summary["status"],"INCOMPLETE")
        self.assertEqual(summary["publication_status"],"WITHHELD")

    def test_history_storage_failure_is_visible_not_success(self):
        bank=Mock()
        result=SimpleNamespace(status="INTERNAL_SECONDARY_STAGING",attempted=(),
            companies=(),failures={},primary_checks=(),primary_rejections=(),reserves=())
        with patch("msk_ai_builder_weekly_job.stage_week",return_value=(result,"new")), \
             patch("msk_ai_builder_weekly_job._audit_staged_history",side_effect=RuntimeError("private")):
            summary=run_weekly_job(environ={"MSK_BUILDER_WEEKLY_JOB_ENABLED":"1"},
                bank_factory=Mock(return_value=bank))
        self.assertEqual(summary["historical_audit"]["status"],"AUDIT_OR_STORAGE_FAILED")
        self.assertEqual(summary["publication_status"],"WITHHELD")

    def test_same_week_scheduled_job_resumes_without_replacing_head(self):
        bank=Mock()
        result=SimpleNamespace(status="SKIPPED_ALREADY_REVIEWED",attempted=(),
            companies=(),failures={},primary_checks=(),primary_rejections=(),reserves=())
        with patch("msk_ai_builder_weekly_job.stage_week",return_value=(result,None)), \
             patch("msk_ai_builder_weekly_job._resume_staged_history",
                   return_value={"status":"INCOMPLETE","publication_status":"WITHHELD"}) as resume:
            summary=run_weekly_job(environ={"MSK_BUILDER_WEEKLY_JOB_ENABLED":"1"},
                bank_factory=Mock(return_value=bank),resume_history=True)
        resume.assert_called_once()
        self.assertEqual(resume.call_args.args,(bank,))
        self.assertEqual(summary["historical_audit"]["status"],"INCOMPLETE")
        bank.replace.assert_not_called()

    def test_completed_diagnostic_is_not_refetched_or_published(self):
        from msk_ai_builder_weekly_job import _resume_staged_history
        bank=Mock()
        bank.read_for_review.return_value=("version",{"publication_status":"WITHHELD",
            "companies":[{}]})
        bank.read_recovery_memory.return_value=("digest",{"matched":8,"requested":8,
            "publication_status":"WITHHELD","production_ready":False})
        with patch("msk_ai_builder_evidence.collect_secondary") as collect:
            result=_resume_staged_history(bank,budget=120)
        collect.assert_not_called()
        self.assertEqual(result["status"],"ALREADY_MATCHED_ONLY")
        self.assertEqual(result["publication_status"],"WITHHELD")
        bank.replace.assert_not_called()

    def test_revision_requires_new_review_and_never_mutates_snapshot(self):
        from dataclasses import replace
        from msk_ai_builder_weekly_job import _resume_staged_history
        bank=Mock()
        fresh=provider("TEST001",9)
        def values(rows):
            return [{"end":p.end.isoformat(),"revenue_cr":str(p.revenue_cr),
                "profit_cr":str(p.profit_cr)} for p in rows]
        record={"symbol":"TEST001","isin":"INE000000001","scope":fresh.scope,
                "financial_source_url":fresh.source_url,"annual":values(fresh.annual),
                "quarterly":values(fresh.quarterly)}
        bank.read_for_review.return_value=("version",{"publication_status":"WITHHELD",
            "companies":[record]})
        bank.read_recovery_memory.return_value=None
        revised=replace(fresh,quarterly=fresh.quarterly[:-1]+(
            replace(fresh.quarterly[-1],profit_cr=fresh.quarterly[-1].profit_cr+1),))
        with patch("msk_ai_builder_evidence.collect_secondary",return_value=revised), \
             patch("msk_ai_builder_diagnostics.diagnose_quarter") as verify:
            result=_resume_staged_history(bank,budget=120)
        verify.assert_not_called()
        self.assertEqual(result["status"],"SNAPSHOT_REVISION_REVIEW_REQUIRED")
        bank.save_recovery_memory.assert_not_called()
        bank.replace.assert_not_called()

    def test_cli_incomplete_audit_is_not_green(self):
        from msk_ai_builder_weekly_job import main
        with patch("msk_ai_builder_weekly_job.run_weekly_job",return_value={
            "status":"SKIPPED_ALREADY_REVIEWED","historical_audit":{"status":"INCOMPLETE"}}) as run:
            self.assertEqual(main(),1)
        run.assert_called_once_with(resume_history=True)

    def test_owner_internal_milestone_preserves_denominator_and_failures(self):
        from msk_ai_builder_weekly_job import accepted_internal_history
        rows=[]
        for i in range(20):
            for j in range(8):
                rows.append({"symbol":f"TEST{i}","isin":f"INE{i:09}","scope":"consolidated",
                    "period":str(j),"publication_status":"WITHHELD",
                    "status":"LATEST_QUARTER_MATCHED_ONLY" if j==7 else
                    "QUARTER_CHECK_VALUE_MISMATCH" if j==0 else "HISTORICAL_QUARTER_MATCHED_ONLY"})
        self.assertTrue(accepted_internal_history(rows,matched=140,requested=160))
        self.assertFalse(accepted_internal_history(rows,matched=139,requested=160))
        self.assertFalse(accepted_internal_history(rows,matched=140,requested=160,source_stop_reason="OUTAGE"))
        self.assertFalse(accepted_internal_history(rows[:-1],matched=140,requested=160))
        for bad in ("NOT_ATTEMPTED","LATEST_QUARTER_MATCHED_ONLY"):
            changed=[dict(r) for r in rows]
            changed[0]["status"]=bad
            self.assertFalse(accepted_internal_history(changed,matched=140,requested=160))
        bank=Mock()
        bank.read_for_review.return_value=("version",{"publication_status":"WITHHELD","companies":[{}]*20})
        bank.read_recovery_memory.return_value=("digest",{"publication_status":"WITHHELD",
            "production_ready":False,"records":rows,"matched":140,"requested":160})
        from msk_ai_builder_weekly_job import _resume_staged_history
        with patch("msk_ai_builder_evidence.collect_secondary") as collect:
            result=_resume_staged_history(bank,budget=120)
        self.assertEqual(result["status"],"ALREADY_ACCEPTED_PARTIAL_INTERNAL")
        self.assertEqual(result["publication_status"],"WITHHELD")
        collect.assert_not_called()

    def test_same_session_week_skips_before_provider_calls(self):
        bank, roster, closes = Mock(), Mock(), Mock()
        bank.read_for_review.return_value = ("old", {"close_date": CLOSE.isoformat()})
        with patch.dict("sys.modules", {"portfolio_doctor_live": SimpleNamespace(
                expected_doctor_session=lambda now: CLOSE)}):
            result, version = stage_week(bank, now=NOW, once_per_week=True,
                                        roster_provider=roster, close_provider=closes)
        self.assertEqual(result.status, "SKIPPED_ALREADY_REVIEWED")
        self.assertIsNone(version)
        roster.assert_not_called()
        closes.assert_not_called()
        bank.replace.assert_not_called()

    def test_prior_session_week_is_refreshed(self):
        bank = Mock()
        bank.read_for_review.return_value = ("old", {"close_date": "2026-11-13",
                                                    "companies": []})
        bank.replace.return_value = "new"
        roster, closes = inputs()
        with patch.dict("sys.modules", {"portfolio_doctor_live": SimpleNamespace(
                expected_doctor_session=lambda now: CLOSE)}):
            result, version = stage_week(bank, now=NOW, once_per_week=True,
                roster_provider=lambda: roster, close_provider=lambda day, rows: closes,
                evidence_provider=provider)
        self.assertEqual(version, "new")
        self.assertEqual(len(result.companies), 20)
        self.assertEqual(bank.replace.call_args.kwargs["expected_version"], "old")

    def test_corrupt_or_future_head_is_rejected(self):
        bank = Mock()
        with patch.dict("sys.modules", {"portfolio_doctor_live": SimpleNamespace(
                expected_doctor_session=lambda now: CLOSE)}):
            for value, code in (("nonsense", "BANK_CLOSE_DATE_INVALID"),
                                ("2026-11-23", "REVIEW_ROLLBACK")):
                bank.read_for_review.return_value = ("old", {"close_date": value})
                with self.assertRaisesRegex(BankError, code):
                    stage_week(bank, now=NOW, once_per_week=True, roster_provider=Mock())
        bank.replace.assert_not_called()
