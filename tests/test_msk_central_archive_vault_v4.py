import tempfile
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from msk_central_archive_vault_v4 import ArchiveVault
from msk_central_consumer_v4 import DailyConsumer,daily_keys
from msk_central_shadow_store_v4 import ShadowEvidenceStore,collect_batch
from test_msk_central_consumer_v4 import DAY,OBSERVED,IDENTITIES,URL,archive
class ArchiveVaultTests(unittest.TestCase):
    def test_restart_rechecks_original_bytes_and_tampering_withholds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            vault=ArchiveVault(root/"vault.sqlite")
            store=ShadowEvidenceStore(root/"store.sqlite")
            series={"INFY":"EQ"}
            doc=vault.retain(archive(),URL,session=DAY,observed_on=OBSERVED,identities=IDENTITIES,series=series)
            collect_batch(store,daily_keys("INFY",IDENTITIES["INFY"],DAY),revision="r1",
                           as_of=OBSERVED,verify=doc.verify,resolve_missing=doc.resolve)
            verifier=ArchiveVault(root/"vault.sqlite").verifier(identities=IDENTITIES,series=series)
            reader=DailyConsumer(ShadowEvidenceStore(root/"store.sqlite"),identities=IDENTITIES,
                            verify=verifier,completed_session=lambda d:d==DAY)
            self.assertIsNotNone(reader.read("doctor",["INFY"],session=DAY,as_of=OBSERVED,revision="r1")["INFY"].bar)
            with closing(sqlite3.connect(root/"vault.sqlite")) as db, db:
                db.execute("UPDATE official_daily_bytes SET raw=?",(b"tampered",))
            self.assertIsNone(reader.read("doctor",["INFY"],session=DAY,as_of=OBSERVED,revision="r1")["INFY"].bar)
    def test_exact_receipt_and_wrong_isin_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault=ArchiveVault(Path(tmp)/"vault.sqlite")
            with self.assertRaises(ValueError):
                vault.retain(archive(isin="INE000A01021"),URL,session=DAY,observed_on=OBSERVED,
                            identities=IDENTITIES,series={"INFY":"EQ"})
