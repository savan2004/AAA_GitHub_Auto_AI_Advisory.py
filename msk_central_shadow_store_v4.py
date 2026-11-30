"""MSK-only local shadow evidence store and incremental collection coordinator.

No production DB, Telegram, AI, or network activation. Trusted adapters own
source-byte verification, market calendars, revision selection and deadlines.
A stored receipt is not publication approval. Conflicts are sticky within a
revision; corrections require a separately reviewed revision.
"""
from contextlib import closing
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3

from msk_central_evidence_v4 import EvidenceKey, Receipt, Resolution, valid_receipt

MAX_FIELDS_PER_BATCH = 50
MAX_RECEIPTS = 60


def _identity(key, revision):
    if not isinstance(key, EvidenceKey) or not isinstance(revision, str) or not revision.strip() or len(revision) > 128:
        raise ValueError("exact evidence identity and revision required")
    return json.dumps([key.symbol, key.isin, key.dataset.value, key.field,
                       key.period_start.isoformat(), key.period_end.isoformat(),
                       key.scope, key.unit, revision], separators=(",", ":"))


def _encode(receipt):
    return json.dumps([str(receipt.value), receipt.source_url, receipt.document_sha256,
                       receipt.published.isoformat(), receipt.locator],
                      separators=(",", ":"), ensure_ascii=False)


class ShadowEvidenceStore:
    def __init__(self, path):
        path = Path(path)
        if not path.is_absolute() or not path.parent.is_dir() or path.is_symlink():
            raise ValueError("explicit local shadow file required")
        self.path = path
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS msk_v4_receipts (identity TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(identity,digest))")
            db.execute("CREATE TABLE IF NOT EXISTS msk_v4_conflicts (identity TEXT PRIMARY KEY)")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def remember(self, key, revision, resolution, *, as_of, verify):
        """Recheck each original document before an atomic idempotent write."""
        identity = _identity(key, revision)
        if type(as_of) is not date or key.period_end > as_of or not isinstance(resolution, Resolution):
            raise ValueError("invalid resolution")
        if resolution.status not in ("verified", "withheld_conflict"):
            return resolution.status
        receipts = resolution.receipts
        if not 1 <= len(receipts) <= MAX_RECEIPTS:
            raise ValueError("invalid receipt count")
        for r in receipts:
            if not valid_receipt(r, key, as_of) or verify(r, key) is not True:
                raise ValueError("original evidence verification failed")
        values = {r.value for r in receipts}
        if resolution.status == "verified" and len(values) != 1:
            raise ValueError("verified resolution disagrees")
        if resolution.status == "withheld_conflict" and len(values) < 2:
            raise ValueError("conflict evidence required")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM msk_v4_conflicts WHERE identity=?", (identity,)).fetchone():
                return "withheld_conflict"
            for r in receipts:
                payload = _encode(r)
                digest = hashlib.sha256(payload.encode()).hexdigest()
                db.execute("INSERT OR IGNORE INTO msk_v4_receipts VALUES(?,?,?)",
                           (identity, digest, payload))
            rows = db.execute("SELECT payload FROM msk_v4_receipts WHERE identity=? LIMIT ?", (identity, MAX_RECEIPTS + 1)).fetchall()
            if len(rows) > MAX_RECEIPTS or len({Decimal(json.loads(p)[0]) for (p,) in rows}) > 1:
                db.execute("INSERT OR IGNORE INTO msk_v4_conflicts VALUES(?)", (identity,))
            conflict = db.execute("SELECT 1 FROM msk_v4_conflicts WHERE identity=?", (identity,)).fetchone()
            return "withheld_conflict" if conflict else "verified"

    def load(self, key, revision, *, as_of, verify):
        return self.load_many((key,), revision, as_of=as_of, verify=verify)[key]

    def load_many(self, keys, revision, *, as_of, verify):
        """One read transaction for an exact bounded evidence bundle.

        Copy only bounded receipts under the snapshot. Independent source
        verification runs after closing the transaction; no network under lock.
        A reader never mixes fields from different database snapshots.
        """
        from itertools import islice
        keys = tuple(islice(keys, MAX_FIELDS_PER_BATCH + 1))
        if not 1 <= len(keys) <= MAX_FIELDS_PER_BATCH or any(not isinstance(k, EvidenceKey) for k in keys) or len(set(keys)) != len(keys):
            raise ValueError("unique bounded batch required")
        identities = {k: _identity(k, revision) for k in keys}
        raw, out = {}, {}
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            for key, identity in identities.items():
                if type(as_of) is not date or key.period_end > as_of:
                    out[key] = Resolution("withheld_future_period")
                    continue
                if db.execute("SELECT 1 FROM msk_v4_conflicts WHERE identity=?", (identity,)).fetchone():
                    out[key] = Resolution("withheld_conflict")
                    continue
                raw[key] = db.execute("SELECT digest,payload FROM msk_v4_receipts WHERE identity=? LIMIT ?",
                                      (identity, MAX_RECEIPTS + 1)).fetchall()
        for key, rows in raw.items():
            out[key] = self._decode_rows(rows, key, as_of, verify)
        return {key: out[key] for key in keys}

    @staticmethod
    def _decode_rows(rows, key, as_of, verify):
        if not rows:
            return Resolution("withheld_missing")
        receipts = []
        try:
            if len(rows) > MAX_RECEIPTS:
                raise ValueError("receipt bound")
            for digest, payload in rows:
                if hashlib.sha256(payload.encode()).hexdigest() != digest:
                    raise ValueError("receipt integrity")
                value, url, source_hash, published, locator = json.loads(payload)
                r = Receipt(key, Decimal(value), url, source_hash, date.fromisoformat(published), locator)
                if r.published > as_of:
                    continue
                if not valid_receipt(r, key, as_of) or verify(r, key) is not True:
                    raise ValueError("source evidence no longer valid")
                receipts.append(r)
        except Exception:
            return Resolution("withheld_invalid_receipt")
        if not receipts:
            return Resolution("withheld_missing")
        if len({r.value for r in receipts}) != 1:
            return Resolution("withheld_conflict")
        return Resolution("verified", tuple(receipts))


def collect_batch(store, keys, *, revision, as_of, verify, resolve_missing):
    """Reuse exact verified receipts; recover only missing fields, never conflicts.

    Callers pass up to 50 explicit evidence keys and trusted bounded adapters.
    Return every requested key, including failures. This shadow path is not a
    consumer release gate; no live financial analysis or recommendation follows.
    """
    from itertools import islice
    keys = tuple(islice(keys, MAX_FIELDS_PER_BATCH + 1))
    if not 1 <= len(keys) <= MAX_FIELDS_PER_BATCH or any(not isinstance(k, EvidenceKey) for k in keys) or len(set(keys)) != len(keys):
        raise ValueError("unique bounded batch required")
    if type(as_of) is not date:
        raise ValueError("explicit as-of required")
    out = {}
    for key in keys:
        current = store.load(key, revision, as_of=as_of, verify=verify)
        if current.status not in ("withheld_missing", "withheld_invalid_receipt"):
            out[key] = current
            continue
        try:
            candidate = resolve_missing(key)
            if not isinstance(candidate, Resolution):
                raise ValueError("invalid resolver output")
            if candidate.status in ("verified", "withheld_conflict"):
                store.remember(key, revision, candidate, as_of=as_of, verify=verify)
                out[key] = store.load(key, revision, as_of=as_of, verify=verify)
            else:
                out[key] = candidate
        except Exception:
            out[key] = Resolution("withheld_provider_failure")
    return out
