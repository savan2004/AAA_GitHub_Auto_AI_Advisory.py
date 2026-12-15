import unittest
from unittest.mock import Mock, patch

from msk_ai_builder_bank import BankError
from msk_ai_builder_weekly_daily import run_daily_price_job, main


class DailyJobTests(unittest.TestCase):
    def test_disabled_no_network_or_database(self):
        prepare,factory=Mock(),Mock()
        self.assertEqual(run_daily_price_job(environ={},prepare=prepare,bank_factory=factory)["status"],"DISABLED")
        prepare.assert_not_called()
        factory.assert_not_called()

    def test_approved_input_checked_before_writing_receipt(self):
        bank=Mock()
        bank.save_daily_price_review.return_value="a"*64
        report={"status":"PRICE_RECONCILED_ONLY","publication_status":"WITHHELD",
                "close_date":"2026-12-14","companies":[{}]}
        prepare=Mock(return_value=report)
        env={"MSK_BUILDER_DAILY_PRICE_JOB_ENABLED":"1","MSK_BUILDER_V2_APPROVED_RESEARCH":"fixture"}
        result=run_daily_price_job(environ=env,prepare=prepare,bank_factory=Mock(return_value=bank))
        prepare.assert_called_once_with("fixture")
        bank.save_daily_price_review.assert_called_once_with(report)
        self.assertEqual(result["receipt_sha256"],"a"*64)
        self.assertEqual(result["publication_status"],"WITHHELD")
        bank.read_for_customer.assert_not_called()

    def test_unapproved_or_conflicting_data_never_reports_success(self):
        env={"MSK_BUILDER_DAILY_PRICE_JOB_ENABLED":"1"}
        factory=Mock()
        with self.assertRaises(ValueError):
            run_daily_price_job(environ=env,prepare=Mock(side_effect=ValueError("unapproved")),bank_factory=factory)
        factory.assert_not_called()
        with patch("msk_ai_builder_weekly_daily.run_daily_price_job",side_effect=BankError("DAILY_RECEIPT_CONFLICT")):
            self.assertEqual(main(),1)
