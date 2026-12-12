"""Offline replay acceptance; synthetic verifier, no model or production calls."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from engineering_ledger import EngineeringLedger
from engineering_service import run_incident
from repair_engine import Solution, Verification, digest

BASE="a"*40
HASH="b"*64
SCOPE={"logic.py":HASH,"tests/test_logic.py":HASH}

class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"ledger.sqlite"
        self.ledger=EngineeringLedger(self.path,"msk")
        self.record={"project":"msk","code":"CI_TEST_FAILED","base":BASE,
                     "scope":SCOPE,"evidence":HASH,"proposal":json.dumps(
                     {"root_cause":"fixture","files":[{"path":p,"before_sha256":h,
                       "content":"pass\n"} for p,h in SCOPE.items()]})}
        self.transport=Mock(side_effect=AssertionError("external AI forbidden"))
        self.verifier=Mock(side_effect=lambda b,c,p:Verification(b,c,"c"*64,True,True,True))
    def admit(self):
        self.ledger.admit(Solution("msk","CI_TEST_FAILED",BASE,HASH,
            "reviewed-replay:"+digest(self.record)),independently_reviewed=True)
    def run_case(self,**kw):
        opts=dict(ledger=self.ledger,key="",verifier=self.verifier,
                  reviewed_repair=self.record,transport=self.transport)
        opts.update(kw)
        return run_incident("msk","CI_TEST_FAILED",BASE,SCOPE,HASH,**opts)
    def test_exact_reviewed_repair_reverified_without_provider_or_budget(self):
        self.admit()
        self.ledger=EngineeringLedger(self.path,"msk")
        result=self.run_case()
        self.assertEqual(result.status,"VERIFIED_CANDIDATE")
        self.assertEqual(result.attempts,0)
        self.assertEqual(result.evidence,"c"*64)
        self.assertFalse(result.deployment_allowed)
        self.verifier.assert_called_once()
        self.transport.assert_not_called()
        self.assertTrue(self.ledger.reserve(HASH))
        self.assertTrue(self.ledger.reserve(HASH))
    def test_unreviewed_or_mutated_recipe_blocked(self):
        self.assertEqual(self.run_case().status,"BLOCKED")
        self.admit()
        self.record["proposal"]=self.record["proposal"].replace("fixture","changed")
        self.assertEqual(self.run_case().status,"BLOCKED")
        self.verifier.assert_not_called()
        self.transport.assert_not_called()
    def test_previous_success_never_substitutes_for_current_test(self):
        self.admit()
        self.verifier.side_effect=lambda b,c,p:Verification(b,c,"c"*64,True,False,True)
        self.assertEqual(self.run_case().status,"BLOCKED")
        self.transport.assert_not_called()
    def test_base_and_scope_mismatch_blocked(self):
        self.admit()
        self.assertEqual(self.run_case(reviewed_repair=dict(self.record,base="d"*40)).status,"BLOCKED")
        self.assertEqual(self.run_case(reviewed_repair=dict(self.record,scope={})).status,"BLOCKED")
        self.verifier.assert_not_called()
        self.transport.assert_not_called()
