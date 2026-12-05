import unittest
from datetime import timedelta
from unittest.mock import Mock, patch
from test_msk_final_cash_evidence import archive, DAY
from msk_central_archive_transport_v4 import (
    ARCHIVES, _database_identity, _scheduled_archive_dsn, acquire, cold_database_dsn, mode,
)
from msk_central_shared_daily_v4 import SourceArchive
from msk_central_evidence_v4 import official_url


ALLOWED_URLS = tuple(url for template in ARCHIVES
                     if official_url(url := template.format(day=DAY.strftime("%Y%m%d"))))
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
        self.assertEqual(self.fetch.call_count,len(ALLOWED_URLS))

    def test_writer_selects_best_single_original_before_retaining(self):
        partial, full = archive(750), archive(1000)
        self.fetch.side_effect = [partial, full]
        retained = self.get("writer")
        self.assertEqual(retained.raw,full)
        self.assertEqual(retained.url,ALLOWED_URLS[1])
        self.assertEqual(self.get("reader"),retained)
        self.assertEqual(self.get("writer"),retained)
        self.assertEqual(self.fetch.call_count,len(ALLOWED_URLS))

    def test_writer_rejects_wrong_session(self):
        first = archive(750)
        self.fetch.side_effect = [archive(wrong=True),first]
        retained = self.get("writer")
        self.assertEqual(retained.raw,first)
        self.assertEqual(retained.url,ALLOWED_URLS[1])
        self.assertEqual(self.fetch.call_count,len(ALLOWED_URLS))

    def test_equal_coverage_keeps_first_allowed_original(self):
        first, second = archive(750), archive(750)
        self.fetch.side_effect = [first, second]
        retained = self.get("writer")
        self.assertEqual(retained.raw, first)
        self.assertEqual(retained.url, ALLOWED_URLS[0])
        self.assertEqual(self.fetch.call_count, len(ALLOWED_URLS))

    def test_disallowed_mirror_never_downloaded(self):
        self.get("writer")
        self.assertEqual([call.args[0] for call in self.fetch.call_args_list],
                         list(ALLOWED_URLS))

    def test_actual_buzz_and_breadth_entrypoints_reuse_source(self):
        first=self.get("writer")
        with patch("msk_central_archive_transport_v4.mode",return_value="reader"),              patch("msk_central_archive_transport_v4.scheduled_archive",return_value=first) as source:
            self.assertEqual(len(liquidity_universe(DAY)["symbols"]),1000)
            rows,url=load_final_rows(DAY)
            self.assertEqual(len(rows),1000)
            self.assertEqual(url,first.url)
            self.assertEqual(source.call_count,2)
        self.assertEqual(self.fetch.call_count,len(ALLOWED_URLS))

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

    def test_verified_cold_readback_of_best_original_precedes_hot_write(self):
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
        first, best = archive(750), archive(1000)
        fetch = Mock(side_effect=[first, best])
        with patch("msk_central_archive_backup_v4.make_hot_room"):
            retained = acquire(store,DAY,observed_on=DAY,completed=lambda d:d==DAY,
                               role="writer",get=fetch,cold=cold)
        self.assertEqual(retained.raw, best)
        self.assertEqual(retained.url, ALLOWED_URLS[1])
        cold.backup.assert_called_once_with(retained)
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

class ScheduledReaderCredentialTests(unittest.TestCase):
    writer = "postgresql://owner:fixture@ep-demo.example.neon.tech/msk_index_research?sslmode=require"
    reader = "postgresql://msk_v4_archive_reader:fixture@ep-demo-pooler.example.neon.tech/msk_index_research?sslmode=require"

    def test_writer_and_reader_use_separate_connections(self):
        with patch.dict("os.environ", {"MSK_INDEX_DATABASE_URL": self.writer,
                        "MSK_V4_ARCHIVE_READER_URL": self.reader}, clear=True):
            self.assertEqual(_scheduled_archive_dsn("writer"), self.writer)
            self.assertEqual(_scheduled_archive_dsn("reader"), self.reader)

    def test_reader_fails_closed_without_correct_scoped_dsn(self):
        for bad in ("", self.writer, self.reader.replace("ep-demo-pooler", "ep-other"),
                    self.reader.replace("msk_index_research", "msk_v4_archive_cold"),
                    self.reader.replace("sslmode=require", "sslmode=disable"),
                    self.reader + "&user=owner", self.reader + "&options=-crole%3Downer",
                    self.reader.replace(".neon.tech/", ".neon.tech:4444/")):
            with self.subTest(case=bad.split("@")[-1]):
                with patch.dict("os.environ", {"MSK_INDEX_DATABASE_URL": self.writer,
                                "MSK_V4_ARCHIVE_READER_URL": bad}, clear=True):
                    with self.assertRaisesRegex(ValueError, "no owner fallback"):
                        _scheduled_archive_dsn("reader")

    def test_writer_does_not_require_reader_configuration(self):
        with patch.dict("os.environ", {"MSK_INDEX_DATABASE_URL": self.writer}, clear=True):
            self.assertEqual(_scheduled_archive_dsn("writer"), self.writer)
