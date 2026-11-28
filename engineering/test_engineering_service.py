import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from engineering_ledger import EngineeringLedger
from engineering_service import run_incident
from repair_engine import Verification
BASE="a"*40
HASH="b"*64
SCOPE={"logic.py":HASH,"tests/test_logic.py":HASH}
class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger=EngineeringLedger(Path(tmp.name)/"state.sqlite","msk")
        self.calls=0
    def send(self,req):
        self.calls+=1
        candidate={"root_cause":"synthetic defect","files":[
            {"path":p,"before_sha256":h,"content":"pass\n"} for p,h in SCOPE.items()]}
        return 200,json.dumps({"choices":[{"finish_reason":"stop",
            "message":{"content":json.dumps(candidate)}}]}).encode()
    def run_case(self,**kw):
        opts=dict(ledger=self.ledger,key="synthetic-key",free_confirmed=True,
                  context_approved=True,transport=self.send,
                  verifier=lambda b,c,p:Verification(b,c,HASH,True,True,True))
        opts.update(kw)
        return run_incident("msk","CI_TEST_FAILED",BASE,SCOPE,HASH,**opts)
    def test_full_flow_and_persisted_cap(self):
        self.assertEqual(self.run_case().status,"VERIFIED_CANDIDATE")
        self.assertEqual(self.run_case().status,"VERIFIED_CANDIDATE")
        self.assertEqual(self.run_case().status,"BLOCKED")
        self.assertEqual(self.calls,2)
    def test_disabled_no_call(self):
        self.assertEqual(self.run_case(free_confirmed=False).status,"BLOCKED")
        self.assertEqual(self.run_case(verifier=None).status,"BLOCKED")
        self.assertEqual(self.calls,0)
if __name__=="__main__":
    unittest.main()
