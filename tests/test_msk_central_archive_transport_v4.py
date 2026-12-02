import unittest
from datetime import timedelta
from unittest.mock import Mock, patch
from test_msk_final_cash_evidence import archive, DAY
from msk_central_archive_transport_v4 import ARCHIVES, acquire, mode
from msk_central_shared_daily_v4 import SourceArchive
from msk_central_evidence_v4 import official_url


ALLOWED_URLS = tuple(url for template in ARCHIVES
                     if official_url(url := template.format(day=DAY.strftime("%Y%m%d"))))
from msk_final_cash_evidence import liquidity_universe, load_final_rows
from test_msk_central_shared_daily_v4 import MemoryStore


class SharedTransportTests(unittest.TestCase):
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

    def test_disabled_default_and_telegram_block(self):
        with patch.dict("os.environ",{},clear=True):
            self.assertEqual(mode(),"off")
        with patch.dict("os.environ",{"MSK_V4_ARCHIVE_MODE":"reader"},clear=True):
            with self.assertRaises(ValueError):mode()
        with patch.dict("os.environ",{"MSK_V4_ARCHIVE_MODE":"writer","MSK_RESEARCH_ONLY":"1"},clear=True):
            self.assertEqual(mode(),"writer")
