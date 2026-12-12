"""Persistent public quota contract and disposable PostgreSQL acceptance."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch
from msk_central_admission_v4 import AdmissionStore,TABLE,META,verified_coverage
from scripts.msk_central_500_evidence import ROSTERS
from msk_central_security_master_v4 import SOURCES

CORE={f"CORE{i:03d}":f"IN{i:010d}" for i in range(500)}
RECEIPT={"sha256":"a"*64,"source_url":ROSTERS[0],"regular_core_count":500,
         "official_roster_count":501,"overflow_not_collected":{"OVERFLOW":"IN0000009999"}}
EXTRA={"sha256":"b"*64,"source_url":SOURCES[0],"retrieved_at":"2026-12-03T12:00:00+00:00"}

class AcceptanceFloorTests(unittest.TestCase):
    def test_exact_integer_threshold_and_identity(self):
        for target, required in ((500,496),(700,695)):
            admitted = {f"STOCK{i}": f"IN{i:010d}" for i in range(target)}
            verified = dict(list(admitted.items())[:required])
            self.assertTrue(verified_coverage(admitted, verified, target=target)["eligible"])
            verified["STOCK0"] = "IN9999999999"
            self.assertFalse(verified_coverage(admitted, verified, target=target)["eligible"])
            self.assertFalse(verified_coverage(dict(list(admitted.items())[:-1]), admitted,
                                               target=target)["eligible"])

@unittest.skipUnless(os.getenv("MSK_V4_TEST_LOCAL_POSTGRES")=="1","isolated PostgreSQL only")
class AdmissionTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.connect=lambda:psycopg.connect(host="127.0.0.1",port=5432,dbname="msk_v4_fixture",
                         user="msk_fixture",password="fixture_only",connect_timeout=3)
        self.store=AdmissionStore(self.connect)
        self.store.initialize()
        with self.connect() as db:
            db.execute(f"TRUNCATE {TABLE},{META}")

    def test_exact_core_and_restart_no_replacement(self):
        with self.assertRaises(ValueError):
            self.store._seed(dict(list(CORE.items())[:-1]),RECEIPT)
        with self.assertRaises(ValueError):
            self.store._seed(CORE,dict(RECEIPT,overflow_not_collected={}))
        self.assertEqual(self.store._seed(CORE,RECEIPT),"stored")
        restarted=AdmissionStore(self.connect)
        self.assertEqual(restarted.read()["core"],CORE)
        self.assertEqual(restarted._seed(CORE,RECEIPT),"reused")
        changed=dict(CORE)
        changed["CORE000"]="IN0000011111"
        with self.assertRaises(ValueError):
            restarted._seed(changed,RECEIPT)
        self.assertEqual(restarted.read()["core"],CORE)

    def test_700_limit_concurrent_and_unique_identity(self):
        self.store._seed(CORE,RECEIPT)
        self.assertEqual(self.store._admit("CORE000",CORE["CORE000"],EXTRA),"reused")
        self.assertEqual(self.store._admit("ALIAS",CORE["CORE000"],EXTRA),"withheld_identity_conflict")
        self.assertEqual(self.store._admit("CORE000","IN0000011111",EXTRA),"withheld_identity_conflict")
        # Concurrent public admissions at capacity. Every transaction takes
        # the same quota lock; there is no per-worker or per-session quota.
        def add(i):
            return AdmissionStore(self.connect)._admit(f"EX{i:03d}",f"IN{i+1000:010d}",EXTRA)
        with ThreadPoolExecutor(max_workers=8) as workers:
            results=list(workers.map(add,range(205)))
        self.assertEqual(results.count("stored"),200)
        self.assertEqual(results.count("withheld_capacity"),5)
        state=AdmissionStore(self.connect).read()
        self.assertEqual(len(state["core"]),500)
        self.assertEqual(len(state["extras"]),200)
        self.assertEqual(len(set(state["core"].values())|set(state["extras"].values())),700)
        symbol,isin=next(iter(state["extras"].items()))
        self.assertEqual(self.store._admit(symbol,isin,EXTRA),"reused")

    def test_missing_master_identity_does_not_admit(self):
        self.store._seed(CORE,RECEIPT)
        self.assertEqual(self.store.admit_requested_public_equity("UNKNOWN",get=lambda *_:b"bad"),
                         "withheld_unverified_identity")
        self.assertEqual(len(self.store.read()["extras"]),0)

    def test_runtime_batch_fetches_master_once_and_reuses_admission(self):
        self.assertIsNone(self.store.read(allow_unseeded=True))
        self.store._seed(CORE,RECEIPT)
        stamp = datetime.fromisoformat(EXTRA["retrieved_at"])
        rows = {"EXTRA1": ("IN0000011000", stamp.date()),
                "EXTRA2": ("IN0000011001", stamp.date())}
        with patch("msk_central_security_master_v4.load_master", return_value=(rows, EXTRA)) as load:
            self.assertEqual(self.store.admit_requested_public_equities(rows, now=stamp),
                             {"EXTRA1": "stored", "EXTRA2": "stored"})
            self.assertEqual(self.store.admit_requested_public_equities(rows, now=stamp),
                             {"EXTRA1": "reused", "EXTRA2": "reused"})
        load.assert_called_once()

    @unittest.skipUnless(os.getenv("MSK_V4_REAL_ARCHIVE_REPLAY")=="1","explicit official roster replay")
    def test_actual_official_roster_persistent_seed(self):
        self.assertEqual(self.store.seed_official_core(),"stored")
        state=AdmissionStore(self.connect).read()
        self.assertEqual(len(state["core"]),500)
        self.assertEqual(len(state["extras"]),0)
        self.assertEqual(len(state["receipt"]["overflow_not_collected"]),
                         state["receipt"]["official_roster_count"]-500)
        print("MSK_V4_ADMISSION_REPLAY official=%s core=%s overflow=%s cap=700 production=false sha256=%s" %
             (state["receipt"]["official_roster_count"],len(state["core"]),
              len(state["receipt"]["overflow_not_collected"]),state["receipt"]["sha256"]),flush=True)
