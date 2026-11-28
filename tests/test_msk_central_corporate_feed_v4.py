import json
import unittest
from datetime import date
from msk_central_corporate_feed_v4 import collect, parse_rows, event_kind

class CorporateFeedTests(unittest.TestCase):
    def setUp(self):
        self.day=date(2026,11,27)
        self.isin="INE205A01025"
        self.row={"symbol":"VEDL","isin":self.isin,"series":"EQ",
                  "subject":"Scheme of Arrangement - Demerger","exDate":"30-Apr-2026"}
    def test_exact_identity_and_no_adjustment(self):
        raw=json.dumps([self.row]).encode()
        r=collect("VEDL",self.isin,self.day,fetch=lambda url,limit:raw)
        self.assertEqual(r["events"][0]["kind"],"demerger")
        self.assertTrue(r["events"][0]["isin_match"])
        self.assertFalse(r["adjustment_verified"])
        self.assertEqual(len(r["sha256"]),64)
    def test_other_identity_is_only_lead(self):
        raw=json.dumps([dict(self.row,isin="INE002A01018")]).encode()
        r=collect("VEDL",self.isin,self.day,fetch=lambda *a:raw)
        self.assertFalse(r["events"][0]["isin_match"])
        self.assertFalse(r["adjustment_verified"])
    def test_no_future_or_wrong_series(self):
        raw=json.dumps([dict(self.row,exDate="30-Nov-2026"),
                        dict(self.row,series="BE"),dict(self.row,symbol="OTHER")]).encode()
        self.assertEqual(collect("VEDL",self.isin,self.day,fetch=lambda *a:raw)["events"],[])
    def test_unavailable_and_ambiguous(self):
        self.assertEqual(collect("VEDL",self.isin,self.day,fetch=lambda *a:b"<html>")["status"],"source_unavailable")
        self.assertEqual(event_kind("Bonus and split"),"ambiguous")
        self.assertEqual(event_kind("Sub-Division of shares"),"split")
        self.assertEqual(event_kind("Bonus 1:1"),"bonus")
        self.assertIsNone(event_kind("Interim Dividend"))
