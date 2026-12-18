from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from engineering_ledger import EngineeringLedger
from repair_engine import Solution

NOW=datetime(2026,11,28,tzinfo=timezone.utc)
HASH="a"*64
class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"engineering.sqlite"
    def test_persistent_incident_and_day_cap(self):
        x=EngineeringLedger(self.path,"msk",daily_limit=3)
        self.assertTrue(x.reserve(HASH,now=NOW))
        self.assertTrue(x.reserve(HASH,now=NOW))
        y=EngineeringLedger(self.path,"msk",daily_limit=3)
        self.assertFalse(y.reserve(HASH,now=NOW))
        self.assertTrue(y.reserve("b"*64,now=NOW))
        self.assertFalse(y.reserve("c"*64,now=NOW))
        tomorrow=NOW+timedelta(days=1)
        self.assertTrue(y.reserve("c"*64,now=tomorrow))
        self.assertFalse(y.reserve(HASH,now=tomorrow))
    def test_atomic_concurrency(self):
        x=EngineeringLedger(self.path,"msk")
        with ThreadPoolExecutor(max_workers=6) as pool:
            result=list(pool.map(lambda _:x.reserve(HASH,now=NOW),range(12)))
        self.assertEqual(result.count(True),2)
    def test_projects_isolated(self):
        x=EngineeringLedger(self.path,"msk",daily_limit=1)
        y=EngineeringLedger(self.path,"aiautoupdate",daily_limit=1)
        self.assertTrue(x.reserve(HASH,now=NOW))
        self.assertFalse(x.reserve("b"*64,now=NOW))
        self.assertTrue(y.reserve(HASH,now=NOW))
    def test_solution_admission_and_isolation(self):
        x=EngineeringLedger(self.path,"msk")
        y=EngineeringLedger(self.path,"aiautoupdate")
        record=Solution("msk","CI_TEST_FAILED","a"*40,HASH,"reviewed recipe")
        with self.assertRaises(ValueError):
            x.admit(record)
        with self.assertRaises(ValueError):
            y.admit(record,independently_reviewed=True)
        x.admit(record,independently_reviewed=True)
        x.admit(record,independently_reviewed=True)
        self.assertEqual(x.solutions(record.code),((record,),frozenset({HASH})))
        self.assertEqual(y.solutions(record.code),((),frozenset()))
        with self.assertRaises(ValueError):
            x.admit(Solution(record.project,record.code,record.commit,HASH,"altered"),independently_reviewed=True)
    def test_invalid_budget_inputs(self):
        x=EngineeringLedger(self.path,"msk")
        with self.assertRaises(ValueError):
            x.reserve("raw log")
        with self.assertRaises(ValueError):
            x.reserve(HASH,now=datetime(2026,11,28))
if __name__=="__main__":
    unittest.main()
