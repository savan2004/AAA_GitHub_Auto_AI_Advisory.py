import unittest
from types import SimpleNamespace
from incident_adapter import prepare, propose

BASE = "a" * 40
KEY = "b" * 64


def event(**changes):
    result = dict(project="msk", component="ci", code="CI_TEST_FAILED", base=BASE, incident_key=KEY)
    result.update(changes)
    return result


class IncidentTests(unittest.TestCase):
    def plan(self, **changes):
        return prepare(event(**changes), project="msk", aliases={})

    def test_exact_code_and_no_raw_log(self):
        self.assertEqual(self.plan().disposition, "REPAIR_REVIEW")
        item = self.plan(code="CI_TEST_FAILED raw secret")
        self.assertEqual((item.code, item.disposition), ("UNKNOWN", "BLOCKED"))
        self.assertNotIn("secret", repr(item))
        with self.assertRaises(ValueError):
            self.plan(raw_log="secret")

    def test_budget_stable_across_commit(self):
        self.assertEqual(self.plan().incident, self.plan(base="c" * 40).incident)
        self.assertNotEqual(self.plan().incident, self.plan(incident_key="c" * 64).incident)

    def test_no_automatic_repair_for_external_blockers(self):
        for component, code in (("telegram", "DELIVERY_UNKNOWN"), ("ci", "CI_STARTUP_FAILED"),
                                ("database", "QUOTA_EXHAUSTED"), ("network", "DNS_FAILED")):
            item = self.plan(component=component, code=code)
            self.assertIsNone(propose(item, approved=True, run=lambda *a, **k: self.fail("invoked")))

    def test_review_required(self):
        item = self.plan()
        self.assertIsNone(propose(item, run=lambda *a, **k: self.fail("invoked")))
        result = propose(item, approved=True, run=lambda *a, **k: (a, k), scope={})
        self.assertEqual(result, (("msk", "CI_TEST_FAILED", BASE), {"incident": item.incident, "scope": {}}))

    def test_local_reviewed_solutions_only(self):
        def solutions(code):
            return [SimpleNamespace(project="msk", code=code, evidence=KEY),
                    SimpleNamespace(project="aiautoupdate", code=code, evidence=KEY),
                    SimpleNamespace(project="msk", code=code, evidence="unreviewed")], {KEY}
        ledger = SimpleNamespace(project="msk", solutions=solutions)
        self.assertEqual(prepare(event(), project="msk", aliases={}, ledger=ledger).reviewed_solution_count, 1)
        ledger.project = "aiautoupdate"
        with self.assertRaises(ValueError):
            prepare(event(), project="msk", aliases={}, ledger=ledger)

    def test_wrong_project_and_bad_digest(self):
        for change in ({"project":"aiautoupdate"}, {"base":"main"}, {"incident_key":"raw"}):
            with self.assertRaises(ValueError):
                self.plan(**change)

    def test_alias_cannot_enable_repair(self):
        with self.assertRaises(ValueError):
            prepare(event(component="fake", code="fake"), project="msk",
                    aliases={("fake", "fake"): ("CI_TEST_FAILED", "REPAIR_REVIEW")})

if __name__ == "__main__":
    unittest.main()
