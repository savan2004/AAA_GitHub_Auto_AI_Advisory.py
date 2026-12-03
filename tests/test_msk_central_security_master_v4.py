import unittest
from datetime import date
from msk_central_security_master_v4 import parse_master, listing_evidence

class MasterTests(unittest.TestCase):
    def test_exact_identity_and_listing_bound(self):
        raw=b"SYMBOL,NAME OF COMPANY,SERIES,DATE OF LISTING,ISIN NUMBER\nVAML,Example,EQ,15-Jun-2026,INE1CDF01017\nTECHM,Example2,EQ,28-Aug-2006,INE669C01036\n"
        rows=parse_master(raw)
        d=date(2026,11,27)
        receipt={"sha256":"a"*64,"source_url":"https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"}
        self.assertEqual(listing_evidence("VAML","INE1CDF01017",d,rows,receipt,bars=115)["sma200_applicability"],"not_yet_eligible")
        self.assertNotIn("sma200_applicability",listing_evidence("TECHM","INE669C01036",d,rows,receipt,bars=176))
        self.assertEqual(listing_evidence("VAML","INE669C01036",d,rows,receipt,bars=115)["listing_status"],"unverified")
        self.assertNotIn("sma200_applicability",listing_evidence("VAML","INE1CDF01017",d,rows,receipt,bars=200))
    def test_duplicate_and_invalid_schema(self):
        line=b"VAML,Example,EQ,15-Jun-2026,INE1CDF01017\n"
        raw=b"SYMBOL,NAME OF COMPANY,SERIES,DATE OF LISTING,ISIN NUMBER\n"+line+line
        self.assertEqual(parse_master(raw),{})
        with self.assertRaises(ValueError):
            parse_master(b"symbol,isin\nVAML,INE1CDF01017\n")
