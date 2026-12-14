import unittest
from unittest.mock import patch
from datetime import date
from types import SimpleNamespace
from msk_ai_builder_primary import IndexMember
from msk_ai_builder_evidence import EvidenceError
from msk_ai_builder_historical_identity import (
    reviewed_transition,check_history_with_transition,historical_legacy_discovery,historical_legacy_verify)

MEMBER=IndexMember("COFORGE","INE591G01025")
OLD="INE591G01017"
PERIOD=date(2025,3,31)
LEGACY=date(2024,12,31)
EVIDENCE=SimpleNamespace(scope="consolidated")

def observed(m,period,status="HISTORICAL_QUARTER_MATCHED_ONLY"):
    return dict(symbol=m.symbol,isin=m.isin,period=period.isoformat(),scope=EVIDENCE.scope,
                status=status,publication_status="WITHHELD",broadcast_at="2025-05-05T18:00:00+05:30",
                document_sha256="a"*64)

class HistoricalIdentityTests(unittest.TestCase):
    def test_period_and_exact_security_restricted(self):
        self.assertEqual(reviewed_transition(MEMBER,PERIOD)["historical_isin"],OLD)
        self.assertIsNone(reviewed_transition(MEMBER,date(2025,12,31)))
        self.assertIsNone(reviewed_transition(IndexMember("COFORGE","INE591G01017"),PERIOD))
        self.assertEqual(reviewed_transition(IndexMember("BAJFINANCE","INE296A01032"),PERIOD)["historical_isin"],"INE296A01024")
        self.assertIsNone(reviewed_transition(IndexMember("BAJFINANCE","INE296A01032"),LEGACY))

    def test_historical_original_only_and_numeric_guard(self):
        def compare(m,e,*,period_end):
            if m==MEMBER:
                raise EvidenceError("FILING_IDENTITY_MISMATCH")
            self.assertEqual(m.isin,OLD)
            return observed(m,period_end)
        result=check_history_with_transition(MEMBER,EVIDENCE,period_end=PERIOD,verify=compare)
        self.assertEqual(result["isin"],MEMBER.isin)
        self.assertEqual(result["filing_isin"],OLD)
        self.assertEqual(result["publication_status"],"WITHHELD")
        def mismatch(m,e,*,period_end):
            raise EvidenceError("QUARTER_CHECK_VALUE_MISMATCH")
        with self.assertRaisesRegex(EvidenceError,"VALUE_MISMATCH"):
            check_history_with_transition(MEMBER,EVIDENCE,period_end=PERIOD,verify=mismatch)

    def test_later_stale_identity_is_not_accepted(self):
        def compare(m,e,*,period_end):
            if m==MEMBER: raise EvidenceError("FILING_IDENTITY_MISMATCH")
            return dict(observed(m,period_end),broadcast_at="2025-06-04T18:00:00+05:30")
        with self.assertRaisesRegex(EvidenceError,"PUBLICATION_UNVERIFIED"):
            check_history_with_transition(MEMBER,EVIDENCE,period_end=PERIOD,verify=compare)

    def test_legacy_requires_reviewed_transition_and_exact_observation(self):
        def discover(m,e,*,period_end):
            if m==MEMBER: raise EvidenceError("LEGACY_METADATA_IDENTITY")
            return dict(observed(m,period_end,"LEGACY_REFERENCES_DISCOVERED_ONLY"),
                references=[{"url":"https://nsearchives.nseindia.com/corporate/xbrl/INDAS_123_456_23012025064350.xml",
                             "disseminated_at":"2025-01-23T18:00:00+05:30"}])
        def verify(m,e,*,period_end,discovery):
            self.assertEqual(m.isin,OLD)
            self.assertNotIn("historical_identity_transition",discovery)
            return observed(m,period_end)
        d=historical_legacy_discovery(MEMBER,EVIDENCE,period_end=LEGACY,discover=discover)
        result=historical_legacy_verify(MEMBER,EVIDENCE,period_end=LEGACY,discovery=d,verify=verify)
        self.assertEqual(result["filing_isin"],OLD)
        self.assertEqual(result["isin"],MEMBER.isin)
        with self.assertRaisesRegex(EvidenceError,"UNREVIEWED"):
            historical_legacy_verify(MEMBER,EVIDENCE,period_end=LEGACY,
                discovery=dict(d,historical_identity_transition={}),verify=verify)

    def test_stale_dixon_metadata_requires_exact_signed_quarter_values(self):
        from msk_ai_builder_historical_identity import reviewed_stale_metadata
        member=IndexMember("DIXON","INE935N01020")
        old="INE935N01012"
        url="https://nsearchives.nseindia.com/corporate/xbrl/INDAS_123_456_21012025121212.xml"
        ref={"url":url,"disseminated_at":"2025-01-21T12:12:12+05:30"}
        def discover(m,e,*,period_end):
            if m==member: raise EvidenceError("LEGACY_METADATA_IDENTITY")
            self.assertEqual(m.isin,old)
            return dict(observed(m,period_end,"LEGACY_REFERENCES_DISCOVERED_ONLY"),references=[ref])
        def verify(m,e,*,period_end,discovery):
            self.assertEqual(m.isin,old)
            return dict(observed(m,period_end),filing_url=url,
                        issuer_revenue_cr="10453.68",issuer_profit_cr="216.23")
        d=historical_legacy_discovery(member,EVIDENCE,period_end=LEGACY,discover=discover)
        self.assertIsNone(reviewed_transition(member,LEGACY))
        result=historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,discovery=d,verify=verify)
        self.assertEqual(result["isin"],member.isin)
        self.assertEqual(result["filing_isin"],old)
        self.assertEqual(result["publication_status"],"WITHHELD")
        self.assertIsNone(reviewed_stale_metadata(member,PERIOD,"consolidated"))
        self.assertIsNone(reviewed_stale_metadata(member,LEGACY,"standalone"))
        with self.assertRaisesRegex(EvidenceError,"SIGNED_STATEMENT_MISMATCH"):
            historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,discovery=d,
                verify=lambda *a,**k:dict(verify(*a,**k),issuer_profit_cr="216.24"))
        with self.assertRaisesRegex(EvidenceError,"REFERENCE_UNVERIFIED"):
            historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,
                discovery=dict(d,references=[dict(ref,disseminated_at="2025-02-01T12:12:12+05:30")]),verify=verify)
        with self.assertRaisesRegex(EvidenceError,"UNREVIEWED"):
            historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,
                discovery=dict(d,reviewed_stale_metadata={}),verify=verify)


    def test_bel_stale_metadata_requires_signed_amounts_and_dated_identity(self):
        member=IndexMember("BEL","INE263A01024")
        url="https://nsearchives.nseindia.in/corporate/xbrl/INDAS_123_456_30012025121212.xml"
        ref={"url":url,"disseminated_at":"2025-01-30T12:12:12+05:30"}
        def discover(m,e,*,period_end):
            if m==member: raise EvidenceError("LEGACY_METADATA_IDENTITY")
            self.assertEqual(m.isin,"INE263A01016")
            return dict(observed(m,period_end,"LEGACY_REFERENCES_DISCOVERED_ONLY"),references=[ref])
        def verify(m,e,*,period_end,discovery):
            return dict(observed(m,period_end),filing_url=url,
                        issuer_revenue_cr="5770.69",issuer_profit_cr="1311.60")
        d=historical_legacy_discovery(member,EVIDENCE,period_end=LEGACY,discover=discover)
        target="msk_ai_builder_historical_identity._historical_archive_identity"
        with patch(target,side_effect=EvidenceError("STALE_METADATA_HISTORICAL_IDENTITY_UNVERIFIED")):
            with self.assertRaisesRegex(EvidenceError,"HISTORICAL_IDENTITY_UNVERIFIED"):
                historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,discovery=d,verify=verify)
        receipt={"session":str(LEGACY),"isin":member.isin,"sha256":"a"*64}
        with patch(target,return_value=receipt) as identity:
            result=historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,discovery=d,verify=verify)
            identity.assert_called_once_with(member,LEGACY)
            self.assertEqual(result["historical_archive_identity"],receipt)
            self.assertEqual(result["publication_status"],"WITHHELD")
        with patch(target) as identity:
            with self.assertRaisesRegex(EvidenceError,"SIGNED_STATEMENT_MISMATCH"):
                historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,discovery=d,
                    verify=lambda *a,**k:dict(verify(*a,**k),issuer_profit_cr="1310.95"))
            identity.assert_not_called()


    def test_adani_power_three_reviewed_quarters_only(self):
        member=IndexMember("ADANIPOWER","INE814H01029")
        for period in (date(2024,12,31),date(2025,3,31),date(2025,6,30)):
            transition=reviewed_transition(member,period)
            self.assertEqual(transition["historical_isin"],"INE814H01011")
            self.assertEqual(transition["effective_date"],"2025-09-22")
            self.assertEqual(len(transition["source_urls"]),2)
        self.assertIsNone(reviewed_transition(member,date(2025,9,30)))
        self.assertIsNone(reviewed_transition(IndexMember("OTHER","INE814H01029"),date(2025,6,30)))
        def compare(m,e,*,period_end):
            if m==member: raise EvidenceError("FILING_IDENTITY_MISMATCH")
            self.assertEqual(m.isin,"INE814H01011")
            return dict(observed(m,period_end),broadcast_at="2025-07-31T18:00:00+05:30")
        record=check_history_with_transition(member,EVIDENCE,period_end=date(2025,6,30),verify=compare)
        self.assertEqual(record["isin"],member.isin)
        self.assertEqual(record["filing_isin"],"INE814H01011")
        self.assertEqual(record["publication_status"],"WITHHELD")

    def test_legacy_transition_rejects_late_and_ambiguous_references(self):
        member=IndexMember("ADANIPOWER","INE814H01029")
        ref={"url":"https://nsearchives.nseindia.com/corporate/xbrl/INDAS_123_456_23012025064350.xml",
             "disseminated_at":"2025-01-23T18:00:00+05:30"}
        def discover(m,e,*,period_end):
            if m==member: raise EvidenceError("LEGACY_METADATA_IDENTITY")
            return dict(observed(m,period_end,"LEGACY_REFERENCES_DISCOVERED_ONLY"),references=[ref])
        d=historical_legacy_discovery(member,EVIDENCE,period_end=LEGACY,discover=discover)
        def verify(m,e,*,period_end,discovery):
            return observed(m,period_end)
        self.assertEqual(historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,
            discovery=d,verify=verify)["filing_isin"],"INE814H01011")
        for refs in ([dict(ref,disseminated_at="2025-09-22T12:00:00+05:30")],[ref,ref],[]):
            with self.assertRaisesRegex(EvidenceError,"PUBLICATION_UNVERIFIED"):
                historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,
                    discovery=dict(d,references=refs),verify=verify)

    def test_titan_stale_metadata_requires_signed_values_and_archive(self):
        from msk_ai_builder_historical_identity import reviewed_stale_metadata
        member=IndexMember("TITAN","INE280A01028")
        old="INE280A01010"
        url="https://nsearchives.nseindia.com/corporate/xbrl/INDAS_123_456_05022025121212.xml"
        ref={"url":url,"disseminated_at":"2025-02-05T12:12:12+05:30"}
        def discover(m,e,*,period_end):
            if m==member: raise EvidenceError("LEGACY_METADATA_IDENTITY")
            self.assertEqual(m.isin,old)
            return dict(observed(m,period_end,"LEGACY_REFERENCES_DISCOVERED_ONLY"),references=[ref])
        def verify(m,e,*,period_end,discovery):
            self.assertEqual(m.isin,old)
            return dict(observed(m,period_end),filing_url=url,
                        issuer_revenue_cr="17740",issuer_profit_cr="1047")
        d=historical_legacy_discovery(member,EVIDENCE,period_end=LEGACY,discover=discover)
        self.assertIsNone(reviewed_transition(member,LEGACY))
        self.assertIsNone(reviewed_stale_metadata(member,PERIOD,"consolidated"))
        self.assertIsNone(reviewed_stale_metadata(member,LEGACY,"standalone"))
        target="msk_ai_builder_historical_identity._historical_archive_identity"
        with patch(target,side_effect=EvidenceError("STALE_METADATA_HISTORICAL_IDENTITY_UNVERIFIED")):
            with self.assertRaisesRegex(EvidenceError,"HISTORICAL_IDENTITY_UNVERIFIED"):
                historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,discovery=d,verify=verify)
        receipt={"session":str(LEGACY),"isin":member.isin,"sha256":"a"*64}
        with patch(target,return_value=receipt) as identity:
            result=historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,discovery=d,verify=verify)
            identity.assert_called_once_with(member,LEGACY)
            self.assertEqual(result["historical_archive_identity"],receipt)
            self.assertEqual(result["filing_isin"],old)
            self.assertEqual(result["publication_status"],"WITHHELD")
        with patch(target) as identity:
            with self.assertRaisesRegex(EvidenceError,"SIGNED_STATEMENT_MISMATCH"):
                historical_legacy_verify(member,EVIDENCE,period_end=LEGACY,discovery=d,
                    verify=lambda *a,**k:dict(verify(*a,**k),issuer_revenue_cr="17868"))
            identity.assert_not_called()
