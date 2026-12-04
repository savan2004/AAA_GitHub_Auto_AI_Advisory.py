import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from datetime import date

from recovery_queue_v4 import RecoveryQueue
from msk_central_daily_recovery_v4 import DailyRecovery
from msk_central_ai_recovery_v4 import recover_public_source
from msk_central_consumer_v4 import DailyConsumer, daily_keys, PRODUCTS
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_shadow_store_v4 import ShadowEvidenceStore
from test_msk_central_consumer_v4 import DAY, OBSERVED, IDENTITIES, URL, archive

REV="daily-shadow:"+DAY.isoformat()

class RecoveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)
        self.queue=RecoveryQueue(self.path/"queue.sqlite","MSK")
        self.store=ShadowEvidenceStore(self.path/"evidence.sqlite")
        self.raw=archive()
        self.doc=OfficialDailyDocument(self.raw,URL,session=DAY,observed_on=OBSERVED,
                            identities=IDENTITIES,series={"INFY":"EQ"})

    def bridge(self,fetch):
        return DailyRecovery(self.queue,self.store,identities=IDENTITIES,
            series={"INFY":"EQ"},fetch=fetch,verify=self.doc.verify,completed_session=lambda d:d==DAY)

    def enqueue(self,b):
        return b.enqueue(["INFY"],session=DAY,as_of=OBSERVED,revision=REV)

    def recover(self,b):
        return b.recover(session=DAY,as_of=OBSERVED,revision=REV)

    def test_missing_bar_recovers_and_all_products_reuse_it(self):
        fetch=Mock(return_value=self.raw)
        bridge=self.bridge(fetch)
        self.assertEqual(self.enqueue(bridge),1)
        self.assertEqual(self.recover(bridge),"VERIFIED_SHADOW_RECOVERY")
        self.assertEqual(self.enqueue(bridge),0)
        self.assertEqual(self.recover(bridge),"NO_ELIGIBLE_TASK")
        fetch.assert_called_once_with(URL,4_000_000)
        for product in PRODUCTS:
            reader=DailyConsumer(ShadowEvidenceStore(self.store.path),identities=IDENTITIES,
                       verify=self.doc.verify,completed_session=lambda d:d==DAY)
            self.assertIsNotNone(reader.read(product,["INFY"],session=DAY,as_of=OBSERVED,revision=REV)["INFY"].bar)
        self.assertFalse(self.queue.pending(DAY.isoformat())[0]["publish_allowed"])

    def test_transport_failure_budget_survives_restart(self):
        bridge=self.bridge(Mock(side_effect=OSError))
        self.enqueue(bridge)
        self.assertEqual(self.recover(bridge),"PENDING_EVIDENCE")
        self.queue=RecoveryQueue(self.queue.path,"MSK")
        self.assertEqual(self.recover(self.bridge(Mock(side_effect=OSError))),"PENDING_EVIDENCE")
        self.assertEqual(self.recover(bridge),"NO_ELIGIBLE_TASK")

    def test_official_wrong_identity_withheld(self):
        fetch=Mock(return_value=archive(isin="INE000A01021"))
        bridge=self.bridge(fetch)
        self.enqueue(bridge)
        self.assertEqual(self.recover(bridge),"WITHHELD_OFFICIAL_ROW")
        fetch.assert_called_once()
        self.assertIsNone(self.queue.pending(DAY.isoformat())[0]["receipt"])

    def test_conflict_not_retried(self):
        key=daily_keys("INFY",IDENTITIES["INFY"],DAY)[3]
        self.store.remember(key,REV,self.doc.resolve(key),as_of=OBSERVED,verify=self.doc.verify)
        other=OfficialDailyDocument(archive(close="1152"),URL,session=DAY,observed_on=OBSERVED,
                             identities=IDENTITIES,series={"INFY":"EQ"})
        self.store.remember(key,REV,other.resolve(key),as_of=OBSERVED,verify=other.verify)
        fetch=Mock()
        bridge=self.bridge(fetch)
        self.assertEqual(self.enqueue(bridge),0)
        self.assertEqual(self.recover(bridge),"NO_ELIGIBLE_TASK")
        fetch.assert_not_called()

    def test_ai_budget_persistent_and_no_entitlement_no_call(self):
        session=DAY.isoformat()
        self.queue.ingest(dict(project="MSK",session=session,items=[
            dict(symbol="INFY",isin=IDENTITIES["INFY"],dataset="fundamental_evidence",
                 period="latest_reported_quarter",publish_allowed=False)]))
        discover=Mock(return_value={"source_urls":[]})
        opts=dict(retrieve=lambda t:{"source_urls":[]},verify=lambda t,u:None,discover=discover)
        self.assertEqual(recover_public_source(self.queue,session,"fundamental_evidence",**opts),"PENDING_EVIDENCE")
        discover.assert_not_called()
        self.assertEqual(recover_public_source(self.queue,session,"fundamental_evidence",free_confirmed=True,**opts),"PENDING_EVIDENCE")
        discover.assert_called_once()
        q=RecoveryQueue(self.queue.path,"MSK")
        self.assertEqual(sum(q.reserve_ai(session) for _ in range(12)),9)
        self.assertFalse(q.reserve_ai(session))
