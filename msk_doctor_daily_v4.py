"""Request-local official V4 daily rows for the read-only Doctor worker."""
import base64
import json
import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from msk_central_consumer_v4 import daily_keys, _assemble
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_security_master_v4 import load_master
from msk_central_shared_daily_v4 import MAX_ARCHIVE, PostgresArchiveStore, SourceArchive
from portfolio_doctor_live import expected_doctor_session, previous_doctor_session
from scripts.msk_central_500_evidence import ARCHIVES, fetch


PUBLIC_ARCHIVE_DIR = "MSK_DOCTOR_V4_INTERNAL_ARCHIVE_DIR"
MAX_BUNDLE = ((MAX_ARCHIVE + 2) // 3) * 4 + 1024


@contextmanager
def retained_public_archives(now, *, store=None):
    """Stage two public documents independently of the customer's input."""
    if store is None:
        dsn = os.environ.get("MSK_DOCTOR_V4_PUBLIC_READER_URL", "")
        url = urlsplit(dsn)
        if (url.scheme not in ("postgres", "postgresql") or not url.hostname
                or not url.hostname.endswith(".neon.tech")
                or parse_qs(url.query).get("sslmode") != ["require"]):
            raise ValueError("Dedicated TLS public archive reader required")
        import psycopg
        store = PostgresArchiveStore(lambda: psycopg.connect(dsn, connect_timeout=5))
    current = expected_doctor_session(now)
    with TemporaryDirectory(prefix="msk-public-daily-") as directory:
        for day in (current, previous_doctor_session(current)):
            source = store.load(day)
            if source is None or source.session != day or source.observed_on > now.date():
                continue
            (Path(directory) / f"{day}.json").write_text(json.dumps({
                "observed": source.observed_on.isoformat(), "url": source.url,
                "digest": source.digest, "raw": base64.b64encode(source.raw).decode("ascii"),
            }), encoding="ascii")
        yield directory


def read_retained_archive(directory, session):
    with (Path(directory) / f"{session}.json").open("rb") as handle:
        encoded = handle.read(MAX_BUNDLE + 1)
    if len(encoded) > MAX_BUNDLE:
        raise ValueError("Public archive handoff exceeds budget")
    entry = json.loads(encoded)
    return SourceArchive(session, date.fromisoformat(entry["observed"]), entry["url"],
                         entry["digest"], base64.b64decode(entry["raw"], validate=True))


class DoctorDailyRows:
    def __init__(self, symbols, now, *, get=fetch, master=load_master, retained=None):
        self.symbols = tuple(dict.fromkeys(symbols))
        if not 1 <= len(self.symbols) <= 10:
            raise ValueError("Invalid Doctor evidence batch")
        current = expected_doctor_session(now)
        self.sessions = (current, previous_doctor_session(current))
        self.as_of = now.date()
        self.get = get
        self.retained = retained
        rows, receipt = master(fetch=get)
        self.listings = {s: rows[s] for s in self.symbols if receipt and s in rows}
        self.cache = {}

    def __call__(self, session, wanted):
        if session not in self.sessions or not set(wanted).issubset(self.symbols):
            return {}
        if session not in self.cache:
            self.cache[session] = self._read(session)
        return {s: self.cache[session][s] for s in wanted if s in self.cache[session]}

    def _read(self, session):
        identities = {s: isin for s, (isin, listed) in self.listings.items() if listed <= session}
        if not identities or len(set(identities.values())) != len(identities):
            return {}
        # Mirrors can contain different partial snapshots. Prefer one archive
        # with the greatest complete identity coverage; never combine rows from
        # separate files. Continue to the next mirror when a valid file is partial.
        best_rows = {}
        for load in self._sources(session):
            try:
                raw, url, observed = load()
                doc = OfficialDailyDocument(raw, url, session=session,
                    observed_on=observed, identities=identities, series={s: "EQ" for s in identities})
            except Exception:
                continue
            rows = {}
            for sym, isin in identities.items():
                keys = daily_keys(sym, isin, session)
                bar = _assemble(keys, {k: doc.resolve(k) for k in keys}, self.as_of).bar
                previous = doc.previous_close(sym)
                if bar is not None and previous is not None:
                    rows[sym] = dict(Open=bar.open, High=bar.high, Low=bar.low, Close=bar.close,
                                     Volume=bar.volume, PreviousClose=previous)
            if len(rows) > len(best_rows):
                best_rows = rows
            if len(rows) == len(identities):
                return rows
        return best_rows

    def _sources(self, session):
        if self.retained is not None:
            def load_retained():
                source = self.retained(session)
                if source.session != session or source.observed_on > self.as_of:
                    raise ValueError("Invalid public archive session")
                return source.raw, source.url, source.observed_on
            yield load_retained
            return
        for template in ARCHIVES:
            url = template.format(day=session.strftime("%Y%m%d"))
            yield lambda url=url: (self.get(url, MAX_ARCHIVE), url, self.as_of)
