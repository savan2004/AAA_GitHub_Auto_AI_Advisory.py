import unittest
from datetime import date,datetime,timezone
from msk_ai_builder_discovery import parse_listing
from msk_ai_builder_evidence import EvidenceError

END=date(2026,9,30)
NOW=datetime(2026,11,21,9,tzinfo=timezone.utc)
URL="https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_212819_12112026172147_iXBRL_WEB.html"
def row(**kw):
    return dict(symbol="NIRAJISPAT",qe_Date="30-SEP-2026",consolidated="Standalone",
        broadcast_Date="12-Nov-2026 17:22:00",revised_Date=None,ixbrl=URL)|kw
def parse(rows,**kw):
    return parse_listing({"totalCount":len(rows),"data":rows}|kw,symbol="NIRAJISPAT",
                         period_end=END,scope="standalone",now=NOW)
class DiscoveryTests(unittest.TestCase):
    def test_original_and_revision(self):
        first=row()
        revised=row(revised_Date="13-Nov-2026 12:00:00",ixbrl=URL.replace("212819","212820"))
        self.assertEqual(parse([first]).url,URL)
        self.assertEqual(parse([first,revised]).url,revised["ixbrl"])
        self.assertIsNotNone(parse([first,revised]).revised_at)
    def test_nse_revision_without_broadcast_requires_exact_original(self):
        original = row()
        revised = row(broadcast_Date=None,
                      revised_Date="13-Nov-2026 12:00:00",
                      ixbrl=URL.replace("212819", "212821"))
        checked = parse([original, revised])
        self.assertEqual(checked.url, revised["ixbrl"])
        self.assertEqual(checked.broadcast_at,
                         datetime(2026, 11, 12, 17, 22, tzinfo=checked.broadcast_at.tzinfo))
        self.assertIsNotNone(checked.revised_at)
        with self.assertRaisesRegex(EvidenceError, "REVISION_UNLINKED"):
            parse([revised])
        with self.assertRaisesRegex(EvidenceError, "REVISION_UNLINKED"):
            parse([original, row(ixbrl=URL.replace("212819", "212822")), revised])
        with self.assertRaisesRegex(EvidenceError, "METADATA_TIME"):
            parse([original, row(broadcast_Date=None,
                                 revised_Date="11-Nov-2026 12:00:00",
                                 ixbrl=revised["ixbrl"])])

    def test_incomplete_or_bad_identity(self):
        for rows,kw in [([row()],{"totalCount":21}),([row(symbol="OTHER")],{}),
           ([row(qe_Date="30-JUN-2026")],{}),([row(consolidated="Consolidated")],{}),
           ([row(broadcast_Date="22-Nov-2026 12:00:00")],{}),
           ([row(revised_Date="11-Nov-2026 12:00:00")],{}),
           ([row(ixbrl="https://example.org/a")],{})]:
            with self.assertRaises(EvidenceError):
                parse(rows,**kw)
    def test_ambiguity_rejected(self):
        with self.assertRaisesRegex(EvidenceError,"AMBIGUOUS_REVISION"):
            parse([row(),row(ixbrl=URL.replace("212819","212820"))])

class LegacyDiscoveryTests(unittest.TestCase):
    def test_legacy_reference_only_and_identity_guards(self):
        from msk_ai_builder_discovery import parse_legacy_listing
        from msk_ai_builder_primary import IndexMember
        member=IndexMember("FIXTURE","INE000000001")
        period=date(2024,12,31)
        base=dict(symbol=member.symbol,isin=member.isin,fromDate="01-Oct-2024",
                  toDate="31-Dec-2024",consolidated="Consolidated",period="Quarterly",
                  cumulative="Non-cumulative",broadCastDate="16-Jan-2025 20:15:20",
                  exchdisstime="16-Jan-2025 20:15:46",
                  xbrl="https://nsearchives.nseindia.com/corporate/xbrl/INDAS_123_456_16012025081520.xml")
        def parse(rows):
            return parse_legacy_listing(rows,member=member,period_end=period,scope="consolidated",now=NOW)
        result=parse([base,dict(base,consolidated="Non-Consolidated")])
        self.assertEqual(result["status"],"LEGACY_REFERENCES_DISCOVERED_ONLY")
        self.assertEqual(result["publication_status"],"WITHHELD")
        self.assertEqual(len(result["references"]),1)
        for change in (dict(isin="INE999999999"),dict(cumulative="Cumulative"),
                       dict(fromDate="01-Apr-2024"),dict(xbrl="https://example.org/x.xml"),
                       dict(exchdisstime="15-Jan-2025 20:15:46"),dict(toDate="30-Sep-2024")):
            with self.subTest(change=change),self.assertRaises(EvidenceError):
                parse([dict(base,**change)])
        other=dict(base,xbrl=base["xbrl"].replace("123","124"))
        self.assertEqual(len(parse([base,other])["references"]),2)

    def test_legacy_identity_diagnostic_keeps_exact_period_and_scope(self):
        from msk_ai_builder_discovery import legacy_identity_diagnostic,parse_legacy_listing
        from msk_ai_builder_primary import IndexMember
        member=IndexMember("FIXTURE","INE000000001")
        period=date(2024,12,31)
        base=dict(symbol=member.symbol,isin=member.isin,toDate="31-Dec-2024",
                  consolidated="Consolidated",period="Quarterly",cumulative="Non-cumulative")
        rows=[base,dict(base,isin="INE999999999"),dict(base,isin=None),
              dict(base,isin="INE777777777",consolidated="Non-Consolidated")]
        observed=legacy_identity_diagnostic(rows,member=member,period_end=period,scope="consolidated")
        self.assertEqual(observed["observed_isins"],["INE000000001","INE999999999"])
        self.assertEqual(observed["matching_rows"],1)
        self.assertEqual(observed["missing_isin_rows"],1)
        self.assertEqual(observed["rows"],3)
        self.assertEqual(observed["publication_status"],"WITHHELD")


class ListingTransportRecoveryTests(unittest.TestCase):
    def test_temporary_server_error_retries_once(self):
        from unittest.mock import Mock, patch
        from msk_ai_builder_discovery import fetch_listing
        payload = {"data": [row()], "totalCount": 1}
        pause = Mock()
        with patch("msk_ai_builder_discovery._fetch_listing_once",
                   side_effect=[EvidenceError("FILING_METADATA_SESSION_HTTP_503"), payload]) as get:
            self.assertEqual(fetch_listing("NIRAJISPAT", END, pause=pause), payload)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(get.call_args.args, ("NIRAJISPAT", END))
        pause.assert_called_once_with(1)

    def test_denials_rate_limits_and_invalid_metadata_never_retry(self):
        from unittest.mock import Mock, patch
        from msk_ai_builder_discovery import fetch_listing
        for code in ("FILING_METADATA_SESSION_HTTP_403", "FILING_METADATA_HTTP_429",
                     "FILING_METADATA_UNAVAILABLE", "FILING_METADATA_COVERAGE"):
            with self.subTest(code=code):
                pause = Mock()
                with patch("msk_ai_builder_discovery._fetch_listing_once",
                           side_effect=EvidenceError(code)) as get:
                    with self.assertRaisesRegex(EvidenceError, code):
                        fetch_listing("NIRAJISPAT", END, pause=pause)
                    get.assert_called_once()
                pause.assert_not_called()

    def test_connect_timeout_retries_once_but_read_timeout_does_not(self):
        from unittest.mock import Mock, patch
        from msk_ai_builder_discovery import fetch_listing
        payload = {"data": [row()], "totalCount": 1}
        pause = Mock()
        with patch("msk_ai_builder_discovery._fetch_listing_once",
                   side_effect=[EvidenceError("FILING_METADATA_CONNECT_TIMEOUT"), payload]) as get:
            self.assertEqual(fetch_listing("NIRAJISPAT", END, pause=pause), payload)
            self.assertEqual(get.call_count, 2)
        pause.assert_called_once_with(1)
        for code in ("FILING_METADATA_READ_TIMEOUT", "FILING_METADATA_CONNECTION_ERROR",
                     "FILING_METADATA_TLS_ERROR", "FILING_METADATA_INVALID_JSON"):
            with patch("msk_ai_builder_discovery._fetch_listing_once",
                       side_effect=EvidenceError(code)) as get:
                with self.assertRaisesRegex(EvidenceError, code):
                    fetch_listing("NIRAJISPAT", END, pause=Mock())
                get.assert_called_once()

    def test_transport_exceptions_classified_at_adapter_boundary(self):
        import requests
        from unittest.mock import Mock, MagicMock
        from msk_ai_builder_discovery import _fetch_listing_once, PAGE, ENDPOINT
        for exc, code in (
            (requests.exceptions.ConnectTimeout(), "CONNECT_TIMEOUT"),
            (requests.exceptions.ReadTimeout(), "READ_TIMEOUT"),
            (requests.exceptions.SSLError(), "TLS_ERROR"),
            (requests.exceptions.ConnectionError(), "CONNECTION_ERROR"),
        ):
            session = Mock()
            session.get.side_effect = exc
            with self.subTest(code=code), self.assertRaisesRegex(EvidenceError, "FILING_METADATA_"+code):
                _fetch_listing_once("NIRAJISPAT", END, session=session)
        session = Mock()
        warm, api = MagicMock(), MagicMock()
        warm.__enter__.return_value = warm
        warm.status_code, warm.url = 200, PAGE
        api.__enter__.return_value = api
        api.status_code, api.url = 200, ENDPOINT
        api.iter_content.return_value = [b"<html>not JSON</html>"]
        session.get.side_effect = [warm, api]
        with self.assertRaisesRegex(EvidenceError, "FILING_METADATA_INVALID_JSON"):
            _fetch_listing_once("NIRAJISPAT", END, session=session)

    def test_persistent_server_error_has_bounded_attempts(self):
        from unittest.mock import Mock, patch
        from msk_ai_builder_discovery import fetch_listing
        pause = Mock()
        with patch("msk_ai_builder_discovery._fetch_listing_once",
                   side_effect=EvidenceError("FILING_METADATA_HTTP_503")) as get:
            with self.assertRaisesRegex(EvidenceError, "FILING_METADATA_HTTP_503"):
                fetch_listing("NIRAJISPAT", END, pause=pause)
            self.assertEqual(get.call_count, 2)
        pause.assert_called_once_with(1)
