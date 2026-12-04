import unittest
from datetime import timedelta
from unittest.mock import Mock, patch
from test_msk_final_cash_evidence import archive, DAY
from msk_central_archive_transport_v4 import _database_identity, acquire, mode, cold_database_dsn
from msk_central_shared_daily_v4 import SourceArchive
from msk_final_cash_evidence import liquidity_universe, load_final_rows
from test_msk_central_shared_daily_v4 import MemoryStore


class SharedTransportTests(unittest.TestCase):
    def test_direct_and_pooled_aliases_cannot_count_as_independent_databases(self):
        direct = "postgresql://reader@ep-demo.example.neon.tech/hot?sslmode=require"
        pooled = "postgresql://other@ep-demo-pooler.example.neon.tech/%68ot?sslmode=require"
        self.assertEqual(_database_identity(direct), _database_identity(pooled))
        self.assertNotEqual(_database_identity(direct),
                            _database_identity(pooled.replace("%68ot", "cold")))
        with self.assertRaises(ValueError):
            _database_identity(pooled + "&dbname=hot")

    def setUp(self):
        self.store=MemoryStore()
        self.fetch=Mock(return_value=archive())
        self.completed=lambda day:day==DAY

    def get(self,role,day=DAY,observed=DAY):
        return acquire(self.store,day,observed_on=observed,completed=self.completed,
                       role=role,get=self.fetch)

    def test_writer_once_and_both_readers_never_download(self):
        self.assertIsNone(self.get("reader"))
        self.fetch.assert_not_called()
        first=self.get("writer")
        self.assertIsInstance(first,SourceArchive)
        self.assertEqual(self.get("reader"),first)
        self.assertEqual(self.get("reader"),first)
        self.assertEqual(self.get("writer"),first)
        self.fetch.assert_called_once()

    def test_actual_buzz_and_breadth_entrypoints_reuse_source(self):
        first=self.get("writer")
        with patch("msk_central_archive_transport_v4.mode",return_value="reader"),              patch("msk_central_archive_transport_v4.scheduled_archive",return_value=first) as source:
            self.assertEqual(len(liquidity_universe(DAY)["symbols"]),1000)
            rows,url=load_final_rows(DAY)
            self.assertEqual(len(rows),1000)
            self.assertEqual(url,first.url)
            self.assertEqual(source.call_count,2)
        self.fetch.assert_called_once()

    def test_missing_and_future_fail_closed_without_direct_fallback(self):
        self.assertIsNone(self.get("writer",DAY+timedelta(days=1)))
        self.fetch.assert_not_called()
        with patch("msk_central_archive_transport_v4.mode",return_value="reader"),              patch("msk_central_archive_transport_v4.scheduled_archive",return_value=None):
            self.assertEqual(load_final_rows(DAY),({},None))
            self.assertEqual(liquidity_universe(DAY),{})
        self.fetch.assert_not_called()

    def test_writer_never_refetches_archived_or_conflicted_session(self):
        for status in ("archived", "conflict"):
            with self.subTest(status=status):
                self.store.withheld[DAY] = status
                self.assertIsNone(self.get("writer"))
        self.fetch.assert_not_called()

    def test_disabled_default_and_telegram_block(self):
        with patch.dict("os.environ",{},clear=True):
            self.assertEqual(mode(),"off")
        with patch.dict("os.environ",{"MSK_V4_ARCHIVE_MODE":"reader"},clear=True):
            with self.assertRaises(ValueError):mode()
        with patch.dict("os.environ",{"MSK_V4_ARCHIVE_MODE":"writer","MSK_RESEARCH_ONLY":"1"},clear=True):
            self.assertEqual(mode(),"writer")


class ColdPublicationTests(unittest.TestCase):
    def test_cold_failed_write_or_readback_never_publishes_hot(self):
        for failure in ("write","read"):
            with self.subTest(failure=failure):
                store=MemoryStore()
                cold=Mock()
                if failure=="write":
                    cold.backup.side_effect=RuntimeError("cold unavailable")
                else:
                    cold.backup.side_effect=lambda item:item
                    cold.restore.return_value=None
                with self.assertRaises(RuntimeError):
                    acquire(store,DAY,observed_on=DAY,completed=lambda d:d==DAY,
                            role="writer",get=lambda *_:archive(),cold=cold)
                self.assertEqual(store.lookup(DAY),("missing",None))
                self.assertIsNone(acquire(store,DAY,observed_on=DAY,completed=lambda d:d==DAY,
                    role="reader",get=lambda *_:self.fail("reader fetched")))

    def test_verified_cold_readback_precedes_hot_write(self):
        order=[]
        store=MemoryStore()
        original=store.retain
        store.retain=lambda item:(order.append("hot"),original(item))[1]
        cold=Mock()
        backed={}
        def backup(item):
            order.append("backup")
            backed[item.session]=item
            return item
        def restore(day):
            order.append("restore")
            return backed[day]
        cold.backup.side_effect=backup
        cold.restore.side_effect=restore
        with patch("msk_central_archive_backup_v4.make_hot_room"):
            self.assertIsNotNone(acquire(store,DAY,observed_on=DAY,completed=lambda d:d==DAY,
                         role="writer",get=lambda *_:archive(),cold=cold))
        self.assertEqual(order,["backup","restore","hot"])

    def test_logical_destination_explicit_and_research_only(self):
        hot="postgresql://owner:fixture@ep-demo.neon.tech/msk_index_research?sslmode=require"
        self.assertEqual(cold_database_dsn(hot,logical_name="msk_v4_archive_cold"),
                         hot.replace("/msk_index_research","/msk_v4_archive_cold"))
        for name in ("","neondb","msk_index_research"):
            with self.assertRaises(ValueError):
                cold_database_dsn(hot,logical_name=name)
        with self.assertRaises(ValueError):
            cold_database_dsn(hot.replace("msk_index_research","portfolio"),logical_name="msk_v4_archive_cold")
        with self.assertRaises(ValueError):
            cold_database_dsn(hot,explicit=hot)
        with self.assertRaises(ValueError):
            cold_database_dsn(hot,explicit=hot.replace("msk_index_research","cold"),logical_name="msk_v4_archive_cold")
