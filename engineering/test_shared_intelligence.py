"""Offline contract tests: synthetic events, no external services."""
import unittest
from shared_intelligence import diagnose, RULES, MAX_ATTEMPTS

class TriageTests(unittest.TestCase):
    def test_both_projects_all_codes(self):
        for project in ("msk", "aiautoupdate"):
            for code, (status, actions) in RULES.items():
                with self.subTest(project=project, code=code):
                    result = diagnose(project, code)
                    self.assertEqual(result.status, status)
                    self.assertEqual(result.actions, actions)
                    self.assertFalse(result.automatic_mutation)
                    self.assertEqual(result.ai_candidate, status == "INVESTIGATE")

    def test_delivery_never_replayed(self):
        for code in ("DELIVERY_UNKNOWN", "DELIVERY_ACCEPTED_NOT_STORED"):
            result = diagnose("msk", code)
            self.assertEqual(result.status, "BLOCKED")
            self.assertFalse(result.ai_candidate)
            self.assertIn("reconcile_receipt_read_only", result.actions)

    def test_budget_exhaustion(self):
        result = diagnose("aiautoupdate", "CI_TEST_FAILED", MAX_ATTEMPTS)
        self.assertEqual(result.status, "BLOCKED")
        self.assertFalse(result.ai_candidate)

    def test_unknown_code_not_echoed(self):
        raw = "unexpected private diagnostic"
        result = diagnose("msk", raw)
        self.assertEqual(result.code, "UNKNOWN")
        self.assertNotIn(raw, repr(result))
        self.assertFalse(result.ai_candidate)

    def test_invalid_attempts(self):
        for value in (True, -1, MAX_ATTEMPTS + 1, 1.0, "1"):
            with self.assertRaises(ValueError):
                diagnose("msk", "CI_TEST_FAILED", value)

    def test_invalid_project_and_code(self):
        with self.assertRaises(ValueError):
            diagnose("other", "CI_TEST_FAILED")
        with self.assertRaises(ValueError):
            diagnose("msk", None)

    def test_no_ai_for_external_blockers(self):
        for code in ("QUOTA_EXHAUSTED", "MEMORY_LOW", "CI_STARTUP_FAILED"):
            self.assertFalse(diagnose("msk", code).ai_candidate)

if __name__ == "__main__":
    unittest.main()
