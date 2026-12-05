import os
import unittest
from datetime import timedelta
from unittest.mock import Mock

from msk_central_shared_daily_v4 import SharedDailyGateway, PostgresArchiveStore, SourceArchive, MAX_SESSIONS, TABLE
from msk_central_consumer_v4 import PRODUCTS
from test_msk_central_consumer_v4 import DAY, OBSERVED, IDENTITIES, URL, archive
from hashlib import sha256


class MemoryStore:
    def __init__(self):
        self.items = {}
        self.withheld = {}
    def load(self, session):
        return self.items.get(session)

    def lookup(self, session):
        item = self.load(session)
        return ("retained", item) if item else (self.withheld.get(session, "missing"), None)
    def retain(self, source):
        self.items[source.session] = source
        return "stored"


def gateway(store, identities=IDENTITIES):
    return SharedDailyGateway(store, identities=identities, series={s:"EQ" for s in identities},
                              completed_session=lambda d:d==DAY)


class SharedDailyTests(unittest.TestCase):
    def test_later_complete_mirror_wins_before_immutable_retention(self):
        store = MemoryStore()
        full = archive()
        get = Mock(side_effect=[archive(isin="INE000A01021"), full])
        writer = gateway(store, {**IDENTITIES, "FIXTURE000": "IN0000000000"})
        result = writer.collect(DAY, observed_on=OBSERVED, fetch=get)
        self.assertEqual(result["status"], "stored")
        self.assertEqual(result["matched"], 2)
        self.assertEqual(store.load(DAY).digest, sha256(full).hexdigest())
        self.assertIsNotNone(writer.read("doctor", ["INFY"], session=DAY, as_of=OBSERVED)["INFY"].bar)
        self.assertEqual(get.call_count, 2)

    def test_eight_products_reuse_same_exact_original_bytes(self):
        store = MemoryStore()
        get = Mock(return_value=archive())
        writer = gateway(store)
        self.assertEqual(writer.collect(DAY,observed_on=OBSERVED,fetch=get)["status"],"stored")
        self.assertEqual(gateway(store).collect(DAY,observed_on=OBSERVED,fetch=get)["status"],"reused")
        get.assert_called_once()
        results = [gateway(store).read(p,["INFY"],session=DAY,as_of=OBSERVED)["INFY"]
                   for p in PRODUCTS]
        self.assertEqual(len(results),8)
        self.assertTrue(all(x==results[0] for x in results))
        self.assertIsNotNone(results[0].bar)
        self.assertEqual(str(results[0].bar.close),"1151.3")
        self.assertEqual(results[0].status,"verified_shadow_bar")

    def test_missing_and_wrong_session_never_publish(self):
        store = MemoryStore()
        writer = gateway(store)
        get = Mock(return_value=archive(isin="INE000A01021"))
        self.assertEqual(writer.collect(DAY,observed_on=OBSERVED,fetch=get)["status"],"withheld_archive_unavailable")
        self.assertIsNone(writer.read("market_health",["INFY"],session=DAY,as_of=OBSERVED)["INFY"].bar)
        self.assertEqual(writer.collect(OBSERVED,observed_on=OBSERVED,fetch=get)["status"],"withheld_uncompleted_session")
        with self.assertRaises(ValueError):
            writer.read("AiAutoUpdate",["INFY"],session=DAY,as_of=OBSERVED)
        with self.assertRaises(ValueError):
            writer.read("doctor",["PRIVATE"],session=DAY,as_of=OBSERVED)

    def test_partial_first_mirror_does_not_poison_immutable_gateway(self):
        store = MemoryStore()
        identities = {**IDENTITIES, "FIXTURE000": "IN0000000000"}
        partial = archive(isin="INE000A01021")
        full = archive()
        get = Mock(side_effect=[partial, full])
        writer = gateway(store, identities)
        report = writer.collect(DAY, observed_on=OBSERVED, fetch=get)
        self.assertEqual(report["matched"], 2)
        self.assertEqual(report["missing"], [])
        self.assertEqual(store.load(DAY).raw, full)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(writer.collect(DAY, observed_on=OBSERVED, fetch=get)["status"], "reused")
        self.assertEqual(get.call_count, 2)

    def test_ambiguous_store_failure_does_not_try_another_write(self):
        store = MemoryStore()
        store.retain = Mock(side_effect=RuntimeError("fixture write failure"))
        get = Mock(return_value=archive())
        report = gateway(store).collect(DAY, observed_on=OBSERVED, fetch=get)
        self.assertEqual(report["status"], "withheld_store_failure")
        self.assertFalse(report["publication_allowed"])
        get.assert_called_once()
        store.retain.assert_called_once()

    def test_cap_and_future_observation(self):
        with self.assertRaises(ValueError):
            gateway(MemoryStore(),{f"S{i}":f"IN{i:010d}" for i in range(701)})
        store = MemoryStore()
        writer = gateway(store)
        writer.collect(DAY,observed_on=OBSERVED,fetch=lambda *_:archive())
        self.assertIsNone(writer.read("doctor",["INFY"],session=DAY,as_of=DAY)["INFY"].bar)


@unittest.skipUnless(os.getenv("MSK_V4_TEST_LOCAL_POSTGRES")=="1","explicit local PostgreSQL fixture only")
class LocalPostgresTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        # Hard-coded isolated runner fixture, never production DSN or secrets.
        self.connect=lambda:psycopg.connect(host="127.0.0.1",port=5432,dbname="msk_v4_fixture",
             user="msk_fixture",password="fixture_only",connect_timeout=3)
        self.store=PostgresArchiveStore(self.connect)
        self.store.initialize()
        with self.connect() as db:
            db.execute(f"TRUNCATE {TABLE}")

    def test_scheduled_writer_lock_is_exclusive_and_released_after_failure(self):
        competitor = PostgresArchiveStore(self.connect)
        with self.assertRaisesRegex(RuntimeError, "first writer failed"):
            with self.store.writer_slot() as first:
                self.assertTrue(first)
                with competitor.writer_slot() as second:
                    self.assertFalse(second)
                raise RuntimeError("first writer failed")
        with competitor.writer_slot() as second:
            self.assertTrue(second)

    def test_durable_restart_idempotence_and_conflict(self):
        get=Mock(return_value=archive())
        self.assertEqual(gateway(self.store).collect(DAY,observed_on=OBSERVED,fetch=get)["status"],"stored")
        restarted=PostgresArchiveStore(self.connect)
        self.assertEqual(gateway(restarted).collect(DAY,observed_on=OBSERVED,fetch=get)["status"],"reused")
        get.assert_called_once()
        self.assertIsNotNone(gateway(restarted).read("market_health",["INFY"],session=DAY,as_of=OBSERVED)["INFY"].bar)
        raw=archive(close="1152")
        self.assertEqual(restarted.retain(SourceArchive(DAY,OBSERVED,URL,sha256(raw).hexdigest(),raw)),"withheld_conflict")
        self.assertIsNone(gateway(restarted).read("doctor",["INFY"],session=DAY,as_of=OBSERVED)["INFY"].bar)
        self.assertEqual(gateway(restarted).collect(DAY,observed_on=OBSERVED,fetch=get)["status"],
                         "withheld_conflict")
        get.assert_called_once()

    def test_tampering_withholds(self):
        gateway(self.store).collect(DAY,observed_on=OBSERVED,fetch=lambda *_:archive())
        with self.connect() as db:
            db.execute(f"UPDATE {TABLE} SET raw=%s",(b"altered",))
        self.assertIsNone(gateway(self.store).read("scanner",["INFY"],session=DAY,as_of=OBSERVED)["INFY"].bar)

    def test_backup_verified_pruning_releases_capacity_and_keeps_conflicts(self):
        from scripts.msk_central_500_evidence import ARCHIVES

        with self.connect() as db:
            db.execute(f"ALTER TABLE {TABLE} ALTER COLUMN raw SET NOT NULL")
        self.store.enable_archival()
        self.store.enable_archival()

        def source(offset, raw=b"synthetic retention fixture"):
            # The store tests byte identity; the gateway's parser is tested separately.
            day = DAY + timedelta(days=offset)
            return SourceArchive(day, day, ARCHIVES[0].format(day=day.strftime("%Y%m%d")),
                                 sha256(raw).hexdigest(), raw)

        # Skip one writer session. Protection is based on retained evidence,
        # rather than calendar days elapsed since the archive was collected.
        sessions = [offset for offset in range(MAX_SESSIONS + 1) if offset != 2]
        for offset in sessions:
            self.assertEqual(self.store.retain(source(offset)), "stored")
        self.assertEqual(self.store.retain(source(MAX_SESSIONS + 1)), "withheld_capacity")
        self.assertEqual(self.store.prune_archived(source(sessions[-4])), "withheld_recent")
        self.assertEqual(self.store.prune_archived(source(0, b"different")), "withheld_backup_mismatch")
        self.assertEqual(self.store.prune_archived(source(0)), "archived")
        self.assertIsNone(self.store.load(DAY))
        self.assertEqual(self.store.lookup(DAY), ("archived", None))
        self.assertEqual(self.store.prune_archived(source(0)), "already_archived")
        self.assertEqual(self.store.retain(source(MAX_SESSIONS + 1)), "stored")
        self.assertEqual(self.store.retain(source(0)), "withheld_archived")
        self.assertEqual(self.store.retain(source(0, b"conflict")), "withheld_conflict")
        self.assertEqual(self.store.prune_archived(source(0)), "withheld_conflict")
