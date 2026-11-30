import unittest
from datetime import date,datetime,timezone
from decimal import Decimal
from types import SimpleNamespace
from msk_ai_builder_evidence import EvidenceError
from msk_ai_builder_primary import IndexMember
from msk_ai_builder_legacy_xml import extract_quarter,verify_legacy_quarter

DAY=date(2024,12,31)
NOW=datetime(2026,11,28,tzinfo=timezone.utc)
FILED=datetime(2025,2,1,tzinfo=timezone.utc)
MEMBER=IndexMember("FIXTURE","INE000000001")
URL="https://nsearchives.nseindia.com/corporate/xbrl/INDAS_123_456_01022025121212.xml"

def fixture():
    return b"""<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:fin="http://www.bseindia.com/xbrl/fin/2020-03-31/in-bse-fin" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
    <xbrli:context id="OneD"><xbrli:period><xbrli:startDate>2024-10-01</xbrli:startDate><xbrli:endDate>2024-12-31</xbrli:endDate></xbrli:period></xbrli:context>
    <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
    <fin:Symbol contextRef="OneD">FIXTURE</fin:Symbol>
    <fin:ISIN contextRef="OneD">INE000000001</fin:ISIN>
    <fin:NatureOfReportStandaloneConsolidated contextRef="OneD">Consolidated</fin:NatureOfReportStandaloneConsolidated>
    <fin:DateOfStartOfReportingPeriod contextRef="OneD">2024-10-01</fin:DateOfStartOfReportingPeriod>
    <fin:DateOfEndOfReportingPeriod contextRef="OneD">2024-12-31</fin:DateOfEndOfReportingPeriod>
    <fin:DescriptionOfPresentationCurrency contextRef="OneD">INR</fin:DescriptionOfPresentationCurrency>
    <fin:WhetherResultsAreAuditedOrUnaudited contextRef="OneD">Unaudited</fin:WhetherResultsAreAuditedOrUnaudited>
    <fin:DateOfBoardMeetingWhenFinancialResultsWereApproved contextRef="OneD">2025-01-31</fin:DateOfBoardMeetingWhenFinancialResultsWereApproved>
    <fin:RevenueFromOperations contextRef="OneD" unitRef="INR">12350000000</fin:RevenueFromOperations>
    <fin:ProfitLossForPeriod contextRef="OneD" unitRef="INR">-230000000</fin:ProfitLossForPeriod>
    <fin:RevenueFromOperations contextRef="FourD" unitRef="INR">99999999999</fin:RevenueFromOperations>
    </xbrli:xbrl>"""

class LegacyXMLTests(unittest.TestCase):
    def extract(self,body):
        return extract_quarter(body,MEMBER,period_end=DAY,scope="consolidated",disseminated_at=FILED,now=NOW)
    def test_exact_quarter_not_ytd_and_actual_rupees(self):
        self.assertEqual(self.extract(fixture()),(Decimal(1235),Decimal(-23)))
    def test_fail_closed(self):
        for old,new in ((b"INE000000001",b"INE999999999"),
                        (b"Consolidated",b"Standalone"),
                        (b"2024-10-01",b"2024-04-01"),
                        (b"iso4217:INR",b"iso4217:USD"),
                        (b"12350000000",b"NaN"),
                        (b"2025-01-31",b"2025-02-02"),
                        (b'contextRef="OneD" unitRef="INR">1235',b'contextRef="FourD" unitRef="INR">1235')):
            with self.subTest(old=old),self.assertRaises(EvidenceError):
                self.extract(fixture().replace(old,new))
        with self.assertRaises(EvidenceError):
            self.extract(b"<!DOCTYPE xbrl>"+fixture())
    def test_identity_in_separate_context_requires_exact_same_entity(self):
        entity=b'<xbrli:entity><xbrli:identifier scheme="urn:fixture:issuer">issuer-123</xbrli:identifier></xbrli:entity>'
        original=fixture().replace(b'<xbrli:context id="OneD">',b'<xbrli:context id="OneD">'+entity)
        other=b'<xbrli:context id="Identity">'+entity+b'<xbrli:period><xbrli:instant>2024-12-31</xbrli:instant></xbrli:period></xbrli:context>'
        moved=original.replace(b'<xbrli:unit id="INR">',other+b'<xbrli:unit id="INR">').replace(
            b'<fin:ISIN contextRef="OneD">',b'<fin:ISIN contextRef="Identity">')
        self.assertEqual(self.extract(moved),(Decimal(1235),Decimal(-23)))
        with self.assertRaisesRegex(EvidenceError,"ISIN_CONTEXT_UNVERIFIED"):
            self.extract(moved.replace(other,other.replace(b"issuer-123",b"other-456")))
        with self.assertRaisesRegex(EvidenceError,"ISIN_CONTEXT_UNVERIFIED"):
            self.extract(moved.replace(other,b""))
        with self.assertRaisesRegex(EvidenceError,"ISIN_NOT_REPORTED"):
            self.extract(fixture().replace(b'<fin:ISIN contextRef="OneD">INE000000001</fin:ISIN>',b""))
        with self.assertRaisesRegex(EvidenceError,"IDENTITY"):
            self.extract(moved.replace(b"</fin:ISIN>",b"</fin:ISIN><fin:ISIN contextRef='OneD'>INE999999999</fin:ISIN>"))
    
    def test_numeric_reconciliation_and_no_publication(self):
        evidence=SimpleNamespace(symbol=MEMBER.symbol,scope="consolidated",retrieved_at=NOW,
                  quarterly=[SimpleNamespace(end=DAY,revenue_cr=1235,profit_cr=-23),
                             SimpleNamespace(end=date(2026,9,30),revenue_cr=1,profit_cr=1)])
        discovery={"status":"LEGACY_REFERENCES_DISCOVERED_ONLY","symbol":MEMBER.symbol,"isin":MEMBER.isin,
                   "period":DAY.isoformat(),"scope":"consolidated","publication_status":"WITHHELD",
                   "references":[{"url":URL,"disseminated_at":FILED.isoformat()}]}
        def check():
            return verify_legacy_quarter(MEMBER,evidence,period_end=DAY,discovery=discovery,
                                         download=lambda _:fixture(),clock=lambda:NOW)
        result=check()
        self.assertEqual(result["status"],"HISTORICAL_QUARTER_MATCHED_ONLY")
        self.assertEqual(result["publication_status"],"WITHHELD")
        self.assertEqual(len(result["document_sha256"]),64)
        evidence.quarterly[0].revenue_cr=999
        with self.assertRaisesRegex(EvidenceError,"VALUE_MISMATCH"):check()
        discovery["references"]*=2
        with self.assertRaisesRegex(EvidenceError,"REFERENCE_AMBIGUOUS"):check()

    def test_direct_identity_does_not_hide_unlinked_external_fact(self):
        body=fixture().replace(b"</fin:ISIN>",b'</fin:ISIN><fin:ISIN contextRef="Unknown">INE000000001</fin:ISIN>')
        with self.assertRaisesRegex(EvidenceError,"ISIN_CONTEXT_UNVERIFIED"):
            self.extract(body)

    def test_schema_diagnostic_retains_exact_names_not_values(self):
        from msk_ai_builder_legacy_xml import schema_diagnostic
        body=fixture().replace(b"<fin:ISIN ",b"<fin:ISINOfCompany ").replace(b"</fin:ISIN>",b"</fin:ISINOfCompany>")
        result=schema_diagnostic(body,MEMBER,period_end=DAY)
        self.assertEqual(result["status"],"LEGACY_SCHEMA_OBSERVED_ONLY")
        self.assertEqual(result["exact_isin_fact_names"],["ISINOfCompany"])
        self.assertEqual(result["exact_symbol_fact_names"],["Symbol"])
        self.assertEqual(result["publication_status"],"WITHHELD")
        self.assertNotIn("12350000000",str(result))
        self.assertEqual(schema_diagnostic(b"<!DOCTYPE xbrl>"+body,MEMBER,period_end=DAY)["status"],
                         "LEGACY_SCHEMA_UNAVAILABLE")
        with self.assertRaisesRegex(EvidenceError,"ISIN_SCHEMA_UNSUPPORTED"):
            self.extract(body)

    def test_failed_extraction_retains_schema_and_remains_withheld(self):
        evidence=SimpleNamespace(symbol=MEMBER.symbol,scope="consolidated",retrieved_at=NOW,
                  quarterly=[SimpleNamespace(end=DAY,revenue_cr=1235,profit_cr=-23),
                             SimpleNamespace(end=date(2026,9,30),revenue_cr=1,profit_cr=1)])
        discovery={"status":"LEGACY_REFERENCES_DISCOVERED_ONLY","symbol":MEMBER.symbol,"isin":MEMBER.isin,
                   "period":DAY.isoformat(),"scope":"consolidated","publication_status":"WITHHELD",
                   "references":[{"url":URL,"disseminated_at":FILED.isoformat()}]}
        body=fixture().replace(b'<fin:ISIN contextRef="OneD">INE000000001</fin:ISIN>',b"")
        observed=[]
        with self.assertRaisesRegex(EvidenceError,"ISIN_NOT_REPORTED"):
            verify_legacy_quarter(MEMBER,evidence,period_end=DAY,discovery=discovery,
                                 download=lambda _:body,clock=lambda:NOW,audit=observed.append)
        self.assertEqual(len(observed),1)
        self.assertEqual(observed[0]["exact_isin_fact_names"],[])
        self.assertEqual(observed[0]["publication_status"],"WITHHELD")

    def test_exchange_bound_missing_isin_requires_exact_fresh_listing(self):
        from msk_ai_builder_discovery import parse_legacy_listing
        evidence=SimpleNamespace(symbol=MEMBER.symbol,scope="consolidated",retrieved_at=NOW,
                  quarterly=[SimpleNamespace(end=DAY,revenue_cr=1235,profit_cr=-23),
                             SimpleNamespace(end=date(2026,9,30),revenue_cr=1,profit_cr=1)])
        row=dict(symbol=MEMBER.symbol,isin=MEMBER.isin,fromDate="01-Oct-2024",
                 toDate="31-Dec-2024",consolidated="Consolidated",period="Quarterly",
                 cumulative="Non-cumulative",broadCastDate="01-Feb-2025 12:12:12",
                 exchdisstime="01-Feb-2025 12:12:13",xbrl=URL)
        discovery=parse_legacy_listing([row],member=MEMBER,period_end=DAY,
                                       scope=evidence.scope,now=NOW)
        body=fixture().replace(b'<fin:ISIN contextRef="OneD">INE000000001</fin:ISIN>',b"")
        def check(payload=None,document=body):
            return verify_legacy_quarter(MEMBER,evidence,period_end=DAY,discovery=discovery,
                       download=lambda _:document,clock=lambda:NOW,
                       exchange_listing=None if payload is None else lambda _:payload)
        with self.assertRaisesRegex(EvidenceError,"ISIN_NOT_REPORTED"):
            check()
        result=check([row])
        self.assertEqual(result["identity_basis"],"EXACT_NSE_METADATA_DOCUMENT_LINK")
        self.assertEqual(len(result["exchange_listing_sha256"]),64)
        self.assertEqual(result["publication_status"],"WITHHELD")
        for bad in ([dict(row,isin="INE999999999")],
                    [dict(row,xbrl=URL.replace("123","124"))],
                    [row,dict(row,xbrl=URL.replace("123","124"))]):
            with self.assertRaises(EvidenceError):
                check(bad)
        for doc in (fixture().replace(b"INE000000001",b"INE999999999"),
                    body.replace(b"FIXTURE",b"OTHER"),
                    body.replace(b"Consolidated",b"Standalone"),
                    body.replace(b"12350000000",b"99950000000"),
                    fixture().replace(b"<fin:ISIN ",b"<fin:ISINOther ").replace(b"</fin:ISIN>",b"</fin:ISINOther>")):
            with self.assertRaises(EvidenceError):
                check([row],doc)

    def test_nbfc_diagnostics_only_no_financial_promotion(self):
        from msk_ai_builder_legacy_xml import check_diagnostic_url,check_url
        url="https://nsearchives.nseindia.in/corporate/xbrl/NBFC_INDAS_120125_1381159_13022025121224.xml"
        self.assertEqual(check_diagnostic_url(url),url)
        with self.assertRaises(EvidenceError):
            check_url(url)
        for bad in (url+"?x=1",url.replace("nsearchives.nseindia.in","example.com")):
            with self.assertRaises(EvidenceError):
                check_diagnostic_url(bad)
        evidence=SimpleNamespace(symbol=MEMBER.symbol,scope="consolidated",retrieved_at=NOW,
                  quarterly=[SimpleNamespace(end=DAY,revenue_cr=1235,profit_cr=-23),
                             SimpleNamespace(end=date(2026,9,30),revenue_cr=1,profit_cr=1)])
        discovery={"status":"LEGACY_REFERENCES_DISCOVERED_ONLY","symbol":MEMBER.symbol,"isin":MEMBER.isin,
                   "period":DAY.isoformat(),"scope":"consolidated","publication_status":"WITHHELD",
                   "references":[{"url":url,"disseminated_at":FILED.isoformat()}]}
        seen=[]
        with self.assertRaisesRegex(EvidenceError,"URL_OR_TAXONOMY"):
            verify_legacy_quarter(MEMBER,evidence,period_end=DAY,discovery=discovery,
                clock=lambda:NOW,audit=seen.append,diagnostic_download=lambda _:fixture())
        self.assertEqual(len(seen),1)
        self.assertEqual(seen[0]["publication_status"],"WITHHELD")

    def test_numeric_mismatch_retains_exact_values(self):
        evidence=SimpleNamespace(symbol=MEMBER.symbol,scope="consolidated",retrieved_at=NOW,
                  quarterly=[SimpleNamespace(end=DAY,revenue_cr=999,profit_cr=-23),
                             SimpleNamespace(end=date(2026,9,30),revenue_cr=1,profit_cr=1)])
        discovery={"status":"LEGACY_REFERENCES_DISCOVERED_ONLY","symbol":MEMBER.symbol,"isin":MEMBER.isin,
                   "period":DAY.isoformat(),"scope":"consolidated","publication_status":"WITHHELD",
                   "references":[{"url":URL,"disseminated_at":FILED.isoformat()}]}
        seen=[]
        with self.assertRaisesRegex(EvidenceError,"VALUE_MISMATCH"):
            verify_legacy_quarter(MEMBER,evidence,period_end=DAY,discovery=discovery,
                download=lambda _:fixture(),clock=lambda:NOW,audit=seen.append)
        self.assertEqual(seen[0]["issuer_revenue_cr"],"1235")
        self.assertEqual(seen[0]["secondary_revenue_cr"],"999")
        self.assertEqual(seen[0]["publication_status"],"WITHHELD")


    def test_nbfc_exact_listing_and_same_strict_numeric_contract(self):
        from msk_ai_builder_discovery import parse_legacy_listing
        url=URL.replace("INDAS_","NBFC_INDAS_")
        row=dict(symbol=MEMBER.symbol,isin=MEMBER.isin,fromDate="01-Oct-2024",
                 toDate="31-Dec-2024",consolidated="Consolidated",period="Quarterly",
                 cumulative="Non-cumulative",broadCastDate="01-Feb-2025 12:12:12",
                 exchdisstime="01-Feb-2025 12:12:13",xbrl=url)
        evidence=SimpleNamespace(symbol=MEMBER.symbol,scope="consolidated",retrieved_at=NOW,
                  quarterly=[SimpleNamespace(end=DAY,revenue_cr=1235,profit_cr=-23),
                             SimpleNamespace(end=date(2026,9,30),revenue_cr=1,profit_cr=1)])
        discovery=parse_legacy_listing([row],member=MEMBER,period_end=DAY,
                                       scope=evidence.scope,now=NOW)
        def check(body,payload):
            return verify_legacy_quarter(MEMBER,evidence,period_end=DAY,
                discovery=discovery,clock=lambda:NOW,exchange_listing=lambda _:payload,
                diagnostic_download=lambda _:body)
        body=fixture().replace(b'<fin:ISIN contextRef="OneD">INE000000001</fin:ISIN>',b"")
        result=check(body,[row])
        self.assertEqual(result["source_format"],"legacy_nbfc_indas_xml_OneD")
        self.assertEqual(result["identity_basis"],"EXACT_NSE_METADATA_DOCUMENT_LINK")
        self.assertEqual(result["publication_status"],"WITHHELD")
        for bad in (body.replace(b"Consolidated",b"Standalone"),
                    body.replace(b"12350000000",b"99950000000"),
                    body.replace(b"iso4217:INR",b"iso4217:USD")):
            with self.assertRaises(EvidenceError):
                check(bad,[row])
        with self.assertRaises(EvidenceError):
            check(body,[dict(row,isin="INE999999999")])

    def test_reviewed_excise_requires_exact_receipt_identity_scope_and_amount(self):
        from msk_ai_builder_legacy_xml import _reviewed_excise_basis
        issuer=IndexMember("RELIANCE","INE002A01018")
        digest="45e06a7ef567ffd564e2234cbe97293407fa7f6dcd4db568c7f25fd44ec492bc"
        url="https://nsearchives.nseindia.in/corporate/xbrl/INDAS_117297_1348248_16012025081520.xml"
        args=(issuer,DAY,"consolidated",digest,url,Decimal("243865"))
        duty,source=_reviewed_excise_basis(*args)
        self.assertEqual(Decimal("243865")-duty,Decimal("239986"))
        self.assertTrue(source.startswith("https://links.sgx.com/"))
        for i,bad in ((0,MEMBER),(1,date(2024,9,30)),(2,"standalone"),(3,"0"*64),(4,URL),(5,Decimal("243866"))):
            changed=list(args)
            changed[i]=bad
            self.assertIsNone(_reviewed_excise_basis(*changed))

    def test_reviewed_alternate_sources_are_receipt_bound_and_preserve_conflict(self):
        from msk_ai_builder_legacy_xml import _reviewed_alternate
        cases=(
            ("BSE","INE118H01025","154ee0312f74186576d8fd82a7d8c2d9041255e800dfff3a2ec87a6337d09b87","INDAS_118932_1373545_06022025065508.xml","773.54","218.59","768"),
            ("KALYANKJIL","INE303R01014","164587c8f8be7a4af824a1d860d6176a94fabf324f28848fdff7c491dc169e32","INDAS_118269_1367079_31012025024029.xml","7286.884","218.681","7278"),
        )
        for sym,isin,digest,filename,rev,pat,old in cases:
            args=(IndexMember(sym,isin),DAY,"consolidated",digest,
                "https://nsearchives.nseindia.in/corporate/xbrl/"+filename,
                Decimal(rev),Decimal(pat),Decimal(old),Decimal("219"))
            result=_reviewed_alternate(*args)
            self.assertEqual(result["status"],"REVIEWED_ALTERNATE_SOURCE_MATCH_ONLY")
            self.assertTrue(result["original_secondary_discrepancy"])
            self.assertEqual(result["publication_status"],"WITHHELD")
            for i,bad in ((0,MEMBER),(1,date(2024,9,30)),(2,"standalone"),
                          (3,"0"*64),(4,URL),(5,Decimal("0")),(6,Decimal("0")),
                          (7,Decimal("1")),(8,Decimal("1"))):
                changed=list(args)
                changed[i]=bad
                self.assertIsNone(_reviewed_alternate(*changed))

    def test_coforge_alternate_requires_reviewed_historical_isin(self):
        from msk_ai_builder_legacy_xml import _reviewed_alternate
        args=(IndexMember("COFORGE","INE591G01017"),DAY,"consolidated",
              "e533631afd60fee0f1b24e09959218b9606b6ddf8145d33c86402d4007dfec84",
              "https://nsearchives.nseindia.in/corporate/xbrl/INDAS_117559_1359616_23012025064350.xml",
              Decimal("3318.20"),Decimal("255.90"),Decimal("3258"),Decimal("256"))
        result=_reviewed_alternate(*args)
        self.assertEqual(result["alternate_profit_cr"],"255.90")
        self.assertTrue(result["original_secondary_discrepancy"])
        self.assertEqual(result["publication_status"],"WITHHELD")
        self.assertIsNone(_reviewed_alternate(IndexMember("COFORGE","INE591G01025"),*args[1:]))
        self.assertIsNone(_reviewed_alternate(*args[:3],"0"*64,*args[4:]))
