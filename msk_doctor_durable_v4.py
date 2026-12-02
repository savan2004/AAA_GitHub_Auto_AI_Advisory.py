"""Credential-free in-memory handoff of public V4 archives to the Doctor worker.

The parent reads at most two exact public sessions. The private worker receives
only validated original bytes and metadata, never a DSN or a DB connection.
"""
import json
import os
import struct
from datetime import date
from urllib.parse import urlsplit, parse_qs
from msk_central_shared_daily_v4 import MAX_ARCHIVE, SourceArchive, PostgresArchiveStore
from portfolio_doctor_input import MAX_BYTES

FLAG = "MSK_DOCTOR_V4_DURABLE_ENABLED"
MAX_METADATA = 4096
MAX_WIRE = MAX_BYTES + 2 * MAX_ARCHIVE + MAX_METADATA + 4


def public_sources(now):
    """Read-only, independent of holdings; missing/corrupt sessions stay absent."""
    from portfolio_doctor_live import expected_doctor_session, previous_doctor_session
    try:
        dsn = os.getenv("MSK_INDEX_DATABASE_URL", "")
        parsed = urlsplit(dsn)
        if (parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname
                or not parsed.hostname.endswith(".neon.tech")
                or parse_qs(parsed.query).get("sslmode") != ["require"]):
            return {}
        import psycopg
        store = PostgresArchiveStore(lambda: psycopg.connect(dsn, connect_timeout=5))
        current = expected_doctor_session(now)
        sessions = (current, previous_doctor_session(current))
    except Exception:
        return {}
    result = {}
    for session in sessions:
        try:
            item = store.load(session)
            if item is not None and item.session == session and item.observed_on <= now.date():
                result[session] = item
        except Exception:
            continue
    return result


def pack(payload, sources):
    if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_BYTES or len(sources) > 2:
        raise ValueError("invalid Doctor bundle")
    items = []
    blobs = []
    for session, item in sorted(sources.items()):
        if not isinstance(item, SourceArchive) or item.session != session:
            raise ValueError("invalid public source")
        items.append([session.isoformat(), item.observed_on.isoformat(),
                      item.url, item.digest, len(item.raw)])
        blobs.append(item.raw)
    meta = json.dumps({"payload_size": len(payload), "sources": items},
                      separators=(",", ":")).encode("utf-8")
    if len(meta) > MAX_METADATA:
        raise ValueError("invalid bundle metadata")
    return b"".join([struct.pack(">I", len(meta)), meta, payload, *blobs])


def unpack(wire):
    if not isinstance(wire, bytes) or not 4 < len(wire) <= MAX_WIRE:
        raise ValueError("invalid Doctor bundle")
    size, = struct.unpack(">I", wire[:4])
    if not 0 < size <= MAX_METADATA or 4 + size > len(wire):
        raise ValueError("invalid bundle metadata")
    meta = json.loads(wire[4:4 + size])
    payload_size, items = meta["payload_size"], meta["sources"]
    if (type(payload_size) is not int or not 0 < payload_size <= MAX_BYTES
            or not isinstance(items, list) or len(items) > 2):
        raise ValueError("invalid bundle bounds")
    pos = 4 + size
    if pos + payload_size > len(wire):
        raise ValueError("truncated Doctor bundle")
    payload = wire[pos:pos + payload_size]
    pos += payload_size
    sources = {}
    for day, observed, url, digest, count in items:
        session = date.fromisoformat(day)
        if (session in sources or type(count) is not int
                or not 0 < count <= MAX_ARCHIVE or pos + count > len(wire)):
            raise ValueError("invalid public archive length")
        sources[session] = SourceArchive(session, date.fromisoformat(observed),
                                         url, digest, wire[pos:pos + count])
        pos += count
    if pos != len(wire):
        raise ValueError("unexpected trailing Doctor bundle data")
    return payload, sources
