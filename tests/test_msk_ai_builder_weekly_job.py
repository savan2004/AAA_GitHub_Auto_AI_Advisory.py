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

    def test_history_audit_uses_reviewed_adapters_and_persists_partial_report(self):
        from msk_ai_builder_weekly_job import _audit_staged_history
        bank=Mock()
        bank.save_recovery_memory.return_value="digest"
        result=SimpleNamespace(companies=("company",),primary_checks=("latest",))
        report={"matched":7,"requested":8,"publication_status":"WITHHELD",
                "source_stop_reason":None}
        with patch("msk_ai_builder_diagnostics.audit_quarter_history",return_value=report) as audit:
            summary=_audit_staged_history(bank,result,"version",budget=120)
        self.assertEqual(audit.call_args.args,(result.companies,result.primary_checks))
        self.assertEqual(audit.call_args.kwargs["deadline_seconds"],120)
        self.assertEqual(audit.call_args.kwargs["environ"],{})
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
