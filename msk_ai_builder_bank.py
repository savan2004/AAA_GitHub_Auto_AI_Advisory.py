"""MSK-only weekly research bank. Internal staging, not a public stock shortlist.

Stores public issuer evidence only. No Telegram IDs, holdings, customer profiles
or API credentials. No live provider calls on reads. Authentic filing and
publication eligibility are intentionally NOT granted by this storage layer.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
import re
from urllib.parse import urlsplit

from msk_ai_builder_evidence import SecondarySnapshot
from msk_ai_builder_primary import IndexMember, SYMBOL, ISIN
from postgres_portfolio import _connect_postgres, _validate_dsn

IST=timezone(timedelta(hours=5,minutes=30))
MAX_BYTES=512_000
LOCK=628705164119
SCHEMA=(
    "CREATE SCHEMA IF NOT EXISTS msk_builder_research",
    """CREATE TABLE IF NOT EXISTS msk_builder_research.snapshots (
      version CHAR(64) PRIMARY KEY,
      reviewed_at TIMESTAMPTZ NOT NULL,
      close_date DATE NOT NULL,
      payload TEXT NOT NULL CHECK(octet_length(payload)<=512000),
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )""",
    """CREATE TABLE IF NOT EXISTS msk_builder_research.head (
      id SMALLINT PRIMARY KEY CHECK(id=1),
      version CHAR(64) REFERENCES msk_builder_research.snapshots(version)
    )""",
    "INSERT INTO msk_builder_research.head(id) VALUES(1) ON CONFLICT(id) DO NOTHING",
)

class BankError(ValueError):
    """Stable operator-facing failure; never expose connection details."""

@dataclass(frozen=True)
class StagedCompany:
    member: IndexMember
    sector: str
    company_name: str
    evidence: SecondarySnapshot
    close_date: date
    close_rupees: Decimal
    price_source_url: str

def _aware(value):
    if not isinstance(value,datetime) or value.utcoffset() is None:
        raise BankError("TIMEZONE_REQUIRED")
    return value.astimezone(timezone.utc)

def _text(value, limit):
    if not isinstance(value,str) or not value.strip() or len(value)>limit or any(ord(x)<32 for x in value):
        raise BankError("INVALID_TEXT")
    return value.strip()

def _decimal(value,*,positive=False):
    if type(value) not in (int,float,Decimal,str):
        raise BankError("INVALID_NUMBER")
    try:
        d=Decimal(str(value))
    except (InvalidOperation,ValueError) as exc:
        raise BankError("INVALID_NUMBER") from exc
    if not d.is_finite() or abs(d)>Decimal("1e14") or (positive and d<=0):
        raise BankError("INVALID_NUMBER")
    return format(d.normalize(),"f")

def _source(url):
    url=_text(url,500)
    u=urlsplit(url)
    if u.scheme!="https" or u.netloc not in ("www.nseindia.com","nsearchives.nseindia.com","archives.nseindia.com","www.bseindia.com") or not u.path.strip("/") or u.fragment:
        raise BankError("PRICE_SOURCE_UNSUPPORTED")
    return url

def _periods(rows,count,cadence,as_of):
    if len(rows)!=count:
        raise BankError("INCOMPLETE_FINANCIAL_HISTORY")
    ends=[p.end for p in rows]
    if any(type(d) is not date or d>as_of for d in ends):
        raise BankError("INVALID_PERIOD")
    if any((b.year-a.year)*12+b.month-a.month!=cadence for a,b in zip(ends,ends[1:])):
        raise BankError("INVALID_PERIOD")
    return [{"end":p.end.isoformat(),"revenue_cr":_decimal(p.revenue_cr,positive=True),
             "profit_cr":_decimal(p.profit_cr)} for p in rows]

def encode_snapshot(companies, *, reviewed_at, close_date, reviews, now):
    """Canonical internal snapshot. Close date must come from exchange calendar upstream.

    Reviews map every previously held symbol to retained or a removal reason.
    No source is promoted beyond secondary/unverified by supplied metadata.
    """
    reviewed_at,now=_aware(reviewed_at),_aware(now)
    day=reviewed_at.astimezone(IST).date()
    if reviewed_at>now or now-reviewed_at>timedelta(hours=24):
        raise BankError("REVIEW_TIME_INVALID")
    if type(close_date) is not date or not 0<=(day-close_date).days<=4:
        raise BankError("CLOSE_DATE_INVALID")
    companies=tuple(companies)
    if not 1<=len(companies)<=20:
        raise BankError("COMPANY_COUNT")
    if not isinstance(reviews,dict) or len(reviews)>20:
        raise BankError("REVIEWS_INVALID")
    review_rows={}
    for symbol,decision in reviews.items():
        if not isinstance(symbol,str) or not SYMBOL.fullmatch(symbol):
            raise BankError("REVIEWS_INVALID")
        decision=_text(decision,250)
        if decision!="retained" and not decision.startswith("removed: "):
            raise BankError("REVIEWS_INVALID")
        if decision=="removed:":
            raise BankError("REVIEWS_INVALID")
        review_rows[symbol]=decision
    rows=[]
    symbols=set()
    isins=set()
    for item in companies:
        if not isinstance(item,StagedCompany) or not isinstance(item.member,IndexMember):
            raise BankError("COMPANY_INVALID")
        m=item.member
        if not isinstance(m.symbol,str) or not SYMBOL.fullmatch(m.symbol) or not isinstance(m.isin,str) or not ISIN.fullmatch(m.isin):
            raise BankError("COMPANY_ID_INVALID")
        if m.symbol in symbols or m.isin in isins:
            raise BankError("DUPLICATE_COMPANY")
        symbols.add(m.symbol)
        isins.add(m.isin)
        e=item.evidence
        if not isinstance(e,SecondarySnapshot) or e.symbol!=m.symbol or e.eligible_for_selection:
            raise BankError("EVIDENCE_ID_INVALID")
        suffix={"standalone":"/","consolidated":"/consolidated/"}.get(e.scope)
        if suffix is None or e.source_url!="https://www.screener.in/company/"+m.symbol+suffix:
            raise BankError("EVIDENCE_SOURCE_INVALID")
        retrieved=_aware(e.retrieved_at)
        if not timedelta(0)<=reviewed_at-retrieved<=timedelta(hours=24):
            raise BankError("EVIDENCE_STALE")
        if item.close_date!=close_date:
            raise BankError("MIXED_CLOSE_DATE")
        rows.append({"symbol":m.symbol,"isin":m.isin,
            "company_name":_text(item.company_name,180),"sector":_text(item.sector,100),
            "annual":_periods(e.annual,5,12,day),"quarterly":_periods(e.quarterly,8,3,day),
            "scope":e.scope,"financial_source_url":e.source_url,
            "financial_retrieved_at":retrieved.isoformat(),
            "close_date":close_date.isoformat(),"close_rupees":_decimal(item.close_rupees,positive=True),
            "price_source_url":_source(item.price_source_url),
            "evidence_status":"SECONDARY_ONLY","price_status":"SOURCE_REFERENCE_NOT_RECONCILED"})
    if any((d=="retained")!=(s in symbols) for s,d in review_rows.items()):
        raise BankError("REVIEW_DECISION_MISMATCH")
    payload={"schema_version":1,"publication_status":"WITHHELD",
        "reviewed_at":reviewed_at.isoformat(),"close_date":close_date.isoformat(),
        "companies":sorted(rows,key=lambda row:row["symbol"]),"reviews":review_rows}
    raw=json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False,ensure_ascii=True)
    if len(raw.encode())>MAX_BYTES:
        raise BankError("SNAPSHOT_TOO_LARGE")
    return sha256(raw.encode()).hexdigest(),raw

RECOVERY_MAX_BYTES=128_000
_RECOVERY_MATCHES=frozenset(("LATEST_QUARTER_MATCHED_ONLY","HISTORICAL_QUARTER_MATCHED_ONLY"))
_RECOVERY_DIGEST=re.compile(r"[0-9a-f]{64}\Z")
_RECOVERY_CODE=re.compile(r"[A-Z][A-Z0-9_]{1,119}\Z")
_RECOVERY_SCHEMA="""CREATE TABLE IF NOT EXISTS msk_builder_research.recovery_memory (
    snapshot_version CHAR(64) NOT NULL REFERENCES msk_builder_research.snapshots(version),
    digest CHAR(64) NOT NULL,
    payload TEXT NOT NULL CHECK(octet_length(payload)<=128000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY(snapshot_version,digest)
)"""

def encode_recovery_memory(report, snapshot):
    """Store compact public-only audit hints, never reusable approval or raw provider bodies."""
    from msk_ai_builder_diagnostics import _history_reason, history_recovery_route
    if (not isinstance(report,dict) or report.get("publication_status")!="WITHHELD"
        or not isinstance(snapshot,dict) or snapshot.get("publication_status")!="WITHHELD"
        or not isinstance(snapshot.get("companies"),list) or not isinstance(report.get("companies"),list)):
        raise BankError("RECOVERY_INVALID")
    expected={(r["symbol"],r["isin"],r["scope"],p["end"])
              for r in snapshot["companies"] for p in r["quarterly"]}
    records=[]
    seen=set()
    for row in report["companies"]:
        if not isinstance(row,dict) or row.get("publication_status")!="WITHHELD" or not isinstance(row.get("periods"),dict):
            raise BankError("RECOVERY_INVALID")
        for period,obs in row["periods"].items():
            key=(row.get("symbol"),row.get("isin"),row.get("scope"),period)
            if key not in expected or key in seen or not isinstance(obs,dict) or obs.get("publication_status")!="WITHHELD":
                raise BankError("RECOVERY_IDENTITY")
            seen.add(key)
            symbol,isin,scope,period=key
            status=obs.get("status")
            if not isinstance(status,str) or not _RECOVERY_CODE.fullmatch(status):
                raise BankError("RECOVERY_STATUS")
            matched=status in _RECOVERY_MATCHES
            item={"symbol":symbol,"isin":isin,"scope":scope,"period":period,
                  "status":status,"publication_status":"WITHHELD","revalidation_required":True}
            if matched:
                digest=obs.get("document_sha256")
                if ((obs.get("symbol"),obs.get("isin"),obs.get("scope"),obs.get("period"))!=key
                    or not isinstance(digest,str) or not _RECOVERY_DIGEST.fullmatch(digest)):
                    raise BankError("RECOVERY_RECEIPT")
                item["document_sha256"]=digest
            else:
                reason=_history_reason(obs)
                item.update(reason_code=reason,route=history_recovery_route(reason))
            for field in ("pending_sha256", "revision_sha256", "mismatch_sha256"):
                if field in obs:
                    if not _RECOVERY_DIGEST.fullmatch(obs[field]):
                        raise BankError("RECOVERY_RECEIPT")
                    item[field]=obs[field]
            trace=obs.get("recovery_retry")
            item["retry_attempted"]=isinstance(trace,dict)
            if isinstance(trace,dict):
                prior=trace.get("prior_reason")
                if isinstance(prior,str) and _RECOVERY_CODE.fullmatch(prior):
                    item["prior_reason"]=prior
            source=obs.get("source_recovery")
            if isinstance(source,dict):
                verification=source.get("verification")
                item["source_recovery_attempted"]=True
                item["source_corroborated"]=isinstance(verification,dict) and verification.get("verified") is True and matched
            records.append(item)
    if seen!=expected or not 1<=len(records)<=160:
        raise BankError("RECOVERY_COVERAGE")
    matched=sum(r["status"] in _RECOVERY_MATCHES for r in records)
    if report.get("requested")!=len(records) or report.get("matched")!=matched:
        raise BankError("RECOVERY_COUNTS")
    stop_reason=report.get("source_stop_reason")
    if stop_reason is not None and (not isinstance(stop_reason,str) or not _RECOVERY_CODE.fullmatch(stop_reason)):
        raise BankError("RECOVERY_STATUS")
    payload={"schema_version":1,"publication_status":"WITHHELD","production_ready":False,
             "source_stop_reason":stop_reason,
             "requested":len(records),"matched":matched,
             "records":sorted(records,key=lambda r:(r["symbol"],r["period"]))}
    raw=json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False,ensure_ascii=True)
    if len(raw.encode())>RECOVERY_MAX_BYTES:
        raise BankError("RECOVERY_TOO_LARGE")
    return sha256(raw.encode()).hexdigest(),raw


# Bounded archive of original official iXBRL bytes, separate from the head
# and approval registry. No customer data; no paid storage expansion.
FILING_ARCHIVE_LIMIT=32_000_000
_FILING_ARCHIVE_SCHEMA="""CREATE TABLE IF NOT EXISTS msk_builder_research.filing_documents (
    reference_key CHAR(64) NOT NULL,
    document_sha256 CHAR(64) NOT NULL,
    source_url TEXT NOT NULL,
    reference_payload TEXT NOT NULL CHECK(octet_length(reference_payload)<=2048),
    body BYTEA NOT NULL CHECK(octet_length(body) BETWEEN 1 AND 2000000),
    first_retrieved_at TIMESTAMPTZ NOT NULL,
    last_retrieved_at TIMESTAMPTZ NOT NULL,
    strong_etag TEXT,
    PRIMARY KEY(reference_key,document_sha256)
)"""

def filing_reference_key(ref):
    from msk_ai_builder_discovery import FilingReference
    from msk_ai_builder_filings import check_url
    if (not isinstance(ref,FilingReference) or not SYMBOL.fullmatch(ref.symbol)
            or type(ref.period_end) is not date or ref.scope not in ("standalone","consolidated")):
        raise BankError("ARCHIVE_REFERENCE_INVALID")
    published=_aware(ref.broadcast_at)
    revised=_aware(ref.revised_at) if ref.revised_at is not None else None
    if published.date()<ref.period_end-timedelta(days=1) or (revised and revised<published):
        raise BankError("ARCHIVE_REFERENCE_INVALID")
    raw=json.dumps({"symbol":ref.symbol,"period":ref.period_end.isoformat(),
        "scope":ref.scope,"url":check_url(ref.url),"broadcast_at":published.isoformat(),
        "revised_at":revised.isoformat() if revised else None},
        sort_keys=True,separators=(",",":"))
    return sha256(raw.encode()).hexdigest(),raw


class WeeklyResearchBank:
    """Explicitly initialized MSK schema. Transactional immutable snapshot + head.

    Stored snapshots are staging records, never approved investment research.
    A failed refresh does not erase history or move the head.
    """
    def __init__(self,dsn,*,connector=None):
        self._dsn=_validate_dsn(dsn)
        self._connect=connector or _connect_postgres
        with self._connect(self._dsn) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
            for sql in SCHEMA:
                conn.execute(sql)

    def replace(self,companies,*,reviewed_at,close_date,reviews,expected_version,now=None):
        now=_aware(now or datetime.now(timezone.utc))
        version,raw=encode_snapshot(companies,reviewed_at=reviewed_at,close_date=close_date,reviews=reviews,now=now)
        payload=json.loads(raw)
        with self._connect(self._dsn) as conn:
            head=conn.execute("SELECT version FROM msk_builder_research.head WHERE id=1 FOR UPDATE").fetchone()
            if head is None:
                raise BankError("HEAD_MISSING")
            current=head[0]
            if current==version:
                return version
            if current!=expected_version:
                raise BankError("VERSION_CONFLICT")
            if current is not None:
                old=conn.execute("SELECT reviewed_at,close_date,payload FROM msk_builder_research.snapshots WHERE version=%s",(current,)).fetchone()
                if old is None or sha256(old[2].encode()).hexdigest()!=current:
                    raise BankError("SNAPSHOT_CORRUPT")
                if reviewed_at<=old[0] or close_date<old[1]:
                    raise BankError("REVIEW_ROLLBACK")
                old_symbols={row["symbol"] for row in json.loads(old[2])["companies"]}
                if set(reviews)!=old_symbols:
                    raise BankError("PREVIOUS_COMPANY_REVIEW_INCOMPLETE")
            elif reviews:
                raise BankError("INITIAL_REVIEWS_MUST_BE_EMPTY")
            conn.execute("""INSERT INTO msk_builder_research.snapshots(version,reviewed_at,close_date,payload)
                            VALUES(%s,%s,%s,%s)""",(version,reviewed_at,close_date,raw))
            conn.execute("UPDATE msk_builder_research.head SET version=%s WHERE id=1",(version,))
        return version

    def _read_head(self,*,now=None,allow_stale=False):
        now=_aware(now or datetime.now(timezone.utc))
        with self._connect(self._dsn) as conn:
            row=conn.execute("""SELECT s.version,s.reviewed_at,s.close_date,s.payload
              FROM msk_builder_research.head h JOIN msk_builder_research.snapshots s ON h.version=s.version
              WHERE h.id=1""").fetchone()
        if row is None:
            raise BankError("BANK_EMPTY")
        version,reviewed,close,raw=row
        if sha256(raw.encode()).hexdigest()!=version:
            raise BankError("SNAPSHOT_CORRUPT")
        if reviewed>now or close>now.astimezone(IST).date():
            raise BankError("BANK_FUTURE")
        if not allow_stale and (now-reviewed>timedelta(days=8) or (now.astimezone(IST).date()-close).days>8):
            raise BankError("BANK_STALE")
        return version,json.loads(raw)

    def read_staging(self,*,now=None):
        return self._read_head(now=now)

    def read_for_review(self,*,now=None):
        # Internal recovery only; stale evidence can identify incumbents, never serve customers.
        return self._read_head(now=now,allow_stale=True)

    def save_recovery_memory(self,version,report,*,expected_digest=None):
        """Explicit staging-only persistence. Never changes the research head."""
        if not isinstance(version,str) or not _RECOVERY_DIGEST.fullmatch(version):
            raise BankError("RECOVERY_VERSION")
        with self._connect(self._dsn) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
            row=conn.execute("SELECT payload FROM msk_builder_research.snapshots WHERE version=%s",(version,)).fetchone()
            if row is None or sha256(row[0].encode()).hexdigest()!=version:
                raise BankError("RECOVERY_SNAPSHOT_MISSING_OR_CORRUPT")
            digest,raw=encode_recovery_memory(report,json.loads(row[0]))
            head=conn.execute("SELECT version FROM msk_builder_research.head WHERE id=1 FOR UPDATE").fetchone()
            if not head or head[0]!=version:
                raise BankError("RECOVERY_HEAD_CHANGED")
            conn.execute(_RECOVERY_SCHEMA)
            current=conn.execute("""SELECT digest FROM msk_builder_research.recovery_memory
                WHERE snapshot_version=%s ORDER BY created_at DESC,digest DESC LIMIT 1""",(version,)).fetchone()
            previous=current[0] if current else None
            if previous==digest:
                return digest
            if previous!=expected_digest:
                raise BankError("RECOVERY_CONCURRENT_UPDATE")
            conn.execute("""INSERT INTO msk_builder_research.recovery_memory(snapshot_version,digest,payload,created_at)
                VALUES(%s,%s,%s,clock_timestamp()) ON CONFLICT(snapshot_version,digest)
                DO UPDATE SET created_at=clock_timestamp()""",(version,digest,raw))
        return digest

    def read_recovery_memory(self,version):
        """Read the latest stored diagnostic only; callers must revalidate sources."""
        if not isinstance(version,str) or not _RECOVERY_DIGEST.fullmatch(version):
            raise BankError("RECOVERY_VERSION")
        with self._connect(self._dsn) as conn:
            exists=conn.execute("SELECT to_regclass('msk_builder_research.recovery_memory')").fetchone()
            if exists is None or exists[0] is None:
                return None
            row=conn.execute("""SELECT digest,payload FROM msk_builder_research.recovery_memory
                WHERE snapshot_version=%s ORDER BY created_at DESC,digest DESC LIMIT 1""",(version,)).fetchone()
        if row is None:
            return None
        digest,raw=row
        if sha256(raw.encode()).hexdigest()!=digest:
            raise BankError("RECOVERY_MEMORY_CORRUPT")
        return digest,json.loads(raw)

    def archived_filing(self,ref,*,download=None,clock=None):
        """Use only fresh bytes for an exact freshly discovered revision.

        Keep historical bytes indefinitely within the explicit storage cap,
        but never relabel their retrieval timestamp or allow stale offline
        evidence. Normal issuer/parser/numerical checks still run upstream.
        """
        from msk_ai_builder_filings import DownloadedFiling, MAX_BYTES, download_filing, strong_etag
        clock=clock or (lambda:datetime.now(timezone.utc))
        conditional=download is None
        download=download or download_filing
        key,raw=filing_reference_key(ref)
        now=_aware(clock())
        with self._connect(self._dsn) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
            conn.execute(_FILING_ARCHIVE_SCHEMA)
            conn.execute("ALTER TABLE msk_builder_research.filing_documents ADD COLUMN IF NOT EXISTS strong_etag TEXT")
            row=conn.execute("""SELECT document_sha256,source_url,reference_payload,body,last_retrieved_at,strong_etag
                FROM msk_builder_research.filing_documents WHERE reference_key=%s
                ORDER BY last_retrieved_at DESC,document_sha256 DESC LIMIT 1""",(key,)).fetchone()
        previous=None
        if row is not None:
            digest,url,payload,body,retrieved,etag=row
            body=bytes(body)
            if (url!=ref.url or payload!=raw or not 0<len(body)<=MAX_BYTES
                    or sha256(body).hexdigest()!=digest or _aware(retrieved)>now):
                raise BankError("ARCHIVE_DOCUMENT_CORRUPT")
            previous=DownloadedFiling(url,body,retrieved,strong_etag(etag))
            if now-retrieved<=timedelta(hours=24):
                return previous
        # Fresh revision discovery remains mandatory; no strong tag means full download.
        doc=(download(ref.url,previous=previous) if conditional and previous is not None
             and previous.etag is not None else download(ref.url))
        fetched=_aware(clock())
        if (not isinstance(doc,DownloadedFiling) or doc.url!=ref.url
                or not isinstance(doc.body,bytes) or not 0<len(doc.body)<=MAX_BYTES
                or not timedelta(0)<=fetched-_aware(doc.retrieved_at)<=timedelta(hours=24)):
            raise BankError("ARCHIVE_DOWNLOAD_INVALID")
        with self._connect(self._dsn) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
            existing=conn.execute("""SELECT source_url,reference_payload,body FROM
                msk_builder_research.filing_documents WHERE reference_key=%s AND document_sha256=%s""",
                (key,doc.digest)).fetchone()
            if existing is not None:
                if existing[0]!=ref.url or existing[1]!=raw or bytes(existing[2])!=doc.body:
                    raise BankError("ARCHIVE_DOCUMENT_CORRUPT")
                conn.execute("""UPDATE msk_builder_research.filing_documents SET
                    strong_etag=CASE WHEN last_retrieved_at<=%s THEN %s ELSE strong_etag END,
                    last_retrieved_at=GREATEST(last_retrieved_at,%s)
                    WHERE reference_key=%s AND document_sha256=%s""",
                    (doc.retrieved_at,strong_etag(doc.etag),doc.retrieved_at,key,doc.digest))
            else:
                used=conn.execute("SELECT COALESCE(sum(octet_length(body)),0) FROM msk_builder_research.filing_documents").fetchone()[0]
                # Storage is optional once the cap is reached. Never delete
                # retained history or make live validation depend on capacity.
                if used+len(doc.body)<=FILING_ARCHIVE_LIMIT:
                    conn.execute("""INSERT INTO msk_builder_research.filing_documents
                        (reference_key,document_sha256,source_url,reference_payload,body,first_retrieved_at,last_retrieved_at,strong_etag)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (key,doc.digest,ref.url,raw,doc.body,doc.retrieved_at,doc.retrieved_at,strong_etag(doc.etag)))
        return doc

    def save_daily_price_review(self, report):
        """Immutable staging receipt per prior artifact and session; no approval."""
        from msk_ai_builder_weekly_sources import CLOSE_CSV, FINAL_ZIP
        if (not isinstance(report,dict) or report.get("schema_version")!=1
                or report.get("publication_status")!="WITHHELD"
                or report.get("status")!="PRICE_RECONCILED_ONLY"):
            raise BankError("DAILY_RECEIPT_INVALID")
        try:
            prior=report["prior_artifact_sha256"]
            day=date.fromisoformat(report["close_date"])
            if not _RECOVERY_DIGEST.fullmatch(prior):
                raise ValueError()
            sources=report["source_receipts"]
            urls=[CLOSE_CSV.format(d=day.strftime("%d%m%Y")),FINAL_ZIP.format(d=day.strftime("%Y%m%d"))]
            if not isinstance(sources,list) or len(sources)!=2 or any(
                set(row)!={"url","sha256"} or row["url"]!=url or not _RECOVERY_DIGEST.fullmatch(row["sha256"])
                for row,url in zip(sources,urls)):
                raise ValueError()
            companies=report["companies"]
            if not isinstance(companies,list) or not 1<=len(companies)<=20:
                raise ValueError()
            clean=[]
            for row in companies:
                if (set(row)!={"symbol","isin","close_date","close_rupees","price_source_url"}
                        or not SYMBOL.fullmatch(row["symbol"]) or not ISIN.fullmatch(row["isin"])
                        or row["close_date"]!=day.isoformat() or row["price_source_url"]!=urls[1]):
                    raise ValueError()
                clean.append({**row,"close_rupees":_decimal(row["close_rupees"],positive=True)})
            if len({r["symbol"] for r in clean})!=len(clean) or len({r["isin"] for r in clean})!=len(clean):
                raise ValueError()
            payload={"schema_version":1,"publication_status":"WITHHELD","status":"PRICE_RECONCILED_ONLY",
                "close_date":day.isoformat(),"prior_artifact_sha256":prior,
                "source_receipts":sources,"companies":sorted(clean,key=lambda r:r["symbol"]),
                "remaining_release_gates":["corporate actions","valuation and risk","independent daily artifact approval"]}
            raw=json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False)
            if len(raw.encode())>32768:
                raise ValueError()
        except (KeyError,TypeError,ValueError,AttributeError,ArithmeticError) as exc:
            raise BankError("DAILY_RECEIPT_INVALID") from exc
        digest=sha256(raw.encode()).hexdigest()
        with self._connect(self._dsn) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
            conn.execute("""CREATE TABLE IF NOT EXISTS msk_builder_research.daily_price_reviews (
                prior_artifact_sha256 CHAR(64) NOT NULL, close_date DATE NOT NULL,
                digest CHAR(64) NOT NULL, payload TEXT NOT NULL CHECK(octet_length(payload)<=32768),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY(prior_artifact_sha256,close_date))""")
            existing=conn.execute("""SELECT digest,payload FROM msk_builder_research.daily_price_reviews
                WHERE prior_artifact_sha256=%s AND close_date=%s""",(prior,day)).fetchone()
            if existing is not None:
                if sha256(existing[1].encode()).hexdigest()!=existing[0]:
                    raise BankError("DAILY_RECEIPT_CORRUPT")
                if existing!=(digest,raw):
                    raise BankError("DAILY_RECEIPT_CONFLICT")
                return digest
            conn.execute("""INSERT INTO msk_builder_research.daily_price_reviews
                (prior_artifact_sha256,close_date,digest,payload) VALUES(%s,%s,%s,%s)""",
                (prior,day,digest,raw))
        return digest

    def read_for_customer(self):
        raise BankError("PRODUCTION_PUBLICATION_DISABLED")

def build_weekly_bank(*,environ=None,connector=None):
    env=os.environ if environ is None else environ
    flag=env.get("MSK_BUILDER_BANK_ENABLED","false")
    if flag not in ("true","false"):
        raise BankError("INVALID_BANK_FLAG")
    if flag=="false":
        return None
    dsn=env.get("MSK_BUILDER_BANK_DATABASE_URL")
    if not dsn:
        raise BankError("MSK_BANK_DSN_REQUIRED")
    return WeeklyResearchBank(dsn,connector=connector)
