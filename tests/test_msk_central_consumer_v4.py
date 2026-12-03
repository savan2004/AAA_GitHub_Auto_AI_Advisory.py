import csv
import io
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

from msk_central_consumer_v4 import DailyConsumer, daily_keys, PRODUCTS
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_evidence_v4 import Receipt, Resolution
from msk_central_shadow_store_v4 import ShadowEvidenceStore, collect_batch
from scripts.msk_central_500_evidence import ARCHIVES

DAY=date(2026,11,27)
OBSERVED=date(2026,11,30)
IDENTITIES={"INFY":"INE009A01021"}
URL=ARCHIVES[0].format(day=DAY.strftime("%Y%m%d"))

def archive(*, close="1151.3", isin=IDENTITIES["INFY"], duplicate=False):
    text=io.StringIO()
    w=csv.writer(text)
    w.writerow(("TradDt","TckrSymb","SctySrs","ISIN","OpnPric","HghPric","LwPric","ClsPric","TtlTradgVol"))
    row=(DAY.isoformat(),"INFY","EQ",isin,"1140","1160","1130",close,"10015114")
    w.writerow(row)
    if duplicate:
        w.writerow(row)
    for i in range(400):
        w.writerow((DAY.isoformat(),f"FIXTURE{i:03d}","EQ",f"IN{i:010d}","10","11","9","10","100"))
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:
        z.writestr("fixture.csv",text.getvalue())
    return out.getvalue()

class ConsumerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"shadow.sqlite"
        self.store=ShadowEvidenceStore(self.path)
        self.keys=daily_keys("INFY",IDENTITIES["INFY"],DAY)
        self.document=OfficialDailyDocument(archive(),URL,session=DAY,observed_on=OBSERVED,
                                           identities=IDENTITIES,series={"INFY":"EQ"})

    def consumer(self, verify=None, completed=None):
        return DailyConsumer(ShadowEvidenceStore(self.path),identities=IDENTITIES,
             verify=verify or self.document.verify,completed_session=completed or (lambda d:d==DAY))

    def seed(self, keys=None, document=None):
        doc=document or self.document
        return collect_batch(self.store,keys or self.keys,revision="r1",as_of=OBSERVED,
                             verify=doc.verify,resolve_missing=doc.resolve)

    def read(self, product="doctor", **kw):
        return self.consumer().read(product,["INFY"],session=DAY,as_of=OBSERVED,revision="r1",**kw)["INFY"]

    def test_seven_products_share_exact_durable_record(self):
        self.seed()
        result=[self.read(product) for product in PRODUCTS]
        self.assertTrue(all(x==result[0] for x in result))
        self.assertEqual(result[0].status,"verified_shadow_bar")
        self.assertEqual(result[0].bar.close,Decimal("1151.3"))
        self.assertEqual(result[0].bar.volume,10015114)
        provider=Mock()
        collect_batch(self.store,self.keys,revision="r1",as_of=OBSERVED,
                      verify=self.document.verify,resolve_missing=provider)
        provider.assert_not_called()

    def test_incomplete_bar_withheld_without_partial_prices(self):
        self.seed(self.keys[:-1])
        result=self.read()
        self.assertIsNone(result.bar)
        self.assertIn("volume:withheld_missing",result.gaps)

    def test_conflict_is_sticky_for_all_consumers(self):
        self.seed()
        key=self.keys[3]
        other=OfficialDailyDocument(archive(close="1152"),URL,session=DAY,observed_on=OBSERVED,
                                    identities=IDENTITIES,series={"INFY":"EQ"})
        self.store.remember(key,"r1",other.resolve(key),as_of=OBSERVED,verify=other.verify)
        self.assertIsNone(self.read().bar)
        self.assertIn("close:withheld_conflict",self.read().gaps)

    def test_mixed_document_bundle_is_rejected(self):
        other=OfficialDailyDocument(archive(close="1152"),URL,session=DAY,observed_on=OBSERVED,
                                    identities=IDENTITIES,series={"INFY":"EQ"})
        for key in self.keys:
            doc=other if key.field=="close" else self.document
            self.store.remember(key,"r1",doc.resolve(key),as_of=OBSERVED,verify=doc.verify)
        reader=self.consumer(verify=lambda r,k:self.document.verify(r,k) or other.verify(r,k))
        out=reader.read("doctor",["INFY"],session=DAY,as_of=OBSERVED,revision="r1")["INFY"]
        self.assertEqual(out.status,"withheld_mixed_evidence")

    def test_no_lookahead_no_incomplete_session_no_wrong_identity(self):
        self.seed()
        reader=self.consumer()
        self.assertIsNone(reader.read("builder",["INFY"],session=DAY,as_of=DAY,revision="r1")["INFY"].bar)
        self.assertEqual(reader.read("doctor",["INFY"],session=OBSERVED,as_of=OBSERVED,revision="r1")["INFY"].status,
                         "withheld_uncompleted_session")
        with self.assertRaises(ValueError):
            reader.read("doctor",["OTHER"],session=DAY,as_of=OBSERVED,revision="r1")
        with self.assertRaises(ValueError):
            reader.read("AiAutoUpdate",["INFY"],session=DAY,as_of=OBSERVED,revision="r1")

    def test_wrong_isin_and_duplicate_archive_rows_are_withheld(self):
        for raw in (archive(isin="INE000A01021"),archive(duplicate=True)):
            doc=OfficialDailyDocument(raw,URL,session=DAY,observed_on=OBSERVED,
                    identities=IDENTITIES,series={"INFY":"EQ"})
            self.assertEqual(doc.resolve(self.keys[0]).status,"withheld_missing")
        with self.assertRaises(ValueError):
            OfficialDailyDocument(archive(),URL.replace("nsearchives.nseindia.com","example.com"),
                session=DAY,observed_on=OBSERVED,identities=IDENTITIES,series={"INFY":"EQ"})

    def test_store_snapshot_preserves_exact_revision(self):
        self.seed()
        result=self.consumer().read("doctor",["INFY"],session=DAY,as_of=OBSERVED,revision="r2")["INFY"]
        self.assertIsNone(result.bar)
        self.assertEqual(len(result.gaps),5)
