"""Explicit public archive cold-copy and restore rehearsal.

Use an independently persistent, operator-approved directory, never a runner
temporary path for production retention. No automatic pruning or new service.
A restored copy is checked against immutable hot metadata before a hot slot
can be released. Cold files are immutable by session, never overwritten.
"""
import base64
import json
import os
from pathlib import Path
import tempfile
from datetime import date

from msk_central_shared_daily_v4 import SourceArchive, MAX_ARCHIVE

MAX_BACKUP_BYTES = 6_000_000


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
