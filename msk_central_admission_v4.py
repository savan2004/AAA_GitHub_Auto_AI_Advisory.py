"""Durable, atomic admission ledger for the Central Data V4 roster.

The in-memory ``Universe`` contract remains useful for planning, but it is
not sufficient when two workers admit symbols at the same time.  This module
is the small durable boundary: it validates symbol/ISIN identity, commits a
complete roster version in one transaction, and makes the 500 + 200 limits
database-enforced rather than advisory.

This is deliberately storage-injected and has no network or production
connection defaults.  A deployment must provide the approved Neon connection
and the official roster receipt to use it.
"""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3

from msk_central_data_v4 import CORE_LIMIT, EXTRA_LIMIT, TOTAL_LIMIT, normalize_symbol

ISIN = re.compile(r"IN[A-Z0-9]{9}[0-9]")
SERIES = {"EQ", "BE", "BZ", "SM", "ST"}
SCHEMA_VERSION = 1


def validate_identity(symbol, isin, series="EQ"):
    symbol = normalize_symbol(symbol)
    if not isinstance(isin, str) or not ISIN.fullmatch(isin.strip().upper()):
        raise ValueError("valid ISIN required")
    series = str(series).strip().upper()
    if series not in SERIES:
        raise ValueError("unsupported NSE series")
    return symbol, isin.strip().upper(), series


def _validated_rows(rows, *, core):
    if not isinstance(rows, dict):
        rows = dict(rows)
    out = {}
    seen_isins = set()
    for symbol, value in rows.items():
        if isinstance(value, str):
            isin, series = value, "EQ"
        else:
            try:
                isin, series = value
            except (TypeError, ValueError):
                raise ValueError("roster rows must be ISIN or (ISIN, series)")
        symbol, isin, series = validate_identity(symbol, isin, series)
        if isin in seen_isins:
            raise ValueError("duplicate ISIN")
        seen_isins.add(isin)
        out[symbol] = (isin, series, "core" if core else "extra")
    return out


class AdmissionLedger:
    """SQLite implementation used by shadow CI and as a Neon schema model."""

    def __init__(self, path):
        path = Path(path)
        if not path.is_absolute() or not path.parent.is_dir() or path.is_symlink():
            raise ValueError("explicit local admission database required")
        self.path = path
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("""CREATE TABLE IF NOT EXISTS msk_v4_roster_versions (
                roster_version TEXT PRIMARY KEY,
                source_sha256 TEXT NOT NULL,
                source_url TEXT NOT NULL,
                admitted_at TEXT NOT NULL,
                schema_version INTEGER NOT NULL,
                core_count INTEGER NOT NULL CHECK(core_count=500),
                extra_count INTEGER NOT NULL CHECK(extra_count BETWEEN 0 AND 200),
                total_count INTEGER NOT NULL CHECK(total_count BETWEEN 500 AND 700))""")
            db.execute("""CREATE TABLE IF NOT EXISTS msk_v4_admissions (
                roster_version TEXT NOT NULL REFERENCES msk_v4_roster_versions(roster_version),
                symbol TEXT NOT NULL,
                isin TEXT NOT NULL,
                series TEXT NOT NULL,
                tier TEXT NOT NULL CHECK(tier IN ('core','extra')),
                PRIMARY KEY(roster_version, symbol),
                UNIQUE(roster_version, isin))""")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def replace_roster(self, roster_version, core, extras=(), *, source_sha256, source_url,
                       admitted_at=None):
        """Atomically publish one complete validated roster version.

        Existing versions are immutable.  Replaying the same version is
        idempotent only when its rows and receipt metadata are identical.
        """
        if not isinstance(roster_version, str) or not roster_version.strip():
            raise ValueError("roster version required")
        if not isinstance(source_sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", source_sha256):
            raise ValueError("source sha256 required")
        if not isinstance(source_url, str) or not source_url.startswith("https://"):
            raise ValueError("official source URL required")
        core_rows = _validated_rows(core, core=True)
        extra_rows = _validated_rows(extras, core=False)
        if len(core_rows) != CORE_LIMIT or len(extra_rows) > EXTRA_LIMIT:
            raise ValueError("roster must contain exactly 500 core and at most 200 extras")
        if set(core_rows) & set(extra_rows) or {v[0] for v in core_rows.values()} & {v[0] for v in extra_rows.values()}:
            raise ValueError("duplicate core/extra identity")
        rows = {**core_rows, **extra_rows}
        if len(rows) > TOTAL_LIMIT:
            raise ValueError("atomic 700-stock admission cap exceeded")
        stamp = admitted_at or datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT source_sha256,source_url FROM msk_v4_roster_versions WHERE roster_version=?",
                                  (roster_version,)).fetchone()
            if existing:
                if tuple(existing) != (source_sha256, source_url):
                    raise ValueError("roster version receipt mismatch")
                return self.snapshot(roster_version)
            db.execute("INSERT INTO msk_v4_roster_versions VALUES(?,?,?,?,?,?,?,?)",
                       (roster_version, source_sha256, source_url, stamp, SCHEMA_VERSION,
                        len(core_rows), len(extra_rows), len(rows)))
            db.executemany("INSERT INTO msk_v4_admissions VALUES(?,?,?,?,?)",
                           [(roster_version, symbol, isin, series, tier)
                            for symbol, (isin, series, tier) in rows.items()])
        return self.snapshot(roster_version)

    def snapshot(self, roster_version):
        with closing(self._connect()) as db:
            meta = db.execute("SELECT roster_version,source_sha256,source_url,admitted_at,core_count,extra_count,total_count FROM msk_v4_roster_versions WHERE roster_version=?", (roster_version,)).fetchone()
            if not meta:
                return None
            rows = db.execute("SELECT symbol,isin,series,tier FROM msk_v4_admissions WHERE roster_version=? ORDER BY tier,symbol", (roster_version,)).fetchall()
        return {"roster_version": meta[0], "source_sha256": meta[1], "source_url": meta[2],
                "admitted_at": meta[3], "core_count": meta[4], "extra_count": meta[5],
                "total_count": meta[6], "rows": rows}
