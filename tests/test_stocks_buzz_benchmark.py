import json
import unittest
from datetime import date, timedelta
from unittest.mock import Mock
from stocks_buzz_benchmark import parse_history, archive_close, recover_nifty


class BenchmarkRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 11, 30)
        self.items = [{"indexName": "NIFTY 50", "HistoricalDate": (self.day-timedelta(days=i)).strftime("%d %b %Y"),
                       "OPEN": "100", "HIGH": "105", "LOW": "99", "CLOSE": "102"}
                      for i in range(160) if (self.day-timedelta(days=i)).weekday() < 5]
        # 220 calendar days contains more than the unchanged 130-bar minimum.
        self.items = [{"indexName": "NIFTY 50", "HistoricalDate": (self.day-timedelta(days=i)).strftime("%d %b %Y"),
                       "OPEN": "100", "HIGH": "105", "LOW": "99", "CLOSE": "102"}
                      for i in range(220) if (self.day-timedelta(days=i)).weekday() < 5]
        self.csv = "Index Name,Index Date,Closing Index Value\nNifty 50,30-11-2026,102\n"

    def test_verified_same_day_and_archive(self):
        http = Mock()
        http.post.return_value.json.return_value = {"d": json.dumps(self.items)}
        http.get.return_value.text = self.csv
        rows = recover_nifty(self.day, http=http)
        self.assertEqual(rows[-1], (self.day, 100., 105., 99., 102.))
        http.get.return_value.text = self.csv.replace(",102", ",103")
        self.assertIsNone(recover_nifty(self.day, http=http))

    def test_reject_stale_duplicate_wrong_symbol_and_invalid_candle(self):
        for items in (self.items[1:], self.items+[self.items[0]],
                      [dict(self.items[0], indexName="NIFTY BANK")]+self.items[1:],
                      [dict(self.items[0], LOW="110")]+self.items[1:]):
            with self.assertRaises(ValueError):
                parse_history({"d": json.dumps(items)}, self.day)

    def test_archive_wrong_session_and_duplicate(self):
        with self.assertRaises(ValueError):
            archive_close(self.csv.replace("30-11-2026", "27-11-2026"), self.day)
        with self.assertRaises(ValueError):
            archive_close(self.csv+"Nifty 50,30-11-2026,102\n", self.day)
