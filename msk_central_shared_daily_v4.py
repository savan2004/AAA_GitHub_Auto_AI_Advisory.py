"""MSK public-data durable daily gateway, explicitly constructed, default OFF.

The gateway stores one immutable original NSE archive per session. It does
not collect private holdings, call AI, approve trades or enable a live route.
The caller owns independently verified current roster identities and calendar.
A daily bar is not proof of independently verified full history/fundamentals.
"""
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from itertools import islice
from types import MappingProxyType
import json

from msk_central_consumer_v4 import DailyConsumer, ConsumerResult, PRODUCTS, MAX_SYMBOLS_PER_READ
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_evidence_v4 import official_url, Resolution
from scripts.msk_central_500_evidence import ARCHIVES, archive_rows, CORE_SERIES, TOTAL_SERIES, SYMBOL, ISIN, ARCHIVE_PARSER_VERSION

MAX_ARCHIVE = 4_000_000
MAX_SESSIONS = 8
PROTECTED_RECENT_SESSIONS = 4
TABLE = "public.msk_v4_public_daily_archive"
LOCK = 40701052


@dataclass(frozen=True)
class SourceArchive:
    session: date
    observed_on: date
    url: str
    digest: str
    raw: bytes
    parser_version: str = ARCHIVE_PARSER_VERSION
    field_provenance: dict = field(default_factory=dict)

    def __post_init__(self):
        if (type(self.session) is not date or type(self.observed_on) is not date
                or self.session > self.observed_on or not isinstance(self.raw, bytes)
                or not 0 < len(self.raw) <= MAX_ARCHIVE
                or sha256(self.raw).hexdigest() != self.digest
                or not official_url(self.url)
                or self.url not in {u.format(day=self.session.strftime("%Y%m%d")) for u in ARCHIVES}):
            raise ValueError("invalid original public archive")


class PostgresArchiveStore:
    """Dedicated public-research DB only; injected connection factory.

    Explicit initialize/write paths, no schema creation on reads. No network
    under database locks. Conflicting documents fail closed for the session.
    Retention is bounded; no automatic deletion of referenced evidence.
    """
    def __init__(self, connect):
        if not callable(connect):
            raise ValueError("explicit MSK public-research connection required")
        self.connect = connect

    def initialize(self):
        with self.connect() as db:
            db.execute("SET LOCAL statement_timeout = '10000ms'")
            db.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
                session DATE PRIMARY KEY, observed_on DATE NOT NULL,
                source_url TEXT NOT NULL, digest CHAR(64) NOT NULL,
                raw BYTEA CHECK (octet_length(raw) BETWEEN 1 AND {MAX_ARCHIVE}),
                conflict BOOLEAN NOT NULL DEFAULT FALSE,
                parser_version TEXT NOT NULL DEFAULT '{ARCHIVE_PARSER_VERSION}',
                field_provenance JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                retained_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                CHECK (observed_on >= session))""")
            db.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS parser_version TEXT NOT NULL DEFAULT '{ARCHIVE_PARSER_VERSION}'")
            db.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS field_provenance JSONB NOT NULL DEFAULT '{{}}'::jsonb")
            db.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS retained_at TIMESTAMPTZ NOT NULL DEFAULT now()")

    def load(self, session):
        if type(session) is not date:
            raise ValueError("exact session required")
        with self.connect() as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout = '5000ms'")
            row = db.execute(f"SELECT observed_on,source_url,digest,raw,conflict,parser_version,field_provenance FROM {TABLE} WHERE session=%s AND octet_length(raw)<=%s",
                             (session, MAX_ARCHIVE)).fetchone()
        if row is None or row[4]:
            return None
        provenance = row[6] if isinstance(row[6], dict) else json.loads(row[6] or "{}")
        return SourceArchive(session, row[0], row[1], str(row[2]).strip(), bytes(row[3]), row[5], provenance)

    def retain(self, source):
        if not isinstance(source, SourceArchive):
            raise ValueError("validated archive required")
        with self.connect() as db:
            db.execute("SET LOCAL statement_timeout = '10000ms'")
            db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            row = db.execute(f"SELECT digest,conflict,raw IS NOT NULL FROM {TABLE} WHERE session=%s FOR UPDATE",
                             (source.session,)).fetchone()
            if row:
                if row[1]:
                    return "withheld_conflict"
                if str(row[0]).strip() != source.digest:
                    db.execute(f"UPDATE {TABLE} SET conflict=TRUE WHERE session=%s", (source.session,))
                    return "withheld_conflict"
                return "reused" if row[2] else "withheld_archived"
            if db.execute(f"SELECT count(*) FROM {TABLE} WHERE raw IS NOT NULL").fetchone()[0] >= MAX_SESSIONS:
                return "withheld_capacity"
            db.execute(f"INSERT INTO {TABLE} (session,observed_on,source_url,digest,raw,parser_version,field_provenance) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                       (source.session,source.observed_on,source.url,source.digest,source.raw,
                        source.parser_version, json.dumps(source.field_provenance, sort_keys=True)))
            return "stored"

    def enable_archival(self):
        """Explicit schema migration for an existing installation."""
        with self.connect() as db:
            db.execute("SET LOCAL statement_timeout = '10000ms'")
            db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            db.execute(f"ALTER TABLE {TABLE} ALTER COLUMN raw DROP NOT NULL")

    def prune_archived(self, restored):
        """Release one hot slot after the operator restores a verified cold copy.

        The durable digest, source, observation date and conflict marker remain.
        Recent files are protected even when a scheduled writer misses a day.
        """
        if not isinstance(restored, SourceArchive):
            raise ValueError("validated restored archive required")
        with self.connect() as db:
            db.execute("SET LOCAL statement_timeout = '10000ms'")
            db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            row = db.execute(f"""SELECT observed_on,source_url,digest,raw IS NOT NULL,conflict
                FROM {TABLE} WHERE session=%s FOR UPDATE""", (restored.session,)).fetchone()
            if row is None:
                return "withheld_missing"
            if row[4]:
                return "withheld_conflict"
            if (row[0], row[1], str(row[2]).strip()) != (restored.observed_on, restored.url, restored.digest):
                return "withheld_backup_mismatch"
            if not row[3]:
                return "already_archived"
            newer = db.execute(f"""SELECT count(*) FROM {TABLE}
                WHERE session>%s AND raw IS NOT NULL AND NOT conflict""",
                (restored.session,)).fetchone()[0]
            if newer < PROTECTED_RECENT_SESSIONS:
                return "withheld_recent"
            db.execute(f"UPDATE {TABLE} SET raw=NULL WHERE session=%s", (restored.session,))
            return "archived"


class _DocumentStore:
    def __init__(self, document):
        self.document = document

    def load_many(self, keys, revision, *, as_of, verify):
        out = {}
        for key in keys:
            result = self.document.resolve(key)
            if result.status == "verified" and not all(verify(r,key) is True for r in result.receipts):
                result = Resolution("withheld_invalid_receipt")
            out[key] = result
        return out


class SharedDailyGateway:
    """All eight roles read the same public source; only missing data fetches.

    The roster must be sourced independently from official membership and
    exact symbol/ISIN/series. No admission from private portfolio input.
    Caller must use the actual trading-session calendar, not a weekday guess.
    """
    def __init__(self, store, *, identities, series, completed_session):
        identities, series = dict(identities), dict(series)
        if (not 1 <= len(identities) <= 700 or set(identities) != set(series)
                or len(set(identities.values())) != len(identities)
                or not all(SYMBOL.fullmatch(s) and ISIN.fullmatch(i) for s,i in identities.items())
                or not all(k in TOTAL_SERIES for k in series.values())
                or not callable(completed_session)):
            raise ValueError("bounded official admitted roster required")
        self.store = store
        self.identities = MappingProxyType(identities)
        self.series = MappingProxyType(series)
        self.completed_session = completed_session

    def _completed(self, session, as_of):
        try:
            return type(session) is date and type(as_of) is date and session <= as_of and self.completed_session(session) is True
        except Exception:
            return False

    def collect(self, session, *, observed_on, fetch):
        """Single scheduled writer; never called by a Telegram request.

        Reuse retained original bytes on subsequent collection. A missing
        session attempts only the allowlisted official endpoints, bounded.
        A partial archive is retained with explicit missing/rejected counts.
        Existing live consumer confirmation rules remain authoritative.
        """
        if not self._completed(session, observed_on):
            return {"status":"withheld_uncompleted_session"}
        try:
            source = self.store.load(session)
        except Exception:
            return {"status":"withheld_store_failure"}
        candidates = ((source.url, source.raw, source.observed_on),) if source else ()
        def sources():
            yield from candidates
            if not source:
                for template in ARCHIVES:
                    url = template.format(day=session.strftime("%Y%m%d"))
                    if not official_url(url):
                        continue
                    try:
                        yield url, fetch(url, MAX_ARCHIVE), observed_on
                    except Exception:
                        continue
        best = None
        for url, raw, observed in sources():
            try:
                item = SourceArchive(session, observed, url, sha256(raw).hexdigest(), raw)
                if item.observed_on > observed_on:
                    continue
                accepted, rejected, provenance = archive_rows(raw, self.identities, session,
                    series=self.series, total_shadow=True, return_provenance=True)
                if not accepted:
                    continue
            except Exception:
                continue
            item = SourceArchive(item.session, item.observed_on, item.url, item.digest, item.raw,
                                 ARCHIVE_PARSER_VERSION, {**provenance, "requested_count": len(self.identities),
                                                           "source_sha256": item.digest})
            if best is None or len(accepted) > len(best[1]):
                best = item, accepted, rejected
            if len(accepted) == len(self.identities):
                break
        if best is None:
            return {"status":"withheld_archive_unavailable","publication_allowed":False}
        item, accepted, rejected = best
        try:
            state = "reused" if source else self.store.retain(item)
        except Exception:
            state = "withheld_store_failure"
        return {"status":state,"session":session.isoformat(),
                "matched":len(accepted),"requested":len(self.identities),
                "missing":sorted(set(self.identities)-set(accepted)),
                "rejected":sorted(rejected),"sha256":item.digest,
                "publication_allowed":False}

    def read(self, product, symbols, *, session, as_of):
        """Read-only, bounded; never fetches or approves missing data."""
        names = tuple(islice(symbols, MAX_SYMBOLS_PER_READ + 1))
        if (product not in PRODUCTS or not 1 <= len(names) <= MAX_SYMBOLS_PER_READ
                or len(set(names)) != len(names) or not set(names)<=set(self.identities)):
            raise ValueError("explicit admitted product and bounded unique symbols required")
        def withheld(reason):
            return {name:ConsumerResult(reason) for name in names}
        if not self._completed(session, as_of):
            return withheld("withheld_uncompleted_session")
        try:
            source = self.store.load(session)
            if source is None or source.observed_on > as_of:
                return withheld("withheld_missing_archive")
            doc = OfficialDailyDocument(source.raw, source.url, session=session,
                   observed_on=source.observed_on,
                   identities={s:self.identities[s] for s in names},
                   series={s:self.series[s] for s in names}, total_shadow=True)
            reader = DailyConsumer(_DocumentStore(doc), identities=self.identities,
                        verify=doc.verify, completed_session=self.completed_session)
            return reader.read(product,names,session=session,as_of=as_of,revision=source.digest)
        except Exception:
            return withheld("withheld_store_failure")
