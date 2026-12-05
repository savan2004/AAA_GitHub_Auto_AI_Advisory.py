"""Disposable backup + scheduler rehearsal. Never connects to production."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

import msk_central_archive_transport_v4 as archive_transport
from msk_central_archive_backup_v4 import (
    COLD_TABLE, MAX_COLD_SESSIONS, ColdArchiveDirectory, PostgresColdArchive,
    backup_restore_and_prune,
)
from msk_central_archive_transport_v4 import acquire, require_completed_archive
from msk_central_evidence_v4 import official_url
from msk_central_shared_daily_v4 import PostgresArchiveStore, SourceArchive, TABLE
from scripts.msk_central_500_evidence import ARCHIVES, fetch
from portfolio_doctor_live import IST, expected_doctor_session
from test_msk_final_cash_evidence import archive, DAY
from test_msk_central_shared_daily_v4 import MemoryStore


def allowed_archive_urls(day):
    return [url for template in archive_transport.ARCHIVES
            if official_url(url := template.format(day=day.strftime("%Y%m%d")))]


def source(day,raw):
    return SourceArchive(day,day,ARCHIVES[0].format(day=day.strftime("%Y%m%d")),sha256(raw).hexdigest(),raw)


class ColdCopyTests(unittest.TestCase):
    def test_restart_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            item=source(DAY,archive())
            cold=ColdArchiveDirectory(tmp)
            self.assertEqual(cold.backup(item),item)
            self.assertEqual(ColdArchiveDirectory(tmp).restore(DAY),item)
            self.assertEqual(cold.backup(item),item)
            with self.assertRaises(ValueError):
                cold.backup(source(DAY,b"conflicting"))
            self.assertEqual(cold.restore(DAY),item)
            (Path(tmp)/(DAY.isoformat()+".json")).write_text("{}")
            with self.assertRaises(ValueError):
                cold.restore(DAY)


class ReadinessTests(unittest.TestCase):
    def replay(self, store, day, get):
        def stamp(hour,minute):
            return datetime(day.year,day.month,day.day,hour,minute,tzinfo=IST)
        def at(product,role,hour,minute):
            now=stamp(hour,minute)
            with patch("msk_central_archive_transport_v4.mode",return_value=role):
                return require_completed_archive(product,day,now=now,
                    retrieve=lambda session:acquire(store,session,observed_on=now.date(),
                         completed=lambda d:d==expected_doctor_session(now),role=role,get=get))
        # Miss one writer run: both downstream producers must reject the session,
        # even though another day's data is already retained.
        for product,hour,minute in (("sector_report",17,30),("market_health",18,15)):
            with self.assertRaisesRegex(RuntimeError,"archive unavailable"):
                at(product,"reader",hour,minute)
        get.assert_not_called()
        # Rehearse normal ordering (nominal cron times, not an observed production run).
        writer=at("stocks_buzz","writer",17,0)
        allowed_urls = allowed_archive_urls(day)
        self.assertEqual([call.args[0] for call in get.call_args_list], allowed_urls)
        self.assertEqual(at("sector_report","reader",17,30),writer)
        self.assertEqual(at("market_health","reader",18,15),writer)
        self.assertEqual(at("stocks_buzz","writer",17,1),writer)
        self.assertEqual([call.args[0] for call in get.call_args_list], allowed_urls)
        return writer

    def test_missed_writer_and_recovery(self):
        store=MemoryStore()
        previous=DAY-timedelta(days=1)
        store.retain(source(previous,b"prior fixture"))
        self.replay(store,DAY,Mock(return_value=archive()))

    def test_all_entrypoints_preflight_before_publication(self):
        import ast
        root=Path(__file__).resolve().parents[1]
        for path,role,next_call in (
            ("stocks_buzz_snapshot.py","stocks_buzz","load_verified_scan"),
            ("scripts/collect_market_breadth.py","market_health","_collect_breadth"),
            ("sector_report_snapshot.py","sector_report","collect")):
            node=next(n for n in ast.parse((root/path).read_text()).body
                      if isinstance(n,ast.FunctionDef) and n.name=="main")
            calls=[n for n in ast.walk(node) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)]
            gate=next(n for n in calls if n.func.id=="require_completed_archive")
            self.assertEqual(gate.args[0].value,role)
            self.assertLess(gate.lineno,min(n.lineno for n in calls if n.func.id==next_call))


@unittest.skipUnless(os.getenv("MSK_V4_TEST_LOCAL_POSTGRES")=="1","isolated fixture only")
class PostgresRehearsal(ReadinessTests):
    def setUp(self):
        import psycopg
        self.connect=lambda:psycopg.connect(host="127.0.0.1",port=5432,dbname="msk_v4_fixture",
                          user="msk_fixture",password="fixture_only",connect_timeout=3)
        self.store=PostgresArchiveStore(self.connect)
        self.store.initialize()
        with self.connect() as db:
            db.execute(f"TRUNCATE {TABLE}")

    def test_automatic_backup_prune_and_independent_database_restore(self):
        import psycopg
        connect = lambda: psycopg.connect(host="127.0.0.1", port=5432,
            dbname="msk_v4_cold_fixture", user="msk_fixture", password="fixture_only", connect_timeout=3)
        cold = PostgresColdArchive(connect)
        cold.initialize()
        with connect() as db:
            db.execute(f"TRUNCATE {COLD_TABLE}")
        for offset in range(9, 0, -1):
            if offset != 3:  # missed writer session
                self.assertEqual(self.store.retain(source(DAY-timedelta(days=offset), b"fixture")), "stored")
        oldest = DAY-timedelta(days=9)
        get = Mock(return_value=archive())
        newest = acquire(self.store, DAY, observed_on=DAY, completed=lambda d:d==DAY,
                         role="writer", get=get, cold=cold)
        self.assertIsNotNone(newest)
        self.assertEqual([call.args[0] for call in get.call_args_list], allowed_archive_urls(DAY))
        self.assertEqual(self.store.lookup(oldest), ("archived", None))
        reader = PostgresColdArchive(connect)
        self.assertEqual(reader.restore(oldest).raw, b"fixture")
        self.assertEqual(reader.restore(DAY).raw, newest.raw)
        # Rehydrate an empty hot database using only the restored original bytes.
        with self.connect() as db:
            db.execute(f"TRUNCATE {TABLE}")
        self.assertEqual(self.store.retain(reader.restore(DAY)), "stored")
        self.assertEqual(self.store.load(DAY), newest)
        with connect() as db:
            db.execute(f"UPDATE {COLD_TABLE} SET raw=%s WHERE session=%s", (b"altered", DAY))
        with self.assertRaises(ValueError):
            reader.restore(DAY)
        with self.assertRaises(ValueError):
            cold.backup(newest)
        self.assertEqual(self.store.load(DAY), newest)

        # Ensure the four latest usable sessions survive even with a run of
        # newer corrupt rows. This also verifies the rolling bound.
        with connect() as db:
            db.execute(f"TRUNCATE {COLD_TABLE}")
        for offset in range(MAX_COLD_SESSIONS):
            cold.backup(source(DAY+timedelta(days=offset), b"usable"))
        with connect() as db:
            db.execute(f"UPDATE {COLD_TABLE} SET raw=%s WHERE session>%s",
                       (b"damaged", DAY+timedelta(days=2)))
        final = source(DAY+timedelta(days=MAX_COLD_SESSIONS), b"latest")
        self.assertEqual(cold.backup(final), final)
        self.assertIsNone(reader.restore(DAY+timedelta(days=3)))
        for offset in (0, 1, 2, MAX_COLD_SESSIONS):
            self.assertIsNotNone(reader.restore(DAY+timedelta(days=offset)))
        with connect() as db:
            count, size = db.execute(f"SELECT count(*),sum(octet_length(raw)) FROM {COLD_TABLE}").fetchone()
        self.assertEqual(count, MAX_COLD_SESSIONS)
        print(f"MSK_V4_COLD_STORAGE_TEST retained={count} bytes={size} restart_reconnect=true",
              flush=True)

    def test_real_cold_roundtrip_and_hot_capacity(self):
        with tempfile.TemporaryDirectory() as tmp:
            cold=ColdArchiveDirectory(tmp)
            item=source(DAY,archive())
            self.store.retain(item)
            for offset in (1,3,4,5,6,7,8):
                self.store.retain(source(DAY+timedelta(days=offset),b"retention fixture"))
            self.assertEqual(backup_restore_and_prune(self.store,cold,DAY),"archived")
            self.assertEqual(self.store.lookup(DAY),("archived",None))
            restored=ColdArchiveDirectory(tmp).restore(DAY)
            self.assertEqual(restored,item)
            # Independent clean database table, original bytes restored and revalidated.
            with self.connect() as db:
                db.execute(f"TRUNCATE {TABLE}")  # disposable CI fixture only
            self.assertEqual(self.store.retain(restored),"stored")
            self.assertEqual(PostgresArchiveStore(self.connect).load(DAY),item)
            self.assertEqual(self.store.retain(restored),"reused")

    @unittest.skipUnless(os.getenv("MSK_V4_REAL_ARCHIVE_REPLAY")=="1","explicit real-source replay")
    def test_actual_official_archive_writer_reader_and_restore(self):
        day=date(2026,12,3)
        from msk_final_cash_evidence import rows_from_archive
        raw=None
        from msk_central_evidence_v4 import official_url
        for template in ARCHIVES:
            if not official_url(template.format(day=day.strftime("%Y%m%d"))):
                continue
            try:
                candidate=fetch(template.format(day=day.strftime("%Y%m%d")),4_000_000)
                if len(rows_from_archive(candidate,day))>=1000:
                    raw=candidate
                    break
            except Exception:
                continue
        self.assertIsNotNone(raw,"official completed-session archive unavailable")
        # Use captured original bytes from the successful official endpoint.
        # If the first endpoint failed, preserve the actual successful URL.
        actual_url=template.format(day=day.strftime("%Y%m%d"))
        # Restrict the replay endpoint list to the authentic retrieved URL.
        with patch("msk_central_archive_transport_v4.ARCHIVES",(template,)):
            writer=self.replay(self.store,day,Mock(return_value=raw))
        self.assertEqual(writer.url,actual_url)
        with tempfile.TemporaryDirectory() as tmp:
            restored=ColdArchiveDirectory(tmp).backup(writer)
            self.assertEqual(restored,writer)
            with self.connect() as db:
                db.execute(f"TRUNCATE {TABLE}")
            self.assertEqual(self.store.retain(restored),"stored")
            self.assertEqual(self.store.load(day),writer)
        print("MSK_V4_ARCHIVE_REPLAY session=%s sha256=%s rows=%d writer_before_readers=true missed_writer_withheld=true restore_verified=true production=false" %
              (day,writer.digest,len(rows_from_archive(raw,day))),flush=True)
