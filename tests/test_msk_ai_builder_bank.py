import json
import os
import unittest
from urllib.parse import urlsplit
from dataclasses import replace
from datetime import timedelta,date
from decimal import Decimal
from msk_ai_builder_primary import IndexMember
from msk_ai_builder_evidence import normalize_secondary
from msk_ai_builder_bank import (
    BankError, StagedCompany, WeeklyResearchBank, encode_snapshot, build_weekly_bank
)
from test_msk_ai_builder_evidence import fixture,NOW

CLOSE=date(2026,11,20)
def company(symbol="FIXTURE",index=1,now=NOW,close=CLOSE):
    data=fixture()
    data["_source_url"]=f"https://www.screener.in/company/{symbol}/consolidated/"
    data["_retrieved_utc"]=(now-timedelta(hours=1)).isoformat()
    return StagedCompany(IndexMember(symbol,f"INE{index:09}"),"Fictional sector",
        "Fictional company "+symbol,normalize_secondary(symbol,data,now=now),
        close,Decimal("123.45"),"https://www.nseindia.com/fictional-test-reference")

def encode(rows,reviews=None,now=NOW,close=CLOSE):
    return encode_snapshot(rows,reviewed_at=now,close_date=close,
                           reviews={} if reviews is None else reviews,now=now)

def recovery_report(snapshot):
    rows=[]
    for c in snapshot["companies"]:
        periods={}
        for i,p in enumerate(c["quarterly"]):
            key=p["end"]
            periods[key]={"symbol":c["symbol"],"isin":c["isin"],"scope":c["scope"],"period":key,
                "status":"LATEST_QUARTER_MATCHED_ONLY" if i==7 else "FILING_METADATA_COVERAGE",
                "publication_status":"WITHHELD","document_sha256":"a"*64,
                "raw_provider_body":"never store this"}
        rows.append({"symbol":c["symbol"],"isin":c["isin"],"scope":c["scope"],
                     "periods":periods,"publication_status":"WITHHELD"})
    return {"companies":rows,"publication_status":"WITHHELD","requested":len(rows)*8,"matched":len(rows)}

class BankContractTests(unittest.TestCase):
    def test_recovery_memory_is_compact_and_does_not_approve(self):
        from msk_ai_builder_bank import encode_recovery_memory
        snap=json.loads(encode([company()])[1])
        report=recovery_report(snap)
        digest,raw=encode_recovery_memory(report,snap)
        saved=json.loads(raw)
        self.assertEqual(len(digest),64)
        self.assertEqual(saved["matched"],1)
        self.assertEqual(len(saved["records"]),8)
        self.assertTrue(all(r["revalidation_required"] for r in saved["records"]))
        self.assertFalse(saved["production_ready"])
        self.assertIsNone(saved["source_stop_reason"])
        blocked=json.loads(encode_recovery_memory(dict(report,source_stop_reason="CONSECUTIVE_SOURCE_FAILURES"),snap)[1])
        self.assertEqual(blocked["source_stop_reason"],"CONSECUTIVE_SOURCE_FAILURES")
        self.assertNotIn("raw_provider_body",raw)
        with self.assertRaises(BankError):
            encode_recovery_memory(dict(report,matched=8),snap)
        report["companies"][0]["isin"]="WRONG"
        with self.assertRaises(BankError):
            encode_recovery_memory(report,snap)

    def test_canonical_order_and_publication_block(self):
        a,b=company(),company("TESTB",2)
        version,raw=encode([a,b])
        self.assertEqual((version,raw),encode([b,a]))
        data=json.loads(raw)
        self.assertEqual(len(version),64)
        self.assertEqual(data["publication_status"],"WITHHELD")
        self.assertEqual(data["companies"][0]["evidence_status"],"SECONDARY_ONLY")
        self.assertEqual(data["companies"][0]["price_status"],"SOURCE_REFERENCE_NOT_RECONCILED")
        self.assertEqual(len(data["companies"][0]["annual"]),5)
        self.assertEqual(len(data["companies"][0]["quarterly"]),8)
    def test_limit_and_duplicate_identity(self):
        rows=[company(f"TEST{i:02}",i+1) for i in range(21)]
        self.assertEqual(len(json.loads(encode(rows[:20])[1])["companies"]),20)
        for bad in (rows,[],[rows[0],rows[0]], [rows[0],replace(rows[1],member=IndexMember("OTHER",rows[0].member.isin))]):
            with self.assertRaises(BankError):
                encode(bad)
    def test_bad_price_and_scope_and_snapshot_dates(self):
        a=company()
        for b in (replace(a,close_rupees=Decimal("NaN")),
                  replace(a,close_rupees=0),
                  replace(a,price_source_url="https://example.com/fake"),
                  replace(a,close_date=CLOSE-timedelta(days=1)),
                  replace(a,evidence=replace(a.evidence,retrieved_at=NOW-timedelta(days=2))),
                  replace(a,evidence=replace(a.evidence,annual=a.evidence.annual[:-1]))):
            with self.assertRaises(BankError):
                encode([b])
        with self.assertRaises(BankError):
            encode([a],close=CLOSE-timedelta(days=10))
    def test_review_reasons(self):
        a=company()
        for bad in ({"FIXTURE":"removed: weak"}, {"OTHER":"retained"}, {"FIXTURE":"unknown"}, {"FIXTURE":"removed: "}):
            with self.assertRaises(BankError):
                encode([a],bad)
        self.assertEqual(json.loads(encode([a],{"FIXTURE":"retained","OLD":"removed: evidence missing"})[1])["reviews"]["FIXTURE"],"retained")
    def test_disabled_default_and_separate_dsn(self):
        self.assertIsNone(build_weekly_bank(environ={"DATABASE_URL":"not-used"}))
        with self.assertRaises(BankError):
            build_weekly_bank(environ={"MSK_BUILDER_BANK_ENABLED":"true"})
        with self.assertRaises(BankError):
            build_weekly_bank(environ={"MSK_BUILDER_BANK_ENABLED":"maybe"})

@unittest.skipUnless(os.getenv("MSK_BUILDER_TEST_POSTGRES"),"Requires disposable CI PostgreSQL service")
class PostgresBankTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        raw=os.environ["MSK_BUILDER_TEST_POSTGRES"]
        p=urlsplit(raw)
        if (p.scheme not in ("postgresql","postgres") or p.hostname not in ("localhost","127.0.0.1")
            or p.port!=5432 or p.username!="builder_test" or p.path!="/builder_test" or p.query or p.fragment):
            raise RuntimeError("Refusing non-disposable builder test database")
        self.connect=lambda _:psycopg.connect(raw)
        with self.connect(None) as conn:
            conn.execute("DROP SCHEMA IF EXISTS msk_builder_research CASCADE")
        self.bank=WeeklyResearchBank("postgresql://test@localhost/test?sslmode=require",connector=self.connect)
    def test_atomic_history_stale_and_all_previous_reviews(self):
        b=self.bank
        with self.assertRaisesRegex(BankError,"BANK_EMPTY"):
            b.read_staging(now=NOW)
        kw=dict(reviewed_at=NOW,close_date=CLOSE,reviews={},expected_version=None,now=NOW)
        v=b.replace([company(),company("OLD",2)],**kw)
        self.assertEqual(b.replace([company(),company("OLD",2)],**kw),v)
        self.assertEqual(b.read_staging(now=NOW)[0],v)
        later=NOW+timedelta(days=7)
        close=CLOSE+timedelta(days=7)
        rows=[company(now=later,close=close),company("NEW",3,now=later,close=close)]
        kw2=dict(reviewed_at=later,close_date=close,now=later,reviews={"FIXTURE":"retained","OLD":"removed: missing evidence"},expected_version=v)
        with self.assertRaisesRegex(BankError,"PREVIOUS_COMPANY_REVIEW_INCOMPLETE"):
            b.replace(rows,**{**kw2,"reviews":{"FIXTURE":"retained"}})
        with self.assertRaisesRegex(BankError,"VERSION_CONFLICT"):
            b.replace(rows,**{**kw2,"expected_version":None})
        self.assertEqual(b.read_staging(now=later)[0],v)
        v2=b.replace(rows,**kw2)
        self.assertNotEqual(v,v2)
        self.assertEqual(b.read_staging(now=later)[0],v2)
        with self.connect(None) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM msk_builder_research.snapshots").fetchone()[0],2)
        with self.assertRaisesRegex(BankError,"BANK_STALE"):
            b.read_staging(now=later+timedelta(days=9))
        self.assertEqual(b.read_for_review(now=later+timedelta(days=9))[0],v2)
        with self.assertRaisesRegex(BankError,"PRODUCTION_PUBLICATION_DISABLED"):
            b.read_for_customer()
    def test_competing_checkpoint_writers_cannot_erase_progress(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        bank=self.bank
        version=bank.replace([company()],reviewed_at=NOW,close_date=CLOSE,
                             reviews={},expected_version=None,now=NOW)
        snapshot=bank.read_staging(now=NOW)[1]
        initial=bank.save_recovery_memory(version,recovery_report(snapshot))
        barrier=Barrier(2)
        def run(index):
            report=recovery_report(snapshot)
            periods=report["companies"][0]["periods"]
            periods[sorted(periods)[index]]["status"]="QUARTER_CHECK_VALUE_MISMATCH"
            barrier.wait(timeout=5)
            try:
                return bank.save_recovery_memory(version,report,expected_digest=initial)
            except BankError as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes=list(workers.map(run,[0,1]))
        self.assertCountEqual(outcomes,["RECOVERY_CONCURRENT_UPDATE",
                                        bank.read_recovery_memory(version)[0]])

    def test_recovery_memory_persistence_idempotency_and_integrity(self):
        b=self.bank
        version=b.replace([company()],reviewed_at=NOW,close_date=CLOSE,
                         reviews={},expected_version=None,now=NOW)
        self.assertIsNone(b.read_recovery_memory(version))
        snapshot=b.read_staging(now=NOW)[1]
        report=recovery_report(snapshot)
        digest=b.save_recovery_memory(version,report)
        self.assertEqual(b.save_recovery_memory(version,report),digest)
        self.assertEqual(b.read_recovery_memory(version)[0],digest)
        self.assertEqual(b.read_staging(now=NOW)[0],version)
        with self.connect(None) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM msk_builder_research.recovery_memory").fetchone()[0],1)
            conn.execute("UPDATE msk_builder_research.recovery_memory SET payload='{}' WHERE snapshot_version=%s",(version,))
        with self.assertRaisesRegex(BankError,"RECOVERY_MEMORY_CORRUPT"):
            b.read_recovery_memory(version)
        with self.assertRaisesRegex(BankError,"PRODUCTION_PUBLICATION_DISABLED"):
            b.read_for_customer()

    def test_filing_archive_reuse_revision_expiry_and_integrity(self):
        from unittest.mock import Mock
        from msk_ai_builder_discovery import FilingReference
        from msk_ai_builder_filings import DownloadedFiling
        from test_msk_ai_builder_filings import URL
        ref=FilingReference("FIXTURE",date(2026,9,30),"consolidated",
            NOW-timedelta(days=1),None,URL)
        first=DownloadedFiling(URL,b"fictional fixture bytes",NOW)
        fetch=Mock(return_value=first)
        self.assertEqual(self.bank.archived_filing(ref,download=fetch,clock=lambda:NOW),first)
        self.assertEqual(self.bank.archived_filing(ref,download=fetch,clock=lambda:NOW+timedelta(hours=1)),first)
        fetch.assert_called_once_with(URL)
        later=NOW+timedelta(days=2)
        second=DownloadedFiling(URL,b"changed fixture bytes",later)
        fetch.return_value=second
        self.assertEqual(self.bank.archived_filing(ref,download=fetch,clock=lambda:later),second)
        self.assertEqual(fetch.call_count,2)
        revised=replace(ref,revised_at=NOW)
        self.bank.archived_filing(revised,download=fetch,clock=lambda:later)
        self.assertEqual(fetch.call_count,3)
        with self.connect(None) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM msk_builder_research.filing_documents").fetchone()[0],3)
            conn.execute("UPDATE msk_builder_research.filing_documents SET body=%s",(b"corrupt",))
        with self.assertRaisesRegex(BankError,"ARCHIVE_DOCUMENT_CORRUPT"):
            self.bank.archived_filing(ref,download=fetch,clock=lambda:later)
        self.assertEqual(fetch.call_count,3)

    def test_expired_archive_revalidates_strong_etag_without_new_body(self):
        from unittest.mock import patch
        from msk_ai_builder_discovery import FilingReference
        from msk_ai_builder_filings import DownloadedFiling
        from test_msk_ai_builder_filings import URL
        ref=FilingReference("FIXTURE",date(2026,9,30),"consolidated",
            NOW-timedelta(days=1),None,URL)
        old=DownloadedFiling(URL,b"fixture",NOW,'"v1"')
        later=NOW+timedelta(days=2)
        confirmed=replace(old,retrieved_at=later)
        with patch("msk_ai_builder_filings.download_filing",side_effect=[old,confirmed]) as fetch:
            self.bank.archived_filing(ref,clock=lambda:NOW)
            self.assertEqual(self.bank.archived_filing(ref,clock=lambda:later),confirmed)
            self.assertEqual(fetch.call_args.kwargs["previous"],old)
        with self.connect(None) as conn:
            row=conn.execute("SELECT count(*),min(first_retrieved_at),max(last_retrieved_at) FROM msk_builder_research.filing_documents").fetchone()
            self.assertEqual(row,(1,NOW,later))

    def test_filing_archive_cap_keeps_live_validation_available(self):
        from unittest.mock import Mock, patch
        from msk_ai_builder_discovery import FilingReference
        from msk_ai_builder_filings import DownloadedFiling
        from test_msk_ai_builder_filings import URL
        ref=FilingReference("FIXTURE",date(2026,9,30),"consolidated",
            NOW-timedelta(days=1),None,URL)
        fetch=Mock(return_value=DownloadedFiling(URL,b"fixture",NOW))
        with patch("msk_ai_builder_bank.FILING_ARCHIVE_LIMIT",1):
            for _ in range(2):
                self.assertEqual(self.bank.archived_filing(ref,download=fetch,clock=lambda:NOW),fetch.return_value)
        self.assertEqual(fetch.call_count,2)
        with self.connect(None) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM msk_builder_research.filing_documents").fetchone()[0],0)

    def test_daily_receipts_idempotent_conflict_and_publication_block(self):
        from msk_ai_builder_weekly_sources import CLOSE_CSV, FINAL_ZIP
        prior="a"*64
        day=CLOSE.isoformat()
        legacy=CLOSE_CSV.format(d=CLOSE.strftime("%d%m%Y"))
        final=FINAL_ZIP.format(d=CLOSE.strftime("%Y%m%d"))
        report={"schema_version":1,"publication_status":"WITHHELD","status":"PRICE_RECONCILED_ONLY",
            "prior_artifact_sha256":prior,"close_date":day,
            "source_receipts":[{"url":legacy,"sha256":"b"*64},{"url":final,"sha256":"c"*64}],
            "companies":[{"symbol":"FIXTURE","isin":"INE000000001","close_date":day,
                          "close_rupees":"123.45","price_source_url":final}]}
        digest=self.bank.save_daily_price_review(report)
        self.assertEqual(self.bank.save_daily_price_review(report),digest)
        changed={**report,"companies":[{**report["companies"][0],"close_rupees":"124"}]}
        with self.assertRaisesRegex(BankError,"DAILY_RECEIPT_CONFLICT"):
            self.bank.save_daily_price_review(changed)
        with self.assertRaisesRegex(BankError,"DAILY_RECEIPT_INVALID"):
            self.bank.save_daily_price_review(dict(report,publication_status="APPROVED"))
        with self.connect(None) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM msk_builder_research.daily_price_reviews").fetchone()[0],1)
            conn.execute("UPDATE msk_builder_research.daily_price_reviews SET payload='{}'")
        with self.assertRaisesRegex(BankError,"DAILY_RECEIPT_CORRUPT"):
            self.bank.save_daily_price_review(report)
        with self.assertRaisesRegex(BankError,"PRODUCTION_PUBLICATION_DISABLED"):
            self.bank.read_for_customer()

    def test_corrupt_snapshot_rejected(self):
        v=self.bank.replace([company()],reviewed_at=NOW,close_date=CLOSE,
                            reviews={},expected_version=None,now=NOW)
        with self.connect(None) as conn:
            conn.execute("UPDATE msk_builder_research.snapshots SET payload='{}' WHERE version=%s",(v,))
        with self.assertRaisesRegex(BankError,"SNAPSHOT_CORRUPT"):
            self.bank.read_staging(now=NOW)
