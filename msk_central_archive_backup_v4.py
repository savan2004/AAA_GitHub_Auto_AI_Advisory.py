"""Verified public archive backup and restore for separate durable storage."""
import base64
import json
import logging
import os
from pathlib import Path
import tempfile
from datetime import date

from msk_central_shared_daily_v4 import (
    SourceArchive, MAX_ARCHIVE, MAX_SESSIONS, PROTECTED_RECENT_SESSIONS, TABLE,
)

MAX_BACKUP_BYTES = 6_000_000
MAX_COLD_SESSIONS = 16
COLD_TABLE = "public.msk_v4_cold_daily_archive"
COLD_LOCK = 40701053
LOG = logging.getLogger(__name__)


class ColdArchiveDirectory:
    def __init__(self, root):
        self.root=Path(root)
        if not self.root.is_absolute() or not self.root.is_dir() or self.root.is_symlink():
            raise ValueError("explicit independent persistent cold directory required")

    def _path(self, session):
        if type(session) is not date:
            raise ValueError("exact session required")
        return self.root / (session.isoformat()+".json")

    def restore(self, session):
        path=self._path(session)
        if path.is_symlink():
            raise ValueError("unsafe cold file")
        with path.open("rb") as f:
            raw=f.read(MAX_BACKUP_BYTES+1)
        if not 0<len(raw)<=MAX_BACKUP_BYTES:
            raise ValueError("cold file size")
        data=json.loads(raw)
        if set(data)!={"session","observed_on","url","digest","raw"} or data["session"]!=session.isoformat():
            raise ValueError("wrong cold session or schema")
        content=base64.b64decode(data["raw"],validate=True)
        return SourceArchive(session,date.fromisoformat(data["observed_on"]),data["url"],data["digest"],content)

    def backup(self, source):
        if not isinstance(source,SourceArchive):
            raise ValueError("validated source required")
        path=self._path(source.session)
        payload=json.dumps({"session":source.session.isoformat(),
          "observed_on":source.observed_on.isoformat(),"url":source.url,
          "digest":source.digest,"raw":base64.b64encode(source.raw).decode("ascii")},
          separators=(",",":")).encode()
        if len(payload)>MAX_BACKUP_BYTES:
            raise ValueError("cold file size")
        temporary=None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root,prefix=".msk-v4-",delete=False) as out:
                temporary=Path(out.name)
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
            try:
                # Same-directory atomic publication without replacing an existing backup.
                os.link(temporary,path)
            except FileExistsError:
                pass
            if os.name != "nt":
                fd=os.open(self.root,os.O_RDONLY | getattr(os,"O_DIRECTORY",0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            restored=self.restore(source.session)
            if restored!=source:
                raise ValueError("cold copy mismatch")
            return restored
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def backup_restore_and_prune(store, cold, session):
    """Explicit maintenance: verified cold restore before any hot removal."""
    state,source=store.lookup(session)
    if state!="retained" or source is None:
        return "withheld_"+state
    restored=cold.backup(source)
    if restored!=source:
        raise ValueError("cold restore differs from source")
    return store.prune_archived(restored)


class PostgresColdArchive:
    """Immutable original bytes on a separately configured durable database."""

    def __init__(self, connect):
        self.connect = connect

    def initialize(self):
        with self.connect() as db:
            db.execute("SET LOCAL statement_timeout = '10000ms'")
            db.execute(f"""CREATE TABLE IF NOT EXISTS {COLD_TABLE} (
                session DATE PRIMARY KEY, observed_on DATE NOT NULL,
                source_url TEXT NOT NULL, digest CHAR(64) NOT NULL,
                raw BYTEA NOT NULL CHECK (octet_length(raw) BETWEEN 1 AND {MAX_ARCHIVE}),
                CHECK (observed_on >= session))""")

    def _restore(self, db, session):
        row = db.execute(f"""SELECT observed_on,source_url,digest,raw FROM {COLD_TABLE}
            WHERE session=%s AND octet_length(raw)<=%s""", (session, MAX_ARCHIVE)).fetchone()
        if row is None:
            return None
        observed, url, digest, raw = row
        return SourceArchive(session, observed, url, str(digest).strip(), bytes(raw))

    def restore(self, session):
        if type(session) is not date:
            raise ValueError("exact cold session required")
        with self.connect() as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout = '5000ms'")
            return self._restore(db, session)

    def backup(self, source):
        if not isinstance(source, SourceArchive):
            raise ValueError("validated source required")
        with self.connect() as db:
            db.execute("SET LOCAL statement_timeout = '10000ms'")
            db.execute("SELECT pg_advisory_xact_lock(%s)", (COLD_LOCK,))
            db.execute(f"""INSERT INTO {COLD_TABLE} (session,observed_on,source_url,digest,raw)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (session) DO NOTHING""",
                (source.session, source.observed_on, source.url, source.digest, source.raw))
            restored = self._restore(db, source.session)
            if restored != source:
                raise ValueError("cold restore differs from source")
            # Protect four SHA-valid sessions even if newer rows are corrupted.
            # Rank the rest after the protected set, keeping total bytes bounded.
            removed = db.execute(f"""WITH protected AS (
                    SELECT session FROM {COLD_TABLE}
                    WHERE encode(sha256(raw),'hex') = digest
                    ORDER BY session DESC LIMIT %s
                ), ranked AS (
                    SELECT c.session FROM {COLD_TABLE} c
                    LEFT JOIN protected p ON p.session=c.session
                    ORDER BY (p.session IS NOT NULL) DESC, c.session DESC
                    OFFSET %s
                )
                DELETE FROM {COLD_TABLE} c USING ranked r WHERE c.session=r.session
                RETURNING c.session""",
                (PROTECTED_RECENT_SESSIONS, MAX_COLD_SESSIONS)).fetchall()
            if (source.session,) in removed:
                raise ValueError("archive outside cold retention window")
            return restored


def make_hot_room(store, cold):
    """Free a full hot store only after its oldest eligible copy is durable."""
    with store.connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        db.execute("SET LOCAL statement_timeout = '5000ms'")
        rows = db.execute(f"""SELECT session, conflict FROM {TABLE}
            WHERE raw IS NOT NULL ORDER BY session DESC LIMIT %s""", (MAX_SESSIONS,)).fetchall()
    if len(rows) < MAX_SESSIONS:
        return
    for session, conflict in reversed(rows[PROTECTED_RECENT_SESSIONS:]):
        if conflict:
            continue
        try:
            if backup_restore_and_prune(store, cold, session) == "archived":
                return
        except ValueError:
            LOG.warning("MSK_V4_COLD_PRUNE_WITHHELD session=%s reason=unverified_backup", session)
