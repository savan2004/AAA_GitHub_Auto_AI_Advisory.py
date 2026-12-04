import unittest
from datetime import date
from msk_central_primary_quarter_v4 import recover, REVIEWED, extract_reviewed_table

class PrimaryQuarterTests(unittest.TestCase):
    def setUp(self):
        self.key=("ENRIN","INE1NPP01017")
        self.day=date(2026,11,27)
        self.record=REVIEWED[self.key]
        self.text=("Siemens Energy India Limited Statement of Audited Financial Results "
            "for the quarter and year ended 30 September 2026 Rs. in million "
            "Quarter ended Year ended 30 September 30 June 30 September "
            "30 September 30 September 2026 2026 2025 2026 2025 Unaudited "
            "Revenue from operations 34,526 24,856 26,457 102,432 78,267 "
            "Profit for the period / year (7-8) 6,525 4,409 3,596 17,809 11,001 "
            "Basic and diluted EPS 18.33 12.38 10.10 50.01 30.89")
    def test_two_copies_and_units(self):
        r=recover(*self.key,self.day,fetch=lambda *a:b"%PDF-fixture",
                  extract=lambda raw:self.text)
        self.assertEqual(r["status"],"reviewed_primary_quarter_matched")
        self.assertEqual(r["metrics"],{"revenue_crore":"3452.6","net_profit_crore":"652.5","eps_rupees":"18.33"})
        self.assertEqual(len(r["receipts"]),2)
        self.assertFalse(r["full_fundamentals_independently_verified"])
    def test_changed_column_or_units_withheld(self):
        for changed in (self.text.replace("34,526","34,525"),
                        self.text.replace("Rs. in million","Rs. in lakh"),
                        self.text.replace("18.33","50.01"),
                        self.text.replace("2026 2026 2025 2026 2025","2025 2026 2026 2026 2025"),
                        self.text.replace("Siemens Energy India Limited","Other")):
            r=recover(*self.key,self.day,fetch=lambda *a:b"%PDF-fixture",extract=lambda raw:changed)
            self.assertEqual(r["status"],"withheld_source_or_table")
            self.assertNotIn("metrics",r)
    def test_identity_cutoff_and_unavailable(self):
        def unexpected(*a):
            self.fail("unexpected source retrieval")
        self.assertEqual(recover("ENRIN","INE002A01018",self.day,fetch=unexpected)["status"],"not_registered")
        self.assertEqual(recover(*self.key,date(2026,11,24),fetch=unexpected)["status"],"withheld_period")
        self.assertEqual(recover(*self.key,self.day,fetch=lambda *a:b"html")["status"],"withheld_source_or_table")
    def test_second_copy_required(self):
        from unittest.mock import Mock
        r=recover(*self.key,self.day,fetch=Mock(side_effect=[b"%PDF-fixture",b"html"]),
                  extract=lambda raw:self.text)
        self.assertNotIn("metrics",r)
        self.assertEqual(len(r["receipts"]),1)

    def test_download_and_table_errors_have_separate_diagnostics(self):
        r=recover(*self.key,self.day,fetch=lambda *a:b"html")
        self.assertEqual(r["stage"],"document_shape")
        r=recover(*self.key,self.day,fetch=lambda *a:b"%PDF-fixture",extract=lambda raw:"wrong table")
        self.assertEqual(r["stage"],"table_validation")
        self.assertIn("nsearchives.nseindia.com",r["failed_url"])
