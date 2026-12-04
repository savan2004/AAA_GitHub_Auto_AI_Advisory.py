import unittest
from datetime import date
from msk_central_post_event_v4 import reviewed_event, REVIEWED, post_event_slice

class PostEventTests(unittest.TestCase):
    def test_two_original_circulars_required(self):
        r=REVIEWED[("VEDL","INE205A01025")]
        texts=iter(" ".join(x[1]) for x in r["sources"])
        proof=reviewed_event("VEDL","INE205A01025",date(2026,11,27),
            fetch=lambda *a:b"%PDF-fixture",extract=lambda raw:next(texts))
        self.assertEqual(proof["effective"],"2026-04-30")
        self.assertFalse(proof["adjustment_verified"])
        self.assertEqual(len(proof["receipts"]),2)
        self.assertIsNone(reviewed_event("VEDL","INE205A01025",date(2026,11,27),
            fetch=lambda *a:b"%PDF-fixture",extract=lambda raw:"different issuer"))
        self.assertIsNone(reviewed_event("VEDL","INE002A01018",date(2026,11,27),
            fetch=lambda *a:self.fail("wrong ISIN")))
    def test_post_event_series_never_adds_bars(self):
        from unittest.mock import MagicMock
        from datetime import datetime,timedelta
        effective=date(2026,4,30)
        frame=MagicMock()
        frame.index=[datetime(2026,4,29)+timedelta(days=i) for i in range(31)]
        frame.Close=[750]+[290+i for i in range(30)]
        tail=frame.iloc[1:].copy()
        tail.__len__.return_value=30
        kw=dict(effective=effective,session=frame.index[-1].date(),
                matches_latest=lambda row:True,matches_event=lambda row:True)
        self.assertIs(post_event_slice(frame,**kw),tail)
        self.assertIsNone(post_event_slice(frame,**dict(kw,matches_event=lambda row:False)))
        frame.Close[10]=100
        self.assertIsNone(post_event_slice(frame,**kw))
