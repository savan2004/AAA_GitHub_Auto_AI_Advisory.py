"""Synthetic contract tests; never call a real model or production service."""
import json
import unittest
from repair_engine import (repair, Solution, Verification, digest, retrieve, safe_path)

BASE = "a" * 40
HASH = "b" * 64
SCOPE = {"logic.py": HASH, "tests/test_logic.py": HASH}
def proposal():
    return json.dumps({"root_cause": "synthetic arithmetic bug", "files": [
        {"path": p, "before_sha256": h, "content": "pass\n"} for p, h in SCOPE.items()]})

class RepairTests(unittest.TestCase):
    def call(self, provider, verifier, **kw):
        opts = dict(provider=provider, verifier=verifier, free_confirmed=True,
                    context_approved=True)
        opts.update(kw)
        return repair("msk", "CI_TEST_FAILED", BASE, SCOPE, **opts)

    def test_verified_candidate_but_never_deploy(self):
        result = self.call(lambda req: proposal(),
                           lambda b,c,p: Verification(b,c,HASH,True,True,True))
        self.assertEqual(result.status, "VERIFIED_CANDIDATE")
        self.assertFalse(result.deployment_allowed)
        self.assertEqual(result.attempts, 1)

    def test_retry_after_independent_failure(self):
        calls = []
        def model(req):
            calls.append(req["feedback"])
            return proposal()
        def verify(b,c,p):
            return Verification(b,c,HASH,True,len(calls)>1,True)
        result = self.call(model, verify)
        self.assertEqual(result.status, "VERIFIED_CANDIDATE")
        self.assertEqual(result.attempts, 2)
        self.assertIn("failed", calls[1])

    def test_budget_and_privacy_gates(self):
        def forbidden(*args):
            self.fail("unexpected external call")
        for opt in ({"free_confirmed":False}, {"context_approved":False}, {"attempts":2}):
            self.assertEqual(self.call(forbidden, forbidden, **opt).status, "BLOCKED")

    def test_external_failure_no_model(self):
        def forbidden(*args):
            self.fail("unexpected external call")
        for code in ("DELIVERY_UNKNOWN", "QUOTA_EXHAUSTED", "CI_STARTUP_FAILED"):
            result = repair("msk",code,BASE,SCOPE,provider=forbidden,verifier=forbidden,
                            free_confirmed=True,context_approved=True)
            self.assertEqual(result.status,"BLOCKED")

    def test_scope_and_hash(self):
        for path in ("../logic.py", "/logic.py", "config.py", ".github/x.py",
                     "secrets/a.py", "src/api_token.py", "migrations/x.py"):
            self.assertFalse(safe_path(path))
        for field,value in (("path","other.py"),("before_sha256","c"*64)):
            bad = json.loads(proposal())
            bad["files"][0][field] = value
            result = self.call(lambda req:json.dumps(bad), lambda *a:self.fail("verify"))
            self.assertEqual((result.status,result.attempts),("BLOCKED",2))

    def test_no_regression_file(self):
        bad = json.loads(proposal())
        bad["files"] = bad["files"][:1]
        self.assertEqual(self.call(lambda r:json.dumps(bad),lambda *a:self.fail("verify")).status,"BLOCKED")

    def test_wrong_verifier_digest(self):
        result = self.call(lambda r:proposal(),lambda b,c,p:Verification(b,HASH,HASH,True,True,True))
        self.assertEqual(result.status,"BLOCKED")

    def test_missing_baseline_or_suite(self):
        for flags in ((False,True,True),(True,False,True),(True,True,False),(1,True,True)):
            result = self.call(lambda r:proposal(),lambda b,c,p:Verification(b,c,HASH,*flags))
            self.assertEqual((result.status,result.attempts),("BLOCKED",2))

    def test_retrieval_isolation(self):
        good = Solution("msk","CI_TEST_FAILED",BASE,HASH,"verified recipe")
        private = Solution("aiautoupdate","CI_TEST_FAILED",BASE,HASH,"private recipe")
        fake = Solution("msk","CI_TEST_FAILED",BASE,"c"*64,"unverified")
        out = retrieve("msk","CI_TEST_FAILED",[good,private,fake],{HASH})
        self.assertEqual([x["recipe"] for x in out],["verified recipe"])

    def test_provider_failure_no_fallback(self):
        def unavailable(req):
            raise RuntimeError("private exception")
        result = self.call(unavailable,lambda *a:self.fail("verify"))
        self.assertEqual((result.status,result.attempts),("BLOCKED",1))
        self.assertNotIn("private",result.reason)

    def test_verifier_failure(self):
        def unavailable(*args):
            raise RuntimeError("private exception")
        result = self.call(lambda r:proposal(), unavailable)
        self.assertEqual(result.status,"BLOCKED")
        self.assertNotIn("private",result.reason)

if __name__ == "__main__":
    unittest.main()
